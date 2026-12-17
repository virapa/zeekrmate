"""Tests for streaming backup export, atomic restore, passphrase portability, and Web UI."""

from __future__ import annotations

import base64
import gzip
import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from zeekrmate.backup import (
    BackupError,
    export_backup_stream,
    export_backup_to_file,
    import_backup_from_file,
    import_backup_stream,
)
from zeekrmate.config import AppConfig
from zeekrmate.db.base import Base, create_engine_and_sessionmaker
from zeekrmate.db.models import (
    Address,
    Car,
    CarSettings,
    Charge,
    ChargingProcess,
    Drive,
    GeoFence,
    GlobalSettings,
    Position,
    State,
    WebUser,
    ZeekrAccount,
)
from zeekrmate.security import SecretCipher
from zeekrmate.web.app import create_app
from zeekrmate.web.auth_security import hash_password


async def _collect_stream(chunks: Any) -> bytes:
    buf = bytearray()
    async for chunk in chunks:
        buf.extend(chunk)
    return bytes(buf)


async def _chunk_bytes(data: bytes, chunk_size: int = 1024):
    for i in range(0, len(data), chunk_size):
        yield data[i : i + chunk_size]


async def _seed_sample_dataset(session_factory, cipher: SecretCipher) -> None:
    async with session_factory() as s:
        s.add(
            GlobalSettings(
                id=1,
                unit_of_length="km",
                unit_of_temperature="C",
                unit_of_pressure="bar",
                preferred_range="ideal",
                currency="EUR",
                language="es",
            )
        )
        cs = CarSettings(id=1, usable_kwh_new=Decimal("94.00"), preset_key="zeekr_7x_lr")
        s.add(cs)
        acc = ZeekrAccount(
            id=1,
            label="Secundaria 7X",
            username="backup-user@example.com",
            country_code="ES",
            region_code="EU",
            encrypted_password=cipher.encrypt_str("super-secret-pass"),
            encrypted_apk_secrets=cipher.encrypt_json({"hmac_access_key": "ak-123"}),
            encrypted_session_json=cipher.encrypt_json({"bearer_token": "tok-xyz"}),
            status="connected",
            enabled=True,
        )
        s.add(acc)
        s.add(
            WebUser(
                id=1,
                username="admin",
                password_hash=hash_password("AdminPass#123"),
                is_active=True,
                token_version=1,
            )
        )
        addr = Address(
            id=1,
            display_name="Calle Mayor 1, Zaragoza",
            osm_id=10001,
            osm_type="way",
            latitude=Decimal("41.656060"),
            longitude=Decimal("-0.877340"),
            city="Zaragoza",
            country="España",
            raw={"place_id": 10001, "category": "highway"},
        )
        s.add(addr)
        gf = GeoFence(
            id=1,
            name="Casa",
            latitude=Decimal("41.656060"),
            longitude=Decimal("-0.877340"),
            radius=80,
            billing_type="per_kwh",
            cost_per_unit=Decimal("0.1450"),
            session_fee=Decimal("0.5000"),
        )
        s.add(gf)
        car = Car(
            id=2,
            vin="L6T79Z1E000000999",
            name="Zeekr 7X",
            model="Zeekr 7X",
            efficiency=0.194,
            settings_id=1,
            account_id=1,
        )
        s.add(car)
        await s.flush()

        t0 = datetime(2026, 12, 16, 8, 0, tzinfo=UTC)
        t1 = datetime(2026, 12, 16, 8, 25, tzinfo=UTC)
        drive = Drive(
            id=4,
            car_id=2,
            start_date=t0,
            end_date=t1,
            speed_max=120,
            distance=20.5,
            duration_min=25,
            start_address_id=1,
            end_geofence_id=1,
            source="live",
        )
        s.add(drive)
        await s.flush()

        p1 = Position(
            id=10,
            car_id=2,
            drive_id=4,
            date=t0,
            latitude=Decimal("41.650000"),
            longitude=Decimal("-0.880000"),
            battery_level=80,
            rated_battery_range_km=Decimal("366.00"),
            ideal_battery_range_km=Decimal("387.63"),
            projected_100_range_km=Decimal("463.30"),
        )
        p2 = Position(
            id=11,
            car_id=2,
            drive_id=4,
            date=t1,
            latitude=Decimal("41.656060"),
            longitude=Decimal("-0.877340"),
            battery_level=75,
            rated_battery_range_km=Decimal("343.00"),
            ideal_battery_range_km=Decimal("363.40"),
            projected_100_range_km=Decimal("457.30"),
        )
        s.add_all([p1, p2])
        await s.flush()
        drive.start_position_id = 10
        drive.end_position_id = 11

        cp = ChargingProcess(
            id=2,
            car_id=2,
            position_id=11,
            address_id=1,
            geofence_id=1,
            start_date=t1,
            end_date=datetime(2026, 12, 16, 10, 0, tzinfo=UTC),
            charge_energy_added=Decimal("20.391"),
            charge_energy_used=Decimal("20.391"),
            cost=Decimal("3.46"),
        )
        s.add(cp)
        await s.flush()
        s.add(
            Charge(
                id=50,
                charging_process_id=2,
                date=t1,
                battery_level=75,
                charge_energy_added=Decimal("0.000"),
                charger_power=11.2,
                charger_voltage=400.0,
                charger_phases=3,
                fast_charger_present=False,
            )
        )
        s.add(State(id=7, car_id=2, state="asleep", start_date=t1, end_date=None))
        await s.commit()


