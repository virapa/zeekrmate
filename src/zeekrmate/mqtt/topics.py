"""TeslaMate-compatible MQTT topic builder for ZeekrMate."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from zeekrmate.db.models import Car, CarSettings
from zeekrmate.engine.state_machine import compute_ideal_range_km
from zeekrmate.zeekr.types import ChargingSnapshot, TelemetrySnapshot


def _fmt_bool(val: bool | None) -> str | None:
    if val is None:
        return None
    return "true" if val else "false"


def _fmt_num(val: float | int | None, decimals: int | None = None) -> str | None:
    if val is None:
        return None
    if decimals is None:
        return str(val)
    return f"{float(val):.{decimals}f}"


def build_car_topic_values(
    *,
    car: Car,
    car_settings: CarSettings | None = None,
    snapshot: TelemetrySnapshot,
    charging: ChargingSnapshot | None,
    state_name: str,
    geofence_name: str | None,
    charge_energy_added: float | None,
    healthy: bool,
    state_since: datetime | None,
) -> dict[str, str]:
    """Return relative MQTT topic -> payload strings for one car."""
    ideal_km = compute_ideal_range_km(snapshot, car, car_settings)
    any_door_open = any(snapshot.doors_open.values()) if snapshot.doors_open else None

    values: dict[str, str | None] = {
        "display_name": car.name or f"Zeekr {car.vin}",
        "state": state_name,
        "since": state_since.isoformat() if state_since else None,
        "healthy": _fmt_bool(healthy),
        "battery_level": _fmt_num(snapshot.battery_level),
        "usable_battery_level": _fmt_num(snapshot.battery_level),
        "rated_battery_range_km": _fmt_num(snapshot.range_km, 2),
        "ideal_battery_range_km": str(ideal_km) if ideal_km is not None else None,
        "projected_100_range_km": _fmt_num(snapshot.projected_100_range_km, 2),
        "odometer": _fmt_num(snapshot.odometer_km, 2),
        "latitude": _fmt_num(snapshot.latitude, 6),
        "longitude": _fmt_num(snapshot.longitude, 6),
        "geofence": geofence_name or "",
        "interior_temp": _fmt_num(snapshot.interior_temp_c, 1),
        "outside_temp": _fmt_num(snapshot.outside_temp_c, 1),
        "is_climate_on": _fmt_bool(snapshot.is_climate_on),
        "plugged_in": _fmt_bool(snapshot.plugged_in),
        "charging": _fmt_bool(snapshot.is_charging),
        "doors_open": _fmt_bool(any_door_open),
        "trunk_open": _fmt_bool(snapshot.trunk_open),
        "aux_battery_voltage": _fmt_num(snapshot.aux_battery_voltage, 2),
        "time_to_full_charge": _fmt_num(snapshot.time_to_full_min),
        "charger_power": _fmt_num(charging.charge_power_kw if charging else 0.0, 2),
        "charger_voltage": _fmt_num(charging.charge_voltage_v if charging else 0.0, 1),
        "charger_actual_current": _fmt_num(charging.charge_current_a if charging else 0.0, 1),
        "charger_phases": (
            str(charging.charger_phases) if charging and charging.charger_phases is not None else ""
        ),
        "fast_charger_present": _fmt_bool(charging.is_dc_fast if charging else False),
        "charge_energy_added": _fmt_num(charge_energy_added, 3)
        if charge_energy_added is not None
        else None,
        "tpms_pressure_fl": _fmt_num(snapshot.tpms_bar.get("fl"), 2),
        "tpms_pressure_fr": _fmt_num(snapshot.tpms_bar.get("fr"), 2),
        "tpms_pressure_rl": _fmt_num(snapshot.tpms_bar.get("rl"), 2),
        "tpms_pressure_rr": _fmt_num(snapshot.tpms_bar.get("rr"), 2),
        "tpms_temp_fl": _fmt_num(snapshot.tpms_temp_c.get("fl"), 1),
        "tpms_temp_fr": _fmt_num(snapshot.tpms_temp_c.get("fr"), 1),
        "tpms_temp_rl": _fmt_num(snapshot.tpms_temp_c.get("rl"), 1),
        "tpms_temp_rr": _fmt_num(snapshot.tpms_temp_c.get("rr"), 1),
    }

    if snapshot.latitude is not None and snapshot.longitude is not None:
        loc_payload: dict[str, Any] = {
            "latitude": round(snapshot.latitude, 6),
            "longitude": round(snapshot.longitude, 6),
            "gps_accuracy": 10,
        }
        values["location_json"] = json.dumps(loc_payload, separators=(",", ":"))

    return {k: v for k, v in values.items() if v is not None}
