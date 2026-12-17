"""Pure normalization and mapping helpers for Zeekr API payloads."""

from __future__ import annotations

from datetime import UTC, datetime
from math import isfinite
from typing import Any

from .types import ChargingSnapshot, JourneySummary, TelemetrySnapshot, TrackPoint

CHARGING_STATES = {"1", "2", "15"}
RANGE_SENTINEL_VALUES = {1023, 2047, 4095, 65535}


def _clean_range_km(
    raw_val: Any,
    *,
    soc_pct: float | None = None,
    disallow_zero_with_soc: bool = True,
) -> float | None:
    """Reject negative ranges, CAN-bus SNA sentinels (e.g. 1023/2047), and 0 km wake glitches."""
    val = _to_float(raw_val)
    if val is None or val < 0:
        return None
    if round(val) in RANGE_SENTINEL_VALUES or val >= 2047.0:
        return None
    if disallow_zero_with_soc and val == 0.0 and (soc_pct is None or soc_pct >= 5.0):
        return None
    return val


def _first_not_none(*values: Any) -> Any:
    for value in values:
        if value is not None and value != "":
            return value
    return None


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if isfinite(parsed) else None


def _to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return round(float(value))
    except (TypeError, ValueError):
        return None


def _to_bool_flag(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    s = str(value).strip().lower()
    if s in {"1", "true", "yes", "on"}:
        return True
    if s in {"0", "false", "no", "off"}:
        return False
    return None


def _ms_to_datetime(ms: Any) -> datetime | None:
    parsed = _to_float(ms)
    if parsed is None or parsed <= 0:
        return None
    # Handle seconds vs milliseconds defensively
    seconds = parsed / 1000.0 if parsed > 1e11 else parsed
    return datetime.fromtimestamp(seconds, tz=UTC)


def _kpa_to_bar(raw_val: Any) -> float | None:
    val = _to_float(raw_val)
    if val is None or val <= 0:
        return None
    # Zeekr API normally sends kPa (~240-290); if already bar (<20), keep as bar
    return round(val / 100.0, 2) if val > 20.0 else round(val, 2)


def map_tire_positions(
    maintenance_status: dict[str, Any],
    drive_side: str = "lhd",
) -> tuple[dict[str, float | None], dict[str, float | None]]:
    """Map Zeekr API LHD-perspective tire keys to fl/fr/rl/rr bar and Celsius."""
    if drive_side.lower() == "rhd":
        mapping = {
            "fl": "Passenger",
            "fr": "Driver",
            "rl": "PassengerRear",
            "rr": "DriverRear",
        }
    else:
        mapping = {
            "fl": "Driver",
            "fr": "Passenger",
            "rl": "DriverRear",
            "rr": "PassengerRear",
        }

    pressures = {
        pos: _kpa_to_bar(maintenance_status.get(f"tyreStatus{api_pos}"))
        for pos, api_pos in mapping.items()
    }
    temps = {
        pos: _to_float(maintenance_status.get(f"tyreTemp{api_pos}"))
        for pos, api_pos in mapping.items()
    }
    return pressures, temps


def infer_ac_dc_and_phases(
    voltage_v: float | None,
    current_a: float | None,
    power_kw: float | None,
    raw_charger_state: str | None = None,
) -> tuple[bool, int | None]:
    """Classify AC vs DC charging and phase count for 400V/800V architectures.

    European 3-phase AC wallboxes run up to ~400V line-to-line and 22 kW (32A).
    Zeekr 7X 800V DC fast chargers exceed 450V, 23.5 kW, or 35A.
    """
    p = power_kw or 0.0
    v = voltage_v or 0.0
    i = current_a or 0.0

    if p > 23.5 or i > 35.0 or v > 450.0:
        return True, None

    if v >= 340.0:
        return False, 3

    if v > 0 and i > 0 and p > 0:
        apparent_va = v * i
        ratio = (p * 1000.0) / apparent_va
        if ratio >= 1.5 or p > 8.0:
            return False, 3
        return False, 1

    if p > 8.0:
        return False, 3

    if raw_charger_state is not None and str(raw_charger_state).strip() == "15":
        return True, None

    return False, 1 if p > 0 else None


def parse_vehicle_status(
    vin: str,
    raw: dict[str, Any],
    *,
    drive_side: str = "lhd",
    now: datetime | None = None,
) -> TelemetrySnapshot:
    """Normalize get_vehicle_status() JSON into TelemetrySnapshot."""
    ts = now or datetime.now(UTC)
    basic = raw.get("basicVehicleStatus") or {}
    pos = basic.get("position") or {}
    additional = raw.get("additionalVehicleStatus") or {}
    ev = additional.get("electricVehicleStatus") or {}
    maint = additional.get("maintenanceStatus") or {}
    climate = additional.get("climateStatus") or {}
    safety = additional.get("drivingSafetyStatus") or {}

    lat = _to_float(pos.get("latitude"))
    lon = _to_float(pos.get("longitude"))
    if lat == 0.0 and lon == 0.0:
        lat, lon = None, None

    charger_state_raw = ev.get("chargerState")
    charger_state = str(charger_state_raw).strip() if charger_state_raw is not None else None
    is_charging = charger_state in CHARGING_STATES

    plugged_raw = ev.get("statusOfChargerConnection")
    plugged_in: bool | None = None
    if plugged_raw is not None:
        plugged_num = _to_int(plugged_raw)
        plugged_in = bool(plugged_num) if plugged_num is not None else _to_bool_flag(plugged_raw)

    raw_ttf = _to_int(ev.get("timeToFullyCharged"))
    time_to_full_min = None if raw_ttf is None or raw_ttf <= 0 or raw_ttf >= 2047 else raw_ttf

    main_batt = maint.get("mainBatteryStatus") or {}
    aux_v = _to_float(main_batt.get("voltage"))
    tpms_bar, tpms_temp_c = map_tire_positions(maint, drive_side=drive_side)

    doors_open = {
        "driver": bool(_to_bool_flag(safety.get("doorOpenStatusDriver"))),
        "passenger": bool(_to_bool_flag(safety.get("doorOpenStatusPassenger"))),
        "driver_rear": bool(_to_bool_flag(safety.get("doorOpenStatusDriverRear"))),
        "passenger_rear": bool(_to_bool_flag(safety.get("doorOpenStatusPassengerRear"))),
    }
    trunk_open = _to_bool_flag(safety.get("trunkOpenStatus"))

    usage_mode_raw = basic.get("usageMode")
    usage_mode = str(usage_mode_raw).strip() if usage_mode_raw is not None else None
    engine_raw = basic.get("engineStatus")
    engine_status = str(engine_raw).strip().lower() if engine_raw is not None else None

    outside_temp = _to_float(
        _first_not_none(climate.get("exteriorTemp"), climate.get("outsideTemp"))
    )

    soc_pct = _to_float(ev.get("chargeLevel"))
    range_km = _clean_range_km(
        ev.get("distanceToEmptyOnBatteryOnly"),
        soc_pct=soc_pct,
        disallow_zero_with_soc=True,
    )
    raw_p100 = _clean_range_km(
        ev.get("distanceToEmptyOnBattery100Soc"),
        soc_pct=soc_pct,
        disallow_zero_with_soc=True,
    )
    if raw_p100 is not None and (range_km is None or raw_p100 >= range_km):
        projected_100 = raw_p100
    elif range_km is not None and soc_pct is not None and soc_pct > 0:
        projected_100 = round((range_km / soc_pct) * 100.0, 1)
    else:
        projected_100 = raw_p100

    return TelemetrySnapshot(
        timestamp=ts,
        vin=vin,
        usage_mode=usage_mode,
        engine_status=engine_status,
        latitude=lat,
        longitude=lon,
        odometer_km=_to_float(maint.get("odometer")),
        battery_level=_to_int(soc_pct),
        range_km=range_km,
        projected_100_range_km=projected_100,
        projected_20_range_km=_clean_range_km(
            ev.get("distanceToEmptyOnBattery20Soc"),
            disallow_zero_with_soc=True,
        ),
        avg_consumption_kwh_100km=_to_float(ev.get("averPowerConsumption")),
        interior_temp_c=_to_float(climate.get("interiorTemp")),
        outside_temp_c=outside_temp,
        aux_battery_voltage=aux_v,
        is_climate_on=_to_bool_flag(climate.get("airBlowerActive")),
        plugged_in=plugged_in,
        is_charging=is_charging,
        charger_state=charger_state,
        time_to_full_min=time_to_full_min,
        doors_open=doors_open,
        trunk_open=trunk_open,
        tpms_bar=tpms_bar,
        tpms_temp_c=tpms_temp_c,
        raw=raw,
    )


def parse_charging_status(
    raw: dict[str, Any],
    *,
    now: datetime | None = None,
) -> ChargingSnapshot:
    """Normalize get_vehicle_charging_status() payload into ChargingSnapshot."""
    ts = now or datetime.now(UTC)
    voltage = _to_float(raw.get("chargeVoltage"))
    current = _to_float(raw.get("chargeCurrent"))
    power = _to_float(raw.get("chargePower"))
    if power is None:
        if voltage is not None and current is not None and voltage > 0 and current > 0:
            power = round((voltage * current) / 1000.0, 3)
        else:
            power = 0.0
    speed_kmh = _to_float(raw.get("chargeSpeed"))
    raw_state = raw.get("chargerState")
    raw_state_str = str(raw_state).strip() if raw_state is not None else None

    is_dc, phases = infer_ac_dc_and_phases(voltage, current, power, raw_state_str)
    return ChargingSnapshot(
        timestamp=ts,
        charge_power_kw=max(0.0, power),
        charge_voltage_v=voltage,
        charge_current_a=current,
        charge_speed_kmh=speed_kmh,
        charger_phases=phases,
        is_dc_fast=is_dc,
        raw_charger_state=raw_state_str,
        raw=raw,
    )


def parse_journey_log(raw: dict[str, Any]) -> list[JourneySummary]:
    """Normalize get_journey_log() response supporting both API field variants."""
    if not isinstance(raw, dict):
        return []
    trips_raw = raw.get("data") or raw.get("list") or []
    if not isinstance(trips_raw, list):
        return []

    parsed: list[JourneySummary] = []
    for item in trips_raw:
        if not isinstance(item, dict):
            continue
        trip_id = _to_int(item.get("tripId"))
        start_dt = _ms_to_datetime(item.get("startTime"))
        end_dt = _ms_to_datetime(item.get("endTime"))
        if trip_id is None or start_dt is None or end_dt is None:
            continue

        report_time = _to_int(item.get("reportTime")) or int(end_dt.timestamp() * 1000)
        track_points = item.get("trackPoints") or []
        first_pt = track_points[0] if track_points and isinstance(track_points[0], dict) else {}
        last_pt = track_points[-1] if track_points and isinstance(track_points[-1], dict) else {}

        distance = _to_float(item.get("traveledDistance"))
        if distance is None:
            distance = _to_float(item.get("distance"))

        consumption = _to_float(item.get("electricConsumption"))
        if consumption is None:
            consumption = _to_float(item.get("energyConsumption"))

        start_odo = _to_float(item.get("startOdometer"))
        if start_odo is None:
            start_odo = _to_float(item.get("startMileage"))

        end_odo = _to_float(item.get("endOdometer"))
        if end_odo is None:
            end_odo = _to_float(item.get("endMileage"))

        duration_s = _to_int(item.get("duration"))
        if duration_s is None:
            duration_s = max(0, int((end_dt - start_dt).total_seconds()))

        start_lat = _first_not_none(
            _to_float(item.get("startLatitude")), _to_float(first_pt.get("latitude"))
        )
        start_lon = _first_not_none(
            _to_float(item.get("startLongitude")), _to_float(first_pt.get("longitude"))
        )
        end_lat = _first_not_none(
            _to_float(item.get("endLatitude")), _to_float(last_pt.get("latitude"))
        )
        end_lon = _first_not_none(
            _to_float(item.get("endLongitude")), _to_float(last_pt.get("longitude"))
        )

        parsed.append(
            JourneySummary(
                trip_id=trip_id,
                report_time=report_time,
                start_time=start_dt,
                end_time=end_dt,
                distance_km=distance,
                duration_s=duration_s,
                avg_speed_kmh=_to_float(item.get("avgSpeed")),
                consumption_kwh_per_100km=consumption,
                regeneration_wh=_to_float(item.get("electricRegeneration")),
                start_odometer_km=start_odo,
                end_odometer_km=end_odo,
                start_lat=start_lat,
                start_lon=start_lon,
                end_lat=end_lat,
                end_lon=end_lon,
            )
        )
    return parsed


def parse_trackpoints(raw: dict[str, Any] | list[Any]) -> list[TrackPoint]:
    """Normalize get_trip_trackpoints() payload into ordered TrackPoint entries."""
    items: list[Any]
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        candidate = (
            raw.get("trackPoints")
            or raw.get("list")
            or raw.get("data")
            or raw.get("trackpoints")
            or []
        )
        items = candidate if isinstance(candidate, list) else []
    else:
        return []

    points: list[TrackPoint] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        lat = _to_float(_first_not_none(item.get("latitude"), item.get("lat")))
        lon = _to_float(_first_not_none(item.get("longitude"), item.get("lon"), item.get("lng")))
        ts = _ms_to_datetime(
            _first_not_none(
                item.get("createTime"),
                item.get("gpsTime"),
                item.get("timestamp"),
                item.get("time"),
            )
        )
        if lat is None or lon is None or ts is None:
            continue
        points.append(
            TrackPoint(
                timestamp=ts,
                latitude=lat,
                longitude=lon,
                speed_kmh=_to_float(_first_not_none(item.get("speed"), item.get("gpsSpeed"))),
                elevation_m=_to_int(_first_not_none(item.get("altitude"), item.get("elevation"))),
            )
        )
    points.sort(key=lambda pt: pt.timestamp)
    return points
