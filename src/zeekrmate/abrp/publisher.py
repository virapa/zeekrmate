"""Async telemetry client for Iternio / A Better Routeplanner (ABRP) API."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
import structlog

from zeekrmate import __version__
from zeekrmate.config import AppConfig
from zeekrmate.db.models import Car, CarSettings, as_utc
from zeekrmate.security import DecryptionError, SecretCipher
from zeekrmate.web.auth_security import redact_sensitive_text
from zeekrmate.zeekr.types import ChargingSnapshot, TelemetrySnapshot

logger = structlog.get_logger(__name__)

_MIN_ACTIVE_INTERVAL_S = 5.0


@dataclass
class AbrpCarStats:
    """In-memory runtime delivery metrics for a single vehicle's ABRP feed."""

    last_sent_at: datetime | None = None
    last_ok: bool | None = None
    last_error: str | None = None
    sent_count: int = 0
    error_count: int = 0
    last_state: str | None = None
    last_soc: int | None = None


def build_abrp_tlm_payload(
    snapshot: TelemetrySnapshot,
    *,
    charging: ChargingSnapshot | None = None,
    state_name: str = "online",
    speed_kmh: int | float | None = None,
    send_location: bool = True,
) -> dict[str, Any] | None:
    """Build an Iternio /1/tlm/send JSON dictionary from normalized Zeekr telemetry.

    Returns None when battery_level (soc) is unavailable, as ABRP rejects frames without SOC.
    """
    if snapshot.battery_level is None:
        return None

    is_charging = 1 if (snapshot.is_charging or state_name == "charging") else 0
    is_parked = 0 if state_name == "driving" else 1

    tlm: dict[str, Any] = {
        "utc": int(as_utc(snapshot.timestamp).timestamp()),
        "soc": int(snapshot.battery_level),
        "is_charging": is_charging,
        "is_parked": is_parked,
    }

    if is_charging:
        is_dcfc = 1 if (charging is not None and charging.is_dc_fast) else 0
        tlm["is_dcfc"] = is_dcfc
        if charging is not None and charging.charge_power_kw > 0:
            # ABRP sign convention: negative power = energy flowing into the battery
            tlm["power"] = -round(float(charging.charge_power_kw), 2)
        if charging is not None and charging.is_dc_fast:
            # Only send voltage/current on DC fast charging where measurements reflect the HV pack;
            # on AC charging Zeekr reports 230V/400V grid voltage rather than 800V pack voltage.
            if charging.charge_voltage_v is not None and charging.charge_voltage_v > 0:
                tlm["voltage"] = round(float(charging.charge_voltage_v), 1)
            if charging.charge_current_a is not None and charging.charge_current_a > 0:
                tlm["current"] = -round(abs(float(charging.charge_current_a)), 1)

    if is_parked:
        tlm["speed"] = 0
    elif speed_kmh is not None and speed_kmh >= 0:
        tlm["speed"] = (
            round(float(speed_kmh), 1) if isinstance(speed_kmh, float) else int(speed_kmh)
        )

    if send_location and snapshot.latitude is not None and snapshot.longitude is not None:
        tlm["lat"] = round(float(snapshot.latitude), 6)
        tlm["lon"] = round(float(snapshot.longitude), 6)

    if snapshot.range_km is not None:
        tlm["est_battery_range"] = round(float(snapshot.range_km), 1)
    if snapshot.odometer_km is not None:
        tlm["odometer"] = round(float(snapshot.odometer_km), 1)
    if snapshot.outside_temp_c is not None:
        tlm["ext_temp"] = round(float(snapshot.outside_temp_c), 1)
    if snapshot.interior_temp_c is not None:
        tlm["cabin_temp"] = round(float(snapshot.interior_temp_c), 1)

    return tlm