@pytest.mark.asyncio
async def test_backup_roundtrip_passphrase_cross_key_and_circular_fk(tmp_path):
    src_cipher = SecretCipher("source-encryption-key-alpha")
    src_engine, src_sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with src_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await _seed_sample_dataset(src_sf, src_cipher)

    archive_path = tmp_path / "zeekr-test.zeekrmate.jsonl.gz"
    async with src_sf() as s:
        await export_backup_to_file(
            s,
            src_cipher,
            archive_path,
            secrets_mode="passphrase",
            passphrase="PortableBackupPassword#1",
            include_web_users=False,
        )

    # Restore into a fresh DB using a completely different ENCRYPTION_KEY
    dst_cipher = SecretCipher("target-encryption-key-omega")
    dst_engine, dst_sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with dst_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with dst_sf() as s:
        # Existing admin user on target must be preserved when include_web_users=False
        s.add(
            WebUser(
                id=99,
                username="target_admin",
                password_hash=hash_password("TargetAdmin#99"),
                is_active=True,
                token_version=1,
            )
        )
        await s.commit()

    async with dst_sf() as s:
        res = await import_backup_from_file(
            s,
            dst_cipher,
            archive_path,
            passphrase="PortableBackupPassword#1",
            include_web_users=False,
        )

    assert res.preserved_web_users is True
    assert res.accounts_requiring_reauth == 0
    assert res.restored_counts["cars"] == 1
    assert res.restored_counts["drives"] == 1
    assert res.restored_counts["positions"] == 2
    assert res.restored_counts["charging_processes"] == 1
    assert res.restored_counts["charges"] == 1
    assert res.restored_counts["states"] == 1

    async with dst_sf() as s:
        acc = (await s.execute(select(ZeekrAccount).where(ZeekrAccount.id == 1))).scalar_one()
        assert dst_cipher.decrypt_str(acc.encrypted_password) == "super-secret-pass"
        assert dst_cipher.decrypt_json(acc.encrypted_apk_secrets)["hmac_access_key"] == "ak-123"
        assert dst_cipher.decrypt_json(acc.encrypted_session_json)["bearer_token"] == "tok-xyz"

        drive = (await s.execute(select(Drive).where(Drive.id == 4))).scalar_one()
        assert drive.start_position_id == 10
        assert drive.end_position_id == 11

        addr = (await s.execute(select(Address).where(Address.id == 1))).scalar_one()
        assert addr.raw == {"place_id": 10001, "category": "highway"}

        gf = (await s.execute(select(GeoFence).where(GeoFence.id == 1))).scalar_one()
        assert gf.cost_per_unit == Decimal("0.1450")

        users = (await s.execute(select(WebUser))).scalars().all()
        assert [u.username for u in users] == ["target_admin"]

    await src_engine.dispose()
    await dst_engine.dispose()


