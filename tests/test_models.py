"""Tests for SQLAlchemy ORM models and schema integrity."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError, InvalidRequestError
from sqlalchemy.orm import selectinload

from zeekrmate.db.base import Base, create_engine_and_sessionmaker
from zeekrmate.db.models import (
    Car,
    CarSettings,
    ChargingProcess,
    Drive,
    GeoFence,
    GlobalSettings,
    Position,
    State,
    ZeekrAccount,
)


@pytest.mark.asyncio
async def test_models_crud_and_constraints():
    engine, session_factory = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with session_factory() as session:
        settings = GlobalSettings()
        session.add(settings)

        account = ZeekrAccount(
            label="EU Secondary",
            username="secondary@example.com",
            country_code="ES",
            encrypted_password="enc-password",
            encrypted_apk_secrets="enc-secrets",
        )
        session.add(account)
        await session.flush()

        car_cfg = CarSettings(preset_key="zeekr_7x_lr", usable_kwh_new=Decimal("94.00"))
        session.add(car_cfg)
        await session.flush()

        car = Car(
            vin="L6T79Z1E000000001",
            name="Zeekr 7X LR",
            model="7X",
            trim_badging="Long Range",
            efficiency=0.153,
            settings_id=car_cfg.id,
            account_id=account.id,
        )
        session.add(car)
        await session.flush()

        pos = Position(
            car_id=car.id,
            date=datetime(2026, 12, 15, 10, 0, tzinfo=UTC),
            latitude=Decimal("40.416775"),
            longitude=Decimal("-3.703790"),
            battery_level=80,
            rated_battery_range_km=Decimal("480.00"),
            projected_100_range_km=Decimal("600.00"),
            aux_battery_voltage=Decimal("13.80"),
        )
        session.add(pos)

        drive = Drive(
            car_id=car.id,
            start_date=datetime(2026, 12, 15, 10, 0, tzinfo=UTC),
            zeekr_trip_id=101,
            source="live",
        )
        session.add(drive)

        gf = GeoFence(
            name="Casa",
            latitude=Decimal("40.416775"),
            longitude=Decimal("-3.703790"),
            radius=75,
            billing_type="per_kwh",
            cost_per_unit=Decimal("0.1500"),
        )
        session.add(gf)

        s1 = State(
            car_id=car.id,
            state="online",
            start_date=datetime(2026, 12, 15, 10, 0, tzinfo=UTC),
        )
        session.add(s1)
        await session.commit()
        car_id = car.id

        loaded_car = (
            await session.execute(select(Car).where(Car.vin == "L6T79Z1E000000001"))
        ).scalar_one()
        assert loaded_car.name == "Zeekr 7X LR"

        # Partial unique index ensures only one open state (end_date IS NULL) per car
        s2 = State(
            car_id=car.id,
            state="asleep",
            start_date=datetime(2026, 12, 15, 10, 5, tzinfo=UTC),
        )
        session.add(s2)
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

        # Partial unique index ensures only one open drive per car
        d2 = Drive(
            car_id=car_id,
            start_date=datetime(2026, 12, 15, 10, 10, tzinfo=UTC),
            source="live",
        )
        session.add(d2)
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

        # Duration check constraint rejects end_date < start_date on ChargingProcess
        bad_cp = ChargingProcess(
            car_id=car_id,
            start_date=datetime(2026, 12, 15, 11, 0, tzinfo=UTC),
            end_date=datetime(2026, 12, 15, 10, 0, tzinfo=UTC),
        )
        session.add(bad_cp)
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

    # Fresh session verifies lazy="raise" blocks implicit lazy loading while selectinload works
    async with session_factory() as session2:
        bare_car = (
            await session2.execute(select(Car).where(Car.vin == "L6T79Z1E000000001"))
        ).scalar_one()
        with pytest.raises(InvalidRequestError):
            _ = bare_car.settings

        eager_car = (
            await session2.execute(
                select(Car)
                .options(selectinload(Car.settings))
                .where(Car.vin == "L6T79Z1E000000001")
            )
        ).scalar_one()
        assert eager_car.settings.preset_key == "zeekr_7x_lr"

    await engine.dispose()


def test_alembic_sqlite_upgrade_downgrade_roundtrip(tmp_path: Path):
    db_file = tmp_path / "alembic_roundtrip.sqlite"
    url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    repo_root = Path(__file__).resolve().parents[1]
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)

    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")

    async def _check_schema() -> set[str]:
        engine, _ = create_engine_and_sessionmaker(url)
        try:
            async with engine.connect() as conn:
                return set(await conn.run_sync(lambda c: inspect(c).get_table_names()))
        finally:
            await engine.dispose()

    tables = asyncio.run(_check_schema())
    assert {"cars", "drives", "positions", "charging_processes", "charges", "web_users"} <= tables
