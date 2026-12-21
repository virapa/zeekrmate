"""Geofence spatial matching and charging cost calculation."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from itertools import pairwise
from math import asin, cos, radians, sin, sqrt
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zeekrmate.db.models import Charge, ChargingProcess, GeoFence, Position, as_utc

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


def _resolve_tz(tz_name: str | None) -> ZoneInfo | Any:
    if tz_name:
        try:
            return ZoneInfo(tz_name)
        except ZoneInfoNotFoundError:
            pass
    try:
        return ZoneInfo("Europe/Madrid")
    except ZoneInfoNotFoundError:
        return UTC


def _parse_rule_days(days_str: str) -> set[str]:
    return {tok.strip().lower() for tok in days_str.split(",") if tok.strip()}


def _parse_rule_months(months_str: str | None) -> set[int]:
    if not months_str:
        return set(range(1, 13))
    out: set[int] = set()
    for tok in months_str.split(","):
        cleaned = tok.strip()
        if cleaned.isdigit():
            m = int(cleaned)
            if 1 <= m <= 12:
                out.add(m)
    return out or set(range(1, 13))


def _rate_for_local_instant(
    local_dt: datetime,
    parsed_rules: list[tuple[int, int, int, set[str], set[int], Decimal]],
    holiday_dates: set[date],
    fallback_rate: Decimal,
) -> Decimal:
    day_key = "holiday" if local_dt.date() in holiday_dates else str(local_dt.weekday())
    month = local_dt.month
    minute = local_dt.hour * 60 + local_dt.minute
    for _prio, start_min, end_min, days_set, months_set, rate in parsed_rules:
        if month in months_set and day_key in days_set and start_min <= minute < end_min:
            return rate
    return fallback_rate


def _interval_tou_cost(
    t0_utc: datetime,
    t1_utc: datetime,
    qty: Decimal,
    tz: Any,
    parsed_rules: list[tuple[int, int, int, set[str], set[int], Decimal]],
    holiday_dates: set[date],
    fallback_rate: Decimal,
) -> Decimal:
    total_s = (t1_utc - t0_utc).total_seconds()
    if total_s <= 0 or qty <= 0:
        return Decimal("0")

    boundaries_set = {1440}
    for _prio, s_min, e_min, _days, _months, _rate in parsed_rules:
        boundaries_set.add(s_min)
        boundaries_set.add(e_min)
    boundaries = sorted(boundaries_set)

    cost = Decimal("0")
    cur_utc = t0_utc
    while cur_utc < t1_utc:
        cur_local = cur_utc.astimezone(tz)
        cur_min = (
            cur_local.hour * 60
            + cur_local.minute
            + (cur_local.second / 60.0)
            + (cur_local.microsecond / 60_000_000.0)
        )
        next_min = next((b for b in boundaries if b > cur_min), 1440)
        if next_min >= 1440:
            next_local = datetime.combine(
                cur_local.date() + timedelta(days=1), time(0, 0), tzinfo=tz
            )
        else:
            next_local = datetime.combine(
                cur_local.date(), time(next_min // 60, next_min % 60), tzinfo=tz
            )
        cand_utc = next_local.astimezone(UTC)
        if cand_utc <= cur_utc:
            cand_utc = cur_utc + timedelta(minutes=1)
        seg_end_utc = min(t1_utc, cand_utc)

        mid_local = (cur_utc + (seg_end_utc - cur_utc) / 2).astimezone(tz)
        rate = _rate_for_local_instant(mid_local, parsed_rules, holiday_dates, fallback_rate)
        frac = Decimal(str((seg_end_utc - cur_utc).total_seconds() / total_s))
        cost += qty * frac * rate
        cur_utc = seg_end_utc
    return cost


def calculate_tou_charge_cost(
    geofence: GeoFence | None,
    charges: Sequence[Charge],
    start_date: datetime,
    end_date: datetime,
    energy_kwh: Decimal | None,
    duration_min: int | None,
    *,
    tz_name: str = "Europe/Madrid",
) -> Decimal | None:
    """Calculate charging cost using GeoFence TOU rules, holidays, and Charge samples."""
    if geofence is None:
        return None
    if geofence.tariff_mode != "tou" or not geofence.tariff_rules:
        return calculate_charge_cost(geofence, energy_kwh, duration_min)

    tz = _resolve_tz(geofence.timezone or tz_name)
    fallback_rate = geofence.cost_per_unit or Decimal("0")
    fee = geofence.session_fee or Decimal("0")
    holiday_dates = {h.holiday_date for h in geofence.holidays}
    parsed_rules = sorted(
        [
            (
                r.priority,
                r.start_minute,
                r.end_minute,
                _parse_rule_days(r.days_of_week),
                _parse_rule_months(getattr(r, "months", None)),
                r.cost_per_unit,
            )
            for r in geofence.tariff_rules
        ],
        key=lambda item: (item[0], item[1]),
    )

    start_utc = as_utc(start_date)
    end_utc = as_utc(end_date)

    if geofence.billing_type == "per_minute":
        total_min = Decimal(
            duration_min
            if duration_min is not None
            else max(0, round((end_utc - start_utc).total_seconds() / 60.0))
        )
        total = _interval_tou_cost(
            start_utc, end_utc, total_min, tz, parsed_rules, holiday_dates, fallback_rate
        )
        return (total + fee).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    target_kwh = energy_kwh or Decimal("0")
    intervals: list[tuple[datetime, datetime, Decimal]] = []
    if len(charges) >= 2:
        ordered = sorted(charges, key=lambda c: (as_utc(c.date), c.id or 0))
        for prev_c, curr_c in pairwise(ordered):
            t0 = as_utc(prev_c.date)
            t1 = as_utc(curr_c.date)
            if t1 <= t0:
                continue
            de = curr_c.charge_energy_added - prev_c.charge_energy_added
            if de > 0:
                intervals.append((t0, t1, de))

    sum_de = sum((de for _, _, de in intervals), Decimal("0"))
    if sum_de > 0:
        scale = (target_kwh / sum_de) if target_kwh > 0 else Decimal("1")
        total = sum(
            (
                _interval_tou_cost(
                    t0, t1, de * scale, tz, parsed_rules, holiday_dates, fallback_rate
                )
                for t0, t1, de in intervals
            ),
            Decimal("0"),
        )
    else:
        total = _interval_tou_cost(
            start_utc, end_utc, target_kwh, tz, parsed_rules, holiday_dates, fallback_rate
        )

    return (total + fee).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


async def recalculate_geofence_costs(
    session: AsyncSession,
    geofence: GeoFence,
    *,
    overwrite_manual: bool = False,
    tz_name: str = "Europe/Madrid",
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
        if geofence.tariff_mode == "tou" and cp.end_date is not None:
            charges = (
                (
                    await session.execute(
                        select(Charge)
                        .where(Charge.charging_process_id == cp.id)
                        .order_by(Charge.date.asc(), Charge.id.asc())
                    )
                )
                .scalars()
                .all()
            )
            cp.cost = calculate_tou_charge_cost(
                geofence,
                charges,
                cp.start_date,
                cp.end_date,
                energy,
                cp.duration_min,
                tz_name=tz_name,
            )
        else:
            cp.cost = calculate_charge_cost(geofence, energy, cp.duration_min)
        cp.cost_manual = False
        updated += 1
    return updated
