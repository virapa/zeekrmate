"""Vehicle operational state machine, drive/charge segmentation, and energy math."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zeekrmate.db.models import (
    Car,
    CarSettings,
    Charge,
    ChargingProcess,
    Drive,
    GeoFence,
    Position,
    State,
    as_utc,
)
from zeekrmate.locations.geocoder import NominatimGeocoder
from zeekrmate.locations.geofence import (
    calculate_charge_cost,
    calculate_tou_charge_cost,
    find_matching_geofence,
    haversine_meters,
)
from zeekrmate.zeekr.types import ChargingSnapshot, TelemetrySnapshot


def _dec(val: float | None, places: str = "0.01") -> Decimal | None:
    if val is None:
        return None
    return Decimal(str(val)).quantize(Decimal(places), rounding=ROUND_HALF_UP)


_as_utc = as_utc


def compute_ideal_range_km(
    snapshot: TelemetrySnapshot,
    car: Car | None = None,
    car_settings: CarSettings | None = None,
) -> Decimal | None:
    """Compute ideal WLTP range from car efficiency/capacity, with projection fallback."""
    if (
        car is not None
        and car_settings is not None
        and car.efficiency is not None
        and car.efficiency > 0
        and car_settings.usable_kwh_new is not None
        and car_settings.usable_kwh_new > 0
        and snapshot.battery_level is not None
    ):
        full_ideal_km = float(car_settings.usable_kwh_new) / float(car.efficiency)
        return _dec((full_ideal_km * snapshot.battery_level) / 100.0, "0.01")
    if snapshot.projected_100_range_km is not None and snapshot.battery_level is not None:
        ideal = (snapshot.projected_100_range_km * snapshot.battery_level) / 100.0
        return _dec(ideal, "0.01")
    return _dec(snapshot.range_km, "0.01")


MAX_PLAUSIBLE_SPEED_KMH = 260


def derive_speed_kmh(
    prev: TelemetrySnapshot | None,
    curr: TelemetrySnapshot,
) -> int | None:
    """Estimate instantaneous speed in km/h from GPS deltas (preferred) or odometer."""
    if prev is None:
        return 0 if curr.engine_status != "engine-running" else None
    dt_s = (curr.timestamp - prev.timestamp).total_seconds()
    if dt_s <= 0:
        return None
    # Prefer GPS coordinates (meter precision) over integer-rounded odometer
    if (
        curr.latitude is not None
        and curr.longitude is not None
        and prev.latitude is not None
        and prev.longitude is not None
    ):
        dist_m = haversine_meters(prev.latitude, prev.longitude, curr.latitude, curr.longitude)
        if dist_m > 5.0:
            speed = round(((dist_m / 1000.0) / dt_s) * 3600.0)
            return speed if speed <= MAX_PLAUSIBLE_SPEED_KMH else None
    if (
        curr.odometer_km is not None
        and prev.odometer_km is not None
        and curr.odometer_km >= prev.odometer_km
    ):
        delta_km = curr.odometer_km - prev.odometer_km
        if delta_km > 0:
            speed = round((delta_km / dt_s) * 3600.0)
            return speed if speed <= MAX_PLAUSIBLE_SPEED_KMH else None
    return 0


def _motion_signature(
    snapshot: TelemetrySnapshot,
) -> tuple[float | None, float | None, float | None]:
    lat = round(snapshot.latitude, 6) if snapshot.latitude is not None else None
    lon = round(snapshot.longitude, 6) if snapshot.longitude is not None else None
    return (lat, lon, snapshot.odometer_km)


@dataclass
class TrackerRuntime:
    """In-memory runtime context for a single vehicle."""

    current_state: str | None = None
    state_since: datetime | None = None
    last_snapshot: TelemetrySnapshot | None = None
    last_motion_snapshot: TelemetrySnapshot | None = None
    last_charging_snapshot: ChargingSnapshot | None = None
    last_geofence_name: str | None = None
    last_speed_kmh: int | None = None
    idle_since: datetime | None = None
    stale_count: int = 0
    active_drive_id: int | None = None
    last_moving_at: datetime | None = None
    active_charging_id: int | None = None
    charge_energy_kwh: float = 0.0
    last_charge_power_kw: float | None = None
    last_charge_ts: datetime | None = None
    pending_reconciliation: bool = False
    rehydrated: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


class VehicleStateTracker:
    """Processes telemetry snapshots into PostgreSQL states, drives, positions, and charges."""

    def __init__(
        self,
        *,
        geocoder: NominatimGeocoder | None = None,
        stop_hysteresis_s: int = 120,
        max_stale_updates: int = 3,
        tz_name: str = "Europe/Madrid",
    ) -> None:
        self.geocoder = geocoder
        self.stop_hysteresis_s = stop_hysteresis_s
        self.max_stale_updates = max_stale_updates
        self.tz_name = tz_name
        self.runtimes: dict[int, TrackerRuntime] = {}

    def get_runtime(self, car_id: int) -> TrackerRuntime:
        """Return or initialize TrackerRuntime for car_id."""
        return self.runtimes.setdefault(car_id, TrackerRuntime())

    def _is_actively_driving(
        self,
        snapshot: TelemetrySnapshot,
        rt: TrackerRuntime,
    ) -> bool:
        """Return True when telemetry shows active propulsion or movement."""
        if snapshot.is_charging:
            return False
        moved = (
            rt.last_snapshot is not None
            and snapshot.odometer_km is not None
            and rt.last_snapshot.odometer_km is not None
            and (snapshot.odometer_km - rt.last_snapshot.odometer_km) >= 0.05
        )
        return snapshot.engine_status == "engine-running" or snapshot.usage_mode == "13" or moved

    def classify_state(
        self,
        snapshot: TelemetrySnapshot,
        rt: TrackerRuntime,
        car_settings: CarSettings,
        *,
        actively_driving: bool | None = None,
    ) -> str:
        """Determine operational state without waking a sleeping vehicle."""
        if snapshot.is_charging:
            return "charging"

        if actively_driving is None:
            actively_driving = self._is_actively_driving(snapshot, rt)
        if actively_driving:
            return "driving"

        if snapshot.usage_mode == "0":
            return "asleep"

        # Stay in driving briefly during stop hysteresis (e.g. traffic lights)
        if rt.active_drive_id is not None and rt.last_moving_at is not None:
            since_move = (snapshot.timestamp - rt.last_moving_at).total_seconds()
            if since_move < self.stop_hysteresis_s:
                return "driving"

        if rt.idle_since is not None:
            idle_min = (snapshot.timestamp - rt.idle_since).total_seconds() / 60.0
            if idle_min >= car_settings.suspend_after_idle_min:
                return "asleep"

        return "online"

    def recommended_poll_seconds(self, state: str, car_settings: CarSettings) -> int:
        """Select adaptive polling interval based on current state."""
        if state in {"driving", "charging"}:
            return max(5, car_settings.poll_active_s)
        if state == "online":
            return max(15, car_settings.poll_online_s)
        return max(30, car_settings.poll_asleep_s)

    async def handle_poll_failure(
        self,
        session: AsyncSession,
        car: Car,
        *,
        now: datetime | None = None,
    ) -> str:
        """Increment stale counter and transition to offline after max_stale_updates."""
        ts = now or datetime.now(UTC)
        rt = self.get_runtime(car.id)
        rt.stale_count += 1
        if rt.stale_count > self.max_stale_updates:
            await self._transition_state(session, car.id, "offline", ts)
            rt.current_state = "offline"
        return rt.current_state or "offline"

    async def process_snapshot(
        self,
        session: AsyncSession,
        car: Car,
        car_settings: CarSettings,
        snapshot: TelemetrySnapshot,
        charging: ChargingSnapshot | None = None,
    ) -> str:
        """Persist state transitions, positions, drives, and charging records."""
        rt = self.get_runtime(car.id)
        rt.stale_count = 0

        actively_driving = self._is_actively_driving(snapshot, rt)

        if snapshot.usage_mode == "0" or actively_driving or snapshot.is_charging:
            rt.idle_since = None
        elif rt.idle_since is None:
            rt.idle_since = snapshot.timestamp

        new_state = self.classify_state(
            snapshot,
            rt,
            car_settings,
            actively_driving=actively_driving,
        )
        await self._transition_state(session, car.id, new_state, snapshot.timestamp)

        geofence = await find_matching_geofence(session, snapshot.latitude, snapshot.longitude)
        rt.last_geofence_name = geofence.name if geofence else None

        if rt.last_motion_snapshot is None:
            speed = derive_speed_kmh(rt.last_snapshot, snapshot)
            rt.last_motion_snapshot = snapshot
        elif _motion_signature(snapshot) != _motion_signature(rt.last_motion_snapshot):
            speed = derive_speed_kmh(rt.last_motion_snapshot, snapshot)
            rt.last_motion_snapshot = snapshot
        else:
            # Cloud returned a cached position/odometer sample; keep last_motion_snapshot
            # so the next real update divides distance by the true elapsed interval.
            cached_age_s = (snapshot.timestamp - rt.last_motion_snapshot.timestamp).total_seconds()
            speed = None if (new_state == "driving" and cached_age_s < 90) else 0
        rt.last_speed_kmh = speed

        # Rehydrate open Drive / ChargingProcess once across worker restarts or reloads
        if not rt.rehydrated:
            if rt.active_charging_id is None:
                open_cp = (
                    await session.execute(
                        select(ChargingProcess)
                        .where(
                            ChargingProcess.car_id == car.id,
                            ChargingProcess.end_date.is_(None),
                        )
                        .order_by(ChargingProcess.start_date.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if open_cp is not None:
                    rt.active_charging_id = open_cp.id
                    rt.charge_energy_kwh = float(open_cp.charge_energy_added or 0.0)
                    last_chg = (
                        await session.execute(
                            select(Charge)
                            .where(Charge.charging_process_id == open_cp.id)
                            .order_by(Charge.date.desc())
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    if last_chg is not None:
                        rt.last_charge_ts = _as_utc(last_chg.date)
                        rt.last_charge_power_kw = (
                            float(last_chg.charger_power)
                            if last_chg.charger_power is not None
                            else None
                        )

            if rt.active_drive_id is None:
                open_drive = (
                    await session.execute(
                        select(Drive)
                        .where(Drive.car_id == car.id, Drive.end_date.is_(None))
                        .order_by(Drive.start_date.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if open_drive is not None:
                    rt.active_drive_id = open_drive.id
                    rt.last_moving_at = _as_utc(open_drive.start_date)

            rt.rehydrated = True

        # Close active charging if we are no longer charging
        if rt.active_charging_id is not None and new_state != "charging":
            await self._close_charging(session, car, car_settings, snapshot, geofence)

        # Close active drive if we left driving state (after hysteresis elapsed)
        if rt.active_drive_id is not None and new_state != "driving":
            await self._close_drive(session, car, snapshot, geofence, car_settings)
            rt.last_motion_snapshot = snapshot

        position: Position | None = None
        if snapshot.latitude is not None and snapshot.longitude is not None:
            position = await self._create_position(
                session,
                car,
                car_settings,
                snapshot,
                speed=speed,
                drive_id=rt.active_drive_id if new_state == "driving" else None,
            )

        if new_state == "driving":
            # Only advance last_moving_at on real driving telemetry; otherwise frequent
            # parked polls (e.g. every 20s) reset the hysteresis timer indefinitely.
            if actively_driving or rt.last_moving_at is None:
                rt.last_moving_at = snapshot.timestamp
            if rt.active_drive_id is None:
                await self._open_drive(session, car, car_settings, snapshot, position, geofence)
                if position is not None:
                    position.drive_id = rt.active_drive_id

        elif new_state == "charging":
            await self._handle_charging(
                session, car, car_settings, snapshot, charging, position, geofence
            )

        rt.current_state = new_state
        rt.last_snapshot = snapshot
        if charging is not None:
            rt.last_charging_snapshot = charging
        elif new_state != "charging":
            rt.last_charging_snapshot = None

        await session.flush()
        return new_state

    async def _transition_state(
        self,
        session: AsyncSession,
        car_id: int,
        new_state: str,
        ts: datetime,
    ) -> None:
        rt = self.get_runtime(car_id)
        if rt.current_state == new_state:
            return

        open_state = (
            await session.execute(
                select(State).where(State.car_id == car_id, State.end_date.is_(None))
            )
        ).scalar_one_or_none()
        if open_state is not None:
            open_start = _as_utc(open_state.start_date)
            ts_utc = _as_utc(ts)
            if open_state.state == new_state:
                rt.current_state = new_state
                rt.state_since = open_start
                return
            open_state.end_date = ts_utc if ts_utc >= open_start else open_start

        created = State(car_id=car_id, state=new_state, start_date=ts)
        session.add(created)
        await session.flush()
        rt.current_state = new_state
        rt.state_since = ts

    async def _create_position(
        self,
        session: AsyncSession,
        car: Car,
        car_settings: CarSettings,
        snapshot: TelemetrySnapshot,
        *,
        speed: int | None,
        drive_id: int | None,
    ) -> Position:
        pos = Position(
            car_id=car.id,
            drive_id=drive_id,
            date=snapshot.timestamp,
            latitude=_dec(snapshot.latitude, "0.000001") or Decimal("0"),
            longitude=_dec(snapshot.longitude, "0.000001") or Decimal("0"),
            speed=speed,
            odometer=snapshot.odometer_km,
            ideal_battery_range_km=compute_ideal_range_km(snapshot, car, car_settings),
            rated_battery_range_km=_dec(snapshot.range_km, "0.01"),
            projected_100_range_km=_dec(snapshot.projected_100_range_km, "0.01"),
            battery_level=snapshot.battery_level,
            usable_battery_level=snapshot.battery_level,
            outside_temp=_dec(snapshot.outside_temp_c, "0.01"),
            inside_temp=_dec(snapshot.interior_temp_c, "0.01"),
            is_climate_on=snapshot.is_climate_on,
            tpms_pressure_fl=_dec(snapshot.tpms_bar.get("fl"), "0.01"),
            tpms_pressure_fr=_dec(snapshot.tpms_bar.get("fr"), "0.01"),
            tpms_pressure_rl=_dec(snapshot.tpms_bar.get("rl"), "0.01"),
            tpms_pressure_rr=_dec(snapshot.tpms_bar.get("rr"), "0.01"),
            tpms_temp_fl=_dec(snapshot.tpms_temp_c.get("fl"), "0.01"),
            tpms_temp_fr=_dec(snapshot.tpms_temp_c.get("fr"), "0.01"),
            tpms_temp_rl=_dec(snapshot.tpms_temp_c.get("rl"), "0.01"),
            tpms_temp_rr=_dec(snapshot.tpms_temp_c.get("rr"), "0.01"),
            aux_battery_voltage=_dec(snapshot.aux_battery_voltage, "0.01"),
            usage_mode=snapshot.usage_mode,
            engine_status=snapshot.engine_status,
        )
        session.add(pos)
        await session.flush()
        return pos

    async def _open_drive(
        self,
        session: AsyncSession,
        car: Car,
        car_settings: CarSettings,
        snapshot: TelemetrySnapshot,
        position: Position | None,
        geofence: Any,
    ) -> None:
        rt = self.get_runtime(car.id)
        addr = (
            await self.geocoder.reverse(session, snapshot.latitude, snapshot.longitude)
            if self.geocoder is not None
            else None
        )
        ideal_km = compute_ideal_range_km(snapshot, car, car_settings)
        rated_km = _dec(snapshot.range_km, "0.01")
        drive = Drive(
            car_id=car.id,
            start_date=snapshot.timestamp,
            start_position_id=position.id if position else None,
            start_address_id=addr.id if addr else None,
            start_geofence_id=geofence.id if geofence else None,
            start_km=snapshot.odometer_km,
            start_ideal_range_km=ideal_km,
            start_rated_range_km=rated_km,
            source="live",
        )
        session.add(drive)
        await session.flush()
        rt.active_drive_id = drive.id
        rt.last_moving_at = snapshot.timestamp

    async def _close_drive(
        self,
        session: AsyncSession,
        car: Car,
        snapshot: TelemetrySnapshot,
        geofence: Any,
        car_settings: CarSettings | None = None,
    ) -> None:
        rt = self.get_runtime(car.id)
        if rt.active_drive_id is None:
            return
        drive = await session.get(Drive, rt.active_drive_id)
        if drive is None:
            rt.active_drive_id = None
            return

        # Detach trailing parked positions recorded while waiting out stop hysteresis
        if rt.last_moving_at is not None:
            cutoff = _as_utc(rt.last_moving_at)
            drive_positions = (
                (
                    await session.execute(
                        select(Position)
                        .where(Position.drive_id == drive.id)
                        .order_by(Position.date.desc(), Position.id.desc())
                    )
                )
                .scalars()
                .all()
            )
            trailing = []
            has_active = False
            for pos in drive_positions:
                if _as_utc(pos.date) > cutoff:
                    trailing.append(pos)
                else:
                    has_active = True
                    break
            if has_active and trailing:
                for pos in trailing:
                    pos.drive_id = None
                await session.flush()

        start_pos = (
            await session.execute(
                select(Position)
                .where(Position.drive_id == drive.id)
                .order_by(Position.date.asc(), Position.id.asc())
                .limit(1)
            )
        ).scalar_one_or_none()
        last_pos = (
            await session.execute(
                select(Position)
                .where(Position.drive_id == drive.id)
                .order_by(Position.date.desc(), Position.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        end_ts = _as_utc(last_pos.date) if last_pos is not None else _as_utc(snapshot.timestamp)
        end_lat = float(last_pos.latitude) if last_pos else snapshot.latitude
        end_lon = float(last_pos.longitude) if last_pos else snapshot.longitude

        addr = (
            await self.geocoder.reverse(session, end_lat, end_lon)
            if self.geocoder is not None
            else None
        )
        end_geofence = (
            await find_matching_geofence(session, end_lat, end_lon)
            if last_pos is not None
            else geofence
        )
        drive.end_date = end_ts
        drive.end_position_id = last_pos.id if last_pos else None
        drive.end_address_id = addr.id if addr else None
        drive.end_geofence_id = end_geofence.id if end_geofence else None
        drive.end_km = (
            last_pos.odometer
            if last_pos is not None and last_pos.odometer is not None
            else snapshot.odometer_km
        )
        drive.end_ideal_range_km = (
            last_pos.ideal_battery_range_km
            if last_pos
            else compute_ideal_range_km(snapshot, car, car_settings)
        )
        drive.end_rated_range_km = (
            last_pos.rated_battery_range_km if last_pos else _dec(snapshot.range_km, "0.01")
        )
        if drive.start_km is not None and drive.end_km is not None:
            drive.distance = round(max(0.0, drive.end_km - drive.start_km), 3)
        duration_s = max(0.0, (end_ts - _as_utc(drive.start_date)).total_seconds())
        drive.duration_min = max(0, round(duration_s / 60.0))

        if drive.distance is not None and drive.distance > 0 and duration_s > 0:
            drive.avg_speed_kmh = round((drive.distance / duration_s) * 3600.0, 1)

        if (
            drive.consumption_kwh_per_100km is None
            and drive.distance is not None
            and drive.distance >= 0.5
        ):
            start_soc = start_pos.battery_level if start_pos else None
            end_soc = last_pos.battery_level if last_pos else snapshot.battery_level
            usable_kwh = (
                float(car_settings.usable_kwh_new)
                if car_settings is not None and car_settings.usable_kwh_new is not None
                else None
            )
            if (
                usable_kwh is not None
                and usable_kwh > 0
                and start_soc is not None
                and end_soc is not None
                and start_soc > end_soc
            ):
                used_kwh = ((start_soc - end_soc) / 100.0) * usable_kwh
                drive.consumption_kwh_per_100km = round((used_kwh / drive.distance) * 100.0, 2)

        valid_speed = case(
            (
                Position.speed.is_not(None)
                & (Position.speed >= 0)
                & (Position.speed <= MAX_PLAUSIBLE_SPEED_KMH),
                Position.speed,
            ),
            else_=None,
        )
        max_speed, avg_in_temp, avg_out_temp = (
            await session.execute(
                select(
                    func.max(valid_speed),
                    func.avg(Position.inside_temp),
                    func.avg(Position.outside_temp),
                ).where(Position.drive_id == drive.id)
            )
        ).one()
        if max_speed is not None:
            drive.speed_max = int(max_speed)
        if avg_in_temp is not None:
            drive.inside_temp_avg = _dec(float(avg_in_temp), "0.01")
        if avg_out_temp is not None:
            drive.outside_temp_avg = _dec(float(avg_out_temp), "0.01")

        rt.active_drive_id = None
        rt.last_moving_at = None
        rt.pending_reconciliation = True

    async def _handle_charging(
        self,
        session: AsyncSession,
        car: Car,
        car_settings: CarSettings,
        snapshot: TelemetrySnapshot,
        charging: ChargingSnapshot | None,
        position: Position | None,
        geofence: Any,
    ) -> None:
        rt = self.get_runtime(car.id)
        if rt.active_charging_id is None:
            addr = (
                await self.geocoder.reverse(session, snapshot.latitude, snapshot.longitude)
                if self.geocoder is not None
                else None
            )
            cp = ChargingProcess(
                car_id=car.id,
                position_id=position.id if position else None,
                address_id=addr.id if addr else None,
                geofence_id=geofence.id if geofence else None,
                start_date=snapshot.timestamp,
                start_battery_level=snapshot.battery_level,
                end_battery_level=snapshot.battery_level,
                start_ideal_range_km=compute_ideal_range_km(snapshot, car, car_settings),
                start_rated_range_km=_dec(snapshot.range_km, "0.01"),
                charge_energy_added=Decimal("0.000"),
            )
            session.add(cp)
            await session.flush()
            rt.active_charging_id = cp.id
            rt.charge_energy_kwh = 0.0
            rt.last_charge_power_kw = charging.charge_power_kw if charging else 0.0
            rt.last_charge_ts = snapshot.timestamp
        else:
            cp = await session.get(ChargingProcess, rt.active_charging_id)

        if cp is None:
            return

        curr_power = charging.charge_power_kw if charging else 0.0
        if rt.last_charge_ts is not None and snapshot.timestamp > rt.last_charge_ts:
            dt_hours = (snapshot.timestamp - rt.last_charge_ts).total_seconds() / 3600.0
            prev_power = (
                rt.last_charge_power_kw if rt.last_charge_power_kw is not None else curr_power
            )
            rt.charge_energy_kwh += ((prev_power + curr_power) / 2.0) * dt_hours

        rt.last_charge_power_kw = curr_power
        rt.last_charge_ts = snapshot.timestamp

        charge_sample = Charge(
            charging_process_id=cp.id,
            date=snapshot.timestamp,
            battery_level=snapshot.battery_level,
            usable_battery_level=snapshot.battery_level,
            charge_energy_added=_dec(rt.charge_energy_kwh, "0.001") or Decimal("0.000"),
            charger_actual_current=charging.charge_current_a if charging else None,
            charger_phases=charging.charger_phases if charging else None,
            charger_power=curr_power,
            charger_voltage=charging.charge_voltage_v if charging else None,
            fast_charger_present=charging.is_dc_fast if charging else None,
            ideal_battery_range_km=compute_ideal_range_km(snapshot, car, car_settings),
            rated_battery_range_km=_dec(snapshot.range_km, "0.01"),
            outside_temp=_dec(snapshot.outside_temp_c, "0.01"),
            raw_charger_state=snapshot.charger_state,
        )
        session.add(charge_sample)

        cp.end_battery_level = snapshot.battery_level
        cp.end_ideal_range_km = compute_ideal_range_km(snapshot, car, car_settings)
        cp.end_rated_range_km = _dec(snapshot.range_km, "0.01")
        cp.charge_energy_added = _dec(rt.charge_energy_kwh, "0.001")
        cp.duration_min = max(
            0,
            round((_as_utc(snapshot.timestamp) - _as_utc(cp.start_date)).total_seconds() / 60.0),
        )

    async def _close_charging(
        self,
        session: AsyncSession,
        car: Car,
        car_settings: CarSettings,
        snapshot: TelemetrySnapshot,
        geofence: Any,
    ) -> None:
        rt = self.get_runtime(car.id)
        if rt.active_charging_id is None:
            return
        cp = await session.get(ChargingProcess, rt.active_charging_id)
        if cp is not None:
            cp.end_date = snapshot.timestamp
            cp.end_battery_level = snapshot.battery_level
            cp.end_ideal_range_km = compute_ideal_range_km(snapshot, car, car_settings)
            cp.end_rated_range_km = _dec(snapshot.range_km, "0.01")
            cp.duration_min = max(
                0,
                round(
                    (_as_utc(snapshot.timestamp) - _as_utc(cp.start_date)).total_seconds() / 60.0
                ),
            )

            energy_added = rt.charge_energy_kwh
            if (
                energy_added <= 0.05
                and cp.start_battery_level is not None
                and cp.end_battery_level is not None
                and cp.end_battery_level > cp.start_battery_level
                and car_settings.usable_kwh_new is not None
            ):
                energy_added = ((cp.end_battery_level - cp.start_battery_level) / 100.0) * float(
                    car_settings.usable_kwh_new
                )

            cp.charge_energy_added = _dec(energy_added, "0.001")
            if cp.charge_energy_used is None:
                cp.charge_energy_used = cp.charge_energy_added

            avg_temp = (
                await session.execute(
                    select(func.avg(Charge.outside_temp)).where(Charge.charging_process_id == cp.id)
                )
            ).scalar_one_or_none()
            if avg_temp is not None:
                cp.outside_temp_avg = _dec(float(avg_temp), "0.01")

            if cp.geofence_id is None and geofence is not None:
                cp.geofence_id = geofence.id
            active_gf = (
                await session.get(GeoFence, cp.geofence_id)
                if cp.geofence_id and geofence is None
                else geofence
            )
            if not cp.cost_manual:
                energy = cp.charge_energy_used or cp.charge_energy_added
                if active_gf is not None and active_gf.tariff_mode == "tou":
                    cp_charges = (
                        (
                            await session.execute(
                                select(Charge)
                                .where(Charge.charging_process_id == cp.id)
                                .order_by(Charge.date.asc(), Charge.id.asc())
                            )
                        )
                        .scalars()
                        .all()
                    )
                    cp.cost = calculate_tou_charge_cost(
                        active_gf,
                        cp_charges,
                        cp.start_date,
                        cp.end_date,
                        energy,
                        cp.duration_min,
                        tz_name=self.tz_name,
                    )
                else:
                    cp.cost = calculate_charge_cost(
                        active_gf,
                        energy,
                        cp.duration_min,
                    )

        rt.active_charging_id = None
        rt.charge_energy_kwh = 0.0
        rt.last_charge_power_kw = None
        rt.last_charge_ts = None