@pytest.mark.asyncio
async def test_backup_atomic_rollback_on_bad_passphrase_or_raw_key_mismatch():
    src_cipher = SecretCipher("source-master-key-123456")
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await _seed_sample_dataset(sf, src_cipher)

    async with sf() as s:
        raw_bytes = await _collect_stream(
            export_backup_stream(s, src_cipher, secrets_mode="raw", include_web_users=False)
        )
        pass_bytes = await _collect_stream(
            export_backup_stream(
                s,
                src_cipher,
                secrets_mode="passphrase",
                passphrase="CorrectPassword99",
                include_web_users=False,
            )
        )

    other_cipher = SecretCipher("different-master-key-999999")
    async with sf() as s:
        with pytest.raises(BackupError, match="ENCRYPTION_KEY"):
            await import_backup_stream(s, other_cipher, _chunk_bytes(raw_bytes))

    async with sf() as s:
        with pytest.raises(BackupError, match="Contraseña"):
            await import_backup_stream(
                s,
                other_cipher,
                _chunk_bytes(pass_bytes),
                passphrase="WrongPassword",
            )
        with pytest.raises(BackupError, match="no incluye usuarios web"):
            await import_backup_stream(
                s,
                src_cipher,
                _chunk_bytes(pass_bytes),
                passphrase="CorrectPassword99",
                include_web_users=True,
            )

    # Pre-existing records remain intact after every failed restore
    async with sf() as s:
        car = (await s.execute(select(Car).where(Car.id == 2))).scalar_one()
        assert car.vin == "L6T79Z1E000000999"
        pos_count = len((await s.execute(select(Position))).scalars().all())
        assert pos_count == 2

    await engine.dispose()


@pytest.mark.asyncio
async def test_backup_none_mode_redacts_secrets_and_marks_reauth():
    cipher = SecretCipher("strong-key-none-mode-test")
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await _seed_sample_dataset(sf, cipher)

    async with sf() as s:
        archive = await _collect_stream(
            export_backup_stream(s, cipher, secrets_mode="none", include_web_users=False)
        )
    assert b"super-secret-pass" not in archive
    assert b"tok-xyz" not in archive

    async with sf() as s:
        res = await import_backup_stream(s, cipher, _chunk_bytes(archive))
        assert res.accounts_requiring_reauth == 1

    async with sf() as s:
        acc = (await s.execute(select(ZeekrAccount).where(ZeekrAccount.id == 1))).scalar_one()
        assert acc.enabled is False
        assert acc.status == "needs_reauth"
        assert acc.encrypted_password == ""

    await engine.dispose()


