"""Tests for ABRP live telemetry payload mapping, throttling, backups, and Web UI."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, unquote

import httpx
import pytest
import respx

from zeekrmate.abrp import AbrpPublisher, build_abrp_tlm_payload
from zeekrmate.backup.service import export_backup_to_file, import_backup_from_file
from zeekrmate.config import DEFAULT_ABRP_API_KEY, AppConfig
from zeekrmate.db.base import Base, create_engine_and_sessionmaker
from zeekrmate.db.models import Car, CarSettings, Position, State
from zeekrmate.security import SecretCipher
from zeekrmate.web.app import create_app
from zeekrmate.zeekr.types import ChargingSnapshot, TelemetrySnapshot


def _make_snapshot(
    ts: datetime,
    *,
    soc: int | None = 78,
    lat: float | None = 41.662333,
    lon: float | None = -0.903454,
    odo: float | None = 1250.4,
    range_km: float | None = 390.0,
    is_charging: bool = False,
    ext_temp: float | None = 14.5,
    cabin_temp: float | None = 21.0,
) -> TelemetrySnapshot:
    return TelemetrySnapshot(
        timestamp=ts,
        vin="VIN7XABRP001",
        usage_mode="13" if not is_charging else "1",
        engine_status="engine-running" if not is_charging else "engine-off",
        latitude=lat,
        longitude=lon,
        odometer_km=odo,
        battery_level=soc,
        range_km=range_km,
        projected_100_range_km=500.0,
        projected_20_range_km=100.0,
        avg_consumption_kwh_100km=18.5,
        interior_temp_c=cabin_temp,
        outside_temp_c=ext_temp,
        aux_battery_voltage=13.8,
        is_climate_on=False,
        plugged_in=is_charging,
        is_charging=is_charging,
        charger_state="2" if is_charging else "0",
        time_to_full_min=35 if is_charging else None,
        doors_open={},
        trunk_open=False,
        tpms_bar={},
        tpms_temp_c={},
    )


def test_build_abrp_tlm_payload_driving_ac_and_dc_800v():
    ts = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)

    # Missing SOC -> returns None
    assert build_abrp_tlm_payload(_make_snapshot(ts, soc=None)) is None

    # Driving with location
    driving_tlm = build_abrp_tlm_payload(
        _make_snapshot(ts, soc=72),
        state_name="driving",
        speed_kmh=112,
        send_location=True,
    )
    assert driving_tlm is not None
    assert driving_tlm["utc"] == int(ts.timestamp())
    assert driving_tlm["soc"] == 72
    assert driving_tlm["is_charging"] == 0
    assert driving_tlm["is_parked"] == 0
    assert driving_tlm["speed"] == 112
    assert driving_tlm["lat"] == pytest.approx(41.662333)
    assert driving_tlm["lon"] == pytest.approx(-0.903454)
    assert driving_tlm["est_battery_range"] == 390.0
    assert driving_tlm["odometer"] == 1250.4
    assert driving_tlm["ext_temp"] == 14.5
    assert driving_tlm["cabin_temp"] == 21.0
    assert "power" not in driving_tlm

    # Privacy flag omits GPS coordinates
    no_gps_tlm = build_abrp_tlm_payload(
        _make_snapshot(ts, soc=72),
        state_name="driving",
        speed_kmh=90,
        send_location=False,
    )
    assert no_gps_tlm is not None
    assert "lat" not in no_gps_tlm
    assert "lon" not in no_gps_tlm

    # AC 3-phase charging: sends negative power, is_dcfc=0, omits 230V/400V grid voltage
    ac_chg = ChargingSnapshot(
        timestamp=ts,
        charge_power_kw=11.0,
        charge_voltage_v=230.0,
        charge_current_a=16.0,
        charge_speed_kmh=55.0,
        charger_phases=3,
        is_dc_fast=False,
        raw_charger_state="2",
    )
    ac_tlm = build_abrp_tlm_payload(
        _make_snapshot(ts, soc=65, is_charging=True),
        charging=ac_chg,
        state_name="charging",
    )
    assert ac_tlm is not None
    assert ac_tlm["is_charging"] == 1
    assert ac_tlm["is_dcfc"] == 0
    assert ac_tlm["is_parked"] == 1
    assert ac_tlm["speed"] == 0
    assert ac_tlm["power"] == -11.0
    assert "voltage" not in ac_tlm
    assert "current" not in ac_tlm

    # 800V DC fast charging: sends negative power, is_dcfc=1, plus HV pack voltage & current
    dc_chg = ChargingSnapshot(
        timestamp=ts,
        charge_power_kw=285.4,
        charge_voltage_v=760.5,
        charge_current_a=375.3,
        charge_speed_kmh=1200.0,
        charger_phases=None,
        is_dc_fast=True,
        raw_charger_state="2",
    )
    dc_tlm = build_abrp_tlm_payload(
        _make_snapshot(ts, soc=35, is_charging=True),
        charging=dc_chg,
        state_name="charging",
    )
    assert dc_tlm is not None
    assert dc_tlm["is_charging"] == 1
    assert dc_tlm["is_dcfc"] == 1
    assert dc_tlm["power"] == -285.4
    assert dc_tlm["voltage"] == 760.5
    assert dc_tlm["current"] == -375.3


@pytest.mark.asyncio
async def test_abrp_publisher_throttling_auth_and_secret_scrubbing():
    cipher = SecretCipher("abrp-test-encryption-key-32-chars!!")
    cfg = AppConfig(
        encryption_key="abrp-test-encryption-key-32-chars!!",
        abrp_api_url="https://api.iternio.com/1/tlm/send",
        abrp_api_key="",  # empty env string falls back to DEFAULT_ABRP_API_KEY
        abrp_idle_interval_s=300,
    )
    assert cfg.resolved_abrp_api_key == DEFAULT_ABRP_API_KEY

    car = Car(id=7, vin="VIN7XABRP001", settings_id=7)
    secret_token = "abrp-secret-user-token-999"
    car_cfg = CarSettings(
        id=7,
        abrp_enabled=True,
        encrypted_abrp_token=cipher.encrypt_str(secret_token),
        abrp_send_location=True,
    )
    t0 = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)

    with respx.mock(assert_all_called=False) as router:
        route = router.post("https://api.iternio.com/1/tlm/send").mock(
            return_value=httpx.Response(200, json={"status": "ok"})
        )
        async with httpx.AsyncClient() as http_client:
            pub = AbrpPublisher(cfg, cipher, client=http_client)

            # 1. Driving at t=0 -> sent
            sent1 = await pub.publish_car_update(
                car=car,
                car_settings=car_cfg,
                snapshot=_make_snapshot(t0, soc=80),
                charging=None,
                state_name="driving",
                speed_kmh=100,
                now=t0,
            )
            assert sent1 is True
            assert route.call_count == 1
            req = route.calls[-1].request
            assert req.headers["Authorization"] == f"APIKEY {DEFAULT_ABRP_API_KEY}"
            form = parse_qs(req.content.decode("utf-8"))
            assert form["token"] == [secret_token]
            parsed_tlm = json.loads(form["tlm"][0])
            assert parsed_tlm["soc"] == 80
            assert parsed_tlm["is_parked"] == 0

            # 2. Transition to online (parked) 20s later -> sent immediately to close trip
            sent2 = await pub.publish_car_update(
                car=car,
                car_settings=car_cfg,
                snapshot=_make_snapshot(t0 + timedelta(seconds=20), soc=80),
                charging=None,
                state_name="online",
                speed_kmh=0,
                now=t0 + timedelta(seconds=20),
            )
            assert sent2 is True
            assert route.call_count == 2

            # 3. Still online with same SOC 60s later -> throttled (< 300s)
            sent3 = await pub.publish_car_update(
                car=car,
                car_settings=car_cfg,
                snapshot=_make_snapshot(t0 + timedelta(seconds=80), soc=80),
                charging=None,
                state_name="online",
                speed_kmh=0,
                now=t0 + timedelta(seconds=80),
            )
            assert sent3 is False
            assert route.call_count == 2

            # 4. After 320s idle -> sent again
            sent4 = await pub.publish_car_update(
                car=car,
                car_settings=car_cfg,
                snapshot=_make_snapshot(t0 + timedelta(seconds=340), soc=80),
                charging=None,
                state_name="online",
                speed_kmh=0,
                now=t0 + timedelta(seconds=340),
            )
            assert sent4 is True
            assert route.call_count == 3

            # 4b. With abrp_idle_only_on_change=True, 600s later with same state & SOC -> skipped
            car_cfg.abrp_idle_only_on_change = True
            sent_skip = await pub.publish_car_update(
                car=car,
                car_settings=car_cfg,
                snapshot=_make_snapshot(t0 + timedelta(seconds=940), soc=80),
                charging=None,
                state_name="online",
                speed_kmh=0,
                now=t0 + timedelta(seconds=940),
            )
            assert sent_skip is False
            assert route.call_count == 3

            # 4c. SOC drops 80 -> 79 while idle -> sent immediately even with idle_only_on_change
            sent_soc = await pub.publish_car_update(
                car=car,
                car_settings=car_cfg,
                snapshot=_make_snapshot(t0 + timedelta(seconds=960), soc=79),
                charging=None,
                state_name="online",
                speed_kmh=0,
                now=t0 + timedelta(seconds=960),
            )
            assert sent_soc is True
            assert route.call_count == 4

            # 5. Error response containing token & api_key -> scrubbed from stats
            router.post("https://api.iternio.com/1/tlm/send").mock(
                return_value=httpx.Response(
                    401,
                    json={
                        "status": "error",
                        "message": f"Invalid token {secret_token} for {DEFAULT_ABRP_API_KEY}",
                    },
                )
            )
            ok, err_msg = await pub.send_test_telemetry(
                car_id=car.id,
                token=secret_token,
                snapshot=_make_snapshot(t0 + timedelta(seconds=350), soc=80),
            )
            assert ok is False
            assert secret_token not in err_msg
            assert DEFAULT_ABRP_API_KEY not in err_msg
            stats = pub.car_stats(car.id)
            assert stats.last_ok is False
            assert stats.error_count == 1
            assert secret_token not in (stats.last_error or "")


@pytest.mark.asyncio
async def test_backup_roundtrip_reencrypts_and_redacts_abrp_token(tmp_path):
    engine1, sf1 = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    engine2, sf2 = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine1.begin() as c1, engine2.begin() as c2:
        await c1.run_sync(Base.metadata.create_all)
        await c2.run_sync(Base.metadata.create_all)

    cipher_a = SecretCipher("server-a-encryption-key-32-chars!!")
    cipher_b = SecretCipher("server-b-different-key-32-chars!!!")

    async with sf1() as s1:
        cs = CarSettings(
            abrp_enabled=True,
            encrypted_abrp_token=cipher_a.encrypt_str("my-portable-abrp-token"),
            abrp_send_location=False,
        )
        s1.add(cs)
        await s1.flush()
        s1.add(Car(vin="VINBACKUPABRP", name="Zeekr 7X", settings_id=cs.id))
        await s1.commit()

    # Passphrase mode -> portable across different ENCRYPTION_KEYs
    archive_pw = tmp_path / "abrp_pw.jsonl.gz"
    async with sf1() as s1:
        await export_backup_to_file(
            s1,
            cipher_a,
            archive_pw,
            secrets_mode="passphrase",
            passphrase="backup-strong-passphrase",
        )
    async with sf2() as s2:
        await import_backup_from_file(
            s2,
            cipher_b,
            archive_pw,
            passphrase="backup-strong-passphrase",
        )
        restored_cs = (await s2.execute(Base.metadata.tables["car_settings"].select())).one()
        assert restored_cs.abrp_enabled is True
        assert restored_cs.abrp_send_location is False
        assert cipher_b.decrypt_str(restored_cs.encrypted_abrp_token) == "my-portable-abrp-token"

    # None mode -> strips token and disables abrp_enabled
    archive_none = tmp_path / "abrp_none.jsonl.gz"
    async with sf1() as s1:
        await export_backup_to_file(s1, cipher_a, archive_none, secrets_mode="none")
    async with sf2() as s2:
        await import_backup_from_file(s2, cipher_b, archive_none)
        redacted_cs = (await s2.execute(Base.metadata.tables["car_settings"].select())).one()
        assert redacted_cs.abrp_enabled is False
        assert redacted_cs.encrypted_abrp_token is None

    await engine1.dispose()
    await engine2.dispose()


@pytest.mark.asyncio
async def test_web_settings_abrp_save_keep_clear_and_live_test():
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    key = "web-abrp-encryption-key-32-chars!!"
    cipher = SecretCipher(key)
    t0 = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)

    async with sf() as session:
        cs = CarSettings(usable_kwh_new=Decimal("94.00"))
        session.add(cs)
        await session.flush()
        car = Car(vin="VINWEBABRP01", name="Zeekr 7X", settings_id=cs.id)
        session.add(car)
        await session.flush()
        session.add(State(car_id=car.id, state="online", start_date=t0))
        session.add(
            Position(
                car_id=car.id,
                date=t0,
                latitude=Decimal("41.662333"),
                longitude=Decimal("-0.903454"),
                odometer=850.0,
                battery_level=82,
                rated_battery_range_km=Decimal("410.00"),
                outside_temp=Decimal("12.5"),
            )
        )
        await session.commit()
        car_id = car.id
        cs_id = cs.id

    cfg = AppConfig(
        encryption_key=key,
        enable_worker=False,
        mqtt_enabled=False,
        web_auth_enabled=False,
    )
    app = create_app(config=cfg, session_factory=sf)
    transport = httpx.ASGITransport(app=app)

    with respx.mock(assert_all_called=False) as router:
        abrp_mock = router.post("https://api.iternio.com/1/tlm/send").mock(
            return_value=httpx.Response(200, json={"status": "ok"})
        )
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Enabling ABRP without a token returns validation error
            r_err = await client.post(
                f"/settings/car/{car_id}",
                data={"name": "Zeekr 7X", "abrp_enabled": "1"},
                follow_redirects=False,
            )
            assert r_err.status_code == 303
            assert "error=" in r_err.headers["location"]

            # Save ABRP token + enable
            r_save = await client.post(
                f"/settings/car/{car_id}",
                data={
                    "name": "Zeekr 7X",
                    "abrp_enabled": "1",
                    "abrp_send_location": "1",
                    "abrp_token": "tok-live-12345",
                },
                follow_redirects=False,
            )
            assert r_save.status_code == 303
            assert "message=" in r_save.headers["location"]

            # Saving again with empty abrp_token preserves existing encrypted token
            r_keep = await client.post(
                f"/settings/car/{car_id}",
                data={
                    "name": "Zeekr 7X",
                    "abrp_enabled": "1",
                    "abrp_idle_only_on_change": "1",
                    "abrp_token": "",
                },
                follow_redirects=False,
            )
            assert r_keep.status_code == 303
            async with sf() as session:
                saved_cs = await session.get(CarSettings, cs_id)
                assert saved_cs is not None
                assert saved_cs.abrp_enabled is True
                assert saved_cs.abrp_send_location is False
                assert saved_cs.abrp_idle_only_on_change is True
                assert cipher.decrypt_str(saved_cs.encrypted_abrp_token) == "tok-live-12345"
                # Raw token must never leak in /settings HTML
                r_html = await client.get("/settings")
                assert "tok-live-12345" not in r_html.text

            # Trigger manual test endpoint using stored DB position & saved encrypted token
            r_test = await client.post(
                f"/settings/car/{car_id}/abrp-test",
                data={},
                follow_redirects=False,
            )
            assert r_test.status_code == 303
            assert "ABRP" in unquote(r_test.headers["location"])
            assert "message=" in r_test.headers["location"]
            assert abrp_mock.call_count == 1

            # Clear saved token
            r_clear = await client.post(
                f"/settings/car/{car_id}",
                data={
                    "name": "Zeekr 7X",
                    "abrp_enabled": "1",
                    "clear_abrp_token": "1",
                },
                follow_redirects=False,
            )
            assert r_clear.status_code == 303
            async with sf() as session:
                cleared_cs = await session.get(CarSettings, cs_id)
                assert cleared_cs is not None
                assert cleared_cs.encrypted_abrp_token is None
                assert cleared_cs.abrp_enabled is False

    await app.state.orchestrator.stop()
    await app.state.abrp_publisher.aclose()
    await engine.dispose()
