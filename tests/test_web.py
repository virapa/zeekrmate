"""End-to-end tests for FastAPI administration Web UI and JSON endpoints."""

import asyncio
import json
import time
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from urllib.parse import quote

import httpx
import pytest

from zeekrmate.config import AppConfig
from zeekrmate.db.base import Base, create_engine_and_sessionmaker
from zeekrmate.db.models import Car, CarSettings, ChargingProcess, GlobalSettings, Position
from zeekrmate.web.app import create_app
from zeekrmate.zeekr.adapter import JourneyLogUnauthorizedError


class FakeClientForWeb:
    def __init__(self, **kwargs):
        self.logged_in = False
        self.region_code = "EU"

    def login(self, relogin: bool = False):
        self.logged_in = True

    def export_session(self):
        return {"bearer_token": "tok-web", "region_code": "EU"}

    def get_vehicle_list(self):
        return [
            SimpleNamespace(
                vin="L6T79Z1E000000777",
                data={"vehicleName": "Mi 7X LR", "vehicleModel": "Zeekr 7X Long Range"},
            )
        ]

    def get_vehicle_status(self, vin: str):
        return {}

    def get_vehicle_charging_status(self, vin: str):
        return {}

    def get_journey_log(self, vin: str, **kwargs):
        delay_s = getattr(self, "journey_log_delay_s", 0.0)
        if delay_s > 0:
            time.sleep(delay_s)
        if getattr(self, "fail_journey_log_unauthorized", False):
            raise JourneyLogUnauthorizedError("Journey Log no autorizado (código 079001)")
        return {"data": []}

    def get_trip_trackpoints(self, vin: str, report_time: int, trip_id: int):
        return {"trackPoints": []}


