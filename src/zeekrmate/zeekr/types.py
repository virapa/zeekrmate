"""Typed data structures for Zeekr API credentials and normalized telemetry."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class ApkSecrets:
    """Cryptographic secrets required by zeekr_ev_api."""

    hmac_access_key: str
    hmac_secret_key: str
    password_public_key: str
    vin_key: str
    vin_iv: str
    prod_secret: str = ""

    @classmethod
    def from_json_dict(cls, payload: dict[str, Any]) -> ApkSecrets:
        """Load secrets flexibly from snake_case, UPPER_CASE, or key-extractor formats."""

        def pick(*keys: str, default: str = "") -> str:
            for key in keys:
                val = payload.get(key)
                if val is not None and str(val).strip():
                    return str(val).strip()
            return default

        secrets = cls(
            hmac_access_key=pick("hmac_access_key", "HMAC_ACCESS_KEY", "hmacAccessKey"),
            hmac_secret_key=pick("hmac_secret_key", "HMAC_SECRET_KEY", "hmacSecretKey"),
            password_public_key=pick(
                "password_public_key", "PASSWORD_PUBLIC_KEY", "passwordPublicKey"
            ),
            vin_key=pick("vin_key", "VIN_KEY", "vinKey"),
            vin_iv=pick("vin_iv", "VIN_IV", "vinIv"),
            prod_secret=pick("prod_secret", "PROD_SECRET", "prodSecret", default=""),
        )
        missing = [
            name
            for name, val in (
                ("hmac_access_key", secrets.hmac_access_key),
                ("hmac_secret_key", secrets.hmac_secret_key),
                ("password_public_key", secrets.password_public_key),
                ("vin_key", secrets.vin_key),
                ("vin_iv", secrets.vin_iv),
            )
            if not val
        ]
        if missing:
            raise ValueError(f"Missing required Zeekr APK secrets: {', '.join(missing)}")
        return secrets

    def to_dict(self) -> dict[str, str]:
        """Serialize secrets to a canonical dictionary."""
        return {
            "hmac_access_key": self.hmac_access_key,
            "hmac_secret_key": self.hmac_secret_key,
            "password_public_key": self.password_public_key,
            "vin_key": self.vin_key,
            "vin_iv": self.vin_iv,
            "prod_secret": self.prod_secret,
        }


@dataclass(frozen=True)
class VehicleSummary:
    """Normalized summary item from get_vehicle_list()."""

    vin: str
    name: str | None
    model: str | None
    trim_badging: str | None
    exterior_color: str | None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TelemetrySnapshot:
    """Normalized snapshot from get_vehicle_status()."""

    timestamp: datetime
    vin: str
    usage_mode: str | None
    engine_status: str | None
    latitude: float | None
    longitude: float | None
    odometer_km: float | None
    battery_level: int | None
    range_km: float | None
    projected_100_range_km: float | None
    projected_20_range_km: float | None
    avg_consumption_kwh_100km: float | None
    interior_temp_c: float | None
    outside_temp_c: float | None
    aux_battery_voltage: float | None
    is_climate_on: bool | None
    plugged_in: bool | None
    is_charging: bool
    charger_state: str | None
    time_to_full_min: int | None
    doors_open: dict[str, bool]
    trunk_open: bool | None
    tpms_bar: dict[str, float | None]
    tpms_temp_c: dict[str, float | None]
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ChargingSnapshot:
    """Normalized snapshot from get_vehicle_charging_status()."""

    timestamp: datetime
    charge_power_kw: float
    charge_voltage_v: float | None
    charge_current_a: float | None
    charge_speed_kmh: float | None
    charger_phases: int | None
    is_dc_fast: bool
    raw_charger_state: str | None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class JourneySummary:
    """Normalized trip record from get_journey_log()."""

    trip_id: int
    report_time: int
    start_time: datetime
    end_time: datetime
    distance_km: float | None
    duration_s: int | None
    avg_speed_kmh: float | None
    consumption_kwh_per_100km: float | None
    regeneration_wh: float | None
    start_odometer_km: float | None
    end_odometer_km: float | None
    start_lat: float | None
    start_lon: float | None
    end_lat: float | None
    end_lon: float | None


@dataclass(frozen=True)
class TrackPoint:
    """Normalized GPS trackpoint from get_trip_trackpoints()."""

    timestamp: datetime
    latitude: float
    longitude: float
    speed_kmh: float | None = None
    elevation_m: int | None = None
