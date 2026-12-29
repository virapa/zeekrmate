"""Background polling orchestrator managing per-account Zeekr worker loops."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Protocol

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from zeekrmate.abrp.publisher import AbrpPublisher
from zeekrmate.config import AppConfig
from zeekrmate.db.models import Car, CarSettings, ZeekrAccount, as_utc
from zeekrmate.engine.reconciler import JourneyReconciler
from zeekrmate.engine.state_machine import VehicleStateTracker
from zeekrmate.locations.geocoder import NominatimGeocoder
from zeekrmate.security import SecretCipher
from zeekrmate.web.auth_security import redact_sensitive_text
from zeekrmate.zeekr.adapter import (
    JourneyLogUnauthorizedError,
    ZeekrAccountClient,
    is_session_invalid_error,
)
from zeekrmate.zeekr.mapper import parse_charging_status, parse_vehicle_status
from zeekrmate.zeekr.presets import detect_preset_from_vehicle_data
from zeekrmate.zeekr.types import ApkSecrets, ChargingSnapshot, TelemetrySnapshot

logger = structlog.get_logger(__name__)


@dataclass
class _ReloginState:
    attempts: int = 0
    last_attempt_at: datetime | None = None
    exhausted: bool = False


class TelemetryPublisher(Protocol):
    """Protocol implemented by MqttPublisher to receive live updates."""

    async def publish_car_update(
        self,
        *,
        car: Car,
        car_settings: CarSettings | None = None,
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
        abrp_publisher: AbrpPublisher | None = None,
        client_factory: Any = None,
    ) -> None:
        self.session_factory = session_factory
        self.config = config
        self.cipher = cipher
        self.geocoder = geocoder or NominatimGeocoder(base_url=config.nominatim_url)
        self.publisher = publisher
        self.abrp_publisher = abrp_publisher
        self._client_factory = client_factory

        self.tracker = VehicleStateTracker(
            geocoder=self.geocoder,
            stop_hysteresis_s=config.stop_hysteresis_s,
            max_stale_updates=config.max_stale_updates,
        )
        self.reconciler = JourneyReconciler(geocoder=self.geocoder)

        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._backfill_tasks: dict[int, asyncio.Task[int]] = {}
        self._adapters: dict[int, ZeekrAccountClient] = {}
        self._relogin_states: dict[int, _ReloginState] = {}
        self._api_req_day: dict[int, date] = {}
        self._paused_cars: set[int] = set()
        self._running = False
        self._last_reconcile: dict[int, datetime] = {}

    def reset_relogin_state(self, account_id: int) -> None:
        """Clear automatic relogin backoff/lockout state for an account."""
        self._relogin_states.pop(account_id, None)

    def get_or_create_adapter(self, account: ZeekrAccount) -> ZeekrAccountClient:
        """Return cached ZeekrAccountClient for account or construct one."""
        adapter = self._adapters.get(account.id)
        if adapter is None:
            adapter = self.build_adapter_for_account(account)
            self._adapters[account.id] = adapter
        return adapter

    def invalidate_adapter(self, account_id: int) -> None:
        """Drop cached ZeekrAccountClient for account_id."""
        self._adapters.pop(account_id, None)

    def _bump_api_requests(
        self,
        account: ZeekrAccount,
        count: int = 1,
        *,
        now: datetime | None = None,
    ) -> None:
        today = (now or datetime.now(UTC)).date()
        last_day = self._api_req_day.get(account.id)
        if last_day is None and account.updated_at is not None and account.api_requests_today > 0:
            last_day = as_utc(account.updated_at).date()
        if last_day is not None and last_day != today:
            account.api_requests_today = 0
        account.api_requests_today += count
        account.api_requests_total += count
        self._api_req_day[account.id] = today

    def is_paused(self, car_id: int) -> bool:
        return car_id in self._paused_cars

    def pause_car(self, car_id: int) -> None:
        self._paused_cars.add(car_id)

    def resume_car(self, car_id: int) -> None:
        self._paused_cars.discard(car_id)

    def reset_runtime_state(self) -> None:
        """Clear in-memory adapter and tracker caches after a database restore."""
        self._adapters.clear()
        self._relogin_states.clear()
        self._api_req_day.clear()
        self._paused_cars.clear()
        self._last_reconcile.clear()
        self.tracker.runtimes.clear()
        if self.abrp_publisher is not None:
            self.abrp_publisher.reset_car_state()

    async def start(self) -> None:
        """Start background polling tasks for all enabled accounts."""
        self._running = True
        await self.reload_accounts()

    async def stop(self) -> None:
        """Cancel all running polling and backfill tasks cleanly."""
        self._running = False
        tasks: list[asyncio.Task[Any]] = [
            *self._tasks.values(),
            *self._backfill_tasks.values(),
        ]
        self._tasks.clear()
        self._backfill_tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await self.geocoder.aclose()
        if self.abrp_publisher is not None:
            await self.abrp_publisher.aclose()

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

        cancelled: list[asyncio.Task[None]] = []
        for acc_id in list(self._tasks.keys()):
            if acc_id not in active_ids:
                task = self._tasks.pop(acc_id)
                task.cancel()
                cancelled.append(task)
                self._adapters.pop(acc_id, None)
                self._relogin_states.pop(acc_id, None)
                self._api_req_day.pop(acc_id, None)

        if cancelled:
            await asyncio.gather(*cancelled, return_exceptions=True)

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
            "timeout_s": self.config.zeekr_api_timeout_s,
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
            adapter = self.get_or_create_adapter(account)

        await adapter.ensure_logged_in()
        summaries = await adapter.get_vehicles()

        async with self.session_factory() as session:
            account = await session.get(ZeekrAccount, account_id)
            if account is None:
                return []
            account.region_code = adapter.region_code
            account.status = "connected"
            account.last_error = None
            account.last_login_at = datetime.now(UTC)
            self._bump_api_requests(account, 1)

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

    def is_backfill_running(self, car_id: int) -> bool:
        """Return True if a background Journey Log backfill task is active for car_id."""
        task = self._backfill_tasks.get(car_id)
        return task is not None and not task.done()

    def start_backfill(self, car_id: int, *, days_back: int = 30) -> asyncio.Task[int]:
        """Start or reuse an in-flight background Journey Log backfill task for car_id."""
        existing = self._backfill_tasks.get(car_id)
        if existing is not None and not existing.done():
            return existing

        task = asyncio.create_task(
            self.trigger_backfill(car_id, days_back=days_back),
            name=f"zeekrmate-backfill-car-{car_id}",
        )

        def _cleanup(done_task: asyncio.Task[int]) -> None:
            if self._backfill_tasks.get(car_id) is done_task:
                self._backfill_tasks.pop(car_id, None)

        task.add_done_callback(_cleanup)
        self._backfill_tasks[car_id] = task
        return task

    async def trigger_backfill(self, car_id: int, *, days_back: int = 30) -> int:
        """Manually trigger Journey Log backfill for a given car."""
        async with self.session_factory() as session:
            car = await session.get(Car, car_id)
            if car is None or car.account_id is None:
                return 0
            account = await session.get(ZeekrAccount, car.account_id)
            if account is None:
                return 0
            adapter = self.get_or_create_adapter(account)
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
                logger.exception(
                    "account_poll_loop_error",
                    account_id=account_id,
                    err=redact_sensitive_text(exc),
                )
                sleep_s = 60
            await asyncio.sleep(sleep_s)

    async def _attempt_relogin_with_backoff(
        self,
        account_id: int,
        adapter: ZeekrAccountClient,
        *,
        trigger_err: Exception | None = None,
    ) -> tuple[bool, int]:
        """Attempt automatic relogin respecting cooldown and max consecutive attempts."""
        max_attempts = self.config.relogin_max_attempts
        if max_attempts <= 0:
            async with self.session_factory() as session:
                account = await session.get(ZeekrAccount, account_id)
                if account is not None:
                    account.status = "error"
                    if trigger_err is not None:
                        account.last_error = redact_sensitive_text(trigger_err, max_len=500)
                    await session.commit()
            return False, self.config.poll_asleep_s

        state = self._relogin_states.setdefault(account_id, _ReloginState())
        if state.exhausted or state.attempts >= max_attempts:
            state.exhausted = True
            return False, self.config.poll_asleep_s

        interval_s = max(1, self.config.relogin_retry_interval_s)
        now = datetime.now(UTC)
        if state.last_attempt_at is not None:
            elapsed = (now - state.last_attempt_at).total_seconds()
            if elapsed < interval_s:
                remaining = max(1, int(interval_s - elapsed))
                return False, min(remaining, self.config.poll_asleep_s)

        state.last_attempt_at = now
        relogin_exc: Exception | None = None
        try:
            await adapter.force_relogin()
        except Exception as exc:
            relogin_exc = exc

        async with self.session_factory() as session:
            account = await session.get(ZeekrAccount, account_id)
            if relogin_exc is not None:
                safe_relogin_err = redact_sensitive_text(relogin_exc, max_len=400)
                state.attempts += 1
                if state.attempts >= max_attempts:
                    state.exhausted = True
                    if account is not None:
                        self._bump_api_requests(account, 1, now=now)
                        account.status = "error"
                        account.last_error = (
                            f"Relogin automático fallido tras {state.attempts}/{max_attempts} "
                            f"intentos: {safe_relogin_err}"
                        )[:500]
                        await session.commit()
                    logger.error(
                        "account_auto_relogin_exhausted",
                        account_id=account_id,
                        attempts=state.attempts,
                        max_attempts=max_attempts,
                        err=safe_relogin_err,
                    )
                    return False, self.config.poll_asleep_s

                if account is not None:
                    self._bump_api_requests(account, 1, now=now)
                    account.status = "retrying"
                    account.last_error = (
                        f"Sesión invalidada; reintento {state.attempts}/{max_attempts} fallido "
                        f"(próximo en {interval_s}s): {safe_relogin_err}"
                    )[:500]
                    await session.commit()
                logger.warning(
                    "account_auto_relogin_failed",
                    account_id=account_id,
                    attempt=state.attempts,
                    max_attempts=max_attempts,
                    next_retry_s=interval_s,
                    err=safe_relogin_err,
                )
                return False, min(interval_s, self.config.poll_asleep_s)

            self.reset_relogin_state(account_id)
            if account is not None:
                account.status = "connected"
                account.last_error = None
                account.last_login_at = now
                self._bump_api_requests(account, 1, now=now)
                await session.commit()
            logger.info("account_auto_relogin_succeeded", account_id=account_id)
            return True, 0

    async def _fetch_car_telemetry(
        self,
        adapter: ZeekrAccountClient,
        vin: str,
        drive_side: str,
    ) -> tuple[TelemetrySnapshot, ChargingSnapshot | None, int]:
        raw_status = await adapter.get_vehicle_status(vin)
        api_calls = 1
        snapshot = parse_vehicle_status(vin, raw_status, drive_side=drive_side)

        charging_snap: ChargingSnapshot | None = None
        if snapshot.is_charging:
            raw_charge = await adapter.get_charging_status(vin)
            api_calls += 1
            if raw_charge:
                charging_snap = parse_charging_status(raw_charge)
        return snapshot, charging_snap, api_calls

    async def _load_account_cars(self, account_id: int) -> list[tuple[Car, CarSettings]]:
        async with self.session_factory() as session:
            rows = (
                await session.execute(
                    select(Car, CarSettings)
                    .join(CarSettings, Car.settings_id == CarSettings.id)
                    .where(Car.account_id == account_id)
                    .order_by(Car.display_priority, Car.id)
                )
            ).all()
            return [(car, cfg) for car, cfg in rows]

    async def _record_account_error(self, account_id: int, err: Exception) -> None:
        async with self.session_factory() as session:
            account = await session.get(ZeekrAccount, account_id)
            if account is not None:
                account.status = "error"
                account.last_error = redact_sensitive_text(err, max_len=500)
                await session.commit()

    async def _record_car_poll_failure(
        self,
        account_id: int,
        car_id: int,
        *,
        err: Exception | None = None,
    ) -> str | None:
        async with self.session_factory() as session:
            if err is not None:
                account = await session.get(ZeekrAccount, account_id)
                if account is not None:
                    account.status = "error"
                    account.last_error = redact_sensitive_text(err, max_len=500)
            car = await session.get(Car, car_id)
            state_name: str | None = None
            if car is not None:
                state_name = await self.tracker.handle_poll_failure(session, car)
            await session.commit()
            return state_name

    async def poll_account_once(self, account_id: int) -> int:
        """Execute a single poll cycle for all cars under account_id."""
        async with self.session_factory() as session:
            account = await session.get(ZeekrAccount, account_id)
            if account is None or not account.enabled:
                return self.config.poll_asleep_s
            adapter = self.get_or_create_adapter(account)

        relogin_state = self._relogin_states.get(account_id)
        if relogin_state is not None:
            if relogin_state.exhausted:
                return self.config.poll_asleep_s
            if relogin_state.attempts > 0:
                recovered, sleep_override = await self._attempt_relogin_with_backoff(
                    account_id, adapter
                )
                if not recovered:
                    return sleep_override

        if not adapter.logged_in:
            recovered, sleep_override = await self._attempt_relogin_with_backoff(
                account_id, adapter
            )
            if not recovered:
                return sleep_override

        car_pairs = await self._load_account_cars(account_id)
        if not car_pairs:
            try:
                synced_cars = await self.sync_account_vehicles(account_id)
            except Exception as err:
                if is_session_invalid_error(err):
                    recovered, sleep_override = await self._attempt_relogin_with_backoff(
                        account_id, adapter, trigger_err=err
                    )
                    if not recovered:
                        return sleep_override
                    try:
                        synced_cars = await self.sync_account_vehicles(account_id)
                    except Exception as retry_err:
                        await self._record_account_error(account_id, retry_err)
                        return self.config.poll_asleep_s
                else:
                    await self._record_account_error(account_id, err)
                    return self.config.poll_asleep_s
            if not synced_cars:
                return self.config.poll_asleep_s
            car_pairs = await self._load_account_cars(account_id)
            if not car_pairs:
                return self.config.poll_asleep_s

        min_interval = self.config.poll_asleep_s
        for car, cfg in car_pairs:
            if not cfg.enabled or self.is_paused(car.id):
                continue

            snapshot: TelemetrySnapshot | None = None
            charging_snap: ChargingSnapshot | None = None
            api_calls = 0
            try:
                snapshot, charging_snap, api_calls = await self._fetch_car_telemetry(
                    adapter, car.vin, cfg.drive_side
                )
            except Exception as err:
                if is_session_invalid_error(err):
                    recovered, sleep_override = await self._attempt_relogin_with_backoff(
                        account_id, adapter, trigger_err=err
                    )
                    if recovered:
                        try:
                            snapshot, charging_snap, api_calls = await self._fetch_car_telemetry(
                                adapter, car.vin, cfg.drive_side
                            )
                        except Exception as retry_err:
                            err = retry_err
                    else:
                        await self._record_car_poll_failure(account_id, car.id)
                        min_interval = sleep_override
                        break

                if snapshot is None:
                    state_name = await self._record_car_poll_failure(account_id, car.id, err=err)
                    logger.warning(
                        "car_poll_failed",
                        car_id=car.id,
                        err=redact_sensitive_text(err),
                    )
                    if state_name is not None:
                        min_interval = min(
                            min_interval, self.tracker.recommended_poll_seconds(state_name, cfg)
                        )
                    continue

            async with self.session_factory() as session:
                account_row = await session.get(ZeekrAccount, account_id)
                car_row = await session.get(Car, car.id)
                cfg_row = await session.get(CarSettings, cfg.id)
                if account_row is None or car_row is None or cfg_row is None:
                    continue
                self._bump_api_requests(account_row, api_calls)
                account_row.status = "connected"
                account_row.last_error = None
                self.reset_relogin_state(account_id)
                state_name = await self.tracker.process_snapshot(
                    session, car_row, cfg_row, snapshot, charging_snap
                )
                await session.commit()

            rt = self.tracker.get_runtime(car.id)
            last_rec = self._last_reconcile.get(car.id)
            if rt.pending_reconciliation or last_rec is None:
                days = 30 if last_rec is None else 2
                async with self.session_factory() as rec_session:
                    try:
                        rec_car = await rec_session.get(Car, car.id)
                        if rec_car is not None:
                            await self.reconciler.sync_vehicle_journeys(
                                rec_session, adapter, rec_car, days_back=days, max_pages=2
                            )
                            await rec_session.commit()
                        rt.pending_reconciliation = False
                        self._last_reconcile[car.id] = datetime.now(UTC)
                    except JourneyLogUnauthorizedError as jl_exc:
                        await rec_session.rollback()
                        rt.pending_reconciliation = False
                        self._last_reconcile[car.id] = datetime.now(UTC)
                        logger.info(
                            "reconcile_journey_log_restricted",
                            car_id=car.id,
                            err=str(jl_exc),
                        )
                    except Exception as rec_exc:
                        await rec_session.rollback()
                        logger.warning("reconcile_failed", car_id=car.id, err=str(rec_exc))

            if self.publisher is not None:
                await self.publisher.publish_car_update(
                    car=car_row,
                    car_settings=cfg_row,
                    snapshot=snapshot,
                    charging=charging_snap,
                    state_name=state_name,
                    geofence_name=rt.last_geofence_name,
                    charge_energy_added=rt.charge_energy_kwh if state_name == "charging" else None,
                    healthy=True,
                    state_since=rt.state_since,
                )

            if self.abrp_publisher is not None:
                try:
                    await self.abrp_publisher.publish_car_update(
                        car=car_row,
                        car_settings=cfg_row,
                        snapshot=snapshot,
                        charging=charging_snap,
                        state_name=state_name,
                        speed_kmh=rt.last_speed_kmh,
                    )
                except Exception as abrp_exc:
                    logger.warning(
                        "abrp_publish_unexpected_error",
                        car_id=car.id,
                        err=redact_sensitive_text(abrp_exc),
                    )

            min_interval = min(
                min_interval, self.tracker.recommended_poll_seconds(state_name, cfg_row)
            )

        return min_interval