@pytest.mark.asyncio
async def test_web_ui_full_flows():
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    cfg = AppConfig(
        encryption_key="test-key-web",
        enable_worker=False,
        mqtt_enabled=False,
        grafana_url="http://localhost:3001",
        web_auth_enabled=False,
    )
    app = create_app(config=cfg, session_factory=sf, client_factory=FakeClientForWeb)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Healthcheck + OpenAPI response schemas
        r_health = await client.get("/healthz")
        assert r_health.status_code == 200
        assert r_health.json()["status"] == "ok"

        openapi = app.openapi()
        assert "HealthResponse" in openapi["components"]["schemas"]
        assert "VehicleSummaryResponse" in openapi["components"]["schemas"]

        # 2. Empty dashboard + logo/favicon/theme assets
        r_home = await client.get("/")
        assert r_home.status_code == 200
        assert "ZeekrMate" in r_home.text
        assert "/static/zeekrmate-mark.svg" in r_home.text
        assert "/favicon.ico" in r_home.text
        assert 'id="theme-toggle"' in r_home.text
        assert "darkMode: 'class'" in r_home.text

        for asset_path, expected_ct in (
            ("/static/zeekrmate-mark.svg", "image/svg+xml"),
            ("/static/favicon-32x32.png", "image/png"),
            ("/static/apple-touch-icon.png", "image/png"),
            ("/favicon.ico", "image/x-icon"),
        ):
            r_asset = await client.get(asset_path)
            assert r_asset.status_code == 200
            assert expected_ct in r_asset.headers["content-type"]
            assert len(r_asset.content) > 0

        # 2.5 Accounts page shows grouped country selector
        r_acc_page = await client.get("/accounts")
        assert r_acc_page.status_code == 200
        assert '<select name="country_code"' in r_acc_page.text
        assert "<optgroup" in r_acc_page.text
        assert '<option value="ES" selected>' in r_acc_page.text

        # 3. Onboard Zeekr account via JSON secrets
        secrets_json = json.dumps(
            {
                "hmac_access_key": "ak",
                "hmac_secret_key": "sk",
                "password_public_key": "pk",
                "vin_key": "vk",
                "vin_iv": "viv",
            }
        )
        r_acc = await client.post(
            "/accounts",
            data={
                "label": "Cuenta Sec",
                "username": "sec@example.com",
                "password": "pw",
                "country_code": "ES",
                "secrets_json": secrets_json,
            },
            follow_redirects=False,
        )
        assert r_acc.status_code == 303
        assert (
            "Veh%C3%ADculos" in r_acc.headers["location"]
            or "Conectado" in r_acc.headers["location"]
        )

        # 4. API v1 vehicles reflects synced Zeekr 7X LR
        r_api = await client.get("/api/v1/vehicles")
        assert r_api.status_code == 200
        vehicles = r_api.json()
        assert len(vehicles) == 1
        assert vehicles[0]["vin"] == "L6T79Z1E000000777"
        car_id = vehicles[0]["id"]

        # 5. Car partial card
        r_part = await client.get(f"/partials/car/{car_id}")
        assert r_part.status_code == 200
        assert "Mi 7X LR" in r_part.text

        # 5.5 Backfill success and 079001 restricted popup on dashboard
        r_bf_ok = await client.post(f"/cars/{car_id}/backfill", follow_redirects=False)
        assert r_bf_ok.status_code == 303
        assert "message=" in r_bf_ok.headers["location"]

        app.state.orchestrator._adapters[1]._client.fail_journey_log_unauthorized = True
        r_bf_restricted = await client.post(f"/cars/{car_id}/backfill", follow_redirects=False)
        assert r_bf_restricted.status_code == 303
        assert r_bf_restricted.headers["location"] == "/?journey_log_restricted=1"

        r_modal = await client.get("/?journey_log_restricted=1")
        assert r_modal.status_code == 200
        assert "journey-log-modal" in r_modal.text
        assert "079001" in r_modal.text
        assert "cuenta secundaria/compartida" in r_modal.text
        app.state.orchestrator._adapters[1]._client.fail_journey_log_unauthorized = False

        # Slow backfill hands off cleanly to background task without blocking HTTP response
        app.state.config.backfill_http_timeout_s = 0.05
        app.state.orchestrator._adapters[1]._client.journey_log_delay_s = 0.2
        r_bf_bg = await client.post(f"/cars/{car_id}/backfill", follow_redirects=False)
        assert r_bf_bg.status_code == 303
        assert "segundo%20plano" in r_bf_bg.headers["location"]
        bg_task = app.state.orchestrator._backfill_tasks.get(car_id)
        if bg_task is not None:
            await asyncio.wait_for(bg_task, timeout=2.0)
        app.state.orchestrator._adapters[1]._client.journey_log_delay_s = 0.0
        app.state.config.backfill_http_timeout_s = 20.0

        # 6. Insert a charging process and create geofence recalculating cost
        async with sf() as session:
            pos = Position(
                car_id=car_id,
                date=datetime(2026, 12, 15, 10, 0, tzinfo=UTC),
                latitude=Decimal("40.416775"),
                longitude=Decimal("-3.703790"),
            )
            session.add(pos)
            await session.flush()
            cp = ChargingProcess(
                car_id=car_id,
                position_id=pos.id,
                start_date=datetime(2026, 12, 15, 10, 0, tzinfo=UTC),
                end_date=datetime(2026, 12, 15, 11, 0, tzinfo=UTC),
                charge_energy_added=Decimal("30.000"),
                charge_energy_used=Decimal("30.000"),
                duration_min=60,
            )
            session.add(cp)
            await session.commit()
            cp_id = cp.id

        r_gf = await client.post(
            "/geo-fences",
            data={
                "name": "Casa",
                "latitude": "40.416775",
                "longitude": "-3.703790",
                "radius": "75",
                "billing_type": "per_kwh",
                "cost_per_unit": "0.15",
                "session_fee": "0.50",
                "recalculate": "1",
            },
            follow_redirects=False,
        )
        assert r_gf.status_code == 303

        r_charges = await client.get("/charges")
        assert r_charges.status_code == 200
        assert "5.00" in r_charges.text  # 30 * 0.15 + 0.50 = 5.00

        # Filtering by car_id and resetting back to "Todos los vehículos" (?car_id=)
        r_charges_car = await client.get(f"/charges?car_id={car_id}")
        assert r_charges_car.status_code == 200
        assert "5.00" in r_charges_car.text

        r_charges_all = await client.get("/charges?car_id=")
        assert r_charges_all.status_code == 200
        assert "5.00" in r_charges_all.text

        r_charges_bad = await client.get("/charges?car_id=notanint")
        assert r_charges_bad.status_code == 422

        # 7. Manual charge cost override
        r_override = await client.post(
            f"/charge-cost/{cp_id}",
            data={"cost": "6.25", "charge_energy_used": "31.000"},
            follow_redirects=False,
        )
        assert r_override.status_code == 303

        # 8. Global & car settings
        r_set_g = await client.post(
            "/settings/global",
            data={
                "unit_of_length": "km",
                "unit_of_temperature": "C",
                "unit_of_pressure": "bar",
                "preferred_range": "rated",
                "currency": "EUR",
                "grafana_url": "http://localhost:3001",
                "base_url": "http://localhost:4000",
                "language": "es",
            },
            follow_redirects=False,
        )
        assert r_set_g.status_code == 303
        assert app.state.global_settings_cache is not None
        assert app.state.global_settings_cache.currency == "EUR"

        r_set_c = await client.post(
            f"/settings/car/{car_id}",
            data={
                "name": "Zeekr 7X LR Casa",
                "preset_key": "zeekr_7x_lr",
                "apply_preset": "1",
                "drive_side": "lhd",
                "poll_active_s": "15",
                "poll_online_s": "60",
                "poll_asleep_s": "300",
                "suspend_after_idle_min": "15",
                "enabled": "1",
            },
            follow_redirects=False,
        )
        assert r_set_c.status_code == 303
        expected_loc = f"/settings?message={quote('Ajustes del vehículo guardados')}"
        assert r_set_c.headers["location"] == expected_loc
        assert r_set_c.headers["location"].isascii()

        r_settings = await client.get("/settings")
        assert r_settings.status_code == 200
        assert "Zeekr 7X LR Casa" in r_settings.text
        assert r_settings.headers.get("referrer-policy") == "strict-origin-when-cross-origin"
        assert "https://tile.openstreetmap.org" in r_settings.headers.get(
            "content-security-policy", ""
        )

        # Ensure CarSettings persisted
        async with sf() as session:
            c = await session.get(Car, car_id)
            cs = await session.get(CarSettings, c.settings_id)
            assert cs.poll_active_s == 15
            assert cs.max_dc_charge_kw == 400

        # 9. TOU Geofence with overnight rule splitting and holiday calendar
        r_tou = await client.post(
            "/geo-fences",
            data={
                "name": "Trabajo TOU",
                "latitude": "41.638060",
                "longitude": "-0.762950",
                "radius": "100",
                "billing_type": "per_kwh",
                "tariff_mode": "tou",
                "timezone": "Europe/Madrid",
                "cost_per_unit": "0.25",
                "session_fee": "0.00",
                "rule_name": ["Valle Noche", "Punta"],
                "rule_days": ["0,1,2,3,4", "0,1,2,3,4"],
                "rule_start": ["22:00", "10:00"],
                "rule_end": ["08:00", "14:00"],
                "rule_cost": ["0.10", "0.22"],
                "holiday_date": ["2026-12-25"],
                "holiday_name": ["Navidad"],
            },
            follow_redirects=False,
        )
        assert r_tou.status_code == 303
        r_list_gf = await client.get("/geo-fences")
        assert r_list_gf.status_code == 200
        assert "Trabajo TOU" in r_list_gf.text
        # 22:00-08:00 splits into 2 rules + 10:00-14:00 = 3 rules
        assert "Tramos (3)" in r_list_gf.text or "TOU (3 periods)" in r_list_gf.text

    await orchestrator_cleanup(app)
    await engine.dispose()


