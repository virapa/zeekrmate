"""FastAPI application factory and lifespan management."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import structlog
from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from zeekrmate import __version__
from zeekrmate.abrp import AbrpPublisher
from zeekrmate.config import AppConfig, get_config, is_weak_encryption_key
from zeekrmate.db.base import create_engine_and_sessionmaker
from zeekrmate.engine.worker import PollingOrchestrator
from zeekrmate.locations.geocoder import NominatimGeocoder
from zeekrmate.mqtt.publisher import MqttPublisher
from zeekrmate.security import SecretCipher
from zeekrmate.web.auth_security import (
    LoginRateLimiter,
    WebSecurityManager,
    is_request_https,
)
from zeekrmate.web.deps import (
    AuthRedirect,
    ensure_global_settings,
    require_csrf,
    require_web_auth,
)
from zeekrmate.web.routes import (
    api_v1,
    auth,
    backup,
    charges,
    dashboard,
    geofences,
    health,
    settings,
    web_auth,
)

logger = structlog.get_logger(__name__)


_DEFAULT_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com https://unpkg.com; "
    "style-src 'self' 'unsafe-inline' https://unpkg.com; "
    "img-src 'self' data: https://tile.openstreetmap.org "
    "https://*.tile.openstreetmap.org https://unpkg.com; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'self'; "
    "form-action 'self'"
)
_PUBLIC_PROBE_PATHS = frozenset({"/healthz", "/api/ping", "/api/healthz", "/api/readyz"})


def create_app(
    *,
    config: AppConfig | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    client_factory: Any = None,
) -> FastAPI:
    """Create and configure the ZeekrMate FastAPI application."""
    cfg = config or get_config()
    if is_weak_encryption_key(cfg.encryption_key):
        if cfg.enable_worker and cfg.web_auth_enabled:
            raise ValueError(
                "Refusing to start with a default or weak ENCRYPTION_KEY (<16 chars). "
                "Configure a strong random ENCRYPTION_KEY in .env."
            )
        logger.warning("insecure_default_encryption_key_active")
    if cfg.api_token and len(cfg.api_token) < 32:
        logger.warning("weak_api_token_configured", length=len(cfg.api_token))

    engine = None
    if session_factory is None:
        engine, session_factory = create_engine_and_sessionmaker(cfg.resolved_database_url)

    cipher = SecretCipher(cfg.encryption_key)
    web_security = WebSecurityManager(cfg.encryption_key)
    login_limiter = LoginRateLimiter(
        max_attempts=cfg.web_login_max_attempts,
        window_s=cfg.web_login_window_s,
    )
    mqtt_publisher = MqttPublisher(cfg)
    abrp_publisher = AbrpPublisher(cfg, cipher)
    geocoder = NominatimGeocoder(base_url=cfg.nominatim_url)
    orchestrator = PollingOrchestrator(
        session_factory=session_factory,
        config=cfg,
        cipher=cipher,
        geocoder=geocoder,
        publisher=mqtt_publisher,
        abrp_publisher=abrp_publisher,
        client_factory=client_factory,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with session_factory() as session:
            app.state.global_settings_cache = await ensure_global_settings(session, cfg)
        if cfg.enable_worker:
            await mqtt_publisher.start()
            await orchestrator.start()
        try:
            yield
        finally:
            if cfg.enable_worker:
                await orchestrator.stop()
                await mqtt_publisher.stop()
            else:
                await orchestrator.geocoder.aclose()
                await abrp_publisher.aclose()
            if engine is not None:
                await engine.dispose()

    app = FastAPI(
        title="ZeekrMate",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.config = cfg
    app.state.session_factory = session_factory
    app.state.cipher = cipher
    app.state.web_security = web_security
    app.state.login_limiter = login_limiter
    app.state.mqtt_publisher = mqtt_publisher
    app.state.abrp_publisher = abrp_publisher
    app.state.orchestrator = orchestrator
    app.state.global_settings_cache = None
    geocoder.language_provider = lambda: (
        getattr(app.state.global_settings_cache, "language", None) or "es"
    )
    app.state.setup_lock = asyncio.Lock()
    app.state.backup_lock = asyncio.Lock()

    @app.exception_handler(AuthRedirect)
    async def _auth_redirect_handler(request: Request, exc: AuthRedirect) -> RedirectResponse:
        return RedirectResponse(exc.location, status_code=303)

    @app.middleware("http")
    async def _security_headers(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy",
            "geolocation=(), camera=(), microphone=(), payment=()",
        )
        response.headers.setdefault("Content-Security-Policy", _DEFAULT_CSP)
        if is_request_https(request, cfg):
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        path = request.url.path
        if path not in _PUBLIC_PROBE_PATHS:
            response.headers.setdefault("Cache-Control", "no-store")
        if path == "/api" or path.startswith("/api/"):
            response.headers.setdefault("API-Version", "1")
        return response

    protected = [Depends(require_web_auth), Depends(require_csrf)]
    static_dir = Path(__file__).resolve().parent / "static"
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> FileResponse:
        return FileResponse(static_dir / "favicon.ico", media_type="image/x-icon")

    app.include_router(health.router)
    app.include_router(api_v1.probe_router)
    app.include_router(api_v1.v1_router)
    app.include_router(web_auth.router)
    app.include_router(dashboard.router, dependencies=protected)
    app.include_router(auth.router, dependencies=protected)
    app.include_router(geofences.router, dependencies=protected)
    app.include_router(charges.router, dependencies=protected)
    app.include_router(settings.router, dependencies=protected)
    app.include_router(backup.router, dependencies=protected)
    return app


_default_app: FastAPI | None = None


def __getattr__(name: str) -> Any:
    global _default_app
    if name == "app":
        if _default_app is None:
            _default_app = create_app()
        return _default_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
