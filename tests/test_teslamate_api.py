"""Tests for TeslaMateApi v1 compatibility routes, security, and telemetry mapping."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from zeekrmate.config import AppConfig
from zeekrmate.db.base import Base, create_engine_and_sessionmaker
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
    WebUser,
)
from zeekrmate.web.app import create_app
from zeekrmate.zeekr.types import ChargingSnapshot, TelemetrySnapshot

TEST_TOKEN = "a" * 32


async def _setup_test_app():
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    cfg = AppConfig(
        encryption_key="test-secret-key-for-teslamate-api",
        enable_worker=False,
        mqtt_enabled=False,
        web_auth_enabled=True,
        api_token=TEST_TOKEN,
        tz="UTC",
    )
    app = create_app(config=cfg, session_factory=sf)

    now = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
    async with sf() as db:
        gsettings = GlobalSettings(
            unit_of_length="km",
            unit_of_temperature="C",
            unit_of_pressure="bar",
            preferred_range="rated",
            currency="EUR",
            base_url="http://zeekr.local",
            grafana_url="http://grafana.local",
        )
        db.add(gsettings)

        cs1 = CarSettings(usable_kwh_new=Decimal("94.00"), drive_side="lhd")
        cs2 = CarSettings(usable_kwh_new=Decimal("75.00"), drive_side="lhd")
        db.add_all([cs1, cs2])
        await db.flush()

        car1 = Car(
            id=1,
            vin="ZEEKR7X0000000001",
            name="Zeekr 7X",
            model="7X",
            trim_badging="Long Range",
            exterior_color="Black",
            efficiency=0.16,
            settings_id=cs1.id,
        )
        car2 = Car(
            id=2,
            vin="ZEEKR001000000002",
            name="Zeekr 001",
            model="001",
            settings_id=cs2.id,
        )
        db.add_all([car1, car2])
        await db.flush()

        addr_home = Address(
            display_name="Calle Mayor 1, Madrid",
            latitude=Decimal("40.416800"),
            longitude=Decimal("-3.703800"),
            road="Calle Mayor",
            house_number="1",
            city="Madrid",
        )
        addr_work = Address(
            display_name="Paseo Castellana 100, Madrid",
            latitude=Decimal("40.446000"),
            longitude=Decimal("-3.692000"),
            road="Paseo Castellana",
            house_number="100",
            city="Madrid",
        )
        gf_home = GeoFence(
            name="Casa",
            latitude=Decimal("40.416800"),
            longitude=Decimal("-3.703800"),
            radius=80,
        )
        db.add_all([addr_home, addr_work, gf_home])
        await db.flush()

        # Drive 1: explicit consumption (18.0 kWh/100km over 50 km -> 9.0 kWh, 180.0 Wh/km)
        d1 = Drive(
            id=10,
            car_id=1,
            start_date=now - timedelta(hours=5),
            end_date=now - timedelta(hours=4),
            start_km=1000.0,
            end_km=1050.0,
            distance=50.0,
            duration_min=60,
            speed_max=120,
            avg_speed_kmh=50.0,
            power_max=150,
            power_min=-30,
            start_ideal_range_km=Decimal("450.00"),
            end_ideal_range_km=Decimal("400.00"),
            start_rated_range_km=Decimal("480.00"),
            end_rated_range_km=Decimal("430.00"),
            outside_temp_avg=Decimal("22.50"),
            inside_temp_avg=Decimal("21.00"),
            start_geofence_id=gf_home.id,
            end_address_id=addr_work.id,
            consumption_kwh_per_100km=18.0,
            source="journey_log",
        )
        # Drive 2: live drive without consumption_kwh_per_100km (SOC 80 -> 70, 40 km -> 9.4 kWh)
        d2 = Drive(
            id=11,
            car_id=1,
            start_date=now - timedelta(hours=2),
            end_date=now - timedelta(hours=1),
            start_km=1050.0,
            end_km=1090.0,
            distance=40.0,
            duration_min=45,
            speed_max=110,
            start_ideal_range_km=Decimal("400.00"),
            end_ideal_range_km=Decimal("350.00"),
            start_rated_range_km=Decimal("430.00"),
            end_rated_range_km=Decimal("376.00"),
            start_address_id=addr_work.id,
            end_geofence_id=gf_home.id,
            consumption_kwh_per_100km=None,
            source="live",
        )
        db.add_all([d1, d2])
        await db.flush()

        p_d2_start = Position(
            car_id=1,
            drive_id=11,
            date=now - timedelta(hours=2),
            latitude=Decimal("40.446000"),
            longitude=Decimal("-3.692000"),
            speed=10,
            power=25,
            odometer=1050.0,
            battery_level=80,
            usable_battery_level=80,
            rated_battery_range_km=Decimal("430.00"),
            ideal_battery_range_km=Decimal("400.00"),
            outside_temp=Decimal("23.0"),
            inside_temp=Decimal("21.5"),
        )
        p_d2_end = Position(
            car_id=1,
            drive_id=11,
            date=now - timedelta(hours=1),
            latitude=Decimal("40.416800"),
            longitude=Decimal("-3.703800"),
            speed=0,
            power=0,
            odometer=1090.0,
            battery_level=70,
            usable_battery_level=70,
            rated_battery_range_km=Decimal("376.00"),
            ideal_battery_range_km=Decimal("350.00"),
            outside_temp=Decimal("24.0"),
            inside_temp=Decimal("21.5"),
            tpms_pressure_fl=Decimal("2.90"),
            tpms_pressure_fr=Decimal("2.90"),
            tpms_pressure_rl=Decimal("2.80"),
            tpms_pressure_rr=Decimal("2.80"),
        )
        db.add_all([p_d2_start, p_d2_end])
        await db.flush()
        d2.start_position_id = p_d2_start.id
        d2.end_position_id = p_d2_end.id

        # Completed charge on car 1
        cp1 = ChargingProcess(
            id=20,
            car_id=1,
            position_id=p_d2_end.id,
            geofence_id=gf_home.id,
            start_date=now - timedelta(minutes=50),
            end_date=now - timedelta(minutes=20),
            charge_energy_added=Decimal("18.500"),
            charge_energy_used=Decimal("19.800"),
            start_battery_level=70,
            end_battery_level=90,
            start_rated_range_km=Decimal("376.00"),
            end_rated_range_km=Decimal("484.00"),
            start_ideal_range_km=Decimal("350.00"),
            end_ideal_range_km=Decimal("450.00"),
            duration_min=30,
            outside_temp_avg=Decimal("23.5"),
            cost=Decimal("4.20"),
        )
        db.add(cp1)
        await db.flush()
        db.add(
            Charge(
                charging_process_id=cp1.id,
                date=now - timedelta(minutes=25),
                battery_level=90,
                usable_battery_level=90,
                charge_energy_added=Decimal("18.500"),
                charger_power=11.0,
                charger_voltage=400.0,
                charger_actual_current=16.0,
                charger_phases=3,
                fast_charger_present=False,
                rated_battery_range_km=Decimal("484.00"),
                ideal_battery_range_km=Decimal("450.00"),
                outside_temp=Decimal("23.5"),
            )
        )
        db.add(State(car_id=1, state="online", start_date=now - timedelta(minutes=15)))
        db.add(WebUser(username="admin", password_hash="hash-unused", is_active=True))
        await db.commit()

    # Populate live runtime snapshot for car 1
    rt = app.state.orchestrator.tracker.get_runtime(1)
    rt.current_state = "charging"
    rt.state_since = now - timedelta(minutes=5)
    rt.last_geofence_name = "Casa"
    rt.last_snapshot = TelemetrySnapshot(
        timestamp=now,
        vin="ZEEKR7X0000000001",
        usage_mode="active",
        engine_status="off",
        latitude=40.4168,
        longitude=-3.7038,
        odometer_km=1090.0,
        battery_level=78,
        range_km=420.0,
        projected_100_range_km=538.0,
        projected_20_range_km=105.0,
        avg_consumption_kwh_100km=18.2,
        interior_temp_c=22.0,
        outside_temp_c=24.5,
        aux_battery_voltage=14.1,
        is_climate_on=True,
        plugged_in=True,
        is_charging=True,
        charger_state="2",
        time_to_full_min=90,
        doors_open={
            "driver": False,
            "passenger": False,
            "driver_rear": False,
            "passenger_rear": False,
        },
        trunk_open=False,
        tpms_bar={"fl": 2.9, "fr": 2.9, "rl": 2.8, "rr": 2.8},
        tpms_temp_c={"fl": 28.0, "fr": 28.0, "rl": 27.0, "rr": 27.0},
        raw={
            "additionalVehicleStatus": {
                "electricVehicleStatus": {"targetSoc": 90},
                "drivingSafetyStatus": {"centralLockingStatus": 1},
            }
        },
    )
    rt.last_charging_snapshot = ChargingSnapshot(
        timestamp=now,
        charge_power_kw=11.0,
        charge_voltage_v=400.0,
        charge_current_a=16.0,
        charge_speed_kmh=65.0,
        charger_phases=3,
        is_dc_fast=False,
        raw_charger_state="2",
    )

    return engine, sf, app


@pytest.mark.asyncio
async def test_teslamate_api_auth_security_and_probes():
    engine, _sf, app = await _setup_test_app()
    transport = httpx.ASGITransport(app=app)
    headers = {"Authorization": f"Bearer {TEST_TOKEN}"}
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Public probes succeed without auth and include API-Version header
            for probe in ("/api/ping", "/api/healthz", "/api/readyz"):
                r = await client.get(probe)
                assert r.status_code == 200
                assert r.headers["api-version"] == "1"

            # All /api/v1 endpoints deny unauthenticated callers and reject ?token= query param
            for ep in (
                "/api/v1/globalsettings",
                "/api/v1/cars",
                "/api/v1/cars/1",
                "/api/v1/cars/1/status",
                "/api/v1/cars/1/battery-health",
                "/api/v1/cars/1/drives",
                "/api/v1/cars/1/charges",
                "/api/v1/cars/1/updates",
                "/api/v1/cars/1/logging",
            ):
                r_no_auth = await client.get(ep)
                assert r_no_auth.status_code == 401
                assert r_no_auth.headers["api-version"] == "1"

                r_qs_leak = await client.get(f"{ep}?token={TEST_TOKEN}")
                assert r_qs_leak.status_code == 401

            # Vehicle remote commands strictly return 403 even when authenticated
            assert (await client.get("/api/v1/cars/1/command", headers=headers)).status_code == 403
            assert (await client.get("/api/v1/cars/1/commands", headers=headers)).status_code == 403
            assert (await client.post("/api/v1/cars/1/command", headers=headers)).status_code == 403
            r_cmd = await client.post("/api/v1/cars/1/command/door_lock", headers=headers)
            assert r_cmd.status_code == 403
            assert "Read-only mode" in r_cmd.json()["error"]
            assert (await client.post("/api/v1/cars/1/wake_up", headers=headers)).status_code == 403

            # Cross-car isolation
            r_cross_d = await client.get("/api/v1/cars/2/drives/10", headers=headers)
            assert r_cross_d.status_code == 404
            r_cross_c = await client.get("/api/v1/cars/2/charges/20", headers=headers)
            assert r_cross_c.status_code == 404
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_teslamate_api_v1_payloads_and_consumption_estimation():
    engine, sf, app = await _setup_test_app()
    transport = httpx.ASGITransport(app=app)
    headers = {"Authorization": f"Bearer {TEST_TOKEN}"}
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Global settings
            r_gs = await client.get("/api/v1/globalsettings", headers=headers)
            assert r_gs.status_code == 200
            gs = r_gs.json()["data"]["settings"]
            assert gs["teslamate_units"]["unit_of_length"] == "km"
            assert gs["teslamate_urls"]["grafana_url"] == "http://grafana.local"

            # Cars list & single
            r_cars = await client.get("/api/v1/cars", headers=headers)
            assert r_cars.status_code == 200
            cars = r_cars.json()["data"]["cars"]
            assert len(cars) == 2
            assert cars[0]["car_details"]["vin"] == "ZEEKR7X0000000001"
            assert cars[0]["teslamate_stats"] == {
                "total_charges": 1,
                "total_drives": 2,
                "total_updates": 0,
            }

            r_car1 = await client.get("/api/v1/cars/1", headers=headers)
            assert r_car1.status_code == 200
            assert len(r_car1.json()["data"]["cars"]) == 1

            # Status
            r_status = await client.get("/api/v1/cars/1/status", headers=headers)
            assert r_status.status_code == 200
            st = r_status.json()["data"]["status"]
            assert st["state"] == "charging"
            assert st["car_status"]["locked"] is True
            assert st["battery_details"]["battery_level"] == 78
            assert st["charging_details"]["charge_limit_soc"] == 90
            assert st["charging_details"]["charger_power"] == 11.0
            assert st["car_geodata"]["geofence"] == "Casa"

            # Battery health
            r_bh = await client.get("/api/v1/cars/1/battery-health", headers=headers)
            assert r_bh.status_code == 200
            bh = r_bh.json()["data"]["battery_health"]
            assert bh["battery_health_percentage"] > 0
            assert bh["max_capacity"] > 0

            # Drives & live ΔSOC consumption estimate
            r_drives = await client.get("/api/v1/cars/1/drives", headers=headers)
            assert r_drives.status_code == 200
            drives = r_drives.json()["data"]["drives"]
            assert len(drives) == 2
            by_id = {d["drive_id"]: d for d in drives}
            assert by_id[10]["energy_consumed_net"] == pytest.approx(9.0, abs=0.01)
            assert by_id[10]["consumption_net"] == pytest.approx(180.0, abs=0.1)
            # Live drive (no Journey Log): (80 - 70)% * 94 kWh = 9.4 kWh, 235 Wh/km
            assert by_id[11]["energy_consumed_net"] == pytest.approx(9.4, abs=0.01)
            assert by_id[11]["consumption_net"] == pytest.approx(235.0, abs=0.1)
            assert by_id[11]["duration_str"] == "00:45"

            # Drive filters & invalid date rejection
            r_bad_date = await client.get(
                "/api/v1/cars/1/drives?startDate=not-a-date", headers=headers
            )
            assert r_bad_date.status_code == 400
            r_loc = await client.get(
                "/api/v1/cars/1/drives?location=Castellana&minDistance=35&maxDistance=45",
                headers=headers,
            )
            assert [d["drive_id"] for d in r_loc.json()["data"]["drives"]] == [11]

            # Drive details
            r_dd = await client.get("/api/v1/cars/1/drives/11", headers=headers)
            assert r_dd.status_code == 200
            assert len(r_dd.json()["data"]["drive"]["drive_details"]) == 2

            # Charges list & detail
            r_ch = await client.get("/api/v1/cars/1/charges", headers=headers)
            assert r_ch.status_code == 200
            assert r_ch.json()["data"]["charges"][0]["charge_id"] == 20

            r_ch_det = await client.get("/api/v1/cars/1/charges/20", headers=headers)
            assert r_ch_det.status_code == 200
            assert len(r_ch_det.json()["data"]["charge"]["charge_details"]) == 1

            # Current charge: 404 when none active, 200 when active charging exists
            r_no_cur = await client.get("/api/v1/cars/1/charges/current", headers=headers)
            assert r_no_cur.status_code == 404
            async with sf() as db:
                db.add(
                    ChargingProcess(
                        id=21,
                        car_id=1,
                        start_date=datetime(2026, 6, 15, 11, 55, tzinfo=UTC),
                        end_date=None,
                        start_battery_level=75,
                        charge_energy_added=Decimal("2.500"),
                    )
                )
                await db.commit()
            r_cur = await client.get("/api/v1/cars/1/charges/current", headers=headers)
            assert r_cur.status_code == 200
            assert r_cur.json()["data"]["charge"]["is_charging"] is True

            # Updates
            r_upd = await client.get("/api/v1/cars/1/updates", headers=headers)
            assert r_upd.status_code == 200
            assert r_upd.json()["data"]["updates"] == []

            # Logging suspend / resume
            r_log = await client.get("/api/v1/cars/1/logging", headers=headers)
            assert r_log.status_code == 200
            assert r_log.json()["data"]["suspended"] is False

            r_susp = await client.put("/api/v1/cars/1/logging/suspend", headers=headers)
            assert r_susp.status_code == 200
            assert app.state.orchestrator.is_paused(1) is True
            assert (await client.get("/api/v1/cars/1/status", headers=headers)).json()["data"][
                "status"
            ]["state"] == "suspended"

            r_res = await client.put("/api/v1/cars/1/logging/resume", headers=headers)
            assert r_res.status_code == 200
            assert app.state.orchestrator.is_paused(1) is False

            assert (
                await client.put("/api/v1/cars/1/logging/unknown", headers=headers)
            ).status_code == 400

            # Cookie-authenticated unsafe PUT enforces CSRF while Bearer bypasses CSRF
            sec = app.state.web_security
            session_token, claims = sec.issue_session_token(
                subject="admin", token_version=1, ttl_s=3600
            )
            csrf_token = sec.issue_csrf_token(claims.jti)
            cookies = {"zeekrmate_session": session_token}

            r_cookie_no_csrf = await client.put(
                "/api/v1/cars/1/logging/suspend",
                cookies=cookies,
            )
            assert r_cookie_no_csrf.status_code == 403

            r_cookie_csrf = await client.put(
                "/api/v1/cars/1/logging/suspend",
                cookies=cookies,
                headers={"X-CSRF-Token": csrf_token},
            )
            assert r_cookie_csrf.status_code == 200
            assert app.state.orchestrator.is_paused(1) is True
    finally:
        await engine.dispose()
