"""Async serialized adapter over synchronous zeekr_ev_api.ZeekrClient."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

import structlog
from zeekr_ev_api import const, network
from zeekr_ev_api.client import ZeekrClient
from zeekr_ev_api.exceptions import AuthException, ZeekrException

from .types import ApkSecrets, VehicleSummary

logger = structlog.get_logger(__name__)

ClientFactory = Callable[..., Any]
SessionUpdateCallback = Callable[[dict[str, Any]], Awaitable[None]]

_REGION_PROJECT_IDS: dict[str, str] = {
    "EU": "ZEEKR_EU",
    "LA": "ZEEKR_LA",
}

_SESSION_ERROR_MARKERS = (
    "079021",
    "logged in elsewhere",
    "token expired",
    "not logged in",
    "invalid token",
    "unauthorized",
)


def is_session_invalid_error(exc: Exception) -> bool:
    """Return True if exc indicates an expired or invalidated Zeekr cloud session."""
    if isinstance(exc, AuthException):
        return True
    if isinstance(exc, ZeekrException):
        msg = str(exc).lower()
        return any(marker in msg for marker in _SESSION_ERROR_MARKERS)
    return False


class JourneyLogUnauthorizedError(ZeekrException):
    """Raised when Zeekr returns 079001 (Journey Log restricted to owner account)."""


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
        timeout_s: float = 30.0,
    ) -> None:
        self.username = username
        self.password = password
        self.country_code = country_code
        self.secrets = secrets
        self._client_factory = client_factory
        self._on_session_updated = on_session_updated
        self._max_stale_updates = max_stale_updates
        self._timeout_s = max(0.01, float(timeout_s))
        self._lock = asyncio.Lock()

        self._client = self._build_client(session_data=session_data)
        self._sync_region_headers()
        self._last_secondary: dict[tuple[str, str], Any] = {}
        self._secondary_stale_count: dict[tuple[str, str], int] = {}

    def _sync_region_headers(self) -> None:
        """Ensure X-PROJECT-ID matches region_code (ZeekrClient.load_session omits it)."""
        headers = getattr(self._client, "logged_in_headers", None)
        region = getattr(self._client, "region_code", None)
        if isinstance(headers, dict) and region:
            headers["X-PROJECT-ID"] = _REGION_PROJECT_IDS.get(region, "ZEEKR_SEA")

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
        self._sync_region_headers()
        if self._on_session_updated is not None:
            exported = self.export_session()
            if exported:
                await self._on_session_updated(exported)

    async def _run_sync(self, fn: Callable[[], Any]) -> Any:
        try:
            return await asyncio.wait_for(asyncio.to_thread(fn), timeout=self._timeout_s)
        except TimeoutError as exc:
            raise ZeekrException(
                f"Zeekr API request timed out after {self._timeout_s:.1f}s"
            ) from exc

    async def ensure_logged_in(self) -> None:
        """Ensure an active session exists, logging in if needed."""
        async with self._lock:
            if not self._client.logged_in:
                await self._run_sync(lambda: self._client.login(False))
                await self._persist_session()

    async def force_relogin(self) -> None:
        """Force a full re-authentication against Zeekr cloud."""
        async with self._lock:
            await self._run_sync(lambda: self._client.login(True))
            await self._persist_session()

    async def _call_with_reauth(self, fn: Callable[[], Any]) -> Any:
        """Execute a synchronous ZeekrClient call under lock with 1x relogin retry."""
        async with self._lock:
            if not self._client.logged_in:
                await self._run_sync(lambda: self._client.login(False))
                await self._persist_session()

            try:
                return await self._run_sync(fn)
            except AuthException as exc:
                logger.warning("zeekr_auth_expired_relogin", username=self.username, err=str(exc))
                await asyncio.sleep(0.5)
                await self._run_sync(lambda: self._client.login(True))
                await self._persist_session()
                return await self._run_sync(fn)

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

    def _fetch_journey_log_sync(
        self,
        vin: str,
        *,
        page_size: int,
        current_page: int,
        days_back: int,
        end_time: int,
    ) -> dict[str, Any]:
        if not isinstance(self._client, ZeekrClient):
            result = self._client.get_journey_log(
                vin,
                page_size=page_size,
                current_page=current_page,
                days_back=days_back,
                end_time=end_time,
            )
            return dict(result or {}) if isinstance(result, dict) else {}

        c = self._client
        if not c.logged_in:
            raise ZeekrException("Not logged in")

        headers = c.logged_in_headers.copy()
        headers["X-VIN"] = c._get_encrypted_vin(vin)
        now_ms = int(time.time() * 1000)
        actual_end_ms = end_time if end_time > 0 else now_ms
        start_ms = actual_end_ms - (days_back * 24 * 60 * 60 * 1000)
        body = {
            "currentPage": current_page,
            "endTime": actual_end_ms,
            "lastId": -1,
            "pageSize": page_size,
            "startTime": start_ms,
        }
        block = network.appSignedPost(
            c,
            f"{c.region_login_server}{const.JOURNEY_LOG_URL}",
            json.dumps(body, separators=(",", ":")),
            extra_headers=headers,
        )
        if not isinstance(block, dict):
            return {}
        if not block.get("success", False):
            code = str(block.get("code", ""))
            msg = str(block.get("msg", ""))
            if code == "079001" or "未被授权" in msg:
                raise JourneyLogUnauthorizedError(
                    f"Journey Log no autorizado (código 079001): {msg}"
                )
            if any(m in msg.lower() or m in code.lower() for m in _SESSION_ERROR_MARKERS):
                raise ZeekrException(f"Failed to get journey log (code={code}): {msg}")
            logger.debug("journey_log_request_unsuccessful", vin=vin, code=code, msg=msg)
            return {}
        data = block.get("data", {})
        return dict(data or {}) if isinstance(data, dict) else {}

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
        return await self._call_with_reauth(
            lambda: self._fetch_journey_log_sync(
                vin,
                page_size=page_size,
                current_page=current_page,
                days_back=days_back,
                end_time=end_time,
            )
        )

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
