"""Tests for Zeekr telemetry mappers and 800V AC/DC classification."""

from datetime import UTC, datetime

from zeekrmate.zeekr.mapper import (
    infer_ac_dc_and_phases,
    parse_charging_status,
    parse_journey_log,
    parse_trackpoints,
    parse_vehicle_status,
)
from zeekrmate.zeekr.types import ApkSecrets


def test_apk_secrets_flexible_keys():
    secrets = ApkSecrets.from_json_dict(
        {
            "HMAC_ACCESS_KEY": "ak",
            "hmacSecretKey": "sk",
            "password_public_key": "pk",
            "VIN_KEY": "vk",
            "vinIv": "viv",
        }
    )
    assert secrets.hmac_access_key == "ak"
    assert secrets.hmac_secret_key == "sk"
    assert secrets.vin_iv == "viv"


def test_infer_ac_vs_dc_for_800v_and_3phase_400v():
    # EU 3-phase 22 kW AC wallbox (400V line-to-line, 32A) -> AC 3-phase
    is_dc, phases = infer_ac_dc_and_phases(400.0, 32.0, 22.0)
    assert is_dc is False
    assert phases == 3

    # EU 1-phase 7.4 kW AC wallbox (230V, 32A) -> AC 1-phase
    is_dc, phases = infer_ac_dc_and_phases(230.0, 32.0, 7.36)
    assert is_dc is False
    assert phases == 1

    # Zeekr 7X 800V DC fast charge (760V, 380A, 288 kW) -> DC
    is_dc, phases = infer_ac_dc_and_phases(760.0, 380.0, 288.8)
    assert is_dc is True
    assert phases is None

    # 400V DC charger at 120 kW -> DC
    is_dc, phases = infer_ac_dc_and_phases(400.0, 300.0, 120.0)
    assert is_dc is True
    assert phases is None


def test_parse_vehicle_status_lhd_and_rhd_and_sentinel():
    raw = {
        "basicVehicleStatus": {
            "usageMode": "1",
            "engineStatus": "engine-off",
            "position": {"latitude": "40.416775", "longitude": "-3.703790"},
        },
        "additionalVehicleStatus": {
            "electricVehicleStatus": {
                "chargeLevel": 76,
                "distanceToEmptyOnBatteryOnly": 465,
                "distanceToEmptyOnBattery100Soc": 612,
                "distanceToEmptyOnBattery20Soc": 122,
                "averPowerConsumption": 16.4,
                "chargerState": "2",
                "statusOfChargerConnection": "1",
                "timeToFullyCharged": 2047,
            },
            "maintenanceStatus": {
                "odometer": 12345.6,
                "mainBatteryStatus": {"voltage": "13.9"},
                "tyreStatusDriver": 270,
                "tyreStatusPassenger": 275,
                "tyreStatusDriverRear": 280,
                "tyreStatusPassengerRear": 285,
                "tyreTempDriver": 21,
                "tyreTempPassenger": 22,
                "tyreTempDriverRear": 23,
                "tyreTempPassengerRear": 24,
            },
            "climateStatus": {"interiorTemp": "21.5", "airBlowerActive": "1"},
            "drivingSafetyStatus": {
                "doorOpenStatusDriver": "1",
                "doorOpenStatusPassenger": "0",
                "trunkOpenStatus": "0",
            },
        },
    }

    snap_lhd = parse_vehicle_status(
        "VIN7X", raw, drive_side="lhd", now=datetime(2026, 12, 15, tzinfo=UTC)
    )
    assert snap_lhd.battery_level == 76
    assert snap_lhd.projected_100_range_km == 612.0
    assert snap_lhd.time_to_full_min is None
    assert snap_lhd.is_charging is True
    assert snap_lhd.plugged_in is True
    assert snap_lhd.aux_battery_voltage == 13.9
    assert snap_lhd.tpms_bar["fl"] == 2.7
    assert snap_lhd.tpms_bar["fr"] == 2.75
    assert snap_lhd.doors_open["driver"] is True
    assert snap_lhd.trunk_open is False

    snap_rhd = parse_vehicle_status("VIN7X", raw, drive_side="rhd")
    assert snap_rhd.tpms_bar["fl"] == 2.75
    assert snap_rhd.tpms_bar["fr"] == 2.7


def test_parse_charging_status():
    snap = parse_charging_status(
        {
            "chargeVoltage": "780.0",
            "chargeCurrent": "320.0",
            "chargePower": "249.6",
            "chargeSpeed": "1350",
            "chargerState": "2",
        }
    )
    assert snap.is_dc_fast is True
    assert snap.charger_phases is None
    assert snap.charge_power_kw == 249.6


