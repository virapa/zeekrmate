"""Tests for geofence spatial matching, charging cost calculation, and Nominatim caching."""

from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
import respx
from sqlalchemy import select

from zeekrmate.db.base import Base, create_engine_and_sessionmaker
from zeekrmate.db.models import Address, Car, CarSettings, ChargingProcess, GeoFence, Position
from zeekrmate.locations.geocoder import NominatimGeocoder
from zeekrmate.locations.geofence import (
    calculate_charge_cost,
    find_matching_geofence,
    haversine_meters,
    recalculate_geofence_costs,
)


def test_haversine_and_cost_calculation():
    # Madrid Sol to ~50m away
    d = haversine_meters(40.416775, -3.703790, 40.417100, -3.703790)
    assert 30.0 < d < 45.0

    gf_kwh = GeoFence(
        name="Casa",
        latitude=Decimal("40.416775"),
        longitude=Decimal("-3.703790"),
        radius=50,
        billing_type="per_kwh",
        cost_per_unit=Decimal("0.15"),
        session_fee=Decimal("0.50"),
    )
    assert calculate_charge_cost(gf_kwh, Decimal("40.00"), 120) == Decimal("6.50")

    gf_min = GeoFence(
        name="Parking",
        latitude=Decimal("40.416775"),
        longitude=Decimal("-3.703790"),
        radius=50,
        billing_type="per_minute",
        cost_per_unit=Decimal("0.10"),
        session_fee=None,
    )
    assert calculate_charge_cost(gf_min, Decimal("10.00"), 45) == Decimal("4.50")


@pytest.mark.asyncio
async def test_geofence_matching_and_cost_recalculation():
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with sf() as session:
        cfg = CarSettings()
        session.add(cfg)
        await session.flush()
        car = Car(vin="VIN7X", name="7X", settings_id=cfg.id)
        session.add(car)
        await session.flush()

        pos = Position(
            car_id=car.id,
            date=datetime(2026, 12, 15, 10, 0, tzinfo=UTC),
            latitude=Decimal("40.416800"),
            longitude=Decimal("-3.703800"),
        )
        session.add(pos)
        await session.flush()

        cp = ChargingProcess(
            car_id=car.id,
            position_id=pos.id,
            start_date=datetime(2026, 12, 15, 10, 0, tzinfo=UTC),
            end_date=datetime(2026, 12, 15, 11, 0, tzinfo=UTC),
            charge_energy_added=Decimal("50.000"),
            charge_energy_used=Decimal("52.000"),
            duration_min=60,
        )
        session.add(cp)

        gf = GeoFence(
            name="Casa",
            latitude=Decimal("40.416775"),
            longitude=Decimal("-3.703790"),
            radius=100,
            billing_type="per_kwh",
            cost_per_unit=Decimal("0.2000"),
            session_fee=Decimal("1.0000"),
        )
        session.add(gf)
        await session.flush()

        matched = await find_matching_geofence(session, 40.416800, -3.703800)
        assert matched is not None
        assert matched.name == "Casa"

        updated = await recalculate_geofence_costs(session, gf)
        assert updated == 1
        assert cp.geofence_id == gf.id
        assert cp.cost == Decimal("11.40")

    await engine.dispose()


@pytest.mark.asyncio
async def test_nominatim_geocoder_cache_and_http():
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    with respx.mock(assert_all_called=True) as mock:
        route = mock.get("https://nominatim.openstreetmap.org/reverse").mock(
            return_value=httpx.Response(
                200,
                json={
                    "osm_id": 123456,
                    "osm_type": "way",
                    "display_name": "Calle Mayor 1, Madrid, España",
                    "address": {
                        "road": "Calle Mayor",
                        "house_number": "1",
                        "city": "Madrid",
                        "country": "España",
                    },
                },
            )
        )

        geocoder = NominatimGeocoder(min_interval_s=0.0)
        async with sf() as session:
            addr1 = await geocoder.reverse(session, 40.416775, -3.703790)
            assert addr1 is not None
            assert addr1.city == "Madrid"
            await session.commit()

            # Second nearby call (<30m) must hit DB cache without extra HTTP call
            addr2 = await geocoder.reverse(session, 40.416780, -3.703795)
            assert addr2 is not None
            assert addr2.id == addr1.id
            assert route.call_count == 1
            all_addrs = (await session.execute(select(Address))).scalars().all()
            assert len(all_addrs) == 1

        assert geocoder._owned_client is not None
        assert not geocoder._owned_client.is_closed
        owned_ref = geocoder._owned_client
        await geocoder.aclose()
        assert owned_ref.is_closed
        assert geocoder._owned_client is None

    await engine.dispose()
