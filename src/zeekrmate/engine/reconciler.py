"""Journey Log backfill and post-drive reconciliation against Zeekr trip trackpoints."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zeekrmate.db.models import Car, Drive, Position, as_utc
from zeekrmate.locations.geocoder import NominatimGeocoder
from zeekrmate.locations.geofence import find_matching_geofence
from zeekrmate.zeekr.adapter import ZeekrAccountClient
from zeekrmate.zeekr.mapper import parse_journey_log, parse_trackpoints
from zeekrmate.zeekr.types import JourneySummary, TrackPoint

logger = structlog.get_logger(__name__)
_as_utc = as_utc


class JourneyReconciler:
    """Reconciles Zeekr Journey Log trips and GPS trackpoints into drives/positions."""

    def __init__(self, *, geocoder: NominatimGeocoder | None = None) -> None:
        self.geocoder = geocoder

    async def sync_vehicle_journeys(
        self,
        session: AsyncSession,
        adapter: ZeekrAccountClient,
        car: Car,
        *,
        days_back: int = 30,
        max_pages: int = 5,
        page_size: int = 50,
    ) -> int:
        """Fetch journey log pages, deduplicate, and enrich/create drives + trackpoints."""
        end_time_ms = 0
        synced_count = 0
        seen_trip_ids: set[int] = set()

        for page in range(1, max_pages + 1):
            raw = await adapter.get_journey_log(
                car.vin,
                page_size=page_size,
                current_page=page,
                days_back=days_back,
                end_time=end_time_ms,
            )
            trips = parse_journey_log(raw)
            if not trips:
                break

            trips.sort(key=lambda t: t.start_time, reverse=True)
            page_trip_ids = [t.trip_id for t in trips if t.trip_id not in seen_trip_ids]
            existing_ids: set[int] = set()
            if page_trip_ids:
                existing_rows = (
                    await session.execute(
                        select(Drive.zeekr_trip_id).where(
                            Drive.car_id == car.id,
                            Drive.zeekr_trip_id.in_(page_trip_ids),
                        )
                    )
                ).scalars()
                existing_ids = {tid for tid in existing_rows if tid is not None}

            for trip in trips:
                if trip.trip_id in seen_trip_ids:
                    continue
                seen_trip_ids.add(trip.trip_id)
                if trip.trip_id in existing_ids:
                    continue
                changed = await self._reconcile_single_trip(
                    session, adapter, car, trip, skip_id_check=True
                )
                if changed:
                    synced_count += 1

            if len(trips) < page_size:
                break
            oldest_start_ms = int(trips[-1].start_time.timestamp() * 1000)
            if oldest_start_ms <= 0:
                break
            end_time_ms = oldest_start_ms - 1

        await session.flush()
        return synced_count

    async def _reconcile_single_trip(
        self,
        session: AsyncSession,
        adapter: ZeekrAccountClient,
        car: Car,
        trip: JourneySummary,
        *,
        skip_id_check: bool = False,
    ) -> bool:
        if not skip_id_check:
            existing_by_id = (
                await session.execute(
                    select(Drive).where(Drive.car_id == car.id, Drive.zeekr_trip_id == trip.trip_id)
                )
            ).scalar_one_or_none()
            if existing_by_id is not None:
                return False

        # Match live drive within +-5 minutes of start_time
        window_start = trip.start_time - timedelta(minutes=5)
        window_end = trip.start_time + timedelta(minutes=5)
        candidates = (
            (
                await session.execute(
                    select(Drive)
                    .where(
                        Drive.car_id == car.id,
                        Drive.zeekr_trip_id.is_(None),
                        Drive.start_date >= window_start,
                        Drive.start_date <= window_end,
                    )
                    .order_by(Drive.start_date.asc())
                )
            )
            .scalars()
            .all()
        )
        matched_drive = candidates[0] if candidates else None

        trackpoints: list[TrackPoint] = []
        try:
            raw_pts = await adapter.get_trip_trackpoints(car.vin, trip.report_time, trip.trip_id)
            trackpoints = parse_trackpoints(raw_pts)
        except Exception as exc:
            logger.debug(
                "trackpoints_fetch_failed", vin=car.vin, trip_id=trip.trip_id, err=str(exc)
            )

        if matched_drive is not None:
            return await self._enrich_live_drive(session, matched_drive, trip, trackpoints)

        return await self._create_backfilled_drive(session, car, trip, trackpoints)

    async def _enrich_live_drive(
        self,
        session: AsyncSession,
        drive: Drive,
        trip: JourneySummary,
        trackpoints: list[TrackPoint],
    ) -> bool:
        drive.zeekr_trip_id = trip.trip_id
        drive.zeekr_report_time = trip.report_time
        drive.consumption_kwh_per_100km = trip.consumption_kwh_per_100km
        drive.regeneration_wh = trip.regeneration_wh
        drive.avg_speed_kmh = trip.avg_speed_kmh
        if trip.distance_km is not None and (drive.distance is None or drive.distance == 0):
            drive.distance = trip.distance_km
        if trip.start_odometer_km is not None and drive.start_km is None:
            drive.start_km = trip.start_odometer_km
        if trip.end_odometer_km is not None and drive.end_km is None:
            drive.end_km = trip.end_odometer_km
        if trip.duration_s is not None and (drive.duration_min is None or drive.duration_min == 0):
            drive.duration_min = max(0, round(trip.duration_s / 60.0))
        drive.source = "reconciled"

        if trackpoints:
            existing_pos = (
                (await session.execute(select(Position.date).where(Position.drive_id == drive.id)))
                .scalars()
                .all()
            )
            existing_ts = {_as_utc(d) for d in existing_pos}
            speeds = []
            new_positions: list[Position] = []
            for pt in trackpoints:
                if pt.speed_kmh is not None:
                    speeds.append(round(pt.speed_kmh))
                if _as_utc(pt.timestamp) in existing_ts:
                    continue
                new_positions.append(
                    Position(
                        car_id=drive.car_id,
                        drive_id=drive.id,
                        date=pt.timestamp,
                        latitude=Decimal(f"{pt.latitude:.6f}"),
                        longitude=Decimal(f"{pt.longitude:.6f}"),
                        elevation=pt.elevation_m,
                        speed=round(pt.speed_kmh) if pt.speed_kmh is not None else None,
                    )
                )
            if new_positions:
                session.add_all(new_positions)
            if speeds and (drive.speed_max is None or max(speeds) > drive.speed_max):
                drive.speed_max = max(speeds)
        return True

    async def _create_backfilled_drive(
        self,
        session: AsyncSession,
        car: Car,
        trip: JourneySummary,
        trackpoints: list[TrackPoint],
    ) -> bool:
        start_lat = trackpoints[0].latitude if trackpoints else trip.start_lat
        start_lon = trackpoints[0].longitude if trackpoints else trip.start_lon
        end_lat = trackpoints[-1].latitude if trackpoints else trip.end_lat
        end_lon = trackpoints[-1].longitude if trackpoints else trip.end_lon

        start_gf = await find_matching_geofence(session, start_lat, start_lon)
        end_gf = await find_matching_geofence(session, end_lat, end_lon)

        start_addr = (
            await self.geocoder.reverse(session, start_lat, start_lon)
            if self.geocoder is not None
            else None
        )
        end_addr = (
            await self.geocoder.reverse(session, end_lat, end_lon)
            if self.geocoder is not None
            else None
        )

        speeds = [round(pt.speed_kmh) for pt in trackpoints if pt.speed_kmh is not None]
        drive = Drive(
            car_id=car.id,
            start_date=trip.start_time,
            end_date=trip.end_time,
            start_km=trip.start_odometer_km,
            end_km=trip.end_odometer_km,
            distance=trip.distance_km,
            duration_min=max(0, round((trip.duration_s or 0) / 60.0)),
            avg_speed_kmh=trip.avg_speed_kmh,
            speed_max=max(speeds) if speeds else None,
            start_address_id=start_addr.id if start_addr else None,
            end_address_id=end_addr.id if end_addr else None,
            start_geofence_id=start_gf.id if start_gf else None,
            end_geofence_id=end_gf.id if end_gf else None,
            zeekr_trip_id=trip.trip_id,
            zeekr_report_time=trip.report_time,
            consumption_kwh_per_100km=trip.consumption_kwh_per_100km,
            regeneration_wh=trip.regeneration_wh,
            source="journey_log",
        )
        session.add(drive)
        await session.flush()

        if trackpoints:
            created_positions = [
                Position(
                    car_id=car.id,
                    drive_id=drive.id,
                    date=pt.timestamp,
                    latitude=Decimal(f"{pt.latitude:.6f}"),
                    longitude=Decimal(f"{pt.longitude:.6f}"),
                    elevation=pt.elevation_m,
                    speed=round(pt.speed_kmh) if pt.speed_kmh is not None else None,
                )
                for pt in trackpoints
            ]
            session.add_all(created_positions)
            await session.flush()
            drive.start_position_id = created_positions[0].id
            drive.end_position_id = created_positions[-1].id
        elif start_lat is not None and start_lon is not None:
            p_start = Position(
                car_id=car.id,
                drive_id=drive.id,
                date=trip.start_time,
                latitude=Decimal(f"{start_lat:.6f}"),
                longitude=Decimal(f"{start_lon:.6f}"),
                odometer=trip.start_odometer_km,
            )
            session.add(p_start)
            await session.flush()
            drive.start_position_id = p_start.id
            if end_lat is not None and end_lon is not None:
                p_end = Position(
                    car_id=car.id,
                    drive_id=drive.id,
                    date=trip.end_time,
                    latitude=Decimal(f"{end_lat:.6f}"),
                    longitude=Decimal(f"{end_lon:.6f}"),
                    odometer=trip.end_odometer_km,
                )
                session.add(p_end)
                await session.flush()
                drive.end_position_id = p_end.id

        return True