async def orchestrator_cleanup(app):
    await app.state.orchestrator.stop()


@pytest.mark.asyncio
async def test_settings_backfills_empty_base_url_from_env():
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with sf() as session:
        session.add(
            GlobalSettings(
                currency="EUR",
                grafana_url="https://grafana.example.com",
                base_url="",
                language="es",
            )
        )
        await session.commit()

    cfg = AppConfig(
        enable_worker=False,
        mqtt_enabled=False,
        grafana_url="https://grafana.example.com",
        base_url="https://zeekr.example.com",
        web_auth_enabled=False,
    )
    app = create_app(config=cfg, session_factory=sf)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.get("/settings")
        assert r.status_code == 200
        assert 'value="https://zeekr.example.com"' in r.text

    await orchestrator_cleanup(app)
    await engine.dispose()


@pytest.mark.asyncio
async def test_edit_zeekr_account_password_and_label():
    from zeekrmate.db.models import ZeekrAccount
    from zeekrmate.security import SecretCipher

    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    cipher = SecretCipher("test-secret-key-at-least-32-chars!!")
    async with sf() as session:
        acc = ZeekrAccount(
            label="Old Label",
            username="driver@example.com",
            country_code="ES",
            encrypted_password=cipher.encrypt_str("old-password"),
            encrypted_apk_secrets=cipher.encrypt_json({"hmac_access_key": "k"}),
            encrypted_session_json=cipher.encrypt_json({"token": "stale"}),
            status="connected",
            enabled=True,
        )
        session.add(acc)
        await session.commit()
        acc_id = acc.id

    cfg = AppConfig(
        encryption_key="test-secret-key-at-least-32-chars!!",
        enable_worker=False,
        mqtt_enabled=False,
        web_auth_enabled=False,
    )
    app = create_app(config=cfg, session_factory=sf)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r_list = await client.get("/accounts")
        assert r_list.status_code == 200
        assert f"/accounts/{acc_id}/edit" in r_list.text

        r_edit = await client.get(f"/accounts/{acc_id}/edit")
        assert r_edit.status_code == 200
        assert "Old Label" in r_edit.text

        # Update label + password without re-entering APK secrets, with enabled unchecked
        r_post = await client.post(
            f"/accounts/{acc_id}/edit",
            data={
                "label": "New Label",
                "username": "driver@example.com",
                "country_code": "ES",
                "password": "new-password-123",
            },
            follow_redirects=False,
        )
        assert r_post.status_code == 303
        assert r_post.headers["location"].startswith("/accounts?message=")

    async with sf() as session:
        updated = await session.get(ZeekrAccount, acc_id)
        assert updated is not None
        assert updated.label == "New Label"
        assert updated.enabled is False
        assert cipher.decrypt_str(updated.encrypted_password) == "new-password-123"
        assert cipher.decrypt_json(updated.encrypted_apk_secrets) == {"hmac_access_key": "k"}
        assert updated.encrypted_session_json is None
        assert updated.status == "pending"

    await orchestrator_cleanup(app)
    await engine.dispose()
