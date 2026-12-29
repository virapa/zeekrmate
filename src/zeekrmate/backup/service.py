"""Portable streaming NDJSON.gz backup export and atomic restore service."""

from __future__ import annotations

import json
import math
import zlib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    Integer,
    Numeric,
    delete,
    func,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession

from zeekrmate import __version__
from zeekrmate.db.models import (
    Address,
    Car,
    CarSettings,
    Charge,
    ChargingProcess,
    Drive,
    GeoFence,
    GeoFenceHoliday,
    GeoFenceTariffRule,
    GlobalSettings,
    Position,
    State,
    WebUser,
    ZeekrAccount,
    as_utc,
)
from zeekrmate.security import DecryptionError, SecretCipher
from zeekrmate.web.auth_security import validate_http_url

BACKUP_FORMAT_VERSION = 1
_BATCH_EXPORT_SIZE = 2000
_BATCH_INSERT_SIZE = 250
_MAX_LINE_BYTES = 16 * 1024 * 1024
_REDACTED_MARKER = ""

SecretsMode = Literal["passphrase", "raw", "none"]
VALID_SECRETS_MODES = frozenset({"passphrase", "raw", "none"})

# Topological insertion order (drives circular start/end position FKs are patched after positions).
BACKUP_MODELS: tuple[type[Any], ...] = (
    GlobalSettings,
    CarSettings,
    ZeekrAccount,
    WebUser,
    Address,
    GeoFence,
    GeoFenceTariffRule,
    GeoFenceHoliday,
    Car,
    Drive,
    Position,
    ChargingProcess,
    Charge,
    State,
)
BACKUP_TABLES: tuple[str, ...] = tuple(m.__tablename__ for m in BACKUP_MODELS)
_MODEL_BY_TABLE: dict[str, type[Any]] = {m.__tablename__: m for m in BACKUP_MODELS}

# Deletion order respecting RESTRICT/FK constraints without relying solely on CASCADE.
_DELETE_ORDER: tuple[type[Any], ...] = (
    State,
    Charge,
    ChargingProcess,
    Position,
    Drive,
    Car,
    GeoFenceHoliday,
    GeoFenceTariffRule,
    GeoFence,
    Address,
    ZeekrAccount,
    CarSettings,
    GlobalSettings,
)


class BackupError(Exception):
    """Raised when backup export, validation, or restore fails."""


@dataclass(frozen=True)
class BackupManifest:
    """Metadata header stored as the first NDJSON record of a backup archive."""

    format_version: int
    app_version: str
    alembic_revision: str
    exported_at: str
    dialect: str
    secrets_mode: SecretsMode
    include_web_users: bool
    counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": "manifest",
            "format_version": self.format_version,
            "app_version": self.app_version,
            "alembic_revision": self.alembic_revision,
            "exported_at": self.exported_at,
            "dialect": self.dialect,
            "secrets_mode": self.secrets_mode,
            "include_web_users": self.include_web_users,
            "counts": self.counts,
        }


@dataclass(frozen=True)
class BackupImportResult:
    """Summary of a completed atomic restore operation."""

    manifest: BackupManifest
    restored_counts: dict[str, int]
    preserved_web_users: bool
    accounts_requiring_reauth: int


async def _read_alembic_revision(session: AsyncSession) -> str:
    try:
        res = await session.execute(text("SELECT version_num FROM alembic_version LIMIT 1"))
        row = res.scalar_one_or_none()
        return str(row) if row else "unknown"
    except Exception:
        return "unknown"


