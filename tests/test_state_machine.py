"""Tests for VehicleStateTracker state transitions, drives, and charging integration."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from zeekrmate.db.base import Base, create_engine_and_sessionmaker
from zeekrmate.db.models import Car, CarSettings, Charge, ChargingProcess, Drive, GeoFence, State
from zeekrmate.engine.state_machine import VehicleStateTracker
from zeekrmate.zeekr.types import ChargingSnapshot, TelemetrySnapshot


def _snap(
    ts: datetime,
    *,
    usage_mode: str = "1",
    engine_status: str = "engine-off",
    odometer: float = 1000.0,
    soc: int = 80,
    is_charging: bool = False,
    lat: float = 40.416775,
    lon: float = -3.703790,
) -> TelemetrySnapshot:
    return TelemetrySnapshot(
        timestamp=ts,
        vin="VIN7X",
        usage_mode=usage_mode,
        engine_status=engine_status,
        latitude=lat,
        longitude=lon,
        odometer_km=odometer,
        battery_level=soc,
        range_km=480.0,
        projected_100_range_km=600.0,
        projected_20_range_km=120.0,
        avg_consumption_kwh_100km=16.0,
        interior_temp_c=21.0,
        outside_temp_c=18.0,
        aux_battery_voltage=13.9,
        is_climate_on=False,
        plugged_in=is_charging,
        is_charging=is_charging,
        charger_state="2" if is_charging else "0",
        time_to_full_min=15 if is_charging else None,
        doors_open={"driver": False},
        trunk_open=False,
        tpms_bar={"fl": 2.7, "fr": 2.7, "rl": 2.8, "rr": 2.8},
        tpms_temp_c={"fl": 22.0, "fr": 22.0, "rl": 23.0, "rr": 23.0},
    )


@pytest.mark.asyncio
async def test_drive_segmentation_and_state_transitions():
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    t0 = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
    tracker = VehicleStateTracker(stop_hysteresis_s=60)

    async with sf() as session:
        cfg = CarSettings(usable_kwh_new=Decimal("94.00"))
        session.add(cfg)
        await session.flush()
        car = Car(vin="VIN7X", name="Zeekr 7X LR", settings_id=cfg.id)
        session.add(car)
        await session.flush()

        # 1. Asleep
        assert (
            await tracker.process_snapshot(session, car, cfg, _snap(t0, usage_mode="0")) == "asleep"
        )
        # 2. Driving start
        assert (
            await tracker.process_snapshot(
                session,
                car,
                cfg,
                _snap(
                    t0 + timedelta(minutes=1),
                    usage_mode="4",
                    engine_status="engine-running",
                    odometer=1000.2,
                ),
            )
            == "driving"
        )
        # 3. Still driving 2 min later
        assert (
            await tracker.process_snapshot(
                session,
                car,
                cfg,
                _snap(
                    t0 + timedelta(minutes=3),
                    usage_mode="4",
                    engine_status="engine-running",
                    odometer=1003.2,
                    lat=40.430000,
                    lon=-3.700000,
                ),
            )
            == "driving"
        )
        # 4. Brief stop within hysteresis (30s) -> stays driving
        assert (
            await tracker.process_snapshot(
                session,
                car,
                cfg,
                _snap(
                    t0 + timedelta(minutes=3, seconds=30),
                    usage_mode="1",
                    engine_status="engine-off",
                    odometer=1003.2,
                    lat=40.430000,
                    lon=-3.700000,
                ),
            )
            == "driving"
        )
        # 5. Parked beyond hysteresis (90s later) -> closes drive
        assert (
            await tracker.process_snapshot(
                session,
                car,
                cfg,
                _snap(
                    t0 + timedelta(minutes=5),
                    usage_mode="1",
                    engine_status="engine-off",
                    odometer=1003.2,
                    lat=40.430000,
                    lon=-3.700000,
                ),
            )
            == "online"
        )
        await session.commit()

        drives = (await session.execute(select(Drive))).scalars().all()
        assert len(drives) == 1
        assert drives[0].distance == pytest.approx(3.0, abs=0.05)
        assert drives[0].end_date is not None

        states = (await session.execute(select(State).order_by(State.start_date))).scalars().all()
        assert [s.state for s in states] == ["asleep", "driving", "online"]
        assert states[-1].end_date is None

    await engine.dispose()


@pytest.mark.asyncio
async def test_charging_trapezoidal_energy_and_cost():
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    t0 = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
    tracker = VehicleStateTracker()

    async with sf() as session:
        cfg = CarSettings(usable_kwh_new=Decimal("94.00"))
        session.add(cfg)
        await session.flush()
        car = Car(vin="VIN7X", name="Zeekr 7X LR", settings_id=cfg.id)
        session.add(car)
        gf = GeoFence(
            name="Ionity 800V",
            latitude=Decimal("40.416775"),
            longitude=Decimal("-3.703790"),
            radius=100,
            billing_type="per_kwh",
            cost_per_unit=Decimal("0.5000"),
            session_fee=Decimal("0.0000"),
        )
        session.add(gf)
        await session.flush()

        # t0: 200 kW DC
        c1 = ChargingSnapshot(
            timestamp=t0,
            charge_power_kw=200.0,
            charge_voltage_v=760.0,
            charge_current_a=263.0,
            charge_speed_kmh=1100.0,
            charger_phases=None,
            is_dc_fast=True,
            raw_charger_state="2",
        )
        assert (
            await tracker.process_snapshot(
                session, car, cfg, _snap(t0, is_charging=True, soc=20), c1
            )
            == "charging"
        )

        # t0 + 15 min (0.25h): 300 kW -> avg 250 kW * 0.25h = 62.5 kWh
        t1 = t0 + timedelta(minutes=15)
        c2 = ChargingSnapshot(
            timestamp=t1,
            charge_power_kw=300.0,
            charge_voltage_v=790.0,
            charge_current_a=380.0,
            charge_speed_kmh=1600.0,
            charger_phases=None,
            is_dc_fast=True,
            raw_charger_state="2",
        )
        assert (
            await tracker.process_snapshot(
                session, car, cfg, _snap(t1, is_charging=True, soc=86), c2
            )
            == "charging"
        )

        # t0 + 16 min: unplugged -> online & close charge
        t2 = t0 + timedelta(minutes=16)
        assert (
            await tracker.process_snapshot(
                session, car, cfg, _snap(t2, is_charging=False, soc=86), None
            )
            == "online"
        )
        await session.commit()

        cps = (await session.execute(select(ChargingProcess))).scalars().all()
        assert len(cps) == 1
        assert float(cps[0].charge_energy_added) == pytest.approx(62.5, abs=0.05)
        assert cps[0].cost == Decimal("31.25")
        charges = (await session.execute(select(Charge))).scalars().all()
        assert len(charges) == 2
        assert charges[0].fast_charger_present is True
        assert charges[0].charger_phases is None

    await engine.dispose()
