"""Integration tests validating PostgreSQL migrations, SQL functions, and Grafana queries."""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text

from zeekrmate.db.base import create_engine_and_sessionmaker
from zeekrmate.db.models import (
    Car,
    CarSettings,
    Charge,
    ChargingProcess,
    Drive,
    GeoFence,
    Position,
    State,
)

DASHBOARDS_DIR = Path(__file__).resolve().parents[2] / "grafana" / "dashboards"


def _db_url() -> str:
    return os.environ.get(
        "TEST_DATABASE_URL",
        "postgresql+asyncpg://zeekrmate:secret@127.0.0.1:5432/zeekrmate",
    )


def _render_grafana_sql(
    raw_sql: str,
    *,
    car_id: int,
    drive_id: int,
    cp_id: int,
) -> str:
    sql = raw_sql
    sql = re.sub(r"\$__time\(([^)]+)\)", r"\1 AS time", sql)
    sql = re.sub(
        r"\$__timeFilter\(([^)]+)\)",
        r"\1 >= NOW() - INTERVAL '365 days'",
        sql,
    )
    sql = sql.replace("$car_id", str(car_id))
    sql = sql.replace("$drive_id", str(drive_id))
    sql = sql.replace("$charging_process_id", str(cp_id))
    sql = sql.replace("$length_unit", "km")
    sql = sql.replace("$temp_unit", "C")
    sql = sql.replace("$preferred_range", "rated")
    return sql


@pytest.mark.asyncio
async def test_postgres_functions_and_all_grafana_dashboards():
    engine, sf = create_engine_and_sessionmaker(_db_url())
    try:
        async with sf() as session:
            # 1. Verify PostgreSQL helper functions
            km_to_mi = (
                await session.execute(text("SELECT convert_km(160.934::numeric, 'mi')"))
            ).scalar_one()
            assert float(km_to_mi) == pytest.approx(100.0, abs=0.1)

            c_to_f = (
                await session.execute(text("SELECT convert_celsius(20.0::numeric, 'F')"))
            ).scalar_one()
            assert float(c_to_f) == pytest.approx(68.0, abs=0.1)

            # 2. Seed realistic Zeekr 7X Long Range sample inside a nested transaction / cleanup
            cfg = CarSettings(preset_key="zeekr_7x_lr", usable_kwh_new=Decimal("94.00"))
            session.add(cfg)
            await session.flush()

            car = Car(
                vin="L6T79Z1E_ITEST_7X",
                name="Zeekr 7X LR Test",
                model="7X",
                trim_badging="Long Range",
                efficiency=0.153,
                settings_id=cfg.id,
            )
            session.add(car)
            await session.flush()

            t0 = datetime.now(UTC) - timedelta(hours=3)
            gf = GeoFence(
                name="Ionity Test",
                latitude=Decimal("40.416775"),
                longitude=Decimal("-3.703790"),
                radius=100,
                billing_type="per_kwh",
                cost_per_unit=Decimal("0.4900"),
            )
            session.add(gf)
            await session.flush()

            drive = Drive(
                car_id=car.id,
                start_date=t0,
                end_date=t0 + timedelta(minutes=25),
                start_km=1000.0,
                end_km=1030.0,
                distance=30.0,
                duration_min=25,
                speed_max=120,
                avg_speed_kmh=72.0,
                inside_temp_avg=Decimal("21.00"),
                consumption_kwh_per_100km=15.4,
                regeneration_wh=1200.0,
                start_geofence_id=gf.id,
                source="reconciled",
            )
            session.add(drive)
            await session.flush()

            pos = Position(
                car_id=car.id,
                drive_id=drive.id,
                date=t0 + timedelta(minutes=10),
                latitude=Decimal("40.416775"),
                longitude=Decimal("-3.703790"),
                speed=80,
                odometer=1015.0,
                battery_level=78,
                rated_battery_range_km=Decimal("475.00"),
                ideal_battery_range_km=Decimal("479.00"),
                projected_100_range_km=Decimal("615.00"),
                inside_temp=Decimal("21.00"),
                aux_battery_voltage=Decimal("13.85"),
                tpms_pressure_fl=Decimal("2.70"),
                tpms_pressure_fr=Decimal("2.70"),
                tpms_pressure_rl=Decimal("2.80"),
                tpms_pressure_rr=Decimal("2.80"),
            )
            session.add(pos)
            await session.flush()

            cp = ChargingProcess(
                car_id=car.id,
                position_id=pos.id,
                geofence_id=gf.id,
                start_date=t0 + timedelta(minutes=30),
                end_date=t0 + timedelta(minutes=45),
                charge_energy_added=Decimal("45.000"),
                charge_energy_used=Decimal("47.000"),
                start_battery_level=30,
                end_battery_level=78,
                duration_min=15,
                cost=Decimal("23.03"),
            )
            session.add(cp)
            await session.flush()

            session.add(
                Charge(
                    charging_process_id=cp.id,
                    date=t0 + timedelta(minutes=35),
                    battery_level=55,
                    charge_energy_added=Decimal("22.500"),
                    charger_power=320.0,
                    charger_voltage=780.0,
                    charger_actual_current=410.0,
                    fast_charger_present=True,
                )
            )
            session.add(State(car_id=car.id, state="online", start_date=t0 + timedelta(minutes=45)))
            await session.flush()

            dashboard_files = sorted(DASHBOARDS_DIR.rglob("*.json"))
            assert len(dashboard_files) == 15

            for dash_path in dashboard_files:
                data = json.loads(dash_path.read_text(encoding="utf-8"))
                for panel in data.get("panels", []):
                    for target in panel.get("targets", []):
                        rendered = _render_grafana_sql(
                            target["rawSql"],
                            car_id=car.id,
                            drive_id=drive.id,
                            cp_id=cp.id,
                        )
                        res = await session.execute(text(rendered))
                        res.fetchall()

            await session.rollback()
    finally:
        await engine.dispose()
