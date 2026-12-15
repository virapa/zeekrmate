"""Tests for JourneyReconciler backfill and live-drive deduplication."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from zeekrmate.db.base import Base, create_engine_and_sessionmaker
from zeekrmate.db.models import Car, CarSettings, Drive, Position
from zeekrmate.engine.reconciler import JourneyReconciler


class FakeJourneyAdapter:
    def __init__(self, log_payload, trackpoints_payload):
        self.log_payload = log_payload
        self.trackpoints_payload = trackpoints_payload

    async def get_journey_log(self, vin: str, **kwargs):
        if kwargs.get("current_page", 1) > 1:
            return {"data": []}
        return self.log_payload

    async def get_trip_trackpoints(self, vin: str, report_time: int, trip_id: int):
        return self.trackpoints_payload


@pytest.mark.asyncio
async def test_reconciler_deduplicates_live_drive_and_backfills_new_trip():
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Trip 1 starts at 2025-12-15 10:00Z (1765792800000 ms), matches live drive at 10:02Z
    # Trip 2 starts at 2025-12-14 08:00Z (1765699200000 ms), backfilled from history
    log_payload = {
        "total": 2,
        "data": [
            {
                "tripId": 5001,
                "reportTime": 1765794600000,
                "startTime": 1765792800000,
                "endTime": 1765794600000,
                "traveledDistance": 25.4,
                "avgSpeed": 50.8,
                "electricConsumption": 15.1,
                "electricRegeneration": 980,
                "startOdometer": 1000.0,
                "endOdometer": 1025.4,
            },
            {
                "tripId": 5000,
                "reportTime": 1765701000000,
                "startTime": 1765699200000,
                "endTime": 1765701000000,
                "traveledDistance": 12.0,
                "avgSpeed": 40.0,
                "electricConsumption": 16.5,
                "electricRegeneration": 400,
                "startOdometer": 988.0,
                "endOdometer": 1000.0,
            },
        ],
    }
    trackpoints = {
        "trackPoints": [
            {"createTime": 1765699200000, "latitude": 40.41, "longitude": -3.70, "speed": 30},
            {"createTime": 1765701000000, "latitude": 40.45, "longitude": -3.68, "speed": 0},
        ]
    }

    async with sf() as session:
        cfg = CarSettings()
        session.add(cfg)
        await session.flush()
        car = Car(vin="VIN7X", name="7X", settings_id=cfg.id)
        session.add(car)
        await session.flush()

        live_drive = Drive(
            car_id=car.id,
            start_date=datetime.fromtimestamp(1765792800, tz=UTC),
            end_date=datetime.fromtimestamp(1765794600, tz=UTC),
            source="live",
        )
        session.add(live_drive)
        await session.flush()

        reconciler = JourneyReconciler()
        adapter = FakeJourneyAdapter(log_payload, trackpoints)
        synced = await reconciler.sync_vehicle_journeys(session, adapter, car)
        assert synced == 2

        # Re-running must be idempotent (0 new changes)
        synced_again = await reconciler.sync_vehicle_journeys(session, adapter, car)
        assert synced_again == 0

        drives = (await session.execute(select(Drive).order_by(Drive.start_date))).scalars().all()
        assert len(drives) == 2
        assert drives[0].source == "journey_log"
        assert drives[0].zeekr_trip_id == 5000
        assert drives[1].source == "reconciled"
        assert drives[1].zeekr_trip_id == 5001
        assert drives[1].regeneration_wh == 980.0

        positions = (await session.execute(select(Position))).scalars().all()
        assert len(positions) >= 2

    await engine.dispose()
