"""Async serialized adapter over synchronous zeekr_ev_api.ZeekrClient."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import structlog
from zeekr_ev_api.client import ZeekrClient
from zeekr_ev_api.exceptions import AuthException, ZeekrException

from .types import ApkSecrets, VehicleSummary

logger = structlog.get_logger(__name__)

ClientFactory = Callable[..., Any]
SessionUpdateCallback = Callable[[dict[str, Any]], Awaitable[None]]


class ZeekrAccountClient:
    """Thread-safe async wrapper managing one Zeekr account session."""

    def __init__(
        self,
        *,
        username: str,
        password: str,
        country_code: str,
        secrets: ApkSecrets,
        session_data: dict[str, Any] | None = None,
        client_factory: ClientFactory = ZeekrClient,
        on_session_updated: SessionUpdateCallback | None = None,
        max_stale_updates: int = 3,
    ) -> None:
        self.username = username
        self.password = password
        self.country_code = country_code
        self.secrets = secrets
        self._client_factory = client_factory
        self._on_session_updated = on_session_updated
        self._max_stale_updates = max_stale_updates
        self._lock = asyncio.Lock()

        self._client = self._build_client(session_data=session_data)
        self._last_secondary: dict[tuple[str, str], Any] = {}
        self._secondary_stale_count: dict[tuple[str, str], int] = {}

    def _build_client(self, session_data: dict[str, Any] | None = None) -> Any:
        kwargs: dict[str, Any] = {
            "username": self.username,
            "password": self.password,
            "country_code": self.country_code,
            "hmac_access_key": self.secrets.hmac_access_key,
            "hmac_secret_key": self.secrets.hmac_secret_key,
            "password_public_key": self.secrets.password_public_key,
            "prod_secret": self.secrets.prod_secret,
            "vin_key": self.secrets.vin_key,
            "vin_iv": self.secrets.vin_iv,
        }
        if session_data:
            kwargs["session_data"] = session_data
        return self._client_factory(**kwargs)

    @property
    def region_code(self) -> str | None:
        return getattr(self._client, "region_code", None)

    @property
    def logged_in(self) -> bool:
        return bool(getattr(self._client, "logged_in", False))

    def export_session(self) -> dict[str, Any]:
        """Export current client session dictionary."""
        return dict(self._client.export_session() or {})

    async def _persist_session(self) -> None:
        if self._on_session_updated is not None:
            exported = self.export_session()
            if exported:
                await self._on_session_updated(exported)

    async def ensure_logged_in(self) -> None:
        """Ensure an active session exists, logging in if needed."""
        async with self._lock:
            if not self._client.logged_in:
                await asyncio.to_thread(self._client.login, False)
                await self._persist_session()

    async def force_relogin(self) -> None:
        """Force a full re-authentication against Zeekr cloud."""
        async with self._lock:
            await asyncio.to_thread(self._client.login, True)
            await self._persist_session()

    async def _call_with_reauth(self, fn: Callable[[], Any]) -> Any:
        """Execute a synchronous ZeekrClient call under lock with 1x relogin retry."""
        async with self._lock:
            if not self._client.logged_in:
                await asyncio.to_thread(self._client.login, False)
                await self._persist_session()

            try:
                return await asyncio.to_thread(fn)
            except AuthException as exc:
                logger.warning("zeekr_auth_expired_relogin", username=self.username, err=str(exc))
                await asyncio.sleep(0.5)
                await asyncio.to_thread(self._client.login, True)
                await self._persist_session()
                return await asyncio.to_thread(fn)

    async def get_vehicles(self) -> list[VehicleSummary]:
        """Fetch vehicle list for this account."""
        vehicles = await self._call_with_reauth(self._client.get_vehicle_list)
        summaries: list[VehicleSummary] = []
        for veh in vehicles:
            raw = dict(getattr(veh, "data", {}) or {})
            vin = str(getattr(veh, "vin", "") or raw.get("vin") or "").strip()
            if not vin:
                continue
            name = (
                raw.get("vehicleName")
                or raw.get("nickname")
                or raw.get("plateNumber")
                or raw.get("modelName")
            )
            model = raw.get("vehicleModel") or raw.get("modelName") or raw.get("seriesName")
            trim = raw.get("trimName") or raw.get("vehicleType")
            color = raw.get("exteriorColor") or raw.get("colorName")
            summaries.append(
                VehicleSummary(
                    vin=vin,
                    name=str(name) if name else None,
                    model=str(model) if model else None,
                    trim_badging=str(trim) if trim else None,
                    exterior_color=str(color) if color else None,
                    raw=raw,
                )
            )
        return summaries

    async def get_vehicle_status(self, vin: str) -> dict[str, Any]:
        """Fetch primary vehicle status dictionary."""
        raw = await self._call_with_reauth(lambda: self._client.get_vehicle_status(vin))
        return dict(raw or {})

    async def _fetch_secondary_bounded(
        self,
        vin: str,
        endpoint_name: str,
        fn: Callable[[], dict[str, Any]],
    ) -> dict[str, Any] | None:
        key = (vin, endpoint_name)
        try:
            payload = await self._call_with_reauth(fn)
        except ZeekrException as exc:
            logger.debug(
                "zeekr_secondary_fetch_failed",
                vin=vin,
                endpoint=endpoint_name,
                err=str(exc),
            )
            payload = None

        if isinstance(payload, dict) and payload:
            self._last_secondary[key] = payload
            self._secondary_stale_count.pop(key, None)
            return payload

        previous = self._last_secondary.get(key)
        if previous is None:
            return None

        stale = self._secondary_stale_count.get(key, 0) + 1
        if stale > self._max_stale_updates:
            self._last_secondary.pop(key, None)
            self._secondary_stale_count.pop(key, None)
            return None

        self._secondary_stale_count[key] = stale
        return previous

    async def get_charging_status(self, vin: str) -> dict[str, Any] | None:
        """Fetch charging telemetry (bounded carry-forward on transient empty response)."""
        return await self._fetch_secondary_bounded(
            vin,
            "chargingStatus",
            lambda: self._client.get_vehicle_charging_status(vin),
        )

    async def get_journey_log(
        self,
        vin: str,
        *,
        page_size: int = 50,
        current_page: int = 1,
        days_back: int = 30,
        end_time: int = 0,
    ) -> dict[str, Any]:
        """Fetch journey log page for a VIN."""
        result = await self._call_with_reauth(
            lambda: self._client.get_journey_log(
                vin,
                page_size=page_size,
                current_page=current_page,
                days_back=days_back,
                end_time=end_time,
            )
        )
        return dict(result or {}) if isinstance(result, dict) else {}

    async def get_trip_trackpoints(
        self,
        vin: str,
        report_time: int,
        trip_id: int,
    ) -> dict[str, Any] | list[Any]:
        """Fetch GPS trackpoints for a specific trip."""
        result = await self._call_with_reauth(
            lambda: self._client.get_trip_trackpoints(vin, report_time, trip_id)
        )
        if isinstance(result, (dict, list)):
            return result
        return {}
