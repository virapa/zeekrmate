"""Security tests for mixed web authentication, CSRF, rate limiting, and input hardening."""

from __future__ import annotations

import asyncio
import base64
import re
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from zeekrmate.config import AppConfig
from zeekrmate.db.base import Base, create_engine_and_sessionmaker
from zeekrmate.db.models import (
    Car,
    CarSettings,
    ChargingProcess,
    GeoFence,
    GlobalSettings,
    WebUser,
)
from zeekrmate.web.app import create_app
from zeekrmate.web.auth_security import (
    _PBKDF2_ITERATIONS,
    SESSION_COOKIE_NAME,
    LoginRateLimiter,
    WebSecurityManager,
    hash_password,
    redact_sensitive_text,
    safe_next_path,
    verify_password,
)
from zeekrmate.web.routes.web_auth import _DUMMY_HASH


class _DummyClient:
    def __init__(self, **kwargs):
        self.logged_in = False
        self.region_code = "EU"

    def login(self, relogin: bool = False):
        self.logged_in = True

    def export_session(self):
        return {"bearer_token": "tok", "region_code": "EU"}

    def get_vehicle_list(self):
        return [SimpleNamespace(vin="VIN123", data={"vehicleName": "7X"})]


def _extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match is not None, "csrf_token hidden input missing"
    return match.group(1)


async def _make_test_app(**cfg_overrides):
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    defaults = {
        "_env_file": None,
        "encryption_key": "strong-test-secret-key-for-auth",
        "enable_worker": False,
        "mqtt_enabled": False,
        "grafana_url": "http://localhost:3001",
        "web_auth_enabled": True,
        "web_login_max_attempts": 3,
        "web_login_window_s": 300,
    }
    defaults.update(cfg_overrides)
    app = create_app(config=AppConfig(**defaults), session_factory=sf, client_factory=_DummyClient)
    return engine, sf, app


@pytest.mark.asyncio
async def test_setup_login_logout_csrf_and_revocation():
    engine, _sf, app = await _make_test_app(api_token="secret-api-tok-123")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Healthcheck stays public and returns security headers
        r_hz = await client.get("/healthz")
        assert r_hz.status_code == 200
        assert r_hz.headers["x-content-type-options"] == "nosniff"
        assert r_hz.headers["x-frame-options"] == "SAMEORIGIN"

        # Unauthenticated routes redirect to /setup when no user exists
        r_idx = await client.get("/", follow_redirects=False)
        assert r_idx.status_code == 303
        assert r_idx.headers["location"] == "/setup"

        r_htmx = await client.get("/partials/car/1", headers={"HX-Request": "true"})
        assert r_htmx.status_code == 401
        assert r_htmx.headers["hx-redirect"] == "/setup"

        r_api_unauth = await client.get("/api/v1/vehicles")
        assert r_api_unauth.status_code == 401

        # Setup page provides CSRF token; missing CSRF is rejected
        r_setup = await client.get("/setup")
        assert r_setup.status_code == 200
        csrf = _extract_csrf(r_setup.text)

        r_no_csrf = await client.post(
            "/setup",
            data={
                "username": "admin",
                "password": "very-strong-passphrase",
                "password_confirm": "very-strong-passphrase",
            },
        )
        assert r_no_csrf.status_code == 403

        # Weak/common password rejected
        r_weak = await client.post(
            "/setup",
            data={
                "csrf_token": csrf,
                "username": "admin",
                "password": "password123",
                "password_confirm": "password123",
            },
        )
        assert r_weak.status_code == 400

        # Valid setup succeeds and sets HttpOnly session cookie
        r_ok = await client.post(
            "/setup",
            data={
                "csrf_token": csrf,
                "username": "admin",
                "password": "my-unique-zeekr-passphrase",
                "password_confirm": "my-unique-zeekr-passphrase",
            },
            follow_redirects=False,
        )
        assert r_ok.status_code == 303
        assert r_ok.headers["location"] == "/"
        saved_cookie = client.cookies.get(SESSION_COOKIE_NAME)
        assert saved_cookie

        # Subsequent /setup cannot register a second admin
        r_setup2 = await client.get("/setup", follow_redirects=False)
        assert r_setup2.status_code == 303
        assert r_setup2.headers["location"] == "/login"

        # Authenticated Web UI and API access works
        r_home = await client.get("/")
        assert r_home.status_code == 200
        assert "Salir (admin)" in r_home.text
        home_csrf = _extract_csrf(r_home.text)

        r_api = await client.get("/api/v1/vehicles")
        assert r_api.status_code == 200

        # POST without CSRF token fails 403
        r_post_no_csrf = await client.post(
            "/settings/global",
            data={"currency": "USD"},
            follow_redirects=False,
        )
        assert r_post_no_csrf.status_code == 403

        # Logout revokes token_version server-side
        r_logout = await client.post(
            "/logout",
            data={"csrf_token": home_csrf},
            follow_redirects=False,
        )
        assert r_logout.status_code == 303
        assert r_logout.headers["location"].startswith("/login")

        # Replaying old session cookie is rejected even before expiration
        client.cookies.set(SESSION_COOKIE_NAME, saved_cookie)
        r_replay = await client.get("/", follow_redirects=False)
        assert r_replay.status_code == 303
        assert r_replay.headers["location"] == "/login"
        client.cookies.clear()

        # Bearer token works for /api/v1/vehicles; wrong bearer is 401
        r_bearer_ok = await client.get(
            "/api/v1/vehicles", headers={"Authorization": "Bearer secret-api-tok-123"}
        )
        assert r_bearer_ok.status_code == 200
        r_bearer_bad = await client.get(
            "/api/v1/vehicles", headers={"Authorization": "Bearer wrong-token"}
        )
        assert r_bearer_bad.status_code == 401

    await engine.dispose()


