"""TeslaMateApi v1 compatible serializers and query helpers for ZeekrMate."""

from __future__ import annotations

import math
from datetime import UTC, datetime, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from zeekrmate.config import AppConfig
from zeekrmate.db.models import (
    Address,
    Car,
    CarSettings,
    Charge,
    ChargingProcess,
    Drive,
    GeoFence,
    GlobalSettings,
    Position,
    State,
    as_utc,
)
from zeekrmate.engine.worker import PollingOrchestrator

_KM_TO_MI = 0.62137119223733
_BAR_TO_PSI = 14.503773773


def _zone(tz_name: str) -> tzinfo:
    if not tz_name or tz_name.upper() == "UTC":
        return UTC
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        return UTC


def format_timestamp(dt: datetime | None, tz_name: str = "UTC") -> str:
    """Format a datetime as RFC3339 in the configured user timezone."""
    if dt is None:
        return ""
    return as_utc(dt).astimezone(_zone(tz_name)).isoformat(timespec="seconds")


def parse_date_param(raw: str | None, tz_name: str = "UTC") -> datetime | None:
    """Parse RFC3339 or ISO-8601 query timestamp into a UTC datetime."""
    if raw is None or not raw.strip():
        return None
    text = raw.strip()
    if len(text) > 64:
        raise ValueError("Invalid date format.")
    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError("Invalid date format.") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_zone(tz_name))
    return parsed.astimezone(UTC)


def format_duration_str(minutes: int | None) -> str:
    """Format duration in minutes as HH:MM matching TeslaMateApi."""
    total = max(0, int(minutes or 0))
    hours, mins = divmod(total, 60)
    return f"{hours:02d}:{mins:02d}"


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(num) or math.isinf(num)) else num


def _to_int(val: Any) -> int | None:
    num = _to_float(val)
    return round(num) if num is not None else None


def _to_bool(val: Any) -> bool | None:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(int(val))
    if isinstance(val, str):
        norm = val.strip().lower()
        if norm in {"1", "true", "on", "yes", "open"}:
            return True
        if norm in {"0", "false", "off", "no", "closed"}:
            return False
    return None


def _convert_distance(km: float | None, unit_of_length: str) -> float | None:
    if km is None:
        return None
    return km * _KM_TO_MI if unit_of_length == "mi" else km


def _convert_distance_req(km: float | None, unit_of_length: str) -> float:
    return float(_convert_distance(km or 0.0, unit_of_length) or 0.0)


def _convert_temp(celsius: float | None, unit_of_temperature: str) -> float | None:
    if celsius is None:
        return None
    return (celsius * 9.0 / 5.0) + 32.0 if unit_of_temperature == "F" else celsius


def _convert_temp_req(celsius: float | None, unit_of_temperature: str) -> float:
    return float(_convert_temp(celsius or 0.0, unit_of_temperature) or 0.0)


def _convert_pressure(bar: float | None, unit_of_pressure: str) -> float:
    val = bar or 0.0
    return val * _BAR_TO_PSI if unit_of_pressure == "psi" else val


def _format_address(geofence: GeoFence | None, address: Address | None) -> str:
    if geofence is not None and geofence.name:
        return geofence.name
    if address is None:
        return ""
    if address.name:
        street = address.name
    else:
        parts = [p for p in (address.road, address.house_number) if p]
        street = " ".join(parts)
    if street and address.city:
        return f"{street}, {address.city}"
    return address.display_name or street or address.city or ""


def _car_header(car: Car) -> dict[str, Any]:
    return {
        "car_id": car.id,
        "car_name": car.name or "",
    }


def _units_pair(gsettings: GlobalSettings) -> dict[str, str]:
    return {
        "unit_of_length": gsettings.unit_of_length,
        "unit_of_temperature": gsettings.unit_of_temperature,
    }


def serialize_global_settings(settings: GlobalSettings, cfg: AppConfig) -> dict[str, Any]:
    """Serialize GlobalSettings to TeslaMateApi /api/v1/globalsettings schema."""
    return {
        "data": {
            "settings": {
                "setting_id": settings.id,
                "account_info": {
                    "inserted_at": format_timestamp(settings.inserted_at, cfg.tz),
                    "updated_at": format_timestamp(settings.updated_at, cfg.tz),
                },
                "teslamate_units": _units_pair(settings),
                "teslamate_webgui": {
                    "preferred_range": settings.preferred_range,
                    "language": settings.language,
                },
                "teslamate_urls": {
                    "base_url": settings.base_url or cfg.base_url,
                    "grafana_url": settings.grafana_url or cfg.grafana_url,
                },
            }
        }
    }


async def serialize_cars(
    db: AsyncSession,
    cars: list[tuple[Car, CarSettings]],
    tz_name: str,
) -> dict[str, Any]:
    """Serialize car list or single car to TeslaMateApi /api/v1/cars schema."""
    car_ids = [car.id for car, _ in cars]
    drive_counts: dict[int, int] = {}
    charge_counts: dict[int, int] = {}
    if car_ids:
        drive_rows = (
            await db.execute(
                select(Drive.car_id, func.count(Drive.id))
                .where(Drive.car_id.in_(car_ids), Drive.end_date.is_not(None))
                .group_by(Drive.car_id)
            )
        ).all()
        drive_counts = {cid: int(cnt) for cid, cnt in drive_rows}

        charge_rows = (
            await db.execute(
                select(ChargingProcess.car_id, func.count(ChargingProcess.id))
                .where(
                    ChargingProcess.car_id.in_(car_ids),
                    ChargingProcess.end_date.is_not(None),
                )
                .group_by(ChargingProcess.car_id)
            )
        ).all()
        charge_counts = {cid: int(cnt) for cid, cnt in charge_rows}

    payload: list[dict[str, Any]] = []
    for car, settings in cars:
        payload.append(
            {
                "car_id": car.id,
                "name": car.name or "",
                "car_details": {
                    "eid": int(car.eid or car.id),
                    "vid": int(car.vid or car.id),
                    "vin": car.vin,
                    "model": car.model or "",
                    "trim_badging": car.trim_badging or "",
                    "efficiency": car.efficiency,
                },
                "car_exterior": {
                    "exterior_color": car.exterior_color or "",
                    "spoiler_type": "",
                    "wheel_type": "",
                },
                "car_settings": {
                    "suspend_min": settings.suspend_min,
                    "suspend_after_idle_min": settings.suspend_after_idle_min,
                    "req_not_unlocked": settings.req_not_unlocked,
                    "free_supercharging": False,
                    "use_streaming_api": False,
                },
                "teslamate_details": {
                    "inserted_at": format_timestamp(car.inserted_at, tz_name),
                    "updated_at": format_timestamp(car.updated_at, tz_name),
                },
                "teslamate_stats": {
                    "total_charges": charge_counts.get(car.id, 0),
                    "total_drives": drive_counts.get(car.id, 0),
                    "total_updates": 0,
                },
            }
        )
    return {"data": {"cars": payload}}