def _serialize_col_value(col: Any, value: Any) -> Any:
    if value is None:
        return None
    col_type = col.type
    if isinstance(col_type, DateTime):
        return as_utc(value).isoformat()
    if isinstance(col_type, Date):
        return value.isoformat()
    if isinstance(col_type, Numeric):
        return str(value)
    if isinstance(col_type, Decimal):
        return str(value)
    if isinstance(col_type, JSON):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return as_utc(value).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def _deserialize_col_value(col: Any, value: Any) -> Any:
    if value is None:
        return None
    col_type = col.type
    if isinstance(col_type, DateTime):
        if isinstance(value, str):
            try:
                return as_utc(datetime.fromisoformat(value))
            except ValueError as exc:
                raise BackupError(f"Timestamp inválido para columna {col.name}") from exc
        raise BackupError(f"Timestamp inválido para columna {col.name}")
    if isinstance(col_type, Date):
        if isinstance(value, str):
            try:
                return date.fromisoformat(value)
            except ValueError as exc:
                raise BackupError(f"Fecha inválida para columna {col.name}") from exc
        raise BackupError(f"Fecha inválida para columna {col.name}")
    if isinstance(col_type, Numeric):
        if isinstance(value, bool):
            raise BackupError(f"Decimal inválido para columna {col.name}")
        try:
            dec = Decimal(str(value))
        except (InvalidOperation, ValueError, TypeError) as exc:
            raise BackupError(f"Decimal inválido para columna {col.name}") from exc
        if not dec.is_finite():
            raise BackupError(f"Decimal inválido para columna {col.name}")
        return dec
    if isinstance(col_type, Boolean):
        if isinstance(value, bool):
            return value
        raise BackupError(f"Booleano inválido para columna {col.name}")
    if isinstance(col_type, Float):
        if isinstance(value, bool):
            raise BackupError(f"Flotante inválido para columna {col.name}")
        try:
            num = float(value)
        except (TypeError, ValueError) as exc:
            raise BackupError(f"Flotante inválido para columna {col.name}") from exc
        if not math.isfinite(num):
            raise BackupError(f"Flotante inválido para columna {col.name}")
        return num
    if isinstance(col_type, Integer):
        if isinstance(value, bool | float):
            raise BackupError(f"Entero inválido para columna {col.name}")
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise BackupError(f"Entero inválido para columna {col.name}") from exc
    if isinstance(col_type, JSON):
        return value
    return value


def _serialize_row(model: type[Any], obj: Any) -> dict[str, Any]:
    return {
        col.name: _serialize_col_value(col, getattr(obj, col.name))
        for col in model.__table__.columns
    }


