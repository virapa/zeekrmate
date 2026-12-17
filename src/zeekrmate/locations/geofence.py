"""Geofence spatial matching and charging cost calculation."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from math import asin, cos, radians, sin, sqrt

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zeekrmate.db.models import ChargingProcess, GeoFence, Position

EARTH_RADIUS_M = 6_371_000.0


def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return great-circle distance in meters between two WGS84 coordinates."""
    d_lat = radians(lat2 - lat1)
    d_lon = radians(lon2 - lon1)
    a = sin(d_lat / 2.0) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(d_lon / 2.0) ** 2
    return 2.0 * EARTH_RADIUS_M * asin(min(1.0, sqrt(a)))


async def find_matching_geofence(
    session: AsyncSession,
    lat: float | None,
    lon: float | None,
) -> GeoFence | None:
    """Return the closest GeoFence containing (lat, lon) within its radius."""
    if lat is None or lon is None:
        return None

    geofences = (await session.execute(select(GeoFence))).scalars().all()
    best: GeoFence | None = None
    best_dist = float("inf")
    for gf in geofences:
        dist = haversine_meters(lat, lon, float(gf.latitude), float(gf.longitude))
        if dist <= gf.radius and dist < best_dist:
            best = gf
            best_dist = dist
    return best


def calculate_charge_cost(
    geofence: GeoFence | None,
    energy_kwh: Decimal | None,
    duration_min: int | None,
) -> Decimal | None:
    """Calculate total charging session cost from geofence tariff."""
    if geofence is None:
        return None
    if geofence.cost_per_unit is None and geofence.session_fee is None:
        return None

    unit_cost = geofence.cost_per_unit or Decimal("0")
    fee = geofence.session_fee or Decimal("0")

    if geofence.billing_type == "per_minute":
        qty = Decimal(duration_min or 0)
    else:
        qty = energy_kwh or Decimal("0")

    total = (qty * unit_cost) + fee
    return total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


async def recalculate_geofence_costs(
    session: AsyncSession,
    geofence: GeoFence,
    *,
    overwrite_manual: bool = False,
) -> int:
    """Link matching ChargingProcess rows to geofence and recalculate their costs."""
    center_lat = float(geofence.latitude)
    center_lon = float(geofence.longitude)
    lat_margin = ((geofence.radius * 1.25) / 110_000.0) + 0.0005
    cos_lat = max(0.01, abs(cos(radians(center_lat))))
    lon_margin = ((geofence.radius * 1.25) / (110_000.0 * cos_lat)) + 0.0005

    min_lat = Decimal(f"{max(-90.0, center_lat - lat_margin):.6f}")
    max_lat = Decimal(f"{min(90.0, center_lat + lat_margin):.6f}")

    stmt = (
        select(ChargingProcess, Position)
        .join(Position, ChargingProcess.position_id == Position.id)
        .where(Position.latitude.between(min_lat, max_lat))
    )
    if (center_lon - lon_margin) >= -180.0 and (center_lon + lon_margin) <= 180.0:
        min_lon = Decimal(f"{center_lon - lon_margin:.6f}")
        max_lon = Decimal(f"{center_lon + lon_margin:.6f}")
        stmt = stmt.where(Position.longitude.between(min_lon, max_lon))

    rows = (await session.execute(stmt)).all()
    updated = 0
    for cp, pos in rows:
        dist = haversine_meters(
            float(pos.latitude),
            float(pos.longitude),
            float(geofence.latitude),
            float(geofence.longitude),
        )
        if dist > geofence.radius:
            continue
        cp.geofence_id = geofence.id
        if cp.cost_manual and not overwrite_manual:
            continue
        energy = cp.charge_energy_used or cp.charge_energy_added
        cp.cost = calculate_charge_cost(geofence, energy, cp.duration_min)
        cp.cost_manual = False
        updated += 1
    return updated
