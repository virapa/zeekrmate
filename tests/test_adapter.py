"""Tests for ZeekrAccountClient async adapter and relogin/carry-forward behavior."""

import time
from types import SimpleNamespace

import pytest
from zeekr_ev_api.exceptions import AuthException, ZeekrException

from zeekrmate.zeekr.adapter import JourneyLogUnauthorizedError, ZeekrAccountClient
from zeekrmate.zeekr.types import ApkSecrets


class FakeZeekrClient:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.logged_in = bool(kwargs.get("session_data"))
        self.region_code = "EU"
        self.login_calls = []
        self.fail_next_status_with_auth = False
        self.charging_payloads = []

    def login(self, relogin: bool = False):
        self.login_calls.append(relogin)
        self.logged_in = True

    def export_session(self):
        return {"bearer_token": "tok-123", "region_code": "EU"}

    def get_vehicle_list(self):
        return [
            SimpleNamespace(
                vin="L6T79Z1E000000001",
                data={"vehicleName": "My 7X", "vehicleModel": "Zeekr 7X Long Range"},
            )
        ]

    def get_vehicle_status(self, vin: str):
        if self.fail_next_status_with_auth:
            self.fail_next_status_with_auth = False
            raise AuthException("Session expired")
        return {"basicVehicleStatus": {"usageMode": "1"}}

    def get_vehicle_charging_status(self, vin: str):
        nxt = self.charging_payloads.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    def get_journey_log(self, vin: str, **kwargs):
        return {"total": 0, "data": []}

    def get_trip_trackpoints(self, vin: str, report_time: int, trip_id: int):
        return {"trackPoints": []}


def _make_secrets() -> ApkSecrets:
    return ApkSecrets(
        hmac_access_key="ak",
        hmac_secret_key="sk",
        password_public_key="pk",
        vin_key="vk",
        vin_iv="viv",
    )


@pytest.mark.asyncio
async def test_adapter_login_reauth_and_session_callback():
    saved_sessions = []

    async def on_save(sess):
        saved_sessions.append(sess)

    created = []

    def factory(**kwargs):
        c = FakeZeekrClient(**kwargs)
        created.append(c)
        return c

    adapter = ZeekrAccountClient(
        username="u@example.com",
        password="pw",
        country_code="ES",
        secrets=_make_secrets(),
        client_factory=factory,
        on_session_updated=on_save,
    )

    vehicles = await adapter.get_vehicles()
    assert len(vehicles) == 1
    assert vehicles[0].vin == "L6T79Z1E000000001"
    assert created[0].login_calls == [False]
    assert len(saved_sessions) == 1

    # Simulate token expiry -> triggers relogin(relogin=True) and retries read
    created[0].fail_next_status_with_auth = True
    status = await adapter.get_vehicle_status("L6T79Z1E000000001")
    assert status["basicVehicleStatus"]["usageMode"] == "1"
    assert created[0].login_calls == [False, True]
    assert len(saved_sessions) == 2


@pytest.mark.asyncio
async def test_adapter_bounded_carry_forward():
    fake = None

    def factory(**kwargs):
        nonlocal fake
        fake = FakeZeekrClient(**kwargs)
        fake.charging_payloads = [
            {"chargePower": "150.0"},
            ZeekrException("transient"),
            {},
            ZeekrException("still dead"),
        ]
        return fake

    adapter = ZeekrAccountClient(
        username="u@example.com",
        password="pw",
        country_code="ES",
        secrets=_make_secrets(),
        session_data={"bearer_token": "cached"},
        client_factory=factory,
        max_stale_updates=2,
    )

    assert (await adapter.get_charging_status("VIN1"))["chargePower"] == "150.0"
    assert (await adapter.get_charging_status("VIN1"))["chargePower"] == "150.0"  # stale 1/2
    assert (await adapter.get_charging_status("VIN1"))["chargePower"] == "150.0"  # stale 2/2
    assert await adapter.get_charging_status("VIN1") is None  # exceeded max_stale_updates=2


@pytest.mark.asyncio
async def test_adapter_restores_x_project_id_on_session_load():
    """Ensure EU/LA X-PROJECT-ID is restored when ZeekrClient loads a saved session."""
    adapter = ZeekrAccountClient(
        username="u@example.com",
        password="pw",
        country_code="ES",
        secrets=_make_secrets(),
        session_data={
            "username": "u@example.com",
            "country_code": "ES",
            "bearer_token": "cached",
            "region_code": "EU",
            "app_server_host": "https://gateway-pub-azure.zeekr.eu/overseas-app/",
            "usercenter_host": "https://gateway-pub-azure.zeekr.eu/zeekr-cuc-idaas/",
            "message_host": "https://gateway-pub-azure.zeekr.eu/eu-message-core/",
            "region_login_server": "https://eu-snc-tsp-api-gw.zeekrlife.com/",
        },
    )
    assert adapter._client.logged_in is True
    assert adapter._client.logged_in_headers["X-PROJECT-ID"] == "ZEEKR_EU"


@pytest.mark.asyncio
async def test_adapter_raises_journey_log_unauthorized_on_079001(monkeypatch):
    from zeekr_ev_api import network

    adapter = ZeekrAccountClient(
        username="u@example.com",
        password="pw",
        country_code="ES",
        secrets=_make_secrets(),
        session_data={
            "username": "u@example.com",
            "country_code": "ES",
            "bearer_token": "cached",
            "region_code": "EU",
            "region_login_server": "https://eu-snc-tsp-api-gw.zeekrlife.com/",
        },
    )
    monkeypatch.setattr(adapter._client, "_get_encrypted_vin", lambda vin: "enc-vin")
    monkeypatch.setattr(
        network,
        "appSignedPost",
        lambda *args, **kwargs: {
            "code": "079001",
            "msg": "[SDK]此接口未被授权，无法访问!",  # noqa: RUF001
            "success": False,
        },
    )
    with pytest.raises(JourneyLogUnauthorizedError):
        await adapter.get_journey_log("L6T79Z1E000000001")


@pytest.mark.asyncio
async def test_adapter_raises_on_api_timeout():
    class SlowClient(FakeZeekrClient):
        def get_vehicle_status(self, vin: str):
            time.sleep(0.2)
            return {}

    adapter = ZeekrAccountClient(
        username="u@example.com",
        password="pw",
        country_code="ES",
        secrets=_make_secrets(),
        session_data={"bearer_token": "cached"},
        client_factory=lambda **kw: SlowClient(**kw),
        timeout_s=0.05,
    )
    with pytest.raises(ZeekrException, match="timed out"):
        await adapter.get_vehicle_status("L6T79Z1E000000001")
