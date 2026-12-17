"""Rate-limited OpenStreetMap Nominatim reverse geocoder with DB spatial cache."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zeekrmate import __version__
from zeekrmate.db.models import Address
from zeekrmate.locations.geofence import haversine_meters

logger = structlog.get_logger(__name__)


class NominatimGeocoder:
    """Reverse geocodes coordinates via Nominatim with 1 req/s rate limit and DB cache."""

    def __init__(
        self,
        *,
        base_url: str = "https://nominatim.openstreetmap.org",
        cache_radius_m: float = 30.0,
        min_interval_s: float = 1.05,
        client: httpx.AsyncClient | None = None,
        accept_language: str | None = None,
        language_provider: Callable[[], str | None] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.cache_radius_m = cache_radius_m
        self.min_interval_s = min_interval_s
        self._external_client = client
        self._owned_client: httpx.AsyncClient | None = None
        self.accept_language = accept_language
        self.language_provider = language_provider
        self._lock = asyncio.Lock()
        self._last_request_monotonic = 0.0

    def _resolve_accept_language(self, accept_language: str | None = None) -> str | None:
        candidate = accept_language
        if not candidate and self.language_provider is not None:
            candidate = self.language_provider()
        if not candidate:
            candidate = self.accept_language
        if isinstance(candidate, str):
            cleaned = candidate.strip()
            return cleaned or None
        return None

    def _get_client(self) -> httpx.AsyncClient:
        if self._external_client is not None:
            return self._external_client
        if self._owned_client is None or self._owned_client.is_closed:
            self._owned_client = httpx.AsyncClient(timeout=10.0)
        return self._owned_client

    async def aclose(self) -> None:
        """Close the internally managed httpx.AsyncClient if one was created."""
        if self._owned_client is not None and not self._owned_client.is_closed:
            await self._owned_client.aclose()
        self._owned_client = None

    async def _find_cached(self, session: AsyncSession, lat: float, lon: float) -> Address | None:
        lat_delta = 0.001
        lon_delta = 0.0015
        stmt = select(Address).where(
            Address.latitude.between(Decimal(str(lat - lat_delta)), Decimal(str(lat + lat_delta))),
            Address.longitude.between(Decimal(str(lon - lon_delta)), Decimal(str(lon + lon_delta))),
        )
        candidates = (await session.execute(stmt)).scalars().all()
        for addr in candidates:
            if (
                haversine_meters(lat, lon, float(addr.latitude), float(addr.longitude))
                <= self.cache_radius_m
            ):
                return addr
        return None

    async def reverse(
        self,
        session: AsyncSession,
        lat: float | None,
        lon: float | None,
        accept_language: str | None = None,
    ) -> Address | None:
        """Resolve an Address for (lat, lon) using cache first, then Nominatim."""
        if lat is None or lon is None:
            return None

        cached = await self._find_cached(session, lat, lon)
        if cached is not None:
            return cached

        payload = await self._query_nominatim(lat, lon, accept_language=accept_language)
        if not payload:
            return None

        osm_id = payload.get("osm_id")
        osm_type = payload.get("osm_type")
        if osm_id is not None and osm_type:
            existing = (
                await session.execute(
                    select(Address).where(Address.osm_id == osm_id, Address.osm_type == osm_type)
                )
            ).scalar_one_or_none()
            if existing is not None:
                return existing

        addr_parts = payload.get("address") or {}
        city = (
            addr_parts.get("city")
            or addr_parts.get("town")
            or addr_parts.get("village")
            or addr_parts.get("municipality")
        )
        address = Address(
            display_name=str(payload.get("display_name") or f"{lat:.5f}, {lon:.5f}"),
            osm_id=int(osm_id) if osm_id is not None else None,
            osm_type=str(osm_type) if osm_type else None,
            latitude=Decimal(f"{lat:.6f}"),
            longitude=Decimal(f"{lon:.6f}"),
            name=addr_parts.get("amenity") or addr_parts.get("building") or addr_parts.get("shop"),
            house_number=addr_parts.get("house_number"),
            road=addr_parts.get("road"),
            neighbourhood=addr_parts.get("neighbourhood") or addr_parts.get("suburb"),
            city=city,
            county=addr_parts.get("county"),
            postcode=addr_parts.get("postcode"),
            state=addr_parts.get("state"),
            state_district=addr_parts.get("state_district"),
            country=addr_parts.get("country"),
            raw=payload,
        )
        session.add(address)
        await session.flush()
        return address

    async def _query_nominatim(
        self,
        lat: float,
        lon: float,
        accept_language: str | None = None,
    ) -> dict[str, Any] | None:
        async with self._lock:
            elapsed = time.monotonic() - self._last_request_monotonic
            if elapsed < self.min_interval_s:
                await asyncio.sleep(self.min_interval_s - elapsed)

            headers = {"User-Agent": f"ZeekrMate/{__version__} (self-hosted EV logger)"}
            resolved_lang = self._resolve_accept_language(accept_language)
            if resolved_lang is not None:
                headers["Accept-Language"] = resolved_lang
            params = {"format": "jsonv2", "lat": f"{lat:.6f}", "lon": f"{lon:.6f}"}
            url = f"{self.base_url}/reverse"

            try:
                client = self._get_client()
                resp = await client.get(url, params=params, headers=headers, timeout=10.0)
                self._last_request_monotonic = time.monotonic()
                if resp.status_code != 200:
                    logger.warning("nominatim_non_200", status=resp.status_code)
                    return None
                data = resp.json()
                return data if isinstance(data, dict) else None
            except httpx.HTTPError as exc:
                self._last_request_monotonic = time.monotonic()
                logger.warning("nominatim_http_error", err=str(exc))
                return None
