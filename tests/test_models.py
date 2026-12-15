"""Tests for SQLAlchemy ORM models and schema integrity."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from zeekrmate.db.base import Base, create_engine_and_sessionmaker
from zeekrmate.db.models import (
    Car,
    CarSettings,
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

    await engine.dispose()
