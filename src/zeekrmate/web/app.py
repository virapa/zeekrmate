"""FastAPI application factory and lifespan management."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from zeekrmate import __version__
from zeekrmate.config import AppConfig, get_config
from zeekrmate.db.base import create_engine_and_sessionmaker
from zeekrmate.engine.worker import PollingOrchestrator
from zeekrmate.mqtt.publisher import MqttPublisher
from zeekrmate.security import SecretCipher
from zeekrmate.web.deps import ensure_global_settings
from zeekrmate.web.routes import auth, charges, dashboard, geofences, health, settings


def create_app(
    *,
    config: AppConfig | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    client_factory: Any = None,
) -> FastAPI:
    """Create and configure the ZeekrMate FastAPI application."""
    cfg = config or get_config()
    engine = None
    if session_factory is None:
        engine, session_factory = create_engine_and_sessionmaker(cfg.resolved_database_url)

    cipher = SecretCipher(cfg.encryption_key)
    mqtt_publisher = MqttPublisher(cfg)
    orchestrator = PollingOrchestrator(
        session_factory=session_factory,
        config=cfg,
        cipher=cipher,
        publisher=mqtt_publisher,
        client_factory=client_factory,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with session_factory() as session:
            await ensure_global_settings(session, cfg)
        if cfg.enable_worker:
            await mqtt_publisher.start()
            await orchestrator.start()
        try:
            yield
        finally:
            if cfg.enable_worker:
                await orchestrator.stop()
                await mqtt_publisher.stop()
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
    app.state.mqtt_publisher = mqtt_publisher
    app.state.orchestrator = orchestrator

    app.include_router(health.router)
    app.include_router(dashboard.router)
    app.include_router(auth.router)
    app.include_router(geofences.router)
    app.include_router(charges.router)
    app.include_router(settings.router)
    return app


app = create_app()
