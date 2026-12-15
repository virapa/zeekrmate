"""Application configuration loaded from environment variables."""

from __future__ import annotations

from functools import lru_cache
from urllib.parse import quote_plus

from pydantic_settings import BaseSettings, SettingsConfigDict


class AppConfig(BaseSettings):
    """Runtime settings for ZeekrMate."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    encryption_key: str = "dev-insecure-change-me"

    database_user: str = "zeekrmate"
    database_pass: str = "secret"
    database_name: str = "zeekrmate"
    database_host: str = "database"
    database_port: int = 5432
    database_url_override: str | None = None

    mqtt_enabled: bool = True
    mqtt_host: str = "mosquitto"
    mqtt_port: int = 1883
    mqtt_username: str = ""
    mqtt_password: str = ""
    mqtt_namespace: str = "zeekrmate"
    ha_discovery_enabled: bool = True
    ha_discovery_prefix: str = "homeassistant"

    default_currency: str = "EUR"
    default_country_code: str = "ES"
    zeekr_secrets_file: str | None = None
    tz: str = "Europe/Madrid"

    grafana_url: str = "http://localhost:3000"
    base_url: str = "http://localhost:4000"

    poll_asleep_s: int = 300
    poll_online_s: int = 60
    poll_active_s: int = 20
    max_stale_updates: int = 3
    stop_hysteresis_s: int = 120
    enable_worker: bool = True
    nominatim_url: str = "https://nominatim.openstreetmap.org"

    @property
    def resolved_database_url(self) -> str:
        """Return the async SQLAlchemy database URL."""
        if self.database_url_override:
            return self.database_url_override
        user = quote_plus(self.database_user)
        password = quote_plus(self.database_pass)
        return (
            f"postgresql+asyncpg://{user}:{password}"
            f"@{self.database_host}:{self.database_port}/{self.database_name}"
        )


@lru_cache(maxsize=1)
def get_config() -> AppConfig:
    """Return cached application config."""
    return AppConfig()