async def serialize_car_status(
    db: AsyncSession,
    car: Car,
    settings: CarSettings,
    gsettings: GlobalSettings,
    orchestrator: PollingOrchestrator,
    tz_name: str,
) -> dict[str, Any]:
    """Serialize live + persisted car telemetry to TeslaMateApi /status schema."""
    runtime = orchestrator.tracker.runtimes.get(car.id)
    snap = runtime.last_snapshot if runtime is not None else None
    csnap = runtime.last_charging_snapshot if runtime is not None else None

    latest_pos = (
        await db.execute(
            select(Position)
            .where(Position.car_id == car.id)
            .order_by(Position.date.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    open_state = (
        await db.execute(
            select(State)
            .where(State.car_id == car.id, State.end_date.is_(None))
            .order_by(State.start_date.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    open_proc = (
        await db.execute(
            select(ChargingProcess)
            .where(ChargingProcess.car_id == car.id, ChargingProcess.end_date.is_(None))
            .order_by(ChargingProcess.start_date.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    latest_charge = None
    if open_proc is not None:
        latest_charge = (
            await db.execute(
                select(Charge)
                .where(Charge.charging_process_id == open_proc.id)
                .order_by(Charge.date.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    raw = snap.raw if snap is not None and isinstance(snap.raw, dict) else {}
    additional = raw.get("additionalVehicleStatus") or {}
    ev = additional.get("electricVehicleStatus") or {}
    safety = additional.get("drivingSafetyStatus") or {}

    if orchestrator.is_paused(car.id):
        state = "suspended"
    elif runtime is not None and runtime.current_state:
        state = runtime.current_state
    elif open_state is not None:
        state = open_state.state
    else:
        state = "offline"

    state_since = (
        runtime.state_since
        if runtime is not None and runtime.state_since is not None
        else (
            open_state.start_date
            if open_state is not None
            else (latest_pos.date if latest_pos is not None else car.updated_at)
        )
    )

    lat = (
        snap.latitude
        if snap is not None and snap.latitude is not None
        else (_to_float(latest_pos.latitude) if latest_pos else 0.0)
    ) or 0.0
    lon = (
        snap.longitude
        if snap is not None and snap.longitude is not None
        else (_to_float(latest_pos.longitude) if latest_pos else 0.0)
    ) or 0.0

    odometer_km = (
        snap.odometer_km
        if snap is not None and snap.odometer_km is not None
        else (_to_float(latest_pos.odometer) if latest_pos else 0.0)
    ) or 0.0

    battery_level = (
        snap.battery_level
        if snap is not None and snap.battery_level is not None
        else (
            latest_pos.battery_level if latest_pos and latest_pos.battery_level is not None else 0
        )
    )
    usable_level = (
        latest_pos.usable_battery_level
        if latest_pos is not None and latest_pos.usable_battery_level is not None
        else battery_level
    )

    rated_km = (
        _to_float(latest_pos.rated_battery_range_km)
        if latest_pos is not None and latest_pos.rated_battery_range_km is not None
        else (snap.range_km if snap is not None and snap.range_km is not None else 0.0)
    ) or 0.0
    ideal_km = (
        _to_float(latest_pos.ideal_battery_range_km)
        if latest_pos is not None and latest_pos.ideal_battery_range_km is not None
        else rated_km
    ) or 0.0
    est_km = (
        _to_float(latest_pos.est_battery_range_km)
        if latest_pos is not None and latest_pos.est_battery_range_km is not None
        else (snap.range_km if snap is not None and snap.range_km is not None else rated_km)
    ) or 0.0

    inside_c = (
        snap.interior_temp_c
        if snap is not None and snap.interior_temp_c is not None
        else (_to_float(latest_pos.inside_temp) if latest_pos else 0.0)
    ) or 0.0
    outside_c = (
        snap.outside_temp_c
        if snap is not None and snap.outside_temp_c is not None
        else (_to_float(latest_pos.outside_temp) if latest_pos else 0.0)
    ) or 0.0
    is_climate_on = bool(
        snap.is_climate_on
        if snap is not None and snap.is_climate_on is not None
        else (latest_pos.is_climate_on if latest_pos else False)
    )

    tpms_bar = {
        "fl": (
            snap.tpms_bar.get("fl")
            if snap is not None and snap.tpms_bar.get("fl") is not None
            else (_to_float(latest_pos.tpms_pressure_fl) if latest_pos else 0.0)
        ),
        "fr": (
            snap.tpms_bar.get("fr")
            if snap is not None and snap.tpms_bar.get("fr") is not None
            else (_to_float(latest_pos.tpms_pressure_fr) if latest_pos else 0.0)
        ),
        "rl": (
            snap.tpms_bar.get("rl")
            if snap is not None and snap.tpms_bar.get("rl") is not None
            else (_to_float(latest_pos.tpms_pressure_rl) if latest_pos else 0.0)
        ),
        "rr": (
            snap.tpms_bar.get("rr")
            if snap is not None and snap.tpms_bar.get("rr") is not None
            else (_to_float(latest_pos.tpms_pressure_rr) if latest_pos else 0.0)
        ),
    }

    is_charging = bool((snap and snap.is_charging) or state == "charging")
    plugged_in = bool(
        (snap.plugged_in if snap is not None and snap.plugged_in is not None else False)
        or is_charging
        or open_proc is not None
    )
    charge_energy_added = (
        float(runtime.charge_energy_kwh)
        if runtime is not None and runtime.active_charging_id is not None
        else (
            _to_float(open_proc.charge_energy_added)
            if open_proc is not None and open_proc.charge_energy_added is not None
            else 0.0
        )
    ) or 0.0

    charger_power = (
        csnap.charge_power_kw
        if csnap is not None
        else (latest_charge.charger_power if latest_charge is not None else 0.0)
    )
    charger_voltage = (
        _to_int(
            csnap.charge_voltage_v
            if csnap is not None and csnap.charge_voltage_v is not None
            else (latest_charge.charger_voltage if latest_charge is not None else 0)
        )
        or 0
    )
    charger_current = (
        csnap.charge_current_a
        if csnap is not None and csnap.charge_current_a is not None
        else (latest_charge.charger_actual_current if latest_charge is not None else 0.0)
    ) or 0.0
    charger_phases = (
        csnap.charger_phases
        if csnap is not None and csnap.charger_phases is not None
        else (latest_charge.charger_phases if latest_charge is not None else 0)
    ) or 0
    ttf_hours = (
        round(snap.time_to_full_min / 60.0, 2)
        if snap is not None and snap.time_to_full_min is not None
        else 0.0
    )

    doors = snap.doors_open if snap is not None else {}
    rhd = settings.drive_side.lower() == "rhd"
    df_open = bool(doors.get("passenger" if rhd else "driver", False))
    pf_open = bool(doors.get("driver" if rhd else "passenger", False))
    dr_open = bool(doors.get("passenger_rear" if rhd else "driver_rear", False))
    pr_open = bool(doors.get("driver_rear" if rhd else "passenger_rear", False))

    locked = _to_bool(
        safety.get("centralLockingStatus")
        if safety.get("centralLockingStatus") is not None
        else safety.get("doorLockStatus")
    )
    if locked is None:
        locked = state in {"asleep", "suspended", "offline"}

    windows_open = any(
        bool(_to_bool(safety.get(k)))
        for k in (
            "windowOpenStatusDriver",
            "windowOpenStatusPassenger",
            "windowOpenStatusDriverRear",
            "windowOpenStatusPassengerRear",
        )
    )
    frunk_open = bool(_to_bool(safety.get("engineHoodOpenStatus")) or False)
    sentry_mode = bool(_to_bool(safety.get("sentryModeStatus")) or False)
    charge_limit_soc = _to_int(ev.get("targetSoc")) or 100

    speed_kmh = float(latest_pos.speed if latest_pos and latest_pos.speed is not None else 0)
    power_kw = int(latest_pos.power if latest_pos and latest_pos.power is not None else 0)
    elevation = int(latest_pos.elevation if latest_pos and latest_pos.elevation is not None else 0)

    shift_state = "D" if state == "driving" else "P"
    charging_state = "Charging" if is_charging else ("Stopped" if plugged_in else "Disconnected")
    geofence_name = (runtime.last_geofence_name if runtime is not None else None) or ""

    ulen = gsettings.unit_of_length
    utemp = gsettings.unit_of_temperature
    upres = gsettings.unit_of_pressure

    return {
        "data": {
            "car": _car_header(car),
            "status": {
                "display_name": car.name or car.model or "Zeekr",
                "state": state,
                "state_since": format_timestamp(state_since, tz_name),
                "odometer": _convert_distance_req(odometer_km, ulen),
                "car_status": {
                    "healthy": state != "offline",
                    "locked": locked,
                    "sentry_mode": sentry_mode,
                    "windows_open": windows_open,
                    "doors_open": any((df_open, pf_open, dr_open, pr_open)),
                    "driver_front_door_open": df_open,
                    "driver_rear_door_open": dr_open,
                    "passenger_front_door_open": pf_open,
                    "passenger_rear_door_open": pr_open,
                    "trunk_open": bool(snap.trunk_open) if snap is not None else False,
                    "frunk_open": frunk_open,
                    "is_user_present": state == "driving",
                    "center_display_state": 2 if state == "driving" else 0,
                },
                "car_details": {
                    "model": car.model or "",
                    "trim_badging": car.trim_badging or "",
                },
                "car_exterior": {
                    "exterior_color": car.exterior_color or "",
                    "spoiler_type": "",
                    "wheel_type": "",
                },
                "car_geodata": {
                    "geofence": geofence_name,
                    "location": {"latitude": lat, "longitude": lon},
                    "latitude": lat,
                    "longitude": lon,
                },
                "car_versions": {
                    "version": "",
                    "update_available": False,
                    "update_version": "",
                },
                "driving_details": {
                    "active_route": {
                        "destination": "",
                        "energy_at_arrival": 0,
                        "distance_to_arrival": 0.0,
                        "minutes_to_arrival": 0.0,
                        "traffic_minutes_delay": 0.0,
                        "location": {"latitude": 0.0, "longitude": 0.0},
                    },
                    "active_route_destination": "",
                    "active_route_latitude": 0.0,
                    "active_route_longitude": 0.0,
                    "shift_state": shift_state,
                    "power": power_kw,
                    "speed": round(_convert_distance_req(speed_kmh, ulen)),
                    "heading": 0,
                    "elevation": elevation,
                },
                "climate_details": {
                    "is_climate_on": is_climate_on,
                    "inside_temp": _convert_temp_req(inside_c, utemp),
                    "outside_temp": _convert_temp_req(outside_c, utemp),
                    "is_preconditioning": bool(is_climate_on and state != "driving"),
                    "climate_keeper_mode": "off",
                },
                "battery_details": {
                    "est_battery_range": _convert_distance_req(est_km, ulen),
                    "rated_battery_range": _convert_distance_req(rated_km, ulen),
                    "ideal_battery_range": _convert_distance_req(ideal_km, ulen),
                    "battery_level": battery_level,
                    "usable_battery_level": usable_level,
                },
                "charging_details": {
                    "plugged_in": plugged_in,
                    "charging_state": charging_state,
                    "charge_energy_added": round(charge_energy_added, 3),
                    "charge_limit_soc": charge_limit_soc,
                    "charge_port_door_open": plugged_in,
                    "charger_actual_current": charger_current,
                    "charger_phases": charger_phases,
                    "charger_power": charger_power,
                    "charger_voltage": charger_voltage,
                    "charge_current_request": round(charger_current),
                    "charge_current_request_max": round(charger_current),
                    "scheduled_charging_start_time": "",
                    "time_to_full_charge": ttf_hours,
                },
                "tpms_details": {
                    "tpms_pressure_fl": round(_convert_pressure(tpms_bar["fl"], upres), 2),
                    "tpms_pressure_fr": round(_convert_pressure(tpms_bar["fr"], upres), 2),
                    "tpms_pressure_rl": round(_convert_pressure(tpms_bar["rl"], upres), 2),
                    "tpms_pressure_rr": round(_convert_pressure(tpms_bar["rr"], upres), 2),
                    "tpms_soft_warning_fl": False,
                    "tpms_soft_warning_fr": False,
                    "tpms_soft_warning_rl": False,
                    "tpms_soft_warning_rr": False,
                },
            },
            "units": {
                "unit_of_length": ulen,
                "unit_of_pressure": upres,
                "unit_of_temperature": utemp,
            },
        }
    }


async def serialize_battery_health(
    db: AsyncSession,
    car: Car,
    settings: CarSettings,
    gsettings: GlobalSettings,
) -> dict[str, Any]:
    """Compute TeslaMateApi-compatible /battery-health metrics."""
    rated_efficiency = float((car.efficiency or 0.153) * 100.0)
    usable_new = _to_float(settings.usable_kwh_new) or 0.0

    charges = (
        (
            await db.execute(
                select(Charge)
                .join(ChargingProcess, Charge.charging_process_id == ChargingProcess.id)
                .where(
                    ChargingProcess.car_id == car.id,
                    ChargingProcess.end_date.is_not(None),
                    Charge.usable_battery_level.is_not(None),
                    Charge.usable_battery_level > 0,
                )
                .order_by(Charge.date.desc())
                .limit(200)
            )
        )
        .scalars()
        .all()
    )

    rated_full_samples: list[float] = []
    ideal_full_samples: list[float] = []
    cap_samples: list[float] = []
    for ch in charges:
        lvl = ch.usable_battery_level or ch.battery_level or 0
        if lvl <= 0:
            continue
        r_km = _to_float(ch.rated_battery_range_km)
        i_km = _to_float(ch.ideal_battery_range_km)
        if r_km and r_km > 0:
            rated_full_samples.append((r_km / lvl) * 100.0)
            if rated_efficiency > 0:
                cap_samples.append((r_km * rated_efficiency) / lvl)
        if i_km and i_km > 0:
            ideal_full_samples.append((i_km / lvl) * 100.0)

    latest_pos = (
        await db.execute(
            select(Position)
            .where(Position.car_id == car.id)
            .order_by(Position.date.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    if not rated_full_samples and latest_pos is not None:
        lvl = latest_pos.usable_battery_level or latest_pos.battery_level or 0
        r_km = _to_float(latest_pos.rated_battery_range_km)
        i_km = _to_float(latest_pos.ideal_battery_range_km)
        if lvl > 0 and r_km and r_km > 0:
            rated_full_samples.append((r_km / lvl) * 100.0)
            if rated_efficiency > 0:
                cap_samples.append((r_km * rated_efficiency) / lvl)
        if lvl > 0 and i_km and i_km > 0:
            ideal_full_samples.append((i_km / lvl) * 100.0)

    max_cap = max(cap_samples) if cap_samples else usable_new
    current_cap = (sum(cap_samples[:25]) / len(cap_samples[:25])) if cap_samples else usable_new
    max_cap = max(max_cap, current_cap, usable_new)

    prefer_ideal = gsettings.preferred_range == "ideal"
    samples = ideal_full_samples if (prefer_ideal and ideal_full_samples) else rated_full_samples
    if samples:
        max_range_km = max(samples)
        current_range_km = samples[0]
    elif rated_efficiency > 0 and usable_new > 0:
        max_range_km = (usable_new / rated_efficiency) * 100.0
        current_range_km = max_range_km
    else:
        max_range_km = 0.0
        current_range_km = 0.0

    health_pct = (current_cap / max_cap) * 100.0 if max_cap > 0 else 100.0
    ulen = gsettings.unit_of_length

    return {
        "data": {
            "car": _car_header(car),
            "battery_health": {
                "max_range": round(_convert_distance_req(max_range_km, ulen), 2),
                "current_range": round(_convert_distance_req(current_range_km, ulen), 2),
                "max_capacity": round(max_cap, 2),
                "current_capacity": round(current_cap, 2),
                "rated_efficiency": round(rated_efficiency, 2),
                "battery_health_percentage": round(min(100.0, health_pct), 2),
            },
            "units": _units_pair(gsettings),
        }
    }


def _estimate_drive_energy(
    drive: Drive,
    car: Car,
    settings: CarSettings,
    start_soc: int | None,
    end_soc: int | None,
) -> tuple[float | None, float | None]:
    """Return (energy_consumed_net_kwh, consumption_net_wh_per_km)."""
    distance_km = drive.distance or 0.0
    if drive.consumption_kwh_per_100km is not None:
        kwh_100 = max(0.0, float(drive.consumption_kwh_per_100km))
        energy_kwh = (kwh_100 / 100.0) * distance_km if distance_km > 0 else None
        return (
            round(energy_kwh, 3) if energy_kwh is not None else None,
            round(kwh_100 * 10.0, 2),
        )

    usable_kwh = _to_float(settings.usable_kwh_new) or 0.0
    if (
        start_soc is not None
        and end_soc is not None
        and start_soc >= end_soc
        and distance_km > 0
        and usable_kwh > 0
    ):
        energy_kwh = ((start_soc - end_soc) / 100.0) * usable_kwh
        return round(energy_kwh, 3), round((energy_kwh * 1000.0) / distance_km, 2)

    s_rated = _to_float(drive.start_rated_range_km)
    e_rated = _to_float(drive.end_rated_range_km)
    eff = car.efficiency
    if s_rated is not None and e_rated is not None and s_rated > e_rated and eff and eff > 0:
        energy_kwh = (s_rated - e_rated) * eff
        wh_km = (energy_kwh * 1000.0) / distance_km if distance_km > 0 else None
        return round(energy_kwh, 3), (round(wh_km, 2) if wh_km is not None else None)

    return None, None


async def _load_drive_refs(
    db: AsyncSession,
    drives: list[Drive],
) -> tuple[
    dict[int, Position],
    dict[int, Address],
    dict[int, GeoFence],
    dict[int, tuple[Position | None, Position | None]],
]:
    pos_ids = {
        pid for d in drives for pid in (d.start_position_id, d.end_position_id) if pid is not None
    }
    addr_ids = {
        aid for d in drives for aid in (d.start_address_id, d.end_address_id) if aid is not None
    }
    gf_ids = {
        gid for d in drives for gid in (d.start_geofence_id, d.end_geofence_id) if gid is not None
    }

    pos_map: dict[int, Position] = {}
    if pos_ids:
        rows = (await db.execute(select(Position).where(Position.id.in_(pos_ids)))).scalars().all()
        pos_map = {p.id: p for p in rows}

    addr_map: dict[int, Address] = {}
    if addr_ids:
        rows = (await db.execute(select(Address).where(Address.id.in_(addr_ids)))).scalars().all()
        addr_map = {a.id: a for a in rows}

    gf_map: dict[int, GeoFence] = {}
    if gf_ids:
        rows = (await db.execute(select(GeoFence).where(GeoFence.id.in_(gf_ids)))).scalars().all()
        gf_map = {g.id: g for g in rows}

    # For drives without start_position_id/end_position_id, look up edge positions by drive_id
    missing_drive_ids = [
        d.id for d in drives if d.start_position_id is None or d.end_position_id is None
    ]
    edge_map: dict[int, tuple[Position | None, Position | None]] = {}
    if missing_drive_ids:
        edge_rows = (
            (
                await db.execute(
                    select(Position)
                    .where(Position.drive_id.in_(missing_drive_ids))
                    .order_by(Position.drive_id.asc(), Position.date.asc())
                )
            )
            .scalars()
            .all()
        )
        for pos in edge_rows:
            if pos.drive_id is None:
                continue
            first, _last = edge_map.get(pos.drive_id, (pos, pos))
            edge_map[pos.drive_id] = (first, pos)

    return pos_map, addr_map, gf_map, edge_map


def _serialize_drive_item(
    drive: Drive,
    car: Car,
    settings: CarSettings,
    gsettings: GlobalSettings,
    tz_name: str,
    pos_map: dict[int, Position],
    addr_map: dict[int, Address],
    gf_map: dict[int, GeoFence],
    edge_map: dict[int, tuple[Position | None, Position | None]],
) -> dict[str, Any]:
    ulen = gsettings.unit_of_length
    utemp = gsettings.unit_of_temperature

    fallback_start, fallback_end = edge_map.get(drive.id, (None, None))
    start_pos = (
        pos_map.get(drive.start_position_id) if drive.start_position_id else None
    ) or fallback_start
    end_pos = (
        pos_map.get(drive.end_position_id) if drive.end_position_id else None
    ) or fallback_end

    start_soc = start_pos.battery_level if start_pos else None
    end_soc = end_pos.battery_level if end_pos else None
    start_usable = (
        (start_pos.usable_battery_level if start_pos else None) or start_soc if start_pos else None
    )
    end_usable = (end_pos.usable_battery_level if end_pos else None) or end_soc if end_pos else None

    reduced = bool(
        (start_soc is not None and start_usable is not None and start_soc != start_usable)
        or (end_soc is not None and end_usable is not None and end_soc != end_usable)
    )

    energy_kwh, consumption_wh_km = _estimate_drive_energy(
        drive, car, settings, start_usable or start_soc, end_usable or end_soc
    )
    if consumption_wh_km is not None and ulen == "mi":
        consumption_wh_km = round(consumption_wh_km * _KM_TO_MI, 2)

    distance_km = drive.distance or 0.0
    duration_min = drive.duration_min or 0
    speed_avg_kmh = (
        drive.avg_speed_kmh
        if drive.avg_speed_kmh is not None
        else ((distance_km / duration_min) * 60.0 if duration_min > 0 else 0.0)
    )

    s_ideal = _to_float(drive.start_ideal_range_km) or 0.0
    e_ideal = _to_float(drive.end_ideal_range_km) or 0.0
    s_rated = _to_float(drive.start_rated_range_km) or 0.0
    e_rated = _to_float(drive.end_rated_range_km) or 0.0

    start_addr = _format_address(
        gf_map.get(drive.start_geofence_id) if drive.start_geofence_id else None,
        addr_map.get(drive.start_address_id) if drive.start_address_id else None,
    )
    end_addr = _format_address(
        gf_map.get(drive.end_geofence_id) if drive.end_geofence_id else None,
        addr_map.get(drive.end_address_id) if drive.end_address_id else None,
    )

    outside_temp = _to_float(drive.outside_temp_avg)
    inside_temp = _to_float(drive.inside_temp_avg)

    return {
        "drive_id": drive.id,
        "start_date": format_timestamp(drive.start_date, tz_name),
        "end_date": format_timestamp(drive.end_date, tz_name),
        "start_address": start_addr,
        "end_address": end_addr,
        "odometer_details": {
            "odometer_start": round(_convert_distance_req(drive.start_km, ulen), 2),
            "odometer_end": round(_convert_distance_req(drive.end_km, ulen), 2),
            "odometer_distance": round(_convert_distance_req(distance_km, ulen), 2),
        },
        "duration_min": duration_min,
        "duration_str": format_duration_str(duration_min),
        "speed_max": round(_convert_distance_req(float(drive.speed_max or 0), ulen)),
        "speed_avg": round(_convert_distance_req(speed_avg_kmh, ulen), 2),
        "power_max": int(drive.power_max or 0),
        "power_min": int(drive.power_min or 0),
        "battery_details": {
            "start_usable_battery_level": start_usable,
            "start_battery_level": start_soc,
            "end_usable_battery_level": end_usable,
            "end_battery_level": end_soc,
            "reduced_range": reduced,
            "is_sufficiently_precise": bool(
                duration_min > 1 and distance_km > 1 and energy_kwh is not None
            ),
        },
        "range_ideal": {
            "start_range": round(_convert_distance_req(s_ideal, ulen), 2),
            "end_range": round(_convert_distance_req(e_ideal, ulen), 2),
            "range_diff": round(_convert_distance_req(max(0.0, s_ideal - e_ideal), ulen), 2),
        },
        "range_rated": {
            "start_range": round(_convert_distance_req(s_rated, ulen), 2),
            "end_range": round(_convert_distance_req(e_rated, ulen), 2),
            "range_diff": round(_convert_distance_req(max(0.0, s_rated - e_rated), ulen), 2),
        },
        "outside_temp_avg": (
            round(float(_convert_temp(outside_temp, utemp) or 0.0), 1)
            if outside_temp is not None
            else None
        ),
        "inside_temp_avg": (
            round(float(_convert_temp(inside_temp, utemp) or 0.0), 1)
            if inside_temp is not None
            else None
        ),
        "energy_consumed_net": energy_kwh,
        "consumption_net": consumption_wh_km,
    }


async def serialize_drives(
    db: AsyncSession,
    car: Car,
    settings: CarSettings,
    gsettings: GlobalSettings,
    tz_name: str,
    *,
    page: int = 1,
    show: int = 100,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    min_distance: float | None = None,
    max_distance: float | None = None,
    location: str | None = None,
) -> dict[str, Any]:
    """Serialize paginated drives list matching TeslaMateApi /drives."""
    stmt = select(Drive).where(Drive.car_id == car.id, Drive.end_date.is_not(None))
    if start_date is not None:
        stmt = stmt.where(Drive.start_date >= start_date)
    if end_date is not None:
        stmt = stmt.where(Drive.end_date <= end_date)
    if min_distance is not None and min_distance > 0:
        min_km = min_distance / _KM_TO_MI if gsettings.unit_of_length == "mi" else min_distance
        stmt = stmt.where(Drive.distance >= min_km)
    if max_distance is not None and max_distance > 0:
        max_km = max_distance / _KM_TO_MI if gsettings.unit_of_length == "mi" else max_distance
        stmt = stmt.where(Drive.distance <= max_km)
    if location:
        pattern = f"%{location.strip()}%"
        addr_match = select(Address.id).where(
            or_(
                Address.display_name.ilike(pattern),
                Address.city.ilike(pattern),
                Address.name.ilike(pattern),
            )
        )
        gf_match = select(GeoFence.id).where(GeoFence.name.ilike(pattern))
        stmt = stmt.where(
            or_(
                Drive.start_address_id.in_(addr_match),
                Drive.end_address_id.in_(addr_match),
                Drive.start_geofence_id.in_(gf_match),
                Drive.end_geofence_id.in_(gf_match),
            )
        )

    offset = (max(1, page) - 1) * show
    drives = (
        (await db.execute(stmt.order_by(Drive.start_date.desc()).limit(show).offset(offset)))
        .scalars()
        .all()
    )

    pos_map, addr_map, gf_map, edge_map = await _load_drive_refs(db, drives)
    serialized = [
        _serialize_drive_item(
            d, car, settings, gsettings, tz_name, pos_map, addr_map, gf_map, edge_map
        )
        for d in drives
    ]
    return {
        "data": {
            "car": _car_header(car),
            "drives": serialized,
            "units": _units_pair(gsettings),
        }
    }


async def serialize_drive_details(
    db: AsyncSession,
    car: Car,
    settings: CarSettings,
    drive: Drive,
    gsettings: GlobalSettings,
    tz_name: str,
) -> dict[str, Any]:
    """Serialize a single drive and its Position telemetry points."""
    pos_map, addr_map, gf_map, edge_map = await _load_drive_refs(db, [drive])
    drive_payload = _serialize_drive_item(
        drive, car, settings, gsettings, tz_name, pos_map, addr_map, gf_map, edge_map
    )

    positions = (
        (
            await db.execute(
                select(Position).where(Position.drive_id == drive.id).order_by(Position.date.asc())
            )
        )
        .scalars()
        .all()
    )
    ulen = gsettings.unit_of_length
    utemp = gsettings.unit_of_temperature

    details = []
    for pos in positions:
        inside_t = _to_float(pos.inside_temp)
        outside_t = _to_float(pos.outside_temp)
        est_r = _to_float(pos.est_battery_range_km)
        ideal_r = _to_float(pos.ideal_battery_range_km)
        rated_r = _to_float(pos.rated_battery_range_km)
        details.append(
            {
                "detail_id": pos.id,
                "date": format_timestamp(pos.date, tz_name),
                "latitude": _to_float(pos.latitude) or 0.0,
                "longitude": _to_float(pos.longitude) or 0.0,
                "speed": round(_convert_distance_req(float(pos.speed or 0), ulen)),
                "power": pos.power,
                "odometer": (
                    round(_convert_distance_req(pos.odometer, ulen), 2)
                    if pos.odometer is not None
                    else None
                ),
                "battery_level": pos.battery_level,
                "usable_battery_level": pos.usable_battery_level or pos.battery_level,
                "elevation": pos.elevation,
                "climate_info": {
                    "inside_temp": (
                        round(float(_convert_temp(inside_t, utemp) or 0.0), 1)
                        if inside_t is not None
                        else None
                    ),
                    "outside_temp": (
                        round(float(_convert_temp(outside_t, utemp) or 0.0), 1)
                        if outside_t is not None
                        else None
                    ),
                    "is_climate_on": pos.is_climate_on,
                    "fan_status": None,
                    "driver_temp_setting": None,
                    "passenger_temp_setting": None,
                    "is_rear_defroster_on": None,
                    "is_front_defroster_on": None,
                },
                "battery_info": {
                    "est_battery_range": (
                        round(_convert_distance_req(est_r, ulen), 2) if est_r is not None else None
                    ),
                    "ideal_battery_range": (
                        round(_convert_distance_req(ideal_r, ulen), 2)
                        if ideal_r is not None
                        else None
                    ),
                    "rated_battery_range": (
                        round(_convert_distance_req(rated_r, ulen), 2)
                        if rated_r is not None
                        else None
                    ),
                    "battery_heater": False,
                    "battery_heater_on": False,
                    "battery_heater_no_power": False,
                },
            }
        )

    drive_payload["drive_details"] = details
    return {
        "data": {
            "car": _car_header(car),
            "drive": drive_payload,
            "units": _units_pair(gsettings),
        }
    }


async def _load_charge_refs(
    db: AsyncSession,
    procs: list[ChargingProcess],
) -> tuple[dict[int, Position], dict[int, Address], dict[int, GeoFence]]:
    pos_ids = {p.position_id for p in procs if p.position_id is not None}
    addr_ids = {p.address_id for p in procs if p.address_id is not None}
    gf_ids = {p.geofence_id for p in procs if p.geofence_id is not None}

    pos_map: dict[int, Position] = {}
    if pos_ids:
        rows = (await db.execute(select(Position).where(Position.id.in_(pos_ids)))).scalars().all()
        pos_map = {p.id: p for p in rows}
    addr_map: dict[int, Address] = {}
    if addr_ids:
        rows = (await db.execute(select(Address).where(Address.id.in_(addr_ids)))).scalars().all()
        addr_map = {a.id: a for a in rows}
    gf_map: dict[int, GeoFence] = {}
    if gf_ids:
        rows = (await db.execute(select(GeoFence).where(GeoFence.id.in_(gf_ids)))).scalars().all()
        gf_map = {g.id: g for g in rows}

    return pos_map, addr_map, gf_map


def _serialize_charge_summary(
    proc: ChargingProcess,
    gsettings: GlobalSettings,
    tz_name: str,
    pos_map: dict[int, Position],
    addr_map: dict[int, Address],
    gf_map: dict[int, GeoFence],
) -> dict[str, Any]:
    ulen = gsettings.unit_of_length
    utemp = gsettings.unit_of_temperature
    pos = pos_map.get(proc.position_id) if proc.position_id else None
    address_str = _format_address(
        gf_map.get(proc.geofence_id) if proc.geofence_id else None,
        addr_map.get(proc.address_id) if proc.address_id else None,
    )
    duration_min = proc.duration_min or 0
    s_ideal = _to_float(proc.start_ideal_range_km) or 0.0
    e_ideal = _to_float(proc.end_ideal_range_km) or 0.0
    s_rated = _to_float(proc.start_rated_range_km) or 0.0
    e_rated = _to_float(proc.end_rated_range_km) or 0.0
    outside_avg = _to_float(proc.outside_temp_avg) or 0.0

    return {
        "charge_id": proc.id,
        "start_date": format_timestamp(proc.start_date, tz_name),
        "end_date": format_timestamp(proc.end_date, tz_name),
        "address": address_str,
        "charge_energy_added": round(_to_float(proc.charge_energy_added) or 0.0, 3),
        "charge_energy_used": round(
            _to_float(proc.charge_energy_used) or _to_float(proc.charge_energy_added) or 0.0, 3
        ),
        "cost": round(_to_float(proc.cost) or 0.0, 2),
        "duration_min": duration_min,
        "duration_str": format_duration_str(duration_min),
        "battery_details": {
            "start_battery_level": int(proc.start_battery_level or 0),
            "end_battery_level": int(proc.end_battery_level or proc.start_battery_level or 0),
        },
        "range_ideal": {
            "start_range": round(_convert_distance_req(s_ideal, ulen), 2),
            "end_range": round(_convert_distance_req(e_ideal, ulen), 2),
        },
        "range_rated": {
            "start_range": round(_convert_distance_req(s_rated, ulen), 2),
            "end_range": round(_convert_distance_req(e_rated, ulen), 2),
        },
        "outside_temp_avg": round(_convert_temp_req(outside_avg, utemp), 1),
        "odometer": round(_convert_distance_req(pos.odometer if pos else 0.0, ulen), 2),
        "latitude": _to_float(pos.latitude) or 0.0 if pos else 0.0,
        "longitude": _to_float(pos.longitude) or 0.0 if pos else 0.0,
    }


def _serialize_charge_samples(
    samples: list[Charge],
    gsettings: GlobalSettings,
    tz_name: str,
) -> list[dict[str, Any]]:
    ulen = gsettings.unit_of_length
    utemp = gsettings.unit_of_temperature
    out: list[dict[str, Any]] = []
    for ch in samples:
        ideal_r = _to_float(ch.ideal_battery_range_km)
        rated_r = _to_float(ch.rated_battery_range_km)
        out_t = _to_float(ch.outside_temp)
        curr_a = round(ch.charger_actual_current or 0)
        fast_present = bool(ch.fast_charger_present)
        out.append(
            {
                "detail_id": ch.id,
                "date": format_timestamp(ch.date, tz_name),
                "battery_level": ch.battery_level,
                "usable_battery_level": ch.usable_battery_level or ch.battery_level,
                "charge_energy_added": round(_to_float(ch.charge_energy_added) or 0.0, 3),
                "not_enough_power_to_heat": False,
                "charger_details": {
                    "charger_actual_current": curr_a,
                    "charger_phases": int(ch.charger_phases or 0),
                    "charger_pilot_current": curr_a,
                    "charger_power": round(ch.charger_power or 0),
                    "charger_voltage": round(ch.charger_voltage or 0),
                },
                "battery_info": {
                    "ideal_battery_range": (
                        round(_convert_distance_req(ideal_r, ulen), 2)
                        if ideal_r is not None
                        else None
                    ),
                    "rated_battery_range": (
                        round(_convert_distance_req(rated_r, ulen), 2)
                        if rated_r is not None
                        else None
                    ),
                    "battery_heater": False,
                    "battery_heater_on": False,
                    "battery_heater_no_power": False,
                },
                "conn_charge_cable": "CCS" if fast_present else "IEC",
                "fast_charger_info": {
                    "fast_charger_present": fast_present,
                    "fast_charger_brand": "",
                    "fast_charger_type": "CCS" if fast_present else None,
                },
                "outside_temp": (
                    round(float(_convert_temp(out_t, utemp) or 0.0), 1)
                    if out_t is not None
                    else None
                ),
            }
        )
    return out


async def serialize_charges(
    db: AsyncSession,
    car: Car,
    gsettings: GlobalSettings,
    tz_name: str,
    *,
    page: int = 1,
    show: int = 100,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    min_energy: float | None = None,
    max_energy: float | None = None,
    location: str | None = None,
) -> dict[str, Any]:
    """Serialize paginated charging processes matching TeslaMateApi /charges."""
    stmt = select(ChargingProcess).where(
        ChargingProcess.car_id == car.id,
        ChargingProcess.end_date.is_not(None),
    )
    if start_date is not None:
        stmt = stmt.where(ChargingProcess.start_date >= start_date)
    if end_date is not None:
        stmt = stmt.where(ChargingProcess.end_date <= end_date)
    if min_energy is not None and min_energy > 0:
        stmt = stmt.where(ChargingProcess.charge_energy_added >= min_energy)
    if max_energy is not None and max_energy > 0:
        stmt = stmt.where(ChargingProcess.charge_energy_added <= max_energy)
    if location:
        pattern = f"%{location.strip()}%"
        addr_match = select(Address.id).where(
            or_(
                Address.display_name.ilike(pattern),
                Address.city.ilike(pattern),
                Address.name.ilike(pattern),
            )
        )
        gf_match = select(GeoFence.id).where(GeoFence.name.ilike(pattern))
        stmt = stmt.where(
            or_(
                ChargingProcess.address_id.in_(addr_match),
                ChargingProcess.geofence_id.in_(gf_match),
            )
        )

    offset = (max(1, page) - 1) * show
    procs = (
        (
            await db.execute(
                stmt.order_by(ChargingProcess.start_date.desc()).limit(show).offset(offset)
            )
        )
        .scalars()
        .all()
    )

    pos_map, addr_map, gf_map = await _load_charge_refs(db, procs)
    serialized = [
        _serialize_charge_summary(p, gsettings, tz_name, pos_map, addr_map, gf_map) for p in procs
    ]
    return {
        "data": {
            "car": _car_header(car),
            "charges": serialized,
            "units": _units_pair(gsettings),
        }
    }


async def serialize_charge_details(
    db: AsyncSession,
    car: Car,
    proc: ChargingProcess,
    gsettings: GlobalSettings,
    tz_name: str,
) -> dict[str, Any]:
    """Serialize a completed or active charge session with Charge samples."""
    pos_map, addr_map, gf_map = await _load_charge_refs(db, [proc])
    payload = _serialize_charge_summary(proc, gsettings, tz_name, pos_map, addr_map, gf_map)
    samples = (
        (
            await db.execute(
                select(Charge)
                .where(Charge.charging_process_id == proc.id)
                .order_by(Charge.date.asc())
            )
        )
        .scalars()
        .all()
    )
    payload["charge_details"] = _serialize_charge_samples(samples, gsettings, tz_name)
    return {
        "data": {
            "car": _car_header(car),
            "charge": payload,
            "units": _units_pair(gsettings),
        }
    }


async def serialize_current_charge(
    db: AsyncSession,
    car: Car,
    gsettings: GlobalSettings,
    tz_name: str,
) -> dict[str, Any] | None:
    """Serialize active charging session matching /charges/current, or None if idle."""
    proc = (
        await db.execute(
            select(ChargingProcess)
            .where(ChargingProcess.car_id == car.id, ChargingProcess.end_date.is_(None))
            .order_by(ChargingProcess.start_date.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if proc is None:
        return None

    pos_map, addr_map, gf_map = await _load_charge_refs(db, [proc])
    pos = pos_map.get(proc.position_id) if proc.position_id else None
    address_str = _format_address(
        gf_map.get(proc.geofence_id) if proc.geofence_id else None,
        addr_map.get(proc.address_id) if proc.address_id else None,
    )
    samples = (
        (
            await db.execute(
                select(Charge)
                .where(Charge.charging_process_id == proc.id)
                .order_by(Charge.date.asc())
            )
        )
        .scalars()
        .all()
    )
    last_sample = samples[-1] if samples else None
    ulen = gsettings.unit_of_length
    utemp = gsettings.unit_of_temperature

    duration_min = int(
        max(0, round((datetime.now(UTC) - as_utc(proc.start_date)).total_seconds() / 60.0))
    )
    s_rated = _to_float(proc.start_rated_range_km) or 0.0
    c_rated = (
        _to_float(last_sample.rated_battery_range_km)
        if last_sample is not None and last_sample.rated_battery_range_km is not None
        else s_rated
    ) or 0.0
    added_rated = max(0.0, c_rated - s_rated)
    energy_added = (
        _to_float(last_sample.charge_energy_added)
        if last_sample is not None
        else _to_float(proc.charge_energy_added)
    ) or 0.0
    cur_soc = (
        last_sample.battery_level
        if last_sample is not None and last_sample.battery_level is not None
        else (proc.start_battery_level or 0)
    )
    outside_avg = (
        _to_float(last_sample.outside_temp)
        if last_sample is not None and last_sample.outside_temp is not None
        else (_to_float(proc.outside_temp_avg) or 0.0)
    )

    return {
        "data": {
            "car": _car_header(car),
            "charge": {
                "charge_id": proc.id,
                "start_date": format_timestamp(proc.start_date, tz_name),
                "is_charging": True,
                "address": address_str,
                "charge_energy_added": round(energy_added, 3),
                "cost": round(_to_float(proc.cost) or 0.0, 2),
                "duration_min": duration_min,
                "duration_str": format_duration_str(duration_min),
                "battery_details": {
                    "start_battery_level": int(proc.start_battery_level or 0),
                    "current_battery_level": int(cur_soc),
                },
                "rated_range": {
                    "start_range": round(_convert_distance_req(s_rated, ulen), 2),
                    "current_range": round(_convert_distance_req(c_rated, ulen), 2),
                    "added_range": round(_convert_distance_req(added_rated, ulen), 2),
                },
                "outside_temp_avg": round(_convert_temp_req(outside_avg, utemp), 1),
                "odometer": round(_convert_distance_req(pos.odometer if pos else 0.0, ulen), 2),
                "charge_details": _serialize_charge_samples(samples, gsettings, tz_name),
            },
            "units": _units_pair(gsettings),
        }
    }


def serialize_updates(car: Car) -> dict[str, Any]:
    """Return empty updates history (ZeekrMate does not track OTA software history)."""
    return {
        "data": {
            "car": _car_header(car),
            "updates": [],
        }
    }
