"""Home Assistant MQTT Auto-Discovery configuration builders."""

from __future__ import annotations

import json
from typing import Any

from zeekrmate import __version__
from zeekrmate.db.models import Car


def _device_block(car: Car) -> dict[str, Any]:
    return {
        "identifiers": [f"zeekrmate_{car.vin}"],
        "name": car.name or f"Zeekr {car.vin}",
        "manufacturer": "Zeekr",
        "model": f"{car.model or 'EV'} {car.trim_badging or ''}".strip(),
        "sw_version": f"ZeekrMate {__version__}",
    }


def build_ha_discovery_messages(
    car: Car,
    *,
    namespace: str = "zeekrmate",
    discovery_prefix: str = "homeassistant",
) -> list[tuple[str, str]]:
    """Build (topic, json_payload) pairs for Home Assistant MQTT Discovery."""
    base_car = f"{namespace}/cars/{car.id}"
    availability = f"{namespace}/status"
    device = _device_block(car)
    vin_slug = car.vin.lower()
    messages: list[tuple[str, str]] = []

    sensors: list[dict[str, Any]] = [
        {"key": "state", "name": "State", "icon": "mdi:car-connected"},
        {
            "key": "battery_level",
            "name": "Battery Level",
            "device_class": "battery",
            "unit_of_measurement": "%",
            "state_class": "measurement",
        },
        {
            "key": "rated_battery_range_km",
            "name": "Range",
            "device_class": "distance",
            "unit_of_measurement": "km",
            "state_class": "measurement",
        },
        {
            "key": "projected_100_range_km",
            "name": "Projected 100% Range",
            "device_class": "distance",
            "unit_of_measurement": "km",
            "state_class": "measurement",
        },
        {
            "key": "odometer",
            "name": "Odometer",
            "device_class": "distance",
            "unit_of_measurement": "km",
            "state_class": "total_increasing",
        },
        {
            "key": "aux_battery_voltage",
            "name": "12V Battery Voltage",
            "device_class": "voltage",
            "unit_of_measurement": "V",
            "state_class": "measurement",
        },
        {
            "key": "interior_temp",
            "name": "Interior Temperature",
            "device_class": "temperature",
            "unit_of_measurement": "°C",
            "state_class": "measurement",
        },
        {
            "key": "charger_power",
            "name": "Charging Power",
            "device_class": "power",
            "unit_of_measurement": "kW",
            "state_class": "measurement",
        },
        {
            "key": "charger_voltage",
            "name": "Charging Voltage",
            "device_class": "voltage",
            "unit_of_measurement": "V",
            "state_class": "measurement",
        },
        {
            "key": "charger_actual_current",
            "name": "Charging Current",
            "device_class": "current",
            "unit_of_measurement": "A",
            "state_class": "measurement",
        },
        {
            "key": "charge_energy_added",
            "name": "Charge Energy Added",
            "device_class": "energy",
            "unit_of_measurement": "kWh",
            "state_class": "total_increasing",
        },
        {
            "key": "time_to_full_charge",
            "name": "Time to Full Charge",
            "device_class": "duration",
            "unit_of_measurement": "min",
            "state_class": "measurement",
        },
        {"key": "geofence", "name": "Geofence", "icon": "mdi:map-marker-radius"},
    ]

    for tire, label in (
        ("fl", "Front Left"),
        ("fr", "Front Right"),
        ("rl", "Rear Left"),
        ("rr", "Rear Right"),
    ):
        sensors.append(
            {
                "key": f"tpms_pressure_{tire}",
                "name": f"Tire Pressure {label}",
                "device_class": "pressure",
                "unit_of_measurement": "bar",
                "state_class": "measurement",
            }
        )
        sensors.append(
            {
                "key": f"tpms_temp_{tire}",
                "name": f"Tire Temperature {label}",
                "device_class": "temperature",
                "unit_of_measurement": "°C",
                "state_class": "measurement",
            }
        )

    for s in sensors:
        key = s["key"]
        payload: dict[str, Any] = {
            "name": s["name"],
            "unique_id": f"zeekrmate_{vin_slug}_{key}",
            "state_topic": f"{base_car}/{key}",
            "availability_topic": availability,
            "payload_available": "online",
            "payload_not_available": "offline",
            "device": device,
        }
        for opt in ("device_class", "unit_of_measurement", "state_class", "icon"):
            if opt in s:
                payload[opt] = s[opt]
        topic = f"{discovery_prefix}/sensor/zeekrmate_{vin_slug}/{key}/config"
        messages.append((topic, json.dumps(payload, separators=(",", ":"))))

    binary_sensors = [
        ("charging", "Charging", "battery_charging"),
        ("plugged_in", "Plugged In", "plug"),
        ("is_climate_on", "Climate On", "running"),
        ("doors_open", "Doors Open", "door"),
        ("trunk_open", "Trunk Open", "door"),
        ("healthy", "Logger Healthy", "connectivity"),
    ]
    for key, name, dev_class in binary_sensors:
        payload = {
            "name": name,
            "unique_id": f"zeekrmate_{vin_slug}_{key}",
            "state_topic": f"{base_car}/{key}",
            "payload_on": "true",
            "payload_off": "false",
            "device_class": dev_class,
            "availability_topic": availability,
            "payload_available": "online",
            "payload_not_available": "offline",
            "device": device,
        }
        topic = f"{discovery_prefix}/binary_sensor/zeekrmate_{vin_slug}/{key}/config"
        messages.append((topic, json.dumps(payload, separators=(",", ":"))))

    tracker_payload = {
        "name": "Location",
        "unique_id": f"zeekrmate_{vin_slug}_location",
        "json_attributes_topic": f"{base_car}/location_json",
        "source_type": "gps",
        "availability_topic": availability,
        "payload_available": "online",
        "payload_not_available": "offline",
        "device": device,
    }
    messages.append(
        (
            f"{discovery_prefix}/device_tracker/zeekrmate_{vin_slug}/location/config",
            json.dumps(tracker_payload, separators=(",", ":")),
        )
    )
    return messages