def test_parse_journey_log_and_trackpoints():
    raw_log = {
        "total": 1,
        "data": [
            {
                "tripId": 9901,
                "reportTime": 1765796400000,
                "startTime": 1765792800000,
                "endTime": 1765796400000,
                "traveledDistance": 42.5,
                "avgSpeed": 68.0,
                "electricConsumption": 15.8,
                "electricRegeneration": 1420,
                "startOdometer": 12000.0,
                "endOdometer": 12042.5,
                "trackPoints": [
                    {"latitude": 40.41, "longitude": -3.70},
                    {"latitude": 40.55, "longitude": -3.62},
                ],
            }
        ],
    }
    trips = parse_journey_log(raw_log)
    assert len(trips) == 1
    assert trips[0].trip_id == 9901
    assert trips[0].distance_km == 42.5
    assert trips[0].regeneration_wh == 1420.0
    assert trips[0].start_lat == 40.41
    assert trips[0].end_lon == -3.62

    pts = parse_trackpoints(
        {
            "trackPoints": [
                {"createTime": 1765792900000, "latitude": 40.42, "longitude": -3.69, "speed": 72},
                {"createTime": 1765792800000, "latitude": 40.41, "longitude": -3.70, "speed": 10},
            ]
        }
    )
    assert len(pts) == 2
    assert pts[0].latitude == 40.41


def test_parse_vehicle_status_derives_projected_100_when_raw_below_current():
    raw = {
        "basicVehicleStatus": {"usageMode": "1", "engineStatus": "engine-off"},
        "additionalVehicleStatus": {
            "electricVehicleStatus": {
                "chargeLevel": "69.1",
                "distanceToEmptyOnBatteryOnly": "319",
                "distanceToEmptyOnBattery100Soc": "122",
                "distanceToEmptyOnBattery20Soc": "368",
            },
            "maintenanceStatus": {},
            "climateStatus": {},
            "drivingSafetyStatus": {},
        },
    }
    snap = parse_vehicle_status("VIN7X", raw)
    assert snap.battery_level == 69
    assert snap.range_km == 319.0
    assert snap.projected_100_range_km == 461.6


def test_mappers_preserve_zero_values_instead_of_falsy_fallback():
    raw_status = {
        "basicVehicleStatus": {"usageMode": "1", "engineStatus": "engine-off"},
        "additionalVehicleStatus": {
            "electricVehicleStatus": {},
            "maintenanceStatus": {},
            "climateStatus": {"exteriorTemp": 0, "outsideTemp": 22},
            "drivingSafetyStatus": {},
        },
    }
    snap = parse_vehicle_status("VIN7X", raw_status)
    assert snap.outside_temp_c == 0.0


def test_parse_vehicle_status_filters_wake_zero_and_can_sentinel_ranges():
    raw_wake_glitch = {
        "basicVehicleStatus": {"usageMode": "1", "engineStatus": "engine-off"},
        "additionalVehicleStatus": {
            "electricVehicleStatus": {
                "chargeLevel": 79,
                "distanceToEmptyOnBatteryOnly": 0,
                "distanceToEmptyOnBattery100Soc": 1023,
                "distanceToEmptyOnBattery20Soc": 1023,
            },
            "maintenanceStatus": {},
            "climateStatus": {},
            "drivingSafetyStatus": {},
        },
    }
    snap = parse_vehicle_status("VIN7X", raw_wake_glitch)
    assert snap.battery_level == 79
    assert snap.range_km is None
    assert snap.projected_100_range_km is None
    assert snap.projected_20_range_km is None

    # Valid dynamic range with sentinel 1023 on projected 100% falls back to SOC projection
    raw_partial = {
        "basicVehicleStatus": {"usageMode": "1", "engineStatus": "engine-off"},
        "additionalVehicleStatus": {
            "electricVehicleStatus": {
                "chargeLevel": 79,
                "distanceToEmptyOnBatteryOnly": 366,
                "distanceToEmptyOnBattery100Soc": 1023,
            },
            "maintenanceStatus": {},
            "climateStatus": {},
            "drivingSafetyStatus": {},
        },
    }
    snap_partial = parse_vehicle_status("VIN7X", raw_partial)
    assert snap_partial.range_km == 366.0
    assert snap_partial.projected_100_range_km == 463.3

    trips = parse_journey_log(
        {
            "data": [
                {
                    "tripId": 100,
                    "startTime": 1765792800000,
                    "endTime": 1765796400000,
                    "startLatitude": 0.0,
                    "startLongitude": 0.0,
                    "endLatitude": 0.0,
                    "endLongitude": 0.0,
                    "trackPoints": [{"latitude": 51.5, "longitude": -0.1}],
                }
            ]
        }
    )
    assert len(trips) == 1
    assert trips[0].start_lat == 0.0
    assert trips[0].start_lon == 0.0
    assert trips[0].end_lat == 0.0
    assert trips[0].end_lon == 0.0

    pts = parse_trackpoints(
        [
            {
                "createTime": 1765792800000,
                "latitude": 0.0,
                "longitude": 0.0,
                "speed": 0,
                "gpsSpeed": 55,
                "altitude": 0,
                "elevation": 99,
            }
        ]
    )
    assert len(pts) == 1
    assert pts[0].latitude == 0.0
    assert pts[0].longitude == 0.0
    assert pts[0].speed_kmh == 0.0
    assert pts[0].elevation_m == 0
