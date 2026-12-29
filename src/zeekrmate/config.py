"""Application configuration loaded from environment variables."""

from __future__ import annotations

from functools import lru_cache
from urllib.parse import quote_plus

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

INSECURE_ENCRYPTION_KEYS = frozenset(
    {
        "dev-insecure-change-me",
        "change-me-to-a-strong-random-key",
        "dev-local-encryption-key",
        "changeme",
        "secret",
        "password",
    }
)
MIN_ENCRYPTION_KEY_LENGTH = 16
DEFAULT_ABRP_API_KEY = "32b2162f-9599-4647-8139-66e9f9528370"


def is_weak_encryption_key(key: str) -> bool:
    """Return True if key is empty, shorter than 16 chars, or a known placeholder."""
    cleaned = key.strip()
    return len(cleaned) < MIN_ENCRYPTION_KEY_LENGTH or cleaned.lower() in INSECURE_ENCRYPTION_KEYS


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
    relogin_retry_interval_s: int = 300
    relogin_max_attempts: int = 3
    zeekr_api_timeout_s: float = 30.0
    backfill_http_timeout_s: float = 20.0
    backup_max_compressed_mb: int = 512
    backup_max_uncompressed_mb: int = 2048
    enable_worker: bool = True
    nominatim_url: str = "https://nominatim.openstreetmap.org"

    abrp_api_url: str = "https://api.iternio.com/1/tlm/send"
    abrp_api_key: str = DEFAULT_ABRP_API_KEY
    abrp_timeout_s: float = 10.0
    abrp_idle_interval_s: int = 300

    web_auth_enabled: bool = True
    web_auth_username: str = ""
    web_auth_password: str = ""
    web_auth_password_hash: str = ""
    api_token: str = Field(
        default="",
        validation_alias=AliasChoices("api_token", "web_api_token"),
    )
    web_session_ttl_s: int = 86400 * 7
    web_login_max_attempts: int = 5
    web_login_window_s: int = 300
    trusted_proxy_hops: int = 0

    @property
    def web_api_token(self) -> str:
        """Backward-compatible alias for api_token."""
        return self.api_token

    @property
    def resolved_abrp_api_key(self) -> str:
        """Return configured ABRP telemetry API key or the default open telemetry key."""
        return self.abrp_api_key.strip() or DEFAULT_ABRP_API_KEY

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
