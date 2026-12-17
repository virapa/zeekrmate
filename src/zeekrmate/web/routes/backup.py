"""Web UI routes for streaming backup export and atomic restore."""

from __future__ import annotations

import base64
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any, Literal, cast
from urllib.parse import quote

import structlog
from fastapi import APIRouter, Form, Request, status
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from sqlalchemy import select

from zeekrmate.backup import (
    BackupError,
    SecretsMode,
    export_backup_stream,
    import_backup_stream,
)
from zeekrmate.db.models import ZeekrAccount
from zeekrmate.i18n import DEFAULT_LANGUAGE, load_catalog, normalize_language, translate
from zeekrmate.security import DecryptionError
from zeekrmate.web.deps import (
    CipherDep,
    ConfigDep,
    DbDep,
    OrchestratorDep,
    get_cached_global_settings,
    invalidate_global_settings_cache,
    resolve_request_language,
)

router = APIRouter()
logger = structlog.get_logger(__name__)

_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")


@lru_cache(maxsize=1)
def _backup_error_patterns() -> list[tuple[str, re.Pattern[str]]]:
    patterns: list[tuple[str, re.Pattern[str]]] = []
    for key, template in load_catalog(DEFAULT_LANGUAGE).items():
        if not key.startswith("backup.err_"):
            continue
        parts: list[str] = []
        pos = 0
        for match in _PLACEHOLDER_RE.finditer(template):
            parts.append(re.escape(template[pos : match.start()]))
            parts.append(f"(?P<{match.group(1)}>.+?)")
            pos = match.end()
        parts.append(re.escape(template[pos:]))
        patterns.append((key, re.compile("^" + "".join(parts) + "$")))
    return patterns


def _translate_backup_error(exc: BackupError, lang: str) -> str:
    msg = str(exc)
    if normalize_language(lang) == DEFAULT_LANGUAGE:
        return msg
    for key, pattern in _backup_error_patterns():
        match = pattern.fullmatch(msg)
        if match is not None:
            return translate(key, lang=lang, **match.groupdict())
    return msg


def _decode_b64_header(raw: str | None, *, lang: str = DEFAULT_LANGUAGE) -> str | None:
    if not raw:
        return None
    try:
        return base64.b64decode(raw.encode("ascii"), validate=True).decode("utf-8")
    except Exception as exc:
        raise BackupError(translate("backup.invalid_passphrase_header", lang=lang)) from exc


@router.post("/settings/backup/export", response_model=None)
async def export_backup_route(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    cipher: CipherDep,
    secrets_mode: str = Form("passphrase"),
    passphrase: str = Form(""),
    include_web_users: str | None = Form(None),
) -> StreamingResponse | RedirectResponse:
    """Stream a compressed portable backup archive (.zeekrmate.jsonl.gz)."""
    gsettings = await get_cached_global_settings(request, db, cfg)
    lang = resolve_request_language(request, gsettings)

    if secrets_mode not in {"passphrase", "raw", "none"}:
        err = quote(translate("backup.invalid_secrets_mode", lang=lang))
        return RedirectResponse(f"/settings?error={err}", status_code=status.HTTP_303_SEE_OTHER)

    typed_mode = cast(Literal["passphrase", "raw", "none"], secrets_mode)
    clean_pass = passphrase.strip() if passphrase else ""
    if typed_mode == "passphrase" and len(clean_pass) < 8:
        err = quote(translate("backup.passphrase_too_short", lang=lang))
        return RedirectResponse(f"/settings?error={err}", status_code=status.HTTP_303_SEE_OTHER)

    if typed_mode == "passphrase":
        accounts = (await db.execute(select(ZeekrAccount))).scalars().all()
        for acc in accounts:
            try:
                if acc.encrypted_password:
                    cipher.decrypt_str(acc.encrypted_password)
                if acc.encrypted_apk_secrets:
                    cipher.decrypt_str(acc.encrypted_apk_secrets)
                if acc.encrypted_session_json:
                    cipher.decrypt_str(acc.encrypted_session_json)
            except DecryptionError:
                err = quote(translate("backup.decrypt_accounts_failed", lang=lang))
                return RedirectResponse(
                    f"/settings?error={err}",
                    status_code=status.HTTP_303_SEE_OTHER,
                )

    include_users_flag = include_web_users is not None
    ts_label = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    filename = f"zeekrmate-backup-{ts_label}.zeekrmate.jsonl.gz"

    async def _stream_archive() -> AsyncIterator[bytes]:
        session_factory = request.app.state.session_factory
        async with session_factory() as export_session:
            async for chunk in export_backup_stream(
                export_session,
                cipher,
                secrets_mode=cast(SecretsMode, typed_mode),
                passphrase=clean_pass or None,
                include_web_users=include_users_flag,
            ):
                yield chunk

    return StreamingResponse(
        _stream_archive(),
        media_type="application/gzip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/settings/backup/import")
async def import_backup_route(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    cipher: CipherDep,
    orchestrator: OrchestratorDep,
) -> JSONResponse:
    """Atomically replace database contents from a streamed .zeekrmate.jsonl.gz body."""
    gsettings = await get_cached_global_settings(request, db, cfg)
    lang = resolve_request_language(request, gsettings)
    try:
        passphrase = _decode_b64_header(
            request.headers.get("x-backup-passphrase-b64"),
            lang=lang,
        )
    except BackupError as exc:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"error": str(exc)})

    include_web_users = (
        request.headers.get("x-backup-include-web-users", "").strip().lower() == "true"
    )
    backup_lock = request.app.state.backup_lock

    async with backup_lock:
        worker_was_running = bool(cfg.enable_worker)
        if worker_was_running:
            await orchestrator.stop()
        try:
            result = await import_backup_stream(
                db,
                cipher,
                request.stream(),
                passphrase=passphrase,
                include_web_users=include_web_users,
                max_compressed_bytes=cfg.backup_max_compressed_mb * 1024 * 1024,
                max_uncompressed_bytes=cfg.backup_max_uncompressed_mb * 1024 * 1024,
            )
            invalidate_global_settings_cache(request, None)
            orchestrator.reset_runtime_state()
        except BackupError as exc:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={"error": _translate_backup_error(exc, lang)},
            )
        except Exception as exc:
            logger.exception("backup_import_unexpected_error", exc_info=exc)
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content={
                    "error": translate("backup.internal_restore_error", lang=lang),
                },
            )
        finally:
            if worker_was_running:
                await orchestrator.start()

    payload: dict[str, Any] = {
        "status": "ok",
        "preserved_web_users": result.preserved_web_users,
        "accounts_requiring_reauth": result.accounts_requiring_reauth,
        "restored_counts": result.restored_counts,
        "alembic_revision": result.manifest.alembic_revision,
        "exported_at": result.manifest.exported_at,
    }
    return JSONResponse(status_code=status.HTTP_200_OK, content=payload)