def _deserialize_row(model: type[Any], raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise BackupError(f"Registro corrupto en tabla {model.__tablename__}")
    parsed: dict[str, Any] = {}
    for col in model.__table__.columns:
        if col.name not in raw:
            if not col.nullable and col.default is None and col.server_default is None:
                raise BackupError(
                    f"Falta la columna obligatoria '{col.name}' en {model.__tablename__}"
                )
            continue
        parsed[col.name] = _deserialize_col_value(col, raw[col.name])
    if model is GlobalSettings:
        for url_field in ("grafana_url", "base_url"):
            raw_url = parsed.get(url_field)
            if raw_url is None:
                continue
            if not isinstance(raw_url, str):
                raise BackupError(f"URL inválida en global_settings.{url_field}")
            try:
                parsed[url_field] = validate_http_url(raw_url)
            except ValueError as exc:
                raise BackupError(f"URL inválida en global_settings.{url_field}") from exc
    return parsed


def _transform_account_for_export(
    row_data: dict[str, Any],
    *,
    secrets_mode: SecretsMode,
    active_cipher: SecretCipher,
    backup_cipher: SecretCipher | None,
) -> dict[str, Any]:
    out = dict(row_data)
    if secrets_mode == "raw":
        return out
    if secrets_mode == "none":
        out["encrypted_password"] = _REDACTED_MARKER
        out["encrypted_apk_secrets"] = _REDACTED_MARKER
        out["encrypted_session_json"] = None
        out["enabled"] = False
        out["status"] = "needs_reauth"
        out["last_error"] = "Credenciales omitidas en backup; vuelve a iniciar sesión en /accounts."
        return out

    if backup_cipher is None:
        raise BackupError("Falta el cifrado con contraseña para el modo 'passphrase'.")
    raw_pw = out.get("encrypted_password") or ""
    raw_sec = out.get("encrypted_apk_secrets") or ""
    raw_sess = out.get("encrypted_session_json")

    if not raw_pw and not raw_sec:
        return out

    try:
        plain_pw = active_cipher.decrypt_str(raw_pw) if raw_pw else ""
        plain_sec = active_cipher.decrypt_str(raw_sec) if raw_sec else ""
        plain_sess = active_cipher.decrypt_str(raw_sess) if raw_sess else None
    except DecryptionError as exc:
        raise BackupError(
            "No se pueden descifrar las credenciales de ZeekrAccount con la ENCRYPTION_KEY activa."
        ) from exc

    out["encrypted_password"] = backup_cipher.encrypt_str(plain_pw) if plain_pw else ""
    out["encrypted_apk_secrets"] = backup_cipher.encrypt_str(plain_sec) if plain_sec else ""
    out["encrypted_session_json"] = backup_cipher.encrypt_str(plain_sess) if plain_sess else None
    return out


def _transform_account_for_import(
    row_data: dict[str, Any],
    *,
    secrets_mode: SecretsMode,
    target_cipher: SecretCipher,
    backup_cipher: SecretCipher | None,
) -> tuple[dict[str, Any], bool]:
    out = dict(row_data)
    raw_pw = out.get("encrypted_password") or ""
    raw_sec = out.get("encrypted_apk_secrets") or ""
    raw_sess = out.get("encrypted_session_json")

    if secrets_mode == "none" or (not raw_pw and not raw_sec):
        out["encrypted_password"] = _REDACTED_MARKER
        out["encrypted_apk_secrets"] = _REDACTED_MARKER
        out["encrypted_session_json"] = None
        out["enabled"] = False
        out["status"] = "needs_reauth"
        return out, True

    if secrets_mode == "raw":
        try:
            if raw_pw:
                target_cipher.decrypt_str(raw_pw)
            if raw_sec:
                target_cipher.decrypt_str(raw_sec)
            if raw_sess:
                target_cipher.decrypt_str(raw_sess)
        except DecryptionError as exc:
            raise BackupError(
                "El backup usa secrets_mode='raw' y la ENCRYPTION_KEY actual no puede "
                "descifrar las credenciales de ZeekrAccount."
            ) from exc
        return out, False

    if backup_cipher is None:
        raise BackupError("Falta el cifrado con contraseña para el modo 'passphrase'.")
    try:
        plain_pw = backup_cipher.decrypt_str(raw_pw) if raw_pw else ""
        plain_sec = backup_cipher.decrypt_str(raw_sec) if raw_sec else ""
        plain_sess = backup_cipher.decrypt_str(raw_sess) if raw_sess else None
    except DecryptionError as exc:
        raise BackupError(
            "Contraseña de respaldo incorrecta o credenciales corruptas en ZeekrAccount."
        ) from exc

    out["encrypted_password"] = target_cipher.encrypt_str(plain_pw) if plain_pw else ""
    out["encrypted_apk_secrets"] = target_cipher.encrypt_str(plain_sec) if plain_sec else ""
    out["encrypted_session_json"] = target_cipher.encrypt_str(plain_sess) if plain_sess else None
    return out, False


def _transform_car_settings_for_export(
    row_data: dict[str, Any],
    *,
    secrets_mode: SecretsMode,
    active_cipher: SecretCipher,
    backup_cipher: SecretCipher | None,
) -> dict[str, Any]:
    out = dict(row_data)
    raw_tok = out.get("encrypted_abrp_token")
    if not raw_tok:
        return out
    if secrets_mode == "raw":
        return out
    if secrets_mode == "none":
        out["encrypted_abrp_token"] = None
        out["abrp_enabled"] = False
        return out
    if backup_cipher is None:
        raise BackupError("Falta el cifrado con contraseña para el modo 'passphrase'.")
    try:
        plain_tok = active_cipher.decrypt_str(raw_tok)
    except DecryptionError as exc:
        raise BackupError(
            "No se puede descifrar el token ABRP de CarSettings con la ENCRYPTION_KEY activa."
        ) from exc
    out["encrypted_abrp_token"] = backup_cipher.encrypt_str(plain_tok) if plain_tok else None
    return out


def _transform_car_settings_for_import(
    row_data: dict[str, Any],
    *,
    secrets_mode: SecretsMode,
    target_cipher: SecretCipher,
    backup_cipher: SecretCipher | None,
) -> dict[str, Any]:
    out = dict(row_data)
    raw_tok = out.get("encrypted_abrp_token")
    if not raw_tok:
        return out
    if secrets_mode == "none":
        out["encrypted_abrp_token"] = None
        out["abrp_enabled"] = False
        return out
    if secrets_mode == "raw":
        try:
            target_cipher.decrypt_str(raw_tok)
        except DecryptionError as exc:
            raise BackupError(
                "El backup usa secrets_mode='raw' y la ENCRYPTION_KEY actual no puede "
                "descifrar el token ABRP de CarSettings."
            ) from exc
        return out
    if backup_cipher is None:
        raise BackupError("Falta el cifrado con contraseña para el modo 'passphrase'.")
    try:
        plain_tok = backup_cipher.decrypt_str(raw_tok)
    except DecryptionError as exc:
        raise BackupError(
            "Contraseña de respaldo incorrecta o token ABRP corrupto en CarSettings."
        ) from exc
    out["encrypted_abrp_token"] = target_cipher.encrypt_str(plain_tok) if plain_tok else None
    return out


def _validate_secret_options(secrets_mode: SecretsMode, passphrase: str | None) -> None:
    if secrets_mode not in VALID_SECRETS_MODES:
        raise BackupError(f"Modo de secretos no soportado: {secrets_mode!r}")
    if secrets_mode == "passphrase" and (not passphrase or len(passphrase.strip()) < 8):
        raise BackupError(
            "El modo 'passphrase' requiere una contraseña de respaldo de al menos 8 caracteres."
        )


async def export_backup_stream(
    session: AsyncSession,
    cipher: SecretCipher,
    *,
    secrets_mode: SecretsMode = "passphrase",
    passphrase: str | None = None,
    include_web_users: bool = False,
) -> AsyncIterator[bytes]:
    """Stream a gzipped NDJSON backup covering all configured tables in snapshot isolation."""
    _validate_secret_options(secrets_mode, passphrase)
    backup_cipher = SecretCipher(passphrase) if secrets_mode == "passphrase" else None

    if session.in_transaction():
        await session.rollback()

    bind = session.get_bind()
    dialect = bind.dialect.name
    if dialect == "postgresql":
        await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})

    models_to_export = tuple(m for m in BACKUP_MODELS if include_web_users or m is not WebUser)

    counts: dict[str, int] = {}
    for model in models_to_export:
        total = (await session.execute(select(func.count()).select_from(model))).scalar_one()
        counts[model.__tablename__] = int(total)

    alembic_rev = await _read_alembic_revision(session)
    manifest = BackupManifest(
        format_version=BACKUP_FORMAT_VERSION,
        app_version=__version__,
        alembic_revision=alembic_rev,
        exported_at=datetime.now(UTC).isoformat(),
        dialect=dialect,
        secrets_mode=secrets_mode,
        include_web_users=include_web_users,
        counts=counts,
    )

    comp = zlib.compressobj(level=6, wbits=16 + zlib.MAX_WBITS)
    manifest_line = json.dumps(manifest.to_dict(), ensure_ascii=False, separators=(",", ":")) + "\n"
    first_bytes = comp.compress(manifest_line.encode("utf-8"))
    if first_bytes:
        yield first_bytes

    try:
        for model in models_to_export:
            table_name = model.__tablename__
            last_id = -1
            buf: list[str] = []
            while True:
                stmt = (
                    select(model)
                    .where(model.id > last_id)
                    .order_by(model.id.asc())
                    .limit(_BATCH_EXPORT_SIZE)
                )
                rows = (await session.execute(stmt)).scalars().all()
                if not rows:
                    break
                for row in rows:
                    last_id = int(row.id)
                    data = _serialize_row(model, row)
                    if model is ZeekrAccount:
                        data = _transform_account_for_export(
                            data,
                            secrets_mode=secrets_mode,
                            active_cipher=cipher,
                            backup_cipher=backup_cipher,
                        )
                    elif model is CarSettings:
                        data = _transform_car_settings_for_export(
                            data,
                            secrets_mode=secrets_mode,
                            active_cipher=cipher,
                            backup_cipher=backup_cipher,
                        )
                    line = json.dumps(
                        {"type": "row", "table": table_name, "data": data},
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    buf.append(line + "\n")
                    if len(buf) >= 250:
                        chunk = comp.compress("".join(buf).encode("utf-8"))
                        buf.clear()
                        if chunk:
                            yield chunk
            if buf:
                chunk = comp.compress("".join(buf).encode("utf-8"))
                buf.clear()
                if chunk:
                    yield chunk

        tail = comp.flush()
        if tail:
            yield tail
    finally:
        await session.rollback()


async def export_backup_to_file(
    session: AsyncSession,
    cipher: SecretCipher,
    output_path: Path,
    *,
    secrets_mode: SecretsMode = "passphrase",
    passphrase: str | None = None,
    include_web_users: bool = False,
) -> Path:
    """Write a complete compressed backup archive to disk."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("wb") as fh:
        async for chunk in export_backup_stream(
            session,
            cipher,
            secrets_mode=secrets_mode,
            passphrase=passphrase,
            include_web_users=include_web_users,
        ):
            fh.write(chunk)
    return output_path


async def _iter_ndjson_lines(
    byte_chunks: AsyncIterator[bytes],
    *,
    max_compressed_bytes: int,
    max_uncompressed_bytes: int,
) -> AsyncIterator[dict[str, Any]]:
    decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
    compressed_total = 0
    uncompressed_total = 0
    line_buf = bytearray()

    def _emit_ready_lines() -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        while True:
            nl_idx = line_buf.find(b"\n")
            if nl_idx < 0:
                break
            raw_line = bytes(line_buf[:nl_idx]).strip()
            del line_buf[: nl_idx + 1]
            if raw_line:
                try:
                    obj = json.loads(raw_line.decode("utf-8"))
                except Exception as exc:
                    raise BackupError("Línea JSON corrupta en el archivo de backup.") from exc
                if not isinstance(obj, dict):
                    raise BackupError("Registro inválido en el archivo de backup.")
                records.append(obj)
        if len(line_buf) > _MAX_LINE_BYTES:
            raise BackupError("Línea demasiado grande en el archivo de backup.")
        return records

    def _feed_decompressed(data: bytes) -> list[dict[str, Any]]:
        nonlocal uncompressed_total
        uncompressed_total += len(data)
        if uncompressed_total > max_uncompressed_bytes:
            raise BackupError("El backup descomprimido supera el tamaño máximo permitido.")
        line_buf.extend(data)
        return _emit_ready_lines()

    async for chunk in byte_chunks:
        if not chunk:
            continue
        compressed_total += len(chunk)
        if compressed_total > max_compressed_bytes:
            raise BackupError("El archivo de backup comprimido supera el límite permitido.")
        try:
            pos = 0
            view = memoryview(chunk)
            while pos < len(view):
                out = decomp.decompress(view[pos:], 1024 * 1024)
                pos = len(view) - len(decomp.unconsumed_tail)
                if out:
                    for rec in _feed_decompressed(out):
                        yield rec
                if decomp.eof and pos < len(view):
                    decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
        except zlib.error as exc:
            raise BackupError("Archivo .gz inválido o corrupto.") from exc

    try:
        tail = decomp.flush()
    except zlib.error as exc:
        raise BackupError("Final de flujo .gz corrupto.") from exc
    if tail:
        for rec in _feed_decompressed(tail):
            yield rec

    if line_buf.strip():
        try:
            obj = json.loads(bytes(line_buf).decode("utf-8"))
        except Exception as exc:
            raise BackupError("Última línea JSON corrupta en el archivo de backup.") from exc
        if not isinstance(obj, dict):
            raise BackupError("Último registro inválido en el archivo de backup.")
        yield obj


async def _flush_batch(
    session: AsyncSession,
    model: type[Any],
    batch: list[dict[str, Any]],
) -> None:
    if not batch:
        return
    await session.execute(insert(model.__table__), batch)
    batch.clear()


async def _reset_postgres_sequences(
    session: AsyncSession,
    restored_models: list[type[Any]],
) -> None:
    for model in restored_models:
        tbl = model.__tablename__
        max_id = (await session.execute(select(func.max(model.id)))).scalar_one_or_none()
        if max_id is None:
            await session.execute(
                text("SELECT setval(pg_get_serial_sequence(:tbl, 'id'), 1, false)").bindparams(
                    tbl=tbl
                )
            )
        else:
            await session.execute(
                text("SELECT setval(pg_get_serial_sequence(:tbl, 'id'), :val, true)").bindparams(
                    tbl=tbl, val=int(max_id)
                )
            )


async def import_backup_stream(
    session: AsyncSession,
    cipher: SecretCipher,
    byte_chunks: AsyncIterator[bytes],
    *,
    passphrase: str | None = None,
    include_web_users: bool = False,
    max_compressed_bytes: int = 512 * 1024 * 1024,
    max_uncompressed_bytes: int = 2048 * 1024 * 1024,
) -> BackupImportResult:
    """Atomically replace database contents from a streamed .zeekrmate.jsonl.gz archive."""
    if session.in_transaction():
        await session.rollback()

    records = _iter_ndjson_lines(
        byte_chunks,
        max_compressed_bytes=max_compressed_bytes,
        max_uncompressed_bytes=max_uncompressed_bytes,
    )

    manifest_raw = await anext(records, None)
    if manifest_raw is None or manifest_raw.get("type") != "manifest":
        raise BackupError("Falta la cabecera 'manifest' válida al inicio del backup.")

    fmt_ver = manifest_raw.get("format_version")
    if fmt_ver != BACKUP_FORMAT_VERSION:
        raise BackupError(f"Versión de formato de backup no soportada: {fmt_ver!r}")

    secrets_mode = manifest_raw.get("secrets_mode")
    if secrets_mode not in VALID_SECRETS_MODES:
        raise BackupError(f"Modo de secretos inválido en manifest: {secrets_mode!r}")

    if secrets_mode == "passphrase" and not passphrase:
        raise BackupError("Este backup está cifrado con contraseña; introduce la contraseña.")

    backup_includes_web_users = bool(manifest_raw.get("include_web_users", False))
    if include_web_users and not backup_includes_web_users:
        raise BackupError("El archivo de backup no incluye usuarios web (include_web_users=false).")

    raw_counts = manifest_raw.get("counts") or {}
    if not isinstance(raw_counts, dict):
        raise BackupError("Campo 'counts' inválido en el manifest.")
    if include_web_users and int(raw_counts.get("web_users", 0)) <= 0:
        raise BackupError("El backup no contiene ningún usuario web válido para restaurar.")

    manifest = BackupManifest(
        format_version=BACKUP_FORMAT_VERSION,
        app_version=str(manifest_raw.get("app_version") or "unknown"),
        alembic_revision=str(manifest_raw.get("alembic_revision") or "unknown"),
        exported_at=str(manifest_raw.get("exported_at") or ""),
        dialect=str(manifest_raw.get("dialect") or "unknown"),
        secrets_mode=secrets_mode,
        include_web_users=backup_includes_web_users,
        counts={str(k): int(v) for k, v in raw_counts.items()},
    )

    backup_cipher = (
        SecretCipher(passphrase) if secrets_mode == "passphrase" and passphrase else None
    )
    restored_counts: dict[str, int] = dict.fromkeys(BACKUP_TABLES, 0)
    accounts_requiring_reauth = 0
    drive_pos_refs: list[tuple[int, int | None, int | None]] = []
    batch: list[dict[str, Any]] = []
    current_table: str | None = None
    seen_tables: set[str] = set()
    cleared_tables = False
    dialect = session.get_bind().dialect.name

    async with session.begin():
        async for rec in records:
            if not cleared_tables:
                for del_model in _DELETE_ORDER:
                    await session.execute(delete(del_model))
                if include_web_users:
                    await session.execute(delete(WebUser))
                cleared_tables = True

            if rec.get("type") != "row":
                raise BackupError(f"Tipo de registro desconocido: {rec.get('type')!r}")

            table_name = rec.get("table")
            if not isinstance(table_name, str) or table_name not in _MODEL_BY_TABLE:
                raise BackupError(f"Tabla desconocida en el backup: {table_name!r}")

            if table_name == "web_users" and not include_web_users:
                continue

            if current_table is not None and table_name != current_table:
                await _flush_batch(session, _MODEL_BY_TABLE[current_table], batch)
                if table_name in seen_tables:
                    raise BackupError(f"Registros desordenados para tabla {table_name}.")
                if current_table == "positions" and drive_pos_refs:
                    await _patch_drive_positions(session, drive_pos_refs)
                    drive_pos_refs.clear()

            current_table = table_name
            seen_tables.add(table_name)
            model = _MODEL_BY_TABLE[table_name]
            row_data = _deserialize_row(model, rec.get("data"))

            if model is ZeekrAccount:
                row_data, needs_reauth = _transform_account_for_import(
                    row_data,
                    secrets_mode=secrets_mode,
                    target_cipher=cipher,
                    backup_cipher=backup_cipher,
                )
                if needs_reauth:
                    accounts_requiring_reauth += 1
            elif model is CarSettings:
                row_data = _transform_car_settings_for_import(
                    row_data,
                    secrets_mode=secrets_mode,
                    target_cipher=cipher,
                    backup_cipher=backup_cipher,
                )
            elif model is Drive:
                start_pos = row_data.get("start_position_id")
                end_pos = row_data.get("end_position_id")
                if start_pos is not None or end_pos is not None:
                    drive_pos_refs.append((int(row_data["id"]), start_pos, end_pos))
                row_data["start_position_id"] = None
                row_data["end_position_id"] = None

            batch.append(row_data)
            restored_counts[table_name] += 1
            if len(batch) >= _BATCH_INSERT_SIZE:
                await _flush_batch(session, model, batch)

        if not cleared_tables:
            # Valid empty backup archive with manifest only
            for del_model in _DELETE_ORDER:
                await session.execute(delete(del_model))
            if include_web_users:
                await session.execute(delete(WebUser))

        if current_table is not None:
            await _flush_batch(session, _MODEL_BY_TABLE[current_table], batch)
        if drive_pos_refs:
            await _patch_drive_positions(session, drive_pos_refs)
            drive_pos_refs.clear()

        if dialect == "postgresql":
            models_to_reset = [m for m in BACKUP_MODELS if include_web_users or m is not WebUser]
            await _reset_postgres_sequences(session, models_to_reset)

    if not include_web_users:
        restored_counts.pop("web_users", None)

    return BackupImportResult(
        manifest=manifest,
        restored_counts=restored_counts,
        preserved_web_users=not include_web_users,
        accounts_requiring_reauth=accounts_requiring_reauth,
    )


async def _patch_drive_positions(
    session: AsyncSession,
    refs: list[tuple[int, int | None, int | None]],
) -> None:
    for drive_id, start_pos_id, end_pos_id in refs:
        await session.execute(
            update(Drive)
            .where(Drive.id == drive_id)
            .values(start_position_id=start_pos_id, end_position_id=end_pos_id)
        )


async def _file_chunk_iter(path: Path, chunk_size: int = 256 * 1024) -> AsyncIterator[bytes]:
    with path.open("rb") as fh:
        while True:
            data = fh.read(chunk_size)
            if not data:
                break
            yield data


async def import_backup_from_file(
    session: AsyncSession,
    cipher: SecretCipher,
    input_path: Path,
    *,
    passphrase: str | None = None,
    include_web_users: bool = False,
    max_compressed_bytes: int = 512 * 1024 * 1024,
    max_uncompressed_bytes: int = 2048 * 1024 * 1024,
) -> BackupImportResult:
    """Restore database atomically from a local .zeekrmate.jsonl.gz file."""
    return await import_backup_stream(
        session,
        cipher,
        _file_chunk_iter(input_path),
        passphrase=passphrase,
        include_web_users=include_web_users,
        max_compressed_bytes=max_compressed_bytes,
        max_uncompressed_bytes=max_uncompressed_bytes,
    )