@pytest.mark.asyncio
async def test_env_auth_mode_rate_limit_and_open_redirect():
    pw_hash = hash_password("env-strong-passphrase", iterations=100_000)
    assert verify_password("env-strong-passphrase", pw_hash)

    engine, _, app = await _make_test_app(
        web_auth_username="operator",
        web_auth_password_hash=pw_hash,
        web_login_max_attempts=2,
        web_login_window_s=120,
        trusted_proxy_hops=0,
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Env mode disables /setup and goes straight to /login
        r_idx = await client.get("/", follow_redirects=False)
        assert r_idx.status_code == 303
        assert r_idx.headers["location"] == "/login"

        r_login = await client.get("/login")
        assert r_login.status_code == 200
        csrf = _extract_csrf(r_login.text)

        # Two failed login attempts -> 401, third attempt -> 429 with Retry-After
        for idx in range(2):
            r_bad = await client.post(
                "/login",
                data={"csrf_token": csrf, "username": "operator", "password": "wrong"},
                headers={"X-Forwarded-For": f"10.0.0.{idx + 1}"},
            )
            assert r_bad.status_code == 401

        r_limited = await client.post(
            "/login",
            data={"csrf_token": csrf, "username": "operator", "password": "env-strong-passphrase"},
            headers={"X-Forwarded-For": "10.0.0.99"},
        )
        assert r_limited.status_code == 429
        assert int(r_limited.headers["retry-after"]) >= 1

        # Reset limiter manually to test valid login + open-redirect protection
        app.state.login_limiter.reset("127.0.0.1")
        r_ok = await client.post(
            "/login",
            data={
                "csrf_token": csrf,
                "username": "operator",
                "password": "env-strong-passphrase",
                "next_path": "//evil.example.com/phish",
            },
            follow_redirects=False,
        )
        assert r_ok.status_code == 303
        assert r_ok.headers["location"] == "/"

    await engine.dispose()


@pytest.mark.asyncio
async def test_forged_alg_none_and_tampered_tokens_rejected():
    engine, _, app = await _make_test_app()
    sec: WebSecurityManager = app.state.web_security
    valid_tok, _ = sec.issue_session_token(subject="admin", token_version=1, ttl_s=3600)
    _, payload_b64, sig_b64 = valid_tok.split(".")
    alg_none_hdr = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').rstrip(b"=").decode()
    forged_none = f"{alg_none_hdr}.{payload_b64}."
    tampered = f"{alg_none_hdr}.{payload_b64}.{sig_b64}"

    assert sec.verify_session_token(forged_none) is None
    assert sec.verify_session_token(tampered) is None
    assert sec.verify_session_token(valid_tok, now=9_999_999_999) is None

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for bad in (forged_none, tampered, "not-a-jwt"):
            client.cookies.set(SESSION_COOKIE_NAME, bad)
            r = await client.get("/api/v1/vehicles")
            assert r.status_code == 401

    await engine.dispose()


@pytest.mark.asyncio
async def test_input_hardening_rejects_xss_urls_nan_coords_and_oversized_upload():
    engine, sf, app = await _make_test_app(web_auth_enabled=False)
    async with sf() as s:
        cs = CarSettings()
        s.add(cs)
        await s.flush()
        car = Car(vin="VINHARDEN", name="7X", settings_id=cs.id)
        s.add(car)
        await s.flush()
        cp = ChargingProcess(
            car_id=car.id,
            start_date=datetime(2026, 12, 16, 10, 0, tzinfo=UTC),
            end_date=datetime(2026, 12, 16, 11, 0, tzinfo=UTC),
        )
        s.add(cp)
        await s.commit()
        cp_id = cp.id

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Reject javascript: URL in grafana_url
        r_xss = await client.post(
            "/settings/global",
            data={"grafana_url": "javascript:alert(1)", "base_url": "http://localhost:4000"},
            follow_redirects=False,
        )
        assert r_xss.status_code == 303
        assert "error=" in r_xss.headers["location"]

        async with sf() as s:
            gs = (await s.execute(select(GlobalSettings).limit(1))).scalar_one_or_none()
            assert gs is None or gs.grafana_url != "javascript:alert(1)"

        # Reject NaN and out-of-range coordinates in geofence
        for bad_lat in ("NaN", "95.0", "-91.0"):
            r_gf = await client.post(
                "/geo-fences",
                data={"name": "Bad", "latitude": bad_lat, "longitude": "0.0"},
                follow_redirects=False,
            )
            assert r_gf.status_code == 303
            assert "error=" in r_gf.headers["location"]
        async with sf() as s:
            assert (await s.execute(select(GeoFence))).scalars().all() == []

        # Reject negative / Infinity charge cost
        for bad_cost in ("-1.00", "Infinity"):
            r_cost = await client.post(
                f"/charge-cost/{cp_id}",
                data={"cost": bad_cost},
                follow_redirects=False,
            )
            assert r_cost.status_code == 303
            assert "error=" in r_cost.headers["location"]

        # Reject oversized secrets_file (> 64 KB)
        big_payload = b"{" + b" " * 70_000 + b"}"
        r_upload = await client.post(
            "/accounts",
            data={"label": "Test", "username": "u@example.com", "password": "pw"},
            files={"secrets_file": ("big.json", big_payload, "application/json")},
            follow_redirects=False,
        )
        assert r_upload.status_code == 303
        assert "error=" in r_upload.headers["location"]

    await engine.dispose()


def test_dummy_hash_matches_pbkdf2_iterations_and_safe_next_and_limiter_bound():
    assert _DUMMY_HASH.startswith(f"pbkdf2_sha256${_PBKDF2_ITERATIONS}$")

    assert safe_next_path("/charges?car_id=1") == "/charges?car_id=1"
    for bad_next in ("/\r\nLocation: evil", "/\t//evil.com", "/\\evil", "//evil.com", "https://x"):
        assert safe_next_path(bad_next) == "/"

    limiter = LoginRateLimiter(max_attempts=3, window_s=60, max_keys=3)
    limiter.record_failure("1.1.1.1", now=10.0)
    limiter.record_failure("2.2.2.2", now=20.0)
    limiter.record_failure("3.3.3.3", now=30.0)
    limiter.record_failure("4.4.4.4", now=40.0)
    assert len(limiter._failures) == 3
    assert "1.1.1.1" not in limiter._failures

    # Expired keys are purged before active ones
    limiter.record_failure("5.5.5.5", now=95.0)
    assert "2.2.2.2" not in limiter._failures
    assert "4.4.4.4" in limiter._failures
    assert "5.5.5.5" in limiter._failures


@pytest.mark.asyncio
async def test_weak_encryption_key_rejected_in_prod_and_api_token_alias():
    cfg_alias = AppConfig(_env_file=None, web_api_token="legacy-env-api-token-value")
    assert cfg_alias.api_token == "legacy-env-api-token-value"
    assert cfg_alias.web_api_token == "legacy-env-api-token-value"

    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    try:
        for bad_key in ("dev-insecure-change-me", "change-me-to-a-strong-random-key", "short-key"):
            with pytest.raises(ValueError, match="ENCRYPTION_KEY"):
                create_app(
                    config=AppConfig(
                        _env_file=None,
                        encryption_key=bad_key,
                        enable_worker=True,
                        web_auth_enabled=True,
                        mqtt_enabled=False,
                    ),
                    session_factory=sf,
                    client_factory=_DummyClient,
                )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_env_logout_revokes_jti_api_rate_limit_https_proxy_headers_and_sri():
    pw_hash = hash_password("env-strong-passphrase", iterations=100_000)
    engine, _, app = await _make_test_app(
        web_auth_username="operator",
        web_auth_password_hash=pw_hash,
        api_token="a" * 36,
        web_login_max_attempts=2,
        web_login_window_s=120,
        trusted_proxy_hops=1,
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Trusted proxy X-Forwarded-Proto: https enables Secure cookie + HSTS + CSP + SRI
        r_login = await client.get(
            "/login",
            headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "198.51.100.10"},
        )
        assert r_login.status_code == 200
        assert "strict-transport-security" in r_login.headers
        assert "content-security-policy" in r_login.headers
        assert "permissions-policy" in r_login.headers
        assert r_login.headers["cache-control"] == "no-store"
        assert 'integrity="sha384-' in r_login.text
        assert 'crossorigin="anonymous"' in r_login.text
        login_set_cookie = r_login.headers.get("set-cookie", "")
        assert "Secure" in login_set_cookie
        csrf_cookie_match = re.search(r"zeekrmate_csrf=([^;]+)", login_set_cookie)
        assert csrf_cookie_match is not None
        # Simulate TLS-terminating proxy forwarding the browser's Secure cookie over HTTP backend
        client.cookies.set("zeekrmate_csrf", csrf_cookie_match.group(1))
        csrf = _extract_csrf(r_login.text)

        r_ok = await client.post(
            "/login",
            data={
                "csrf_token": csrf,
                "username": "operator",
                "password": "env-strong-passphrase",
            },
            headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "198.51.100.10"},
            follow_redirects=False,
        )
        assert r_ok.status_code == 303
        ok_cookies = "\n".join(r_ok.headers.get_list("set-cookie"))
        assert "Secure" in ok_cookies
        sess_match = re.search(rf"{SESSION_COOKIE_NAME}=([^;]+)", ok_cookies)
        assert sess_match is not None
        env_session = sess_match.group(1)
        client.cookies.set(SESSION_COOKIE_NAME, env_session)

        r_home = await client.get("/")
        assert r_home.status_code == 200
        # Spoofed HTTP without https proto does not emit HSTS
        assert "strict-transport-security" not in r_home.headers
        home_csrf = _extract_csrf(r_home.text)

        # Logout in WEB_AUTH_* env mode immediately revokes the session JTI
        r_logout = await client.post(
            "/logout",
            data={"csrf_token": home_csrf},
            follow_redirects=False,
        )
        assert r_logout.status_code == 303

        client.cookies.set(SESSION_COOKIE_NAME, env_session)
        r_replayed = await client.get("/", follow_redirects=False)
        assert r_replayed.status_code == 303
        assert r_replayed.headers["location"] == "/login"
        client.cookies.clear()

        # Repeated wrong Bearer tokens trigger 429 rate limiting on API routes
        bad_headers = {"Authorization": "Bearer wrong-api-token", "X-Forwarded-For": "203.0.113.7"}
        assert (await client.get("/api/v1/vehicles", headers=bad_headers)).status_code == 401
        assert (await client.get("/api/v1/vehicles", headers=bad_headers)).status_code == 401
        r_api_limited = await client.get("/api/v1/vehicles", headers=bad_headers)
        assert r_api_limited.status_code == 429
        assert int(r_api_limited.headers["retry-after"]) >= 1

    await engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_setup_allows_only_single_admin_and_redacts_secrets():
    engine, sf, app = await _make_test_app()
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as c1,
        httpx.AsyncClient(transport=transport, base_url="http://test") as c2,
    ):
        csrf1 = _extract_csrf((await c1.get("/setup")).text)
        csrf2 = _extract_csrf((await c2.get("/setup")).text)

        r1, r2 = await asyncio.gather(
            c1.post(
                "/setup",
                data={
                    "csrf_token": csrf1,
                    "username": "admin_one",
                    "password": "unique-first-admin-passphrase",
                    "password_confirm": "unique-first-admin-passphrase",
                },
                follow_redirects=False,
            ),
            c2.post(
                "/setup",
                data={
                    "csrf_token": csrf2,
                    "username": "admin_two",
                    "password": "unique-second-admin-passphrase",
                    "password_confirm": "unique-second-admin-passphrase",
                },
                follow_redirects=False,
            ),
        )
        locations = sorted([r1.headers["location"], r2.headers["location"]])
        assert locations == ["/", "/login"]

    async with sf() as s:
        users = (await s.execute(select(WebUser))).scalars().all()
        assert len(users) == 1

    await engine.dispose()

    raw_err = (
        "HTTP 401 Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.secret "
        'password="mySuperSecretPassword" hmac_secret_key=abcdef123456'
    )
    scrubbed = redact_sensitive_text(raw_err)
    assert "eyJhbGciOiJIUzI1NiJ9" not in scrubbed
    assert "mySuperSecretPassword" not in scrubbed
    assert "abcdef123456" not in scrubbed
    assert "[REDACTED]" in scrubbed
