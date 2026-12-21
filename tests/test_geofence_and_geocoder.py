"""Tests for geofence spatial matching, charging cost calculation, and Nominatim caching."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
import respx
from sqlalchemy import select

from zeekrmate.db.base import Base, create_engine_and_sessionmaker
from zeekrmate.db.models import (
    Address,
    Car,
    CarSettings,
    Charge,
    ChargingProcess,
    GeoFence,
    GeoFenceHoliday,
    GeoFenceTariffRule,
    Position,
)
from zeekrmate.locations.geocoder import NominatimGeocoder
from zeekrmate.locations.geofence import (
    calculate_charge_cost,
    calculate_tou_charge_cost,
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


@pytest.mark.asyncio
async def test_tou_geofence_cost_with_midnight_boundary_holiday_and_scaling():
    """Verify TOU interval energy splitting, holiday rate, and wall-energy scaling."""
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with sf() as session:
        cfg = CarSettings(usable_kwh_new=Decimal("94.00"))
        session.add(cfg)
        await session.flush()
        car = Car(vin="VIN7X", name="7X", settings_id=cfg.id)
        session.add(car)
        await session.flush()

        pos = Position(
            car_id=car.id,
            date=datetime(2026, 12, 24, 22, 0, tzinfo=UTC),
            latitude=Decimal("40.416800"),
            longitude=Decimal("-3.703800"),
        )
        session.add(pos)
        await session.flush()

        # 2026-12-24 23:00 CET (UTC+1) -> 2026-12-25 01:00 CET (holiday!)
        # 22:00-23:00 UTC = 23:00-00:00 CET (Thursday Llano = 0.20)
        # 23:00-00:00 UTC = 00:00-01:00 CET (Friday 2026-12-25 Holiday Valle = 0.10)
        t0 = datetime(2026, 12, 24, 22, 0, tzinfo=UTC)
        t1 = datetime(2026, 12, 24, 23, 0, tzinfo=UTC)
        t2 = datetime(2026, 12, 25, 0, 0, tzinfo=UTC)

        cp = ChargingProcess(
            car_id=car.id,
            position_id=pos.id,
            start_date=t0,
            end_date=t2,
            charge_energy_added=Decimal("20.000"),
            charge_energy_used=Decimal("22.000"),  # 1.1x wall loss scaling
            duration_min=120,
        )
        session.add(cp)
        await session.flush()

        # 10 kWh added in Llano (23:00-00:00 CET), 10 kWh added in Holiday Valle (00:00-01:00 CET)
        session.add_all(
            [
                Charge(
                    charging_process_id=cp.id,
                    date=t0,
                    charge_energy_added=Decimal("0.000"),
                    charger_power=10.0,
                ),
                Charge(
                    charging_process_id=cp.id,
                    date=t1,
                    charge_energy_added=Decimal("10.000"),
                    charger_power=10.0,
                ),
                Charge(
                    charging_process_id=cp.id,
                    date=t2,
                    charge_energy_added=Decimal("20.000"),
                    charger_power=10.0,
                ),
            ]
        )

        gf = GeoFence(
            name="Casa TOU",
            latitude=Decimal("40.416775"),
            longitude=Decimal("-3.703790"),
            radius=100,
            billing_type="per_kwh",
            tariff_mode="tou",
            timezone="Europe/Madrid",
            cost_per_unit=Decimal("0.3000"),
            session_fee=Decimal("0.5000"),
            tariff_rules=[
                GeoFenceTariffRule(
                    name="Llano",
                    days_of_week="0,1,2,3,4",
                    start_minute=1320,  # 22:00
                    end_minute=1440,  # 24:00
                    cost_per_unit=Decimal("0.2000"),
                    priority=1,
                ),
                GeoFenceTariffRule(
                    name="Valle Festivo",
                    days_of_week="5,6,holiday",
                    start_minute=0,
                    end_minute=1440,
                    cost_per_unit=Decimal("0.1000"),
                    priority=0,
                ),
            ],
            holidays=[GeoFenceHoliday(holiday_date=date(2026, 12, 25), name="Navidad")],
        )
        session.add(gf)
        await session.flush()

        updated = await recalculate_geofence_costs(session, gf)
        assert updated == 1
        # Scaled: 11 kWh * 0.20 + 11 kWh * 0.10 + 0.50 = 2.20 + 1.10 + 0.50 = 3.80
        assert cp.cost == Decimal("3.80")

        # Fallback uniform split when no Charge samples exist
        uniform_cost = calculate_tou_charge_cost(
            gf,
            [],
            t0,
            t0 + timedelta(hours=2),
            Decimal("20.000"),
            120,
            tz_name="Europe/Madrid",
        )
        # 10 kWh * 0.20 + 10 kWh * 0.10 + 0.50 = 3.50
        assert uniform_cost == Decimal("3.50")

        # Seasonal 3.0TD check: January (High season) vs April (Low season) at 10:00-11:00 CET
        gf_30td = GeoFence(
            name="Empresa 3.0TD",
            latitude=Decimal("41.638060"),
            longitude=Decimal("-0.762950"),
            radius=100,
            billing_type="per_kwh",
            tariff_mode="tou",
            timezone="Europe/Madrid",
            cost_per_unit=Decimal("0.3000"),
            tariff_rules=[
                GeoFenceTariffRule(
                    name="P1 Alta",
                    days_of_week="0,1,2,3,4",
                    months="1,2,7,12",
                    start_minute=540,  # 09:00
                    end_minute=840,  # 14:00
                    cost_per_unit=Decimal("0.2400"),
                    priority=0,
                ),
                GeoFenceTariffRule(
                    name="P4 Baja",
                    days_of_week="0,1,2,3,4",
                    months="4,5,10",
                    start_minute=540,  # 09:00
                    end_minute=840,  # 14:00
                    cost_per_unit=Decimal("0.1400"),
                    priority=0,
                ),
            ],
        )
        # Monday 2026-01-12 10:00-11:00 CET (09:00-10:00 UTC) -> P1 = 0.24
        jan_cost = calculate_tou_charge_cost(
            gf_30td,
            [],
            datetime(2026, 1, 12, 9, 0, tzinfo=UTC),
            datetime(2026, 1, 12, 10, 0, tzinfo=UTC),
            Decimal("10.000"),
            60,
            tz_name="Europe/Madrid",
        )
        assert jan_cost == Decimal("2.40")
        # Monday 2026-04-13 10:00-11:00 CEST (08:00-09:00 UTC) -> P4 = 0.14
        apr_cost = calculate_tou_charge_cost(
            gf_30td,
            [],
            datetime(2026, 4, 13, 8, 0, tzinfo=UTC),
            datetime(2026, 4, 13, 9, 0, tzinfo=UTC),
            Decimal("10.000"),
            60,
            tz_name="Europe/Madrid",
        )
        assert apr_cost == Decimal("1.40")

    await engine.dispose()
