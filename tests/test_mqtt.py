"""Tests for MQTT topics, differential publishing, and Home Assistant Discovery."""

import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from zeekrmate.config import AppConfig
from zeekrmate.db.models import Car, CarSettings
from zeekrmate.mqtt.discovery import build_ha_discovery_messages
from zeekrmate.mqtt.publisher import MqttPublisher
from zeekrmate.mqtt.topics import build_car_topic_values
from zeekrmate.zeekr.types import ChargingSnapshot, TelemetrySnapshot


def _sample_car() -> Car:
    return Car(
        id=1,
        vin="L6T79Z1E000000001",
        name="Zeekr 7X LR",
        model="7X",
        trim_badging="Long Range",
        settings_id=1,
    )


def _sample_snapshot() -> TelemetrySnapshot:
    return TelemetrySnapshot(
        timestamp=datetime(2026, 12, 15, 11, 0, tzinfo=UTC),
        vin="L6T79Z1E000000001",
        usage_mode="1",
        engine_status="engine-off",
        latitude=40.416775,
        longitude=-3.70379,
        odometer_km=1200.5,
        battery_level=72,
        range_km=440.0,
        projected_100_range_km=611.0,
        projected_20_range_km=122.0,
        avg_consumption_kwh_100km=15.9,
        interior_temp_c=21.5,
        outside_temp_c=17.0,
        aux_battery_voltage=13.85,
        is_climate_on=False,
        plugged_in=True,
        is_charging=True,
        charger_state="2",
        time_to_full_min=18,
        doors_open={"driver": False, "passenger": False},
        trunk_open=False,
        tpms_bar={"fl": 2.7, "fr": 2.7, "rl": 2.8, "rr": 2.8},
        tpms_temp_c={"fl": 20.0, "fr": 20.0, "rl": 21.0, "rr": 21.0},
    )


def test_build_car_topic_values_and_discovery():
    car = _sample_car()
    snap = _sample_snapshot()
    charging = ChargingSnapshot(
        timestamp=snap.timestamp,
        charge_power_kw=310.5,
        charge_voltage_v=780.0,
        charge_current_a=398.0,
        charge_speed_kmh=1500.0,
        charger_phases=None,
        is_dc_fast=True,
        raw_charger_state="2",
    )

    topics = build_car_topic_values(
        car=car,
        snapshot=snap,
        charging=charging,
        state_name="charging",
        geofence_name="Ionity",
        charge_energy_added=18.25,
        healthy=True,
        state_since=snap.timestamp,
    )
    assert topics["battery_level"] == "72"
    assert topics["charger_power"] == "310.50"
    assert topics["fast_charger_present"] == "true"
    assert topics["geofence"] == "Ionity"
    assert json.loads(topics["location_json"])["latitude"] == 40.416775

    car.efficiency = 0.200
    cs = CarSettings(usable_kwh_new=Decimal("100.00"))
    topics_with_cfg = build_car_topic_values(
        car=car,
        car_settings=cs,
        snapshot=snap,
        charging=charging,
        state_name="charging",
        geofence_name="Ionity",
        charge_energy_added=18.25,
        healthy=True,
        state_since=snap.timestamp,
    )
    # 100 / 0.200 = 500 km full ideal -> 72% = 360.00 km
    assert topics_with_cfg["ideal_battery_range_km"] == "360.00"

    disc = build_ha_discovery_messages(car, namespace="zeekrmate", discovery_prefix="homeassistant")
    disc_dict = dict(disc)
    assert "homeassistant/sensor/zeekrmate_l6t79z1e000000001/battery_level/config" in disc_dict
    assert "homeassistant/device_tracker/zeekrmate_l6t79z1e000000001/location/config" in disc_dict
    batt_cfg = json.loads(
        disc_dict["homeassistant/sensor/zeekrmate_l6t79z1e000000001/battery_level/config"]
    )
    assert batt_cfg["state_topic"] == "zeekrmate/cars/1/battery_level"
    assert batt_cfg["device"]["manufacturer"] == "Zeekr"


@pytest.mark.asyncio
async def test_differential_publish_skips_unchanged_topics():
    class FakeClient:
        def __init__(self):
            self.published = []

        async def publish(self, topic, payload=None, retain=False, qos=0):
            self.published.append((topic, payload, retain, qos))

    pub = MqttPublisher(AppConfig(mqtt_enabled=True, ha_discovery_enabled=True))
    fake = FakeClient()
    pub._client = fake
    pub._connected = True

    car = _sample_car()
    snap = _sample_snapshot()

    await pub.publish_car_update(
        car=car,
        snapshot=snap,
        charging=None,
        state_name="online",
        geofence_name="Casa",
        charge_energy_added=None,
        healthy=True,
        state_since=snap.timestamp,
    )
    first_count = len(fake.published)
    assert first_count > 20

    # Identical second update publishes zero duplicate messages
    await pub.publish_car_update(
        car=car,
        snapshot=snap,
        charging=None,
        state_name="online",
        geofence_name="Casa",
        charge_energy_added=None,
        healthy=True,
        state_since=snap.timestamp,
    )
    assert len(fake.published) == first_count