@pytest.mark.asyncio
async def test_web_backup_export_import_with_auth_and_csrf():
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    cfg = AppConfig(
        _env_file=None,
        encryption_key="web-backup-strong-encryption-key",
        enable_worker=False,
        mqtt_enabled=False,
        grafana_url="http://localhost:3001",
        web_auth_enabled=True,
    )
    app = create_app(config=cfg, session_factory=sf)
    await _seed_sample_dataset(sf, app.state.cipher)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Unauthenticated requests blocked
        r_unauth = await client.post("/settings/backup/export", follow_redirects=False)
        assert r_unauth.status_code == 401

        r_login_page = await client.get("/login")
        csrf_login = re.search(r'name="csrf_token"\s+value="([^"]+)"', r_login_page.text).group(1)
        r_login = await client.post(
            "/login",
            data={"username": "admin", "password": "AdminPass#123", "csrf_token": csrf_login},
            follow_redirects=False,
        )
        assert r_login.status_code == 303

        r_settings = await client.get("/settings")
        assert r_settings.status_code == 200
        assert "Copia de Seguridad y Recuperación" in r_settings.text
        csrf_tok = re.search(r'name="csrf_token"\s+value="([^"]+)"', r_settings.text).group(1)

        # Export via authenticated POST with CSRF
        r_exp = await client.post(
            "/settings/backup/export",
            data={
                "csrf_token": csrf_tok,
                "secrets_mode": "passphrase",
                "passphrase": "WebBackupPass#42",
            },
        )
        assert r_exp.status_code == 200
        assert r_exp.headers["content-type"] == "application/gzip"
        archive_bytes = r_exp.content

        # Mutate DB before restoring
        async with sf() as s:
            car = await s.get(Car, 2)
            car.name = "Nombre Temporal"
            await s.commit()

        # Import missing CSRF fails with 403
        r_no_csrf = await client.post("/settings/backup/import", content=archive_bytes)
        assert r_no_csrf.status_code == 403

        # Valid streamed import restores original state and invalidates global settings cache
        pass_b64 = base64.b64encode(b"WebBackupPass#42").decode("ascii")
        r_imp = await client.post(
            "/settings/backup/import",
            headers={
                "X-CSRF-Token": csrf_tok,
                "X-Backup-Passphrase-B64": pass_b64,
                "X-Backup-Include-Web-Users": "false",
                "Content-Type": "application/gzip",
            },
            content=archive_bytes,
        )
        assert r_imp.status_code == 200
        body = r_imp.json()
        assert body["status"] == "ok"
        assert body["restored_counts"]["drives"] == 1
        assert body["restored_counts"]["positions"] == 2
        assert app.state.global_settings_cache is None

    async with sf() as s:
        restored_car = await s.get(Car, 2)
        assert restored_car is not None
        assert restored_car.name == "Zeekr 7X"

    await app.state.orchestrator.stop()
    await engine.dispose()


def _build_raw_archive(rows: list[dict[str, Any]]) -> bytes:
    manifest = {
        "type": "manifest",
        "format_version": 1,
        "app_version": "0.1.0",
        "alembic_revision": "0003_db_indexes_and_types",
        "exported_at": "2026-12-17T12:00:00+00:00",
        "dialect": "postgresql",
        "secrets_mode": "none",
        "include_web_users": False,
        "counts": {},
    }
    lines = [json.dumps(manifest), *(json.dumps(r) for r in rows)]
    return gzip.compress(("\n".join(lines) + "\n").encode("utf-8"))


