"""FastAPI dependencies and shared template context helpers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zeekrmate.config import AppConfig
from zeekrmate.db.models import GlobalSettings
from zeekrmate.engine.worker import PollingOrchestrator
from zeekrmate.mqtt.publisher import MqttPublisher
from zeekrmate.security import SecretCipher

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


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
    return row


def base_template_context(
    request: Request,
    settings: GlobalSettings | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """Build standard template context including active nav and Grafana URL."""
    cfg: AppConfig = request.app.state.config
    grafana_url = (settings.grafana_url if settings and settings.grafana_url else None) or (
        cfg.grafana_url
    )
    currency = settings.currency if settings else cfg.default_currency
    ctx: dict[str, Any] = {
        "request": request,
        "grafana_url": grafana_url.rstrip("/"),
        "currency": currency,
        "settings": settings,
        "active_path": request.url.path,
    }
    ctx.update(extra)
    return ctx