class AbrpPublisher:
    """Pushes live vehicle telemetry to A Better Routeplanner (Iternio API)."""

    def __init__(
        self,
        config: AppConfig,
        cipher: SecretCipher,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config = config
        self.cipher = cipher
        self._external_client = client is not None
        self._client = client
        self._stats: dict[int, AbrpCarStats] = {}

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.config.abrp_timeout_s)
        return self._client

    async def aclose(self) -> None:
        """Close the internal HTTP client if owned by this publisher."""
        if self._client is not None and not self._external_client:
            await self._client.aclose()
            self._client = None

    def car_stats(self, car_id: int) -> AbrpCarStats:
        """Return mutable stats bucket for car_id."""
        stats = self._stats.get(car_id)
        if stats is None:
            stats = AbrpCarStats()
            self._stats[car_id] = stats
        return stats

    def reset_car_state(self, car_id: int | None = None) -> None:
        """Clear runtime throttling/delivery state for one car or all cars."""
        if car_id is None:
            self._stats.clear()
        else:
            self._stats.pop(car_id, None)

    def snapshot_stats(self) -> dict[str, Any]:
        """Return global and per-car ABRP telemetry summary for the Settings UI."""
        total_sent = sum(s.sent_count for s in self._stats.values())
        total_errors = sum(s.error_count for s in self._stats.values())
        return {
            "sent_count": total_sent,
            "error_count": total_errors,
            "by_car": dict(self._stats),
        }

    def _scrub(self, raw: Any, *secrets: str) -> str:
        msg = str(raw)
        for sec in secrets:
            cleaned = sec.strip()
            if cleaned:
                msg = msg.replace(cleaned, "[REDACTED]")
        return redact_sensitive_text(msg, max_len=200)

    def should_send(
        self,
        car_id: int,
        *,
        state_name: str,
        soc: int | None,
        now: datetime,
        idle_only_on_change: bool = False,
    ) -> bool:
        """Throttle idle/sleeping updates while forwarding active or state-change frames."""
        stats = self._stats.get(car_id)
        if stats is None or stats.last_sent_at is None:
            return True

        elapsed_s = (now - stats.last_sent_at).total_seconds()
        if state_name in {"driving", "charging"}:
            return elapsed_s >= _MIN_ACTIVE_INTERVAL_S

        # Immediately send when transitioning into parked/online/asleep or when SOC changes
        if stats.last_state != state_name or stats.last_soc != soc:
            return elapsed_s >= _MIN_ACTIVE_INTERVAL_S

        if idle_only_on_change:
            return False

        return elapsed_s >= max(30, self.config.abrp_idle_interval_s)

    async def _post_tlm(
        self,
        car_id: int,
        *,
        token: str,
        tlm: dict[str, Any],
        state_name: str,
        soc: int | None,
        now: datetime,
    ) -> tuple[bool, str]:
        api_key = self.config.resolved_abrp_api_key
        stats = self.car_stats(car_id)
        tlm_json = json.dumps(tlm, separators=(",", ":"))
        headers = {
            "Authorization": f"APIKEY {api_key}",
            "User-Agent": f"ZeekrMate/{__version__}",
        }
        data = {
            "token": token,
            "tlm": tlm_json,
        }
        try:
            resp = await self._get_client().post(
                self.config.abrp_api_url,
                headers=headers,
                data=data,
            )
            body_status: str | None = None
            body_err: str | None = None
            try:
                payload = resp.json()
                if isinstance(payload, dict):
                    body_status = str(payload.get("status", "")).lower() or None
                    raw_msg = (
                        payload.get("result") or payload.get("error") or payload.get("message")
                    )
                    if raw_msg and body_status != "ok":
                        body_err = str(raw_msg)
            except ValueError:
                pass

            if resp.status_code >= 400 or (body_status is not None and body_status != "ok"):
                detail_raw = body_err or f"HTTP {resp.status_code}"
                safe_err = self._scrub(detail_raw, token, api_key)
                stats.last_ok = False
                stats.last_error = safe_err
                stats.error_count += 1
                logger.warning("abrp_send_rejected", car_id=car_id, err=safe_err)
                return False, safe_err

            stats.last_sent_at = now
            stats.last_ok = True
            stats.last_error = None
            stats.sent_count += 1
            stats.last_state = state_name
            stats.last_soc = soc
            return True, "ok"
        except Exception as exc:
            safe_err = self._scrub(exc, token, api_key)
            stats.last_ok = False
            stats.last_error = safe_err
            stats.error_count += 1
            logger.warning("abrp_send_failed", car_id=car_id, err=safe_err)
            return False, safe_err

    async def publish_car_update(
        self,
        *,
        car: Car,
        car_settings: CarSettings | None,
        snapshot: TelemetrySnapshot,
        charging: ChargingSnapshot | None,
        state_name: str,
        speed_kmh: int | float | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Push telemetry for car if ABRP is enabled, token is valid, and not throttled."""
        if (
            car_settings is None
            or not car_settings.abrp_enabled
            or not car_settings.encrypted_abrp_token
        ):
            return False

        try:
            token = self.cipher.decrypt_str(car_settings.encrypted_abrp_token).strip()
        except DecryptionError:
            stats = self.car_stats(car.id)
            stats.last_ok = False
            stats.last_error = "Invalid encrypted ABRP token"
            stats.error_count += 1
            logger.warning("abrp_token_decrypt_failed", car_id=car.id)
            return False

        if not token:
            return False

        tlm = build_abrp_tlm_payload(
            snapshot,
            charging=charging,
            state_name=state_name,
            speed_kmh=speed_kmh,
            send_location=car_settings.abrp_send_location,
        )
        if tlm is None:
            return False

        ts = now or datetime.now(UTC)
        if not self.should_send(
            car.id,
            state_name=state_name,
            soc=snapshot.battery_level,
            now=ts,
            idle_only_on_change=car_settings.abrp_idle_only_on_change,
        ):
            return False

        ok, _ = await self._post_tlm(
            car.id,
            token=token,
            tlm=tlm,
            state_name=state_name,
            soc=snapshot.battery_level,
            now=ts,
        )
        return ok

    async def send_test_telemetry(
        self,
        *,
        car_id: int,
        token: str,
        snapshot: TelemetrySnapshot,
        charging: ChargingSnapshot | None = None,
        state_name: str = "online",
        speed_kmh: int | float | None = None,
        send_location: bool = True,
        now: datetime | None = None,
    ) -> tuple[bool, str]:
        """Force an immediate unthrottled ABRP push to verify token & connectivity."""
        cleaned_token = token.strip()
        if not cleaned_token:
            return False, "Missing ABRP token"

        tlm = build_abrp_tlm_payload(
            snapshot,
            charging=charging,
            state_name=state_name,
            speed_kmh=speed_kmh,
            send_location=send_location,
        )
        if tlm is None:
            return False, "Missing battery SOC in telemetry snapshot"

        ts = now or datetime.now(UTC)
        return await self._post_tlm(
            car_id,
            token=cleaned_token,
            tlm=tlm,
            state_name=state_name,
            soc=snapshot.battery_level,
            now=ts,
        )
