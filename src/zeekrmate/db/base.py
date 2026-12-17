"""SQLAlchemy async engine, session factory, and declarative base."""

from __future__ import annotations

from typing import Any

from sqlalchemy import MetaData
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "%(table_name)s_%(column_0_name)s_key",
    "fk": "%(table_name)s_%(column_0_name)s_fkey",
    "pk": "%(table_name)s_pkey",
}


class Base(DeclarativeBase):
    """Base ORM class for all ZeekrMate models."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def create_engine_and_sessionmaker(
    database_url: str,
    *,
    echo: bool = False,
    pool_size: int = 10,
    max_overflow: int = 10,
    pool_timeout: int = 30,
    pool_recycle: int = 1800,
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    """Build an AsyncEngine and matching async_sessionmaker."""
    engine_kwargs: dict[str, Any] = {
        "echo": echo,
        "pool_pre_ping": True,
    }
    if make_url(database_url).get_backend_name() == "postgresql":
        engine_kwargs.update(
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_timeout=pool_timeout,
            pool_recycle=pool_recycle,
            connect_args={
                "server_settings": {
                    "statement_timeout": "30000",
                    "idle_in_transaction_session_timeout": "60000",
                }
            },
        )
    engine = create_async_engine(database_url, **engine_kwargs)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    return engine, session_factory