@pytest.mark.asyncio
async def test_backup_import_rejects_unsafe_urls_and_non_finite_numbers():
    cipher = SecretCipher("strong-key-validation-test")
    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await _seed_sample_dataset(sf, cipher)

    unsafe_url_archive = _build_raw_archive(
        [
            {
                "type": "row",
                "table": "settings",
                "data": {
                    "id": 1,
                    "unit_of_length": "km",
                    "unit_of_temperature": "C",
                    "unit_of_pressure": "bar",
                    "preferred_range": "rated",
                    "currency": "EUR",
                    "grafana_url": "javascript:alert(1)",
                    "language": "es",
                },
            }
        ]
    )
    async with sf() as s:
        with pytest.raises(
            BackupError, match=re.escape("URL inválida en global_settings.grafana_url")
        ):
            await import_backup_stream(s, cipher, _chunk_bytes(unsafe_url_archive))

    bad_records: list[tuple[dict[str, Any], str]] = [
        (
            {
                "type": "row",
                "table": "cars",
                "data": {"id": 2, "vin": "V1", "settings_id": 1, "efficiency": "NaN"},
            },
            "Flotante inválido para columna efficiency",
        ),
        (
            {
                "type": "row",
                "table": "cars",
                "data": {"id": 2, "vin": "V1", "settings_id": 1, "efficiency": True},
            },
            "Flotante inválido para columna efficiency",
        ),
        (
            {
                "type": "row",
                "table": "car_settings",
                "data": {"id": 1, "usable_kwh_new": "NaN"},
            },
            "Decimal inválido para columna usable_kwh_new",
        ),
        (
            {
                "type": "row",
                "table": "car_settings",
                "data": {"id": True, "usable_kwh_new": "94.00"},
            },
            "Entero inválido para columna id",
        ),
        (
            {
                "type": "row",
                "table": "car_settings",
                "data": {"id": 1.5, "usable_kwh_new": "94.00"},
            },
            "Entero inválido para columna id",
        ),
    ]
    for rec, expected_err in bad_records:
        archive = _build_raw_archive([rec])
        async with sf() as s:
            with pytest.raises(BackupError, match=re.escape(expected_err)):
                await import_backup_stream(s, cipher, _chunk_bytes(archive))

    # Original data remains untouched after failed imports
    async with sf() as s:
        gs = (await s.execute(select(GlobalSettings).where(GlobalSettings.id == 1))).scalar_one()
        assert gs.grafana_url is None
        car = await s.get(Car, 2)
        assert car is not None
        assert car.name == "Zeekr 7X"

    await engine.dispose()


def test_backup_transform_account_missing_passphrase_cipher_raises_backup_error():
    from zeekrmate.backup.service import (
        _transform_account_for_export,
        _transform_account_for_import,
    )

    cipher = SecretCipher("strong-key-transform-test")
    sample = {
        "encrypted_password": cipher.encrypt_str("pw"),
        "encrypted_apk_secrets": cipher.encrypt_str("{}"),
        "encrypted_session_json": None,
    }
    with pytest.raises(BackupError):
        _transform_account_for_export(
            sample,
            secrets_mode="passphrase",
            active_cipher=cipher,
            backup_cipher=None,
        )
    with pytest.raises(BackupError):
        _transform_account_for_import(
            sample,
            secrets_mode="passphrase",
            target_cipher=cipher,
            backup_cipher=None,
        )


@pytest.mark.asyncio
async def test_web_backup_import_500_redacts_internal_exception(monkeypatch):
    from zeekrmate.web.routes import backup as backup_routes

    engine, sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    cfg = AppConfig(
        _env_file=None,
        encryption_key="web-backup-500-strong-encryption-key",
        enable_worker=False,
        mqtt_enabled=False,
        grafana_url="http://localhost:3001",
        web_auth_enabled=True,
    )
    app = create_app(config=cfg, session_factory=sf)
    await _seed_sample_dataset(sf, app.state.cipher)

    async def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("secret-db-detail-must-not-leak")

    monkeypatch.setattr(backup_routes, "import_backup_stream", boom)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r_login_page = await client.get("/login")
        csrf_login = re.search(r'name="csrf_token"\s+value="([^"]+)"', r_login_page.text).group(1)
        r_login = await client.post(
            "/login",
            data={"username": "admin", "password": "AdminPass#123", "csrf_token": csrf_login},
            follow_redirects=False,
        )
        assert r_login.status_code == 303

        r_settings = await client.get("/settings")
        csrf_tok = re.search(r'name="csrf_token"\s+value="([^"]+)"', r_settings.text).group(1)

        r_imp = await client.post(
            "/settings/backup/import",
            headers={"X-CSRF-Token": csrf_tok},
            content=b"dummy",
        )
        assert r_imp.status_code == 500
        err_msg = r_imp.json()["error"]
        assert "secret-db-detail-must-not-leak" not in err_msg

    await app.state.orchestrator.stop()
    await engine.dispose()
