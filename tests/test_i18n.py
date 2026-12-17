"""Tests for i18n catalog parity, Accept-Language resolution, and bilingual Web UI."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import httpx
import pytest
from sqlalchemy import select
from starlette.requests import Request

from zeekrmate.config import AppConfig
from zeekrmate.db.base import Base, create_engine_and_sessionmaker
from zeekrmate.db.models import (
    Car,
    CarSettings,
    ChargingProcess,
    GeoFence,
    GlobalSettings,
    Position,
)
from zeekrmate.i18n import (
    DEFAULT_LANGUAGE,
    SUPPORTED_LANGUAGES,
    load_catalog,
    normalize_language,
    parse_accept_language,
    translate,
)
from zeekrmate.locations.geocoder import NominatimGeocoder
from zeekrmate.web.app import create_app
from zeekrmate.web.auth_security import (
    WebSecurityManager,
    parse_finite_decimal,
    validate_http_url,
    validate_new_password,
)
from zeekrmate.web.deps import base_template_context, resolve_request_language


def test_normalize_and_parse_accept_language():
    assert DEFAULT_LANGUAGE == "es"
    assert set(SUPPORTED_LANGUAGES.keys()) == {"es", "en"}
    assert normalize_language("en-US") == "en"
    assert normalize_language("ES_es") == "es"
    assert normalize_language("fr") == "es"
    assert normalize_language(None) == "es"

    assert parse_accept_language("en-US,en;q=0.9,es;q=0.8") == "en"
    assert parse_accept_language("fr-FR,fr;q=0.9,en-GB;q=0.7,es;q=0.5") == "en"
    assert parse_accept_language("es-ES,es;q=0.9,en;q=0.8") == "es"
    assert parse_accept_language("de-DE,de;q=0.9") is None


def test_catalog_parity_and_placeholders():
    locales_dir = Path(__file__).resolve().parents[1] / "src" / "zeekrmate" / "i18n" / "locales"
    catalogs = {
        lang: json.loads((locales_dir / f"{lang}.json").read_text(encoding="utf-8"))
        for lang in SUPPORTED_LANGUAGES
    }
    base_keys = set(load_catalog("es").keys())
    assert len(base_keys) > 50
    for lang in SUPPORTED_LANGUAGES:
        cat = load_catalog(lang)
        assert set(cat.keys()) == base_keys, f"Key mismatch for {lang}"
        for key in base_keys:
            es_vars = set(re.findall(r"\{([a-zA-Z0-9_]+)\}", load_catalog("es")[key]))
            lang_vars = set(re.findall(r"\{([a-zA-Z0-9_]+)\}", cat[key]))
            assert lang_vars == es_vars, f"Placeholder mismatch for {lang}.{key}"

    assert translate("nonexistent.key", lang="en") == "nonexistent.key"
    assert isinstance(catalogs["es"], dict)


@pytest.mark.asyncio
async def test_nominatim_geocoder_sends_accept_language_header():
    seen_headers: list[str | None] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_headers.append(req.headers.get("accept-language"))
        return httpx.Response(
            200,
            json={"display_name": "Main St", "address": {"city": "Madrid"}},
        )

    current_lang: str | None = "en"
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    geocoder = NominatimGeocoder(
        min_interval_s=0.0,
        client=client,
        accept_language="es",
        language_provider=lambda: current_lang,
    )
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with sf() as session:
        await geocoder.reverse(session, 40.4167, -3.7038)
        assert seen_headers == ["en"]

        current_lang = "es"
        await geocoder.reverse(session, 41.6561, -0.8773)
        assert seen_headers == ["en", "es"]

        await geocoder.reverse(session, 43.2630, -2.9350, accept_language="en-US")
        assert seen_headers == ["en", "es", "en-US"]

        current_lang = None
        await geocoder.reverse(session, 37.3891, -5.9845)
        assert seen_headers == ["en", "es", "en-US", "es"]

    await client.aclose()
    await engine.dispose()


def test_validation_helpers_bilingual():
    assert validate_new_password("short", lang="es") == (
        "La contraseña debe tener al menos 10 caracteres."
    )
    assert validate_new_password("short", lang="en") == (
        "Password must be at least 10 characters long."
    )
    assert "1024 bytes" in (validate_new_password("a" * 1025, lang="es") or "")
    assert "1024 byte limit" in (validate_new_password("a" * 1025, lang="en") or "")
    assert "demasiado común" in (validate_new_password("password123", lang="es") or "")
    assert "too common" in (validate_new_password("password123", lang="en") or "")
    assert validate_new_password("correct-horse-battery-staple", lang="en") is None

    long_url = "https://example.com/" + "a" * 240
    with pytest.raises(ValueError, match="255 caracteres"):
        validate_http_url(long_url, lang="es")
    with pytest.raises(ValueError, match="255 characters"):
        validate_http_url(long_url, lang="en")
    with pytest.raises(ValueError, match="http:// o https://"):
        validate_http_url("javascript:alert(1)", lang="es")
    with pytest.raises(ValueError, match="http:// or https://"):
        validate_http_url("javascript:alert(1)", lang="en")
    assert validate_http_url("https://example.com", lang="en") == "https://example.com"

    with pytest.raises(ValueError, match="Coste es obligatorio"):
        parse_finite_decimal(None, field_name="Coste", allow_none=False, lang="es")
    with pytest.raises(ValueError, match="Cost is required"):
        parse_finite_decimal("  ", field_name="Cost", allow_none=False, lang="en")
    with pytest.raises(ValueError, match="no es un número válido"):
        parse_finite_decimal("abc", field_name="Coste", lang="es")
    with pytest.raises(ValueError, match="is not a valid number"):
        parse_finite_decimal("abc", field_name="Cost", lang="en")
    with pytest.raises(ValueError, match="número finito"):
        parse_finite_decimal("NaN", field_name="Coste", lang="es")
    with pytest.raises(ValueError, match="finite number"):
        parse_finite_decimal("Infinity", field_name="Cost", lang="en")
    with pytest.raises(ValueError, match="no puede ser menor que 1"):
        parse_finite_decimal("0", field_name="Coste", min_value=Decimal("1"), lang="es")
    with pytest.raises(ValueError, match="cannot be less than 1"):
        parse_finite_decimal("0", field_name="Cost", min_value=Decimal("1"), lang="en")
    with pytest.raises(ValueError, match="no puede ser mayor que 5"):
        parse_finite_decimal("6", field_name="Coste", max_value=Decimal("5"), lang="es")
    with pytest.raises(ValueError, match="cannot be greater than 5"):
        parse_finite_decimal("6", field_name="Cost", max_value=Decimal("5"), lang="en")
    assert parse_finite_decimal("12.34", field_name="Cost", lang="en") == Decimal("12.34")


def _make_fake_request(*, accept_language: str | None = None, cached_lang: str | None = None):
    headers = []
    if accept_language is not None:
        headers.append((b"accept-language", accept_language.encode("latin-1")))
    app_state = SimpleNamespace(
        config=SimpleNamespace(
            grafana_url="http://localhost:3001",
            default_currency="EUR",
            web_auth_enabled=False,
        ),
        web_security=WebSecurityManager("0123456789abcdef0123456789abcdef"),
        global_settings_cache=SimpleNamespace(language=cached_lang) if cached_lang else None,
    )
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/settings",
        "headers": headers,
        "app": SimpleNamespace(state=app_state),
    }
    return Request(scope)


def test_resolve_request_language_and_base_template_context():
    req_en = _make_fake_request(accept_language="en-US,en;q=0.9", cached_lang="es")
    assert resolve_request_language(req_en) == "es"
    assert resolve_request_language(req_en, use_accept_language=True) == "en"

    settings_en = SimpleNamespace(
        language="en",
        grafana_url="http://grafana.local",
        currency="USD",
    )
    assert resolve_request_language(req_en, settings_en) == "en"

    ctx = base_template_context(req_en, settings_en)
    assert ctx["lang"] == "en"
    assert ctx["supported_languages"] == SUPPORTED_LANGUAGES
    assert ctx["t"]("nav.settings") == "Settings"

    ctx_override = base_template_context(req_en, settings_en, lang="es")
    assert ctx_override["lang"] == "es"
    assert ctx_override["t"]("nav.settings") == "Ajustes"


class _DummyWebClient:
    def __init__(self, **kwargs):
        self.logged_in = False
        self.region_code = "EU"

    def login(self, relogin: bool = False):
        self.logged_in = True

    def export_session(self):
        return {"bearer_token": "tok", "region_code": "EU"}

    def get_vehicle_list(self):
        return []

    def get_journey_log(self, vin: str, **kwargs):
        return {"data": []}


def _extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match is not None, "csrf_token hidden input missing"
    return match.group(1)


@pytest.mark.asyncio
async def test_setup_post_accept_language_persists_english_and_localizes_errors():
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    cfg = AppConfig(
        _env_file=None,
        encryption_key="strong-test-secret-key-for-i18n",
        enable_worker=False,
        mqtt_enabled=False,
        grafana_url="http://localhost:3001",
        web_auth_enabled=True,
    )
    app = create_app(config=cfg, session_factory=sf, client_factory=_DummyWebClient)
    en_headers = {"Accept-Language": "en-US,en;q=0.9"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r_setup = await client.get("/setup", headers=en_headers)
        assert r_setup.status_code == 200
        csrf = _extract_csrf(r_setup.text)

        # Password mismatch error in English
        r_mismatch = await client.post(
            "/setup",
            headers=en_headers,
            data={
                "csrf_token": csrf,
                "username": "admin",
                "password": "unique-english-passphrase",
                "password_confirm": "different-passphrase",
            },
        )
        assert r_mismatch.status_code == 400
        assert "Passwords do not match." in r_mismatch.text

        # Short password error in English
        r_short = await client.post(
            "/setup",
            headers=en_headers,
            data={
                "csrf_token": csrf,
                "username": "admin",
                "password": "short",
                "password_confirm": "short",
            },
        )
        assert r_short.status_code == 400
        assert "Password must be at least 10 characters long." in r_short.text

        # Successful setup saves GlobalSettings.language == "en"
        r_ok = await client.post(
            "/setup",
            headers=en_headers,
            data={
                "csrf_token": csrf,
                "username": "admin",
                "password": "unique-english-passphrase",
                "password_confirm": "unique-english-passphrase",
            },
            follow_redirects=False,
        )
        assert r_ok.status_code == 303
        assert r_ok.headers["location"] == "/"

        async with sf() as s:
            gs = (await s.execute(select(GlobalSettings).limit(1))).scalar_one()
            assert gs.language == "en"
        assert app.state.global_settings_cache is not None
        assert app.state.global_settings_cache.language == "en"

        # Logout redirects with English message
        r_home = await client.get("/")
        home_csrf = _extract_csrf(r_home.text)
        r_logout = await client.post(
            "/logout",
            data={"csrf_token": home_csrf},
            follow_redirects=False,
        )
        assert r_logout.status_code == 303
        assert quote("Signed out successfully.") in r_logout.headers["location"]

        # Login with bad credentials and Accept-Language: en returns English error
        r_login_page = await client.get("/login", headers=en_headers)
        login_csrf = _extract_csrf(r_login_page.text)
        r_bad_login = await client.post(
            "/login",
            headers=en_headers,
            data={"csrf_token": login_csrf, "username": "admin", "password": "wrong-password"},
        )
        assert r_bad_login.status_code == 401
        assert "Invalid username or password." in r_bad_login.text

    await app.state.orchestrator.stop()
    await engine.dispose()


@pytest.mark.asyncio
async def test_routes_english_flashes_and_validation_after_language_switch():
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with sf() as s:
        cs = CarSettings()
        s.add(cs)
        await s.flush()
        car = Car(vin="VINI18N001", name="7X I18N", settings_id=cs.id)
        s.add(car)
        await s.flush()
        cp = ChargingProcess(
            car_id=car.id,
            start_date=datetime(2026, 12, 16, 10, 0, tzinfo=UTC),
            end_date=datetime(2026, 12, 16, 11, 0, tzinfo=UTC),
        )
        s.add(cp)
        await s.commit()
        car_id = car.id
        cp_id = cp.id

    cfg = AppConfig(
        _env_file=None,
        encryption_key="strong-test-secret-key-for-i18n",
        enable_worker=False,
        mqtt_enabled=False,
        grafana_url="http://localhost:3001",
        web_auth_enabled=False,
    )
    app = create_app(config=cfg, session_factory=sf, client_factory=_DummyWebClient)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Switch global language to English
        r_set = await client.post(
            "/settings/global",
            data={
                "unit_of_length": "km",
                "unit_of_temperature": "C",
                "unit_of_pressure": "bar",
                "preferred_range": "rated",
                "currency": "EUR",
                "grafana_url": "http://localhost:3001",
                "base_url": "http://localhost:4000",
                "language": "en",
            },
            follow_redirects=False,
        )
        assert r_set.status_code == 303
        assert r_set.headers["location"] == f"/settings?message={quote('Global settings saved')}"

        # Invalid URL validation error in English
        r_bad_url = await client.post(
            "/settings/global",
            data={"grafana_url": "javascript:alert(1)", "language": "en"},
            follow_redirects=False,
        )
        assert r_bad_url.status_code == 303
        assert quote("URL must start with http:// or https://.") in r_bad_url.headers["location"]

        # Geofence creation flash & Latitude validation error in English
        r_gf_ok = await client.post(
            "/geo-fences",
            data={
                "name": "Home",
                "latitude": "40.416775",
                "longitude": "-3.703790",
                "radius": "50",
            },
            follow_redirects=False,
        )
        assert r_gf_ok.status_code == 303
        assert quote("Geofence 'Home' created") in r_gf_ok.headers["location"]

        r_gf_bad = await client.post(
            "/geo-fences",
            data={"name": "Bad", "latitude": "NaN", "longitude": "0.0"},
            follow_redirects=False,
        )
        assert r_gf_bad.status_code == 303
        assert quote("Latitude must be a finite number.") in r_gf_bad.headers["location"]

        # Charge cost flash & Cost validation error in English
        r_charge_ok = await client.post(
            f"/charge-cost/{cp_id}",
            data={"cost": "5.50", "charge_energy_used": "20.0"},
            follow_redirects=False,
        )
        assert r_charge_ok.status_code == 303
        assert r_charge_ok.headers["location"] == (
            f"/charges?message={quote('Charging cost updated')}"
        )

        r_charge_bad = await client.post(
            f"/charge-cost/{cp_id}",
            data={"cost": "-1"},
            follow_redirects=False,
        )
        assert r_charge_bad.status_code == 303
        assert quote("Cost cannot be less than 0.") in r_charge_bad.headers["location"]

        # Accounts page shows English country group & country names
        r_acc = await client.get("/accounts")
        assert r_acc.status_code == 200
        assert "Europe (EU)" in r_acc.text
        assert "Spain (ES)" in r_acc.text

        # Backup route invalid mode error in English
        r_bk = await client.post(
            "/settings/backup/export",
            data={"secrets_mode": "invalid"},
            follow_redirects=False,
        )
        assert r_bk.status_code == 303
        assert quote("Invalid secrets mode") in r_bk.headers["location"]

        # Car settings saved in English
        r_car = await client.post(
            f"/settings/car/{car_id}",
            data={"name": "7X EN"},
            follow_redirects=False,
        )
        assert r_car.status_code == 303
        assert r_car.headers["location"] == f"/settings?message={quote('Vehicle settings saved')}"

        # Backfill route success message in English
        r_bf = await client.post(f"/cars/{car_id}/backfill", follow_redirects=False)
        assert r_bf.status_code == 303
        assert quote("Journey Log synced: 0 trips processed.") in r_bf.headers["location"]

    await app.state.orchestrator.stop()
    await engine.dispose()


@pytest.mark.asyncio
async def test_templates_render_in_english_and_settings_dropdown():
    en_headers = {"Accept-Language": "en-US,en;q=0.9"}

    # 1. /setup with Accept-Language: en renders <html lang="en" and English headings/buttons
    engine_auth, sf_auth = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine_auth.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    cfg_auth = AppConfig(
        _env_file=None,
        encryption_key="strong-test-secret-key-for-i18n",
        enable_worker=False,
        mqtt_enabled=False,
        grafana_url="http://localhost:3001",
        web_auth_enabled=True,
    )
    app_auth = create_app(config=cfg_auth, session_factory=sf_auth, client_factory=_DummyWebClient)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_auth), base_url="http://test"
    ) as client:
        r_setup = await client.get("/setup", headers=en_headers)
        assert r_setup.status_code == 200
        assert '<html lang="en"' in r_setup.text
        assert "Create ZeekrMate Administrator" in r_setup.text
        assert "Create Account &amp; Sign In" in r_setup.text

        csrf_setup = _extract_csrf(r_setup.text)
        r_ok = await client.post(
            "/setup",
            headers=en_headers,
            data={
                "csrf_token": csrf_setup,
                "username": "admin",
                "password": "unique-english-passphrase",
                "password_confirm": "unique-english-passphrase",
            },
            follow_redirects=False,
        )
        assert r_ok.status_code == 303

        r_home = await client.get("/")
        home_csrf = _extract_csrf(r_home.text)
        await client.post("/logout", data={"csrf_token": home_csrf}, follow_redirects=False)

        r_login = await client.get("/login", headers=en_headers)
        assert r_login.status_code == 200
        assert '<html lang="en"' in r_login.text
        assert "ZeekrMate Sign In" in r_login.text
        assert "Sign In" in r_login.text

    await app_auth.state.orchestrator.stop()
    await engine_auth.dispose()

    # 2. Switching language="en" via POST /settings/global updates templates & dropdown
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    cfg = AppConfig(
        _env_file=None,
        encryption_key="strong-test-secret-key-for-i18n",
        enable_worker=False,
        mqtt_enabled=False,
        grafana_url="http://localhost:3001",
        web_auth_enabled=False,
    )
    app = create_app(config=cfg, session_factory=sf, client_factory=_DummyWebClient)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        r_set = await client.post(
            "/settings/global",
            data={
                "unit_of_length": "km",
                "unit_of_temperature": "C",
                "unit_of_pressure": "bar",
                "preferred_range": "rated",
                "currency": "EUR",
                "grafana_url": "http://localhost:3001",
                "base_url": "http://localhost:4000",
                "language": "en",
            },
            follow_redirects=False,
        )
        assert r_set.status_code == 303

        r_settings = await client.get("/settings")
        assert r_settings.status_code == 200
        assert '<html lang="en"' in r_settings.text
        assert '<select name="language"' in r_settings.text
        assert '<option value="en" selected>' in r_settings.text
        assert "Global Settings" in r_settings.text
        assert "Backup &amp; Recovery" in r_settings.text
        # Nav items in English
        assert "Settings" in r_settings.text
        assert "Charges" in r_settings.text
        assert "Accounts" in r_settings.text
        assert "Geofences" in r_settings.text

        r_dash = await client.get("/")
        assert r_dash.status_code == 200
        assert '<html lang="en"' in r_dash.text
        assert "Vehicles" in r_dash.text

    await app.state.orchestrator.stop()
    await engine.dispose()


@pytest.mark.asyncio
async def test_full_web_ui_roundtrip_es_en_and_nominatim():
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with sf() as s:
        cs = CarSettings()
        s.add(cs)
        await s.flush()
        car = Car(vin="VINI18NROUND001", name="7X Roundtrip", settings_id=cs.id)
        s.add(car)
        await s.flush()
        pos = Position(
            car_id=car.id,
            date=datetime(2026, 12, 17, 10, 0, tzinfo=UTC),
            latitude=Decimal("40.416775"),
            longitude=Decimal("-3.703790"),
            battery_level=82,
            rated_battery_range_km=420,
            odometer=Decimal("1234.5"),
        )
        s.add(pos)
        await s.flush()
        cp = ChargingProcess(
            car_id=car.id,
            position_id=pos.id,
            start_date=datetime(2026, 12, 17, 10, 0, tzinfo=UTC),
            end_date=datetime(2026, 12, 17, 11, 0, tzinfo=UTC),
            charge_energy_added=Decimal("25.000"),
            charge_energy_used=Decimal("26.000"),
            duration_min=60,
        )
        s.add(cp)
        gf = GeoFence(
            name="HQ",
            latitude=Decimal("40.416775"),
            longitude=Decimal("-3.703790"),
            radius=75,
        )
        s.add(gf)
        await s.commit()
        car_id = car.id

    cfg = AppConfig(
        _env_file=None,
        encryption_key="strong-test-secret-key-for-i18n",
        enable_worker=False,
        mqtt_enabled=False,
        grafana_url="http://localhost:3001",
        web_auth_enabled=False,
    )
    app = create_app(config=cfg, session_factory=sf, client_factory=_DummyWebClient)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Switch global language to English
        r_en = await client.post(
            "/settings/global",
            data={
                "unit_of_length": "km",
                "unit_of_temperature": "C",
                "unit_of_pressure": "bar",
                "preferred_range": "rated",
                "currency": "EUR",
                "grafana_url": "http://localhost:3001",
                "base_url": "http://localhost:4000",
                "language": "en",
            },
            follow_redirects=False,
        )
        assert r_en.status_code == 303
        assert r_en.headers["location"] == f"/settings?message={quote('Global settings saved')}"

        # Nominatim geocoder language_provider immediately reflects "en"
        assert app.state.orchestrator.geocoder.language_provider is not None
        assert app.state.orchestrator.geocoder.language_provider() == "en"

        # Verify all full pages and car partial render English
        r_home_en = await client.get("/")
        assert r_home_en.status_code == 200
        assert '<html lang="en"' in r_home_en.text
        assert "Vehicles" in r_home_en.text
        assert "Pause logging" in r_home_en.text

        r_partial_en = await client.get(f"/partials/car/{car_id}")
        assert r_partial_en.status_code == 200
        assert "Pause logging" in r_partial_en.text
        assert "Sync Journey Log" in r_partial_en.text

        r_accounts_en = await client.get("/accounts")
        assert r_accounts_en.status_code == 200
        assert '<html lang="en"' in r_accounts_en.text
        assert "Connect Zeekr Account" in r_accounts_en.text
        assert "Spain (ES)" in r_accounts_en.text

        r_charges_en = await client.get("/charges")
        assert r_charges_en.status_code == 200
        assert '<html lang="en"' in r_charges_en.text
        assert "Charging Sessions" in r_charges_en.text
        assert "All vehicles" in r_charges_en.text

        r_gf_en = await client.get("/geo-fences")
        assert r_gf_en.status_code == 200
        assert '<html lang="en"' in r_gf_en.text
        assert "Geofences &amp; Charging Tariffs" in r_gf_en.text

        r_gf_new_en = await client.get("/geo-fences/new")
        assert r_gf_new_en.status_code == 200
        assert '<html lang="en"' in r_gf_new_en.text
        assert "New Geofence" in r_gf_new_en.text

        r_settings_en = await client.get("/settings")
        assert r_settings_en.status_code == 200
        assert '<html lang="en"' in r_settings_en.text
        assert "Settings" in r_settings_en.text
        assert "Global Settings" in r_settings_en.text
        assert "Backup &amp; Recovery" in r_settings_en.text

        # 2. Switch back to Spanish
        r_es = await client.post(
            "/settings/global",
            data={
                "unit_of_length": "km",
                "unit_of_temperature": "C",
                "unit_of_pressure": "bar",
                "preferred_range": "rated",
                "currency": "EUR",
                "grafana_url": "http://localhost:3001",
                "base_url": "http://localhost:4000",
                "language": "es",
            },
            follow_redirects=False,
        )
        assert r_es.status_code == 303
        assert r_es.headers["location"] == (
            f"/settings?message={quote('Ajustes globales guardados')}"
        )

        # Nominatim geocoder language_provider immediately reflects "es"
        assert app.state.orchestrator.geocoder.language_provider() == "es"

        r_settings_es = await client.get(r_es.headers["location"])
        assert r_settings_es.status_code == 200
        assert '<html lang="es"' in r_settings_es.text
        assert "Ajustes globales guardados" in r_settings_es.text
        assert "Copia de Seguridad y Recuperación" in r_settings_es.text

        r_home_es = await client.get("/")
        assert r_home_es.status_code == 200
        assert '<html lang="es"' in r_home_es.text
        assert "Vehículos" in r_home_es.text
        assert "Pausar logging" in r_home_es.text

        r_partial_es = await client.get(f"/partials/car/{car_id}")
        assert r_partial_es.status_code == 200
        assert "Pausar logging" in r_partial_es.text

        r_accounts_es = await client.get("/accounts")
        assert r_accounts_es.status_code == 200
        assert '<html lang="es"' in r_accounts_es.text
        assert "Conectar Cuenta Zeekr" in r_accounts_es.text
        assert "España (ES)" in r_accounts_es.text

        r_charges_es = await client.get("/charges")
        assert r_charges_es.status_code == 200
        assert '<html lang="es"' in r_charges_es.text
        assert "Sesiones de Carga" in r_charges_es.text

        r_gf_es = await client.get("/geo-fences")
        assert r_gf_es.status_code == 200
        assert '<html lang="es"' in r_gf_es.text
        assert "Geocercas y Tarifas de Carga" in r_gf_es.text

        r_gf_new_es = await client.get("/geo-fences/new")
        assert r_gf_new_es.status_code == 200
        assert '<html lang="es"' in r_gf_new_es.text
        assert "Nueva Geocerca" in r_gf_new_es.text

    await app.state.orchestrator.stop()
    await engine.dispose()
