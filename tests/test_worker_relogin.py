"""Tests for PollingOrchestrator automatic relogin backoff and max-attempt lockout."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from zeekr_ev_api.exceptions import AuthException, ZeekrException

from zeekrmate.config import AppConfig
from zeekrmate.db.base import Base, create_engine_and_sessionmaker
from zeekrmate.db.models import Car, CarSettings, ZeekrAccount
from zeekrmate.engine.worker import PollingOrchestrator
from zeekrmate.security import SecretCipher


class _FakeReloginClient:
    def __init__(self, **kwargs):
        self.logged_in = bool(kwargs.get("session_data"))
        self.region_code = "EU"
        self.login_calls: list[bool] = []
        self.status_calls = 0
        self.fail_login: Exception | None = None
        self.fail_status_once: Exception | None = None

    def login(self, relogin: bool = False):
        self.login_calls.append(relogin)
        if self.fail_login is not None:
            raise self.fail_login
        self.logged_in = True

    def export_session(self):
        return {"bearer_token": "tok-new", "region_code": "EU"}

    def get_vehicle_list(self):
        return [
            SimpleNamespace(
                vin="L6T79Z1E000000001",
                data={"vehicleName": "My 7X", "vehicleModel": "Zeekr 7X Long Range"},
            )
        ]

    def get_vehicle_status(self, vin: str):
        self.status_calls += 1
        if self.fail_status_once is not None:
            exc = self.fail_status_once
            self.fail_status_once = None
            raise exc
        return {
            "basicVehicleStatus": {"usageMode": "0", "speed": "0"},
            "additionalVehicleStatus": {
                "electricVehicleStatus": {
                    "chargeLevel": "75",
                    "distanceToEmptyOnBatteryOnly": "410",
                }
            },
        }

    def get_journey_log(self, vin: str, **kwargs):
        return {"data": []}


async def _setup_orchestrator(
    *,
    retry_interval_s: int = 300,
    max_attempts: int = 3,
    client_holder: list[_FakeReloginClient] | None = None,
):
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    cfg = AppConfig(
        encryption_key="test-key-relogin",
        enable_worker=False,
        mqtt_enabled=False,
        relogin_retry_interval_s=retry_interval_s,
        relogin_max_attempts=max_attempts,
    )
    cipher = SecretCipher(cfg.encryption_key)

    def factory(**kwargs):
        c = _FakeReloginClient(**kwargs)
        if client_holder is not None:
            client_holder.append(c)
        return c

    orch = PollingOrchestrator(
        session_factory=sf,
        config=cfg,
        cipher=cipher,
        client_factory=factory,
    )

    async with sf() as s:
        acc = ZeekrAccount(
            label="Test EU",
            username="sec@example.com",
            country_code="ES",
            region_code="EU",
            encrypted_password=cipher.encrypt_str("pw"),
            encrypted_apk_secrets=cipher.encrypt_json(
                {
                    "hmac_access_key": "ak",
                    "hmac_secret_key": "sk",
                    "password_public_key": "pk",
                    "vin_key": "vk",
                    "vin_iv": "viv",
                }
            ),
            encrypted_session_json=cipher.encrypt_json(
                {"bearer_token": "old-tok", "region_code": "EU"}
            ),
            status="connected",
            enabled=True,
        )
        s.add(acc)
        await s.flush()

        cs = CarSettings()
        s.add(cs)
        await s.flush()

        car = Car(
            vin="L6T79Z1E000000001",
            name="My 7X",
            settings_id=cs.id,
            account_id=acc.id,
        )
        s.add(car)
        await s.commit()
        acc_id = acc.id

    return engine, sf, orch, acc_id


@pytest.mark.asyncio
async def test_auto_relogin_recovers_on_079021():
    clients: list[_FakeReloginClient] = []
    engine, sf, orch, acc_id = await _setup_orchestrator(client_holder=clients)
    try:
        # Pre-seed adapter so we can inject a 079021 on first status poll
        async with sf() as s:
            acc = await s.get(ZeekrAccount, acc_id)
            adapter = orch.build_adapter_for_account(acc)
            orch._adapters[acc_id] = adapter

        clients[0].fail_status_once = ZeekrException(
            "Failed to get vehicle status: "
            "{'code': '079021', 'msg': 'The account is currently logged in elsewhere.'}"
        )

        await orch.poll_account_once(acc_id)

        assert clients[0].login_calls == [True]
        assert clients[0].status_calls == 2
        async with sf() as s:
            acc = await s.get(ZeekrAccount, acc_id)
            assert acc.status == "connected"
            assert acc.last_error is None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_auto_relogin_cooldown_and_max_attempts_lockout():
    clients: list[_FakeReloginClient] = []
    engine, sf, orch, acc_id = await _setup_orchestrator(
        retry_interval_s=300, max_attempts=3, client_holder=clients
    )
    try:
        async with sf() as s:
            acc = await s.get(ZeekrAccount, acc_id)
            orch._adapters[acc_id] = orch.build_adapter_for_account(acc)

        clients[0].fail_status_once = ZeekrException(
            "Failed to get vehicle status: "
            "{'code': '079021', 'msg': 'The account is currently logged in elsewhere.'}"
        )
        clients[0].fail_login = AuthException("Invalid password")

        # Attempt 1 fails -> status='retrying', next sleep <= 300s
        sleep_1 = await orch.poll_account_once(acc_id)
        assert sleep_1 == 300
        assert clients[0].login_calls == [True]
        assert clients[0].status_calls == 1
        async with sf() as s:
            acc = await s.get(ZeekrAccount, acc_id)
            assert acc.status == "retrying"
            assert "1/3" in (acc.last_error or "")

        # Immediate cycle within cooldown -> must NOT hit login or status again
        sleep_cd = await orch.poll_account_once(acc_id)
        assert 1 <= sleep_cd <= 300
        assert len(clients[0].login_calls) == 1
        assert clients[0].status_calls == 1

        # Expire cooldown -> Attempt 2 fails -> still 'retrying' (no wasted status call)
        orch._relogin_states[acc_id].last_attempt_at = datetime.now(UTC) - timedelta(seconds=301)
        await orch.poll_account_once(acc_id)
        assert len(clients[0].login_calls) == 2
        assert clients[0].status_calls == 1
        async with sf() as s:
            acc = await s.get(ZeekrAccount, acc_id)
            assert acc.status == "retrying"
            assert "2/3" in (acc.last_error or "")

        # Expire cooldown -> Attempt 3 fails -> locked out ('error', exhausted=True)
        orch._relogin_states[acc_id].last_attempt_at = datetime.now(UTC) - timedelta(seconds=301)
        await orch.poll_account_once(acc_id)
        assert len(clients[0].login_calls) == 3
        assert clients[0].status_calls == 1
        assert orch._relogin_states[acc_id].exhausted is True
        async with sf() as s:
            acc = await s.get(ZeekrAccount, acc_id)
            assert acc.status == "error"
            assert "3/3" in (acc.last_error or "")

        # Subsequent cycles even after long time must make ZERO API calls
        orch._relogin_states[acc_id].last_attempt_at = datetime.now(UTC) - timedelta(hours=2)
        status_before = clients[0].status_calls
        await orch.poll_account_once(acc_id)
        assert len(clients[0].login_calls) == 3
        assert clients[0].status_calls == status_before

        # Resetting relogin state (e.g. after user clicks Forzar re-login / fixes password) recovers
        clients[0].fail_login = None
        orch.reset_relogin_state(acc_id)
        await orch.poll_account_once(acc_id)
        async with sf() as s:
            acc = await s.get(ZeekrAccount, acc_id)
            assert acc.status == "connected"
            assert acc.last_error is None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_auto_relogin_disabled_when_max_attempts_zero():
    clients: list[_FakeReloginClient] = []
    engine, sf, orch, acc_id = await _setup_orchestrator(
        retry_interval_s=300, max_attempts=0, client_holder=clients
    )
    try:
        async with sf() as s:
            acc = await s.get(ZeekrAccount, acc_id)
            orch._adapters[acc_id] = orch.build_adapter_for_account(acc)

        clients[0].fail_status_once = ZeekrException("079021")
        await orch.poll_account_once(acc_id)

        assert clients[0].login_calls == []
        async with sf() as s:
            acc = await s.get(ZeekrAccount, acc_id)
            assert acc.status == "error"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_api_requests_today_resets_on_utc_rollover():
    engine, sf, orch, acc_id = await _setup_orchestrator()
    try:
        yesterday = datetime.now(UTC) - timedelta(days=1)
        async with sf() as s:
            acc = await s.get(ZeekrAccount, acc_id)
            acc.updated_at = yesterday
            acc.api_requests_today = 12
            acc.api_requests_total = 42
            orch._bump_api_requests(acc, 1, now=yesterday)
            assert acc.api_requests_today == 13
            assert acc.api_requests_total == 43

            orch._bump_api_requests(acc, 2, now=datetime.now(UTC))
            assert acc.api_requests_today == 2
            assert acc.api_requests_total == 45
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_poll_account_once_auto_syncs_when_no_cars_yet():
    clients: list[_FakeReloginClient] = []
    engine, sf, orch, acc_id = await _setup_orchestrator(client_holder=clients)
    try:
        async with sf() as s:
            cars = (await s.execute(select(Car).where(Car.account_id == acc_id))).scalars().all()
            for car in cars:
                await s.delete(car)
            acc = await s.get(ZeekrAccount, acc_id)
            acc.region_code = None
            await s.commit()

        await orch.poll_account_once(acc_id)

        async with sf() as s:
            acc = await s.get(ZeekrAccount, acc_id)
            synced_cars = (
                (await s.execute(select(Car).where(Car.account_id == acc_id))).scalars().all()
            )
            assert len(synced_cars) == 1
            assert acc.region_code == "EU"
            assert acc.status == "connected"
            assert acc.api_requests_total >= 2
    finally:
        await engine.dispose()
