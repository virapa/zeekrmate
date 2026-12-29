"""FastAPI dependencies, authentication/CSRF guards, and template context helpers."""

from __future__ import annotations

import hmac
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import Depends, HTTPException, Request, status
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zeekrmate.abrp import AbrpPublisher
from zeekrmate.config import AppConfig
from zeekrmate.db.models import GlobalSettings, WebUser
from zeekrmate.engine.worker import PollingOrchestrator
from zeekrmate.i18n import (
    DEFAULT_LANGUAGE,
    SUPPORTED_LANGUAGES,
    normalize_language,
    parse_accept_language,
    translate,
)
from zeekrmate.mqtt.publisher import MqttPublisher
from zeekrmate.security import SecretCipher
from zeekrmate.web.auth_security import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    LoginRateLimiter,
    SessionClaims,
    WebSecurityManager,
    extract_client_ip,
    parse_bearer_token,
    safe_next_path,
)

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


class AuthRedirect(Exception):
    """Internal exception triggering a 303 redirect to /login or /setup."""

    def __init__(self, location: str) -> None:
        self.location = location
        super().__init__(location)


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield an AsyncSession from app state."""
    session_factory = request.app.state.session_factory
    async with session_factory() as session:
        yield session


def get_app_config(request: Request) -> AppConfig:
    return request.app.state.config


def get_cipher(request: Request) -> SecretCipher:
    return request.app.state.cipher


def get_orchestrator(request: Request) -> PollingOrchestrator:
    return request.app.state.orchestrator


def get_mqtt_publisher(request: Request) -> MqttPublisher:
    return request.app.state.mqtt_publisher


def get_abrp_publisher(request: Request) -> AbrpPublisher:
    return request.app.state.abrp_publisher


def get_security_manager(request: Request) -> WebSecurityManager:
    return request.app.state.web_security


def get_login_limiter(request: Request) -> LoginRateLimiter:
    return request.app.state.login_limiter


DbDep = Annotated[AsyncSession, Depends(get_db)]
ConfigDep = Annotated[AppConfig, Depends(get_app_config)]
CipherDep = Annotated[SecretCipher, Depends(get_cipher)]
OrchestratorDep = Annotated[PollingOrchestrator, Depends(get_orchestrator)]
MqttDep = Annotated[MqttPublisher, Depends(get_mqtt_publisher)]
AbrpDep = Annotated[AbrpPublisher, Depends(get_abrp_publisher)]
SecurityDep = Annotated[WebSecurityManager, Depends(get_security_manager)]
LoginLimiterDep = Annotated[LoginRateLimiter, Depends(get_login_limiter)]


def env_auth_configured(cfg: AppConfig) -> bool:
    """Return True when env-based WEB_AUTH_USERNAME and password/hash are set."""
    return bool(
        cfg.web_auth_username.strip()
        and (cfg.web_auth_password or cfg.web_auth_password_hash.strip())
    )


async def has_db_users(db: AsyncSession) -> bool:
    """Return True if at least one WebUser exists in the database."""
    count = (await db.execute(select(func.count()).select_from(WebUser))).scalar_one()
    return int(count) > 0


async def _resolve_session_claims(
    request: Request,
    db: AsyncSession,
    cfg: AppConfig,
    sec: WebSecurityManager,
) -> SessionClaims | None:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    claims = sec.verify_session_token(token)
    if claims is None:
        return None

    if env_auth_configured(cfg):
        if (
            hmac.compare_digest(claims.subject, cfg.web_auth_username.strip())
            and claims.token_version == 1
        ):
            return claims
        return None

    user = (
        await db.execute(select(WebUser).where(WebUser.username == claims.subject))
    ).scalar_one_or_none()
    if user is None or not user.is_active or user.token_version != claims.token_version:
        return None
    return claims


async def require_web_auth(
    request: Request,
    db: AsyncSession = Depends(get_db),
    cfg: AppConfig = Depends(get_app_config),
    sec: WebSecurityManager = Depends(get_security_manager),
) -> str | None:
    """Enforce session authentication on HTML/HTMX routes when web_auth_enabled=True."""
    if not cfg.web_auth_enabled:
        request.state.current_user = None
        request.state.session_claims = None
        return None

    claims = await _resolve_session_claims(request, db, cfg, sec)
    if claims is not None:
        request.state.current_user = claims.subject
        request.state.session_claims = claims
        return claims.subject

    needs_setup = not env_auth_configured(cfg) and not await has_db_users(db)
    if needs_setup:
        target = "/setup"
    else:
        next_path = safe_next_path(
            request.url.path + (f"?{request.url.query}" if request.url.query else "")
        )
        target = "/login" if next_path == "/" else f"/login?next={quote(next_path, safe='')}"

    if request.headers.get("hx-request", "").lower() == "true":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"HX-Redirect": target},
        )
    if request.method in {"GET", "HEAD"}:
        raise AuthRedirect(target)
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required",
    )


async def require_api_auth(
    request: Request,
    db: AsyncSession = Depends(get_db),
    cfg: AppConfig = Depends(get_app_config),
    sec: WebSecurityManager = Depends(get_security_manager),
    limiter: LoginRateLimiter = Depends(get_login_limiter),
) -> str:
    """Enforce session cookie or Bearer API_TOKEN on JSON API routes with per-IP rate limiting."""
    if not cfg.web_auth_enabled:
        return "anonymous"

    client_ip = extract_client_ip(request, trusted_proxy_hops=cfg.trusted_proxy_hops)
    rate_key = f"api:{client_ip}"
    allowed, retry_after = limiter.check(rate_key)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many authentication failures",
            headers={"Retry-After": str(retry_after)},
        )

    raw_auth = request.headers.get("authorization")
    if raw_auth:
        bearer = parse_bearer_token(raw_auth)
        if (
            bearer is not None
            and cfg.api_token
            and hmac.compare_digest(bearer.encode("utf-8"), cfg.api_token.encode("utf-8"))
        ):
            limiter.reset(rate_key)
            return "api-token"
        limiter.record_failure(rate_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if request.cookies.get(SESSION_COOKIE_NAME):
        claims = await _resolve_session_claims(request, db, cfg, sec)
        if claims is not None:
            limiter.reset(rate_key)
            request.state.current_user = claims.subject
            request.state.session_claims = claims
            return claims.subject
        limiter.record_failure(rate_key)

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def require_api_csrf(
    request: Request,
    cfg: AppConfig = Depends(get_app_config),
    sec: WebSecurityManager = Depends(get_security_manager),
) -> None:
    """Verify CSRF only for unsafe API calls authenticated via browser session cookie."""
    if not cfg.web_auth_enabled or request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    if getattr(request.state, "session_claims", None) is None:
        return
    await require_csrf(request, cfg, sec)


async def require_csrf(
    request: Request,
    cfg: AppConfig = Depends(get_app_config),
    sec: WebSecurityManager = Depends(get_security_manager),
) -> None:
    """Verify session-bound CSRF token on unsafe HTTP methods."""
    if not cfg.web_auth_enabled or request.method in {"GET", "HEAD", "OPTIONS"}:
        return

    claims: SessionClaims | None = getattr(request.state, "session_claims", None)
    scope_id = claims.jti if claims is not None else request.cookies.get(CSRF_COOKIE_NAME)
    if not scope_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing CSRF token",
        )

    token = request.headers.get("x-csrf-token")
    if not token:
        form = await request.form()
        raw = form.get("csrf_token")
        token = raw if isinstance(raw, str) else None

    if not sec.verify_csrf_token(token, scope_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing CSRF token",
        )


async def ensure_global_settings(session: AsyncSession, config: AppConfig) -> GlobalSettings:
    """Return the singleton GlobalSettings row, creating it if absent."""
    row = (await session.execute(select(GlobalSettings).limit(1))).scalar_one_or_none()
    if row is None:
        row = GlobalSettings(
            currency=config.default_currency,
            grafana_url=config.grafana_url,
            base_url=config.base_url,
        )
        session.add(row)
        await session.commit()
    else:
        changed = False
        if not row.grafana_url and config.grafana_url:
            row.grafana_url = config.grafana_url
            changed = True
        if not row.base_url and config.base_url:
            row.base_url = config.base_url
            changed = True
        if changed:
            await session.commit()
    return row


async def get_cached_global_settings(
    request: Request,
    session: AsyncSession,
    config: AppConfig,
) -> GlobalSettings:
    """Return cached GlobalSettings from app.state, loading from DB on cache miss."""
    cached: GlobalSettings | None = getattr(request.app.state, "global_settings_cache", None)
    if cached is not None:
        return cached
    row = await ensure_global_settings(session, config)
    request.app.state.global_settings_cache = row
    return row


def invalidate_global_settings_cache(
    request: Request,
    updated: GlobalSettings | None = None,
) -> None:
    """Clear or replace the cached GlobalSettings instance on app.state."""
    request.app.state.global_settings_cache = updated


def resolve_request_language(
    request: Request,
    settings: GlobalSettings | None = None,
    *,
    use_accept_language: bool = False,
) -> str:
    """Resolve active UI language from Accept-Language (optional) or GlobalSettings."""
    if use_accept_language:
        detected = parse_accept_language(request.headers.get("accept-language"))
        if detected is not None:
            return detected

    effective_settings = settings
    if effective_settings is None:
        app_state = getattr(getattr(request, "app", None), "state", None)
        effective_settings = getattr(app_state, "global_settings_cache", None)

    raw_lang = getattr(effective_settings, "language", None) if effective_settings else None
    if raw_lang:
        return normalize_language(raw_lang)
    return DEFAULT_LANGUAGE


def base_template_context(
    request: Request,
    settings: GlobalSettings | None = None,
    *,
    lang: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """Build standard template context including active nav, auth state, and CSRF token."""
    cfg: AppConfig = request.app.state.config
    sec: WebSecurityManager = request.app.state.web_security
    grafana_url = getattr(settings, "grafana_url", None) or getattr(
        cfg, "grafana_url", "http://localhost:3000"
    )
    base_url = getattr(settings, "base_url", None) or getattr(
        cfg, "base_url", "http://localhost:4000"
    )
    currency = settings.currency if settings else cfg.default_currency
    active_lang = (
        normalize_language(lang)
        if lang is not None
        else resolve_request_language(request, settings)
    )

    claims: SessionClaims | None = getattr(request.state, "session_claims", None)
    csrf_scope = (
        claims.jti
        if claims is not None
        else getattr(request.state, "csrf_scope", None) or request.cookies.get(CSRF_COOKIE_NAME)
    )
    csrf_token = sec.issue_csrf_token(csrf_scope) if csrf_scope else ""

    ctx: dict[str, Any] = {
        "request": request,
        "grafana_url": grafana_url.rstrip("/"),
        "base_url": base_url.rstrip("/"),
        "currency": currency,
        "settings": settings,
        "active_path": request.url.path,
        "web_auth_enabled": cfg.web_auth_enabled,
        "current_user": getattr(request.state, "current_user", None),
        "csrf_token": csrf_token,
        "lang": active_lang,
        "supported_languages": SUPPORTED_LANGUAGES,
        "t": lambda key, **kw: translate(key, lang=active_lang, **kw),
    }
    ctx.update(extra)
    return ctx
