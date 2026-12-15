"""Background polling orchestrator managing per-account Zeekr worker loops."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from zeekrmate.config import AppConfig
from zeekrmate.db.models import Car, CarSettings, ZeekrAccount
from zeekrmate.engine.reconciler import JourneyReconciler
from zeekrmate.engine.state_machine import VehicleStateTracker
from zeekrmate.locations.geocoder import NominatimGeocoder
from zeekrmate.security import SecretCipher
from zeekrmate.zeekr.adapter import ZeekrAccountClient
from zeekrmate.zeekr.mapper import parse_charging_status, parse_vehicle_status
from zeekrmate.zeekr.presets import detect_preset_from_vehicle_data
from zeekrmate.zeekr.types import ApkSecrets, ChargingSnapshot, TelemetrySnapshot

logger = structlog.get_logger(__name__)


class TelemetryPublisher(Protocol):
    """Protocol implemented by MqttPublisher to receive live updates."""

    async def publish_car_update(
        self,
        car: Car,
        snapshot: TelemetrySnapshot,
        charging: ChargingSnapshot | None,
        state_name: str,
        geofence_name: str | None,
        charge_energy_added: float | None,
        healthy: bool,
        state_since: datetime | None,
    ) -> None: ...


class PollingOrchestrator:
    """Supervises async polling tasks for all enabled Zeekr accounts."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        config: AppConfig,
        cipher: SecretCipher,
        geocoder: NominatimGeocoder | None = None,
        publisher: TelemetryPublisher | None = None,
        client_factory: Any = None,
    ) -> None:
        self.session_factory = session_factory
        self.config = config
        self.cipher = cipher
        self.geocoder = geocoder or NominatimGeocoder(base_url=config.nominatim_url)
        self.publisher = publisher
        self._client_factory = client_factory

        self.tracker = VehicleStateTracker(
            geocoder=self.geocoder,
            stop_hysteresis_s=config.stop_hysteresis_s,
            max_stale_updates=config.max_stale_updates,
        )
        self.reconciler = JourneyReconciler(geocoder=self.geocoder)

        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._adapters: dict[int, ZeekrAccountClient] = {}
        self._paused_cars: set[int] = set()
        self._running = False
        self._last_reconcile: dict[int, datetime] = {}

    def is_paused(self, car_id: int) -> bool:
        return car_id in self._paused_cars

    def pause_car(self, car_id: int) -> None:
        self._paused_cars.add(car_id)

    def resume_car(self, car_id: int) -> None:
        self._paused_cars.discard(car_id)

    async def start(self) -> None:
        """Start background polling tasks for all enabled accounts."""
        self._running = True
        await self.reload_accounts()

    async def stop(self) -> None:
        """Cancel all running polling tasks cleanly."""
        self._running = False
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def reload_accounts(self) -> None:
        """Reconcile active worker tasks against enabled ZeekrAccount rows."""
        if not self._running:
            return
        async with self.session_factory() as session:
            accounts = (
                (await session.execute(select(ZeekrAccount).where(ZeekrAccount.enabled.is_(True))))
                .scalars()
                .all()
            )
            active_ids = {acc.id for acc in accounts}

        for acc_id in list(self._tasks.keys()):
            if acc_id not in active_ids:
                task = self._tasks.pop(acc_id)
                task.cancel()
                self._adapters.pop(acc_id, None)

        for acc in accounts:
            if acc.id not in self._tasks or self._tasks[acc.id].done():
                self._tasks[acc.id] = asyncio.create_task(
                    self._account_loop(acc.id),
                    name=f"zeekrmate-account-{acc.id}",
                )

    def build_adapter_for_account(self, account: ZeekrAccount) -> ZeekrAccountClient:
        """Construct a ZeekrAccountClient from an encrypted DB account row."""
        password = self.cipher.decrypt_str(account.encrypted_password)
        secrets = ApkSecrets.from_json_dict(self.cipher.decrypt_json(account.encrypted_apk_secrets))
        session_data = (
            self.cipher.decrypt_json(account.encrypted_session_json)
            if account.encrypted_session_json
            else None
        )

        async def _save_session(new_session: dict[str, Any]) -> None:
            async with self.session_factory() as s:
                row = await s.get(ZeekrAccount, account.id)
                if row is not None:
                    row.encrypted_session_json = self.cipher.encrypt_json(new_session)
                    row.last_login_at = datetime.now(UTC)
                    row.status = "connected"
                    row.last_error = None
                    await s.commit()

        kwargs: dict[str, Any] = {
            "username": account.username,
            "password": password,
            "country_code": account.country_code,
            "secrets": secrets,
            "session_data": session_data,
            "on_session_updated": _save_session,
            "max_stale_updates": self.config.max_stale_updates,
        }
        if self._client_factory is not None:
            kwargs["client_factory"] = self._client_factory
        return ZeekrAccountClient(**kwargs)

    async def sync_account_vehicles(self, account_id: int) -> list[Car]:
        """Log in if needed, fetch vehicle list, and upsert Car/CarSettings rows."""
        async with self.session_factory() as session:
            account = await session.get(ZeekrAccount, account_id)
            if account is None:
                return []
            adapter = self._adapters.get(account_id) or self.build_adapter_for_account(account)
            self._adapters[account_id] = adapter

            await adapter.ensure_logged_in()
            summaries = await adapter.get_vehicles()
            account.region_code = adapter.region_code
            account.status = "connected"
            account.last_error = None
            account.last_login_at = datetime.now(UTC)
            account.api_requests_today += 1
            account.api_requests_total += 1

            cars: list[Car] = []
            for idx, summary in enumerate(summaries, start=1):
                car = (
                    await session.execute(select(Car).where(Car.vin == summary.vin))
                ).scalar_one_or_none()
                if car is None:
                    preset = detect_preset_from_vehicle_data(summary.raw)
                    cfg = CarSettings(
                        preset_key=preset.key,
                        usable_kwh_new=preset.usable_kwh_new,
                        lfp_battery=preset.lfp_battery,
                        max_dc_charge_kw=preset.max_dc_charge_kw,
                        max_ac_charge_kw=preset.max_ac_charge_kw,
                        poll_asleep_s=self.config.poll_asleep_s,
                        poll_online_s=self.config.poll_online_s,
                        poll_active_s=self.config.poll_active_s,
                    )
                    session.add(cfg)
                    await session.flush()

                    car = Car(
                        vin=summary.vin,
                        name=summary.name or f"Zeekr {preset.model}",
                        model=summary.model or preset.model,
                        trim_badging=summary.trim_badging or preset.trim_badging,
                        exterior_color=summary.exterior_color,
                        efficiency=preset.efficiency,
                        display_priority=idx,
                        settings_id=cfg.id,
                        account_id=account.id,
                    )
                    session.add(car)
                else:
                    car.account_id = account.id
                    if summary.name and not car.name:
                        car.name = summary.name
                cars.append(car)

            await session.commit()
            return cars

    async def trigger_backfill(self, car_id: int, *, days_back: int = 30) -> int:
        """Manually trigger Journey Log backfill for a given car."""
        async with self.session_factory() as session:
            car = await session.get(Car, car_id)
            if car is None or car.account_id is None:
                return 0
            account = await session.get(ZeekrAccount, car.account_id)
            if account is None:
                return 0
            adapter = self._adapters.get(account.id) or self.build_adapter_for_account(account)
            self._adapters[account.id] = adapter
            count = await self.reconciler.sync_vehicle_journeys(
                session, adapter, car, days_back=days_back
            )
            await session.commit()
            return count

    async def _account_loop(self, account_id: int) -> None:
        while self._running:
            sleep_s = self.config.poll_online_s
            try:
                sleep_s = await self.poll_account_once(account_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("account_poll_loop_error", account_id=account_id, err=str(exc))
                sleep_s = 60
            await asyncio.sleep(sleep_s)

    async def poll_account_once(self, account_id: int) -> int:
        """Execute a single poll cycle for all cars under account_id."""
        next_sleep_s = self.config.poll_online_s
        async with self.session_factory() as session:
            account = await session.get(ZeekrAccount, account_id)
            if account is None or not account.enabled:
                return self.config.poll_asleep_s

            adapter = self._adapters.get(account_id)
            if adapter is None:
                adapter = self.build_adapter_for_account(account)
                self._adapters[account_id] = adapter

            cars = (
                (await session.execute(select(Car).where(Car.account_id == account_id)))
                .scalars()
                .all()
            )
            if not cars:
                cars = await self.sync_account_vehicles(account_id)
                if not cars:
                    return self.config.poll_asleep_s

            min_interval = self.config.poll_asleep_s
            for car in cars:
                cfg = await session.get(CarSettings, car.settings_id)
                if cfg is None or not cfg.enabled or self.is_paused(car.id):
                    continue

                rt = self.tracker.get_runtime(car.id)
                try:
                    raw_status = await adapter.get_vehicle_status(car.vin)
                    account.api_requests_today += 1
                    account.api_requests_total += 1
                    account.status = "connected"
                    account.last_error = None
                    snapshot = parse_vehicle_status(car.vin, raw_status, drive_side=cfg.drive_side)

                    charging_snap: ChargingSnapshot | None = None
                    if snapshot.is_charging:
                        raw_charge = await adapter.get_charging_status(car.vin)
                        account.api_requests_today += 1
                        account.api_requests_total += 1
                        if raw_charge:
                            charging_snap = parse_charging_status(raw_charge)

                    state_name = await self.tracker.process_snapshot(
                        session, car, cfg, snapshot, charging_snap
                    )
                    healthy = True

                    # Initial backfill or post-drive reconciliation
                    now = datetime.now(UTC)
                    last_rec = self._last_reconcile.get(car.id)
                    if rt.pending_reconciliation or last_rec is None:
                        days = 30 if last_rec is None else 2
                        try:
                            await self.reconciler.sync_vehicle_journeys(
                                session, adapter, car, days_back=days, max_pages=2
                            )
                            rt.pending_reconciliation = False
                            self._last_reconcile[car.id] = now
                        except Exception as rec_exc:
                            logger.warning("reconcile_failed", car_id=car.id, err=str(rec_exc))

                    if self.publisher is not None:
                        await self.publisher.publish_car_update(
                            car=car,
                            snapshot=snapshot,
                            charging=charging_snap,
                            state_name=state_name,
                            geofence_name=rt.last_geofence_name,
                            charge_energy_added=rt.charge_energy_kwh
                            if state_name == "charging"
                            else None,
                            healthy=healthy,
                            state_since=rt.state_since,
                        )

                    car_interval = self.tracker.recommended_poll_seconds(state_name, cfg)
                    min_interval = min(min_interval, car_interval)

                except Exception as err:
                    account.status = "error"
                    account.last_error = str(err)[:500]
                    state_name = await self.tracker.handle_poll_failure(session, car)
                    logger.warning("car_poll_failed", car_id=car.id, err=str(err))
                    min_interval = min(
                        min_interval, self.tracker.recommended_poll_seconds(state_name, cfg)
                    )

            await session.commit()
            next_sleep_s = min_interval
        return next_sleep_s


def decimal_or_none(value: float | None) -> Decimal | None:
    return Decimal(f"{value:.2f}") if value is not None else None
