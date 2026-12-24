"""Zeekr account onboarding, APK secret management, and vehicle sync routes."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Form, Request, UploadFile, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from zeekrmate.config import AppConfig
from zeekrmate.db.models import ZeekrAccount
from zeekrmate.i18n import translate
from zeekrmate.web.auth_security import redact_sensitive_text
from zeekrmate.web.deps import (
    CipherDep,
    ConfigDep,
    DbDep,
    OrchestratorDep,
    base_template_context,
    get_cached_global_settings,
    resolve_request_language,
    templates,
)
from zeekrmate.zeekr.types import ApkSecrets

router = APIRouter()
_MAX_SECRETS_BYTES = 65_536

_COUNTRY_CODES_BY_GROUP: list[tuple[str, list[str]]] = [
    (
        "group_eu",
        ["ES", "SE", "NL", "NO", "DE", "DK", "CH", "BE", "FR", "IT", "PT", "AT", "GR", "PL", "GB"],
    ),
    (
        "group_sea",
        ["AU", "NZ", "TH", "SG", "MY", "PH", "ID", "HK", "KZ"],
    ),
    (
        "group_uae",
        ["AE", "SA", "QA", "KW", "BH", "IL"],
    ),
    (
        "group_la",
        ["MX", "BR", "CO", "CR", "UY", "CL"],
    ),
]


def get_country_groups(lang: str) -> list[tuple[str, list[tuple[str, str]]]]:
    """Return localized Zeekr region groups and country labels for the active language."""
    return [
        (
            translate(f"countries.{group_key}", lang=lang),
            [(code, translate(f"countries.{code}", lang=lang)) for code in codes],
        )
        for group_key, codes in _COUNTRY_CODES_BY_GROUP
    ]


def _read_secrets_file_sync(file_path: str) -> dict[str, Any] | None:
    path = Path(file_path)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


async def _load_env_secrets_if_configured(config: AppConfig) -> dict[str, Any] | None:
    if not config.zeekr_secrets_file:
        return None
    return await asyncio.to_thread(_read_secrets_file_sync, config.zeekr_secrets_file)


@router.get("/accounts", response_class=HTMLResponse)
async def list_accounts(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
) -> HTMLResponse:
    """Render Zeekr accounts and onboarding form."""
    gsettings = await get_cached_global_settings(request, db, cfg)
    lang = resolve_request_language(request, gsettings)
    accounts = (await db.execute(select(ZeekrAccount).order_by(ZeekrAccount.id))).scalars().all()
    has_secrets_file = (await _load_env_secrets_if_configured(cfg)) is not None
    return templates.TemplateResponse(
        request,
        "accounts.html",
        base_template_context(
            request,
            gsettings,
            accounts=accounts,
            has_secrets_file=has_secrets_file,
            country_groups=get_country_groups(lang),
            default_country_code=(cfg.default_country_code or "ES").upper(),
            error=request.query_params.get("error"),
            message=request.query_params.get("message"),
        ),
    )


async def _parse_apk_secrets_from_form(
    *,
    cfg: ConfigDep,
    lang: str,
    secrets_json: str,
    secrets_file: UploadFile | None,
    use_env_secrets_file: str | None,
    hmac_access_key: str,
    hmac_secret_key: str,
    password_public_key: str,
    vin_key: str,
    vin_iv: str,
    prod_secret: str,
    allow_empty: bool = False,
) -> ApkSecrets | None:
    """Parse optional or required APK secrets from form inputs."""
    has_individual = any(
        val.strip()
        for val in (
            hmac_access_key,
            hmac_secret_key,
            password_public_key,
            vin_key,
            vin_iv,
            prod_secret,
        )
    )
    has_file = secrets_file is not None and bool(secrets_file.filename)
    has_json = bool(secrets_json.strip())

    if (
        allow_empty
        and not has_file
        and not has_json
        and not use_env_secrets_file
        and not has_individual
    ):
        return None

    raw_secrets: dict[str, Any] = {}
    if has_file and secrets_file is not None:
        raw_bytes = await secrets_file.read(_MAX_SECRETS_BYTES + 1)
        if len(raw_bytes) > _MAX_SECRETS_BYTES:
            raise ValueError(translate("accounts.secrets_file_too_large", lang=lang))
        if raw_bytes.strip():
            loaded = json.loads(raw_bytes.decode("utf-8"))
            if not isinstance(loaded, dict):
                raise ValueError(translate("accounts.secrets_json_must_be_object", lang=lang))
            raw_secrets = loaded
    elif has_json:
        if len(secrets_json) > _MAX_SECRETS_BYTES:
            raise ValueError(translate("accounts.secrets_json_too_large", lang=lang))
        loaded = json.loads(secrets_json)
        if not isinstance(loaded, dict):
            raise ValueError(translate("accounts.secrets_json_must_be_object", lang=lang))
        raw_secrets = loaded
    elif use_env_secrets_file and (env_data := await _load_env_secrets_if_configured(cfg)):
        raw_secrets = env_data
    else:
        raw_secrets = {
            "hmac_access_key": hmac_access_key,
            "hmac_secret_key": hmac_secret_key,
            "password_public_key": password_public_key,
            "vin_key": vin_key,
            "vin_iv": vin_iv,
            "prod_secret": prod_secret,
        }
    return ApkSecrets.from_json_dict(raw_secrets)


@router.post("/accounts")
async def create_or_update_account(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    cipher: CipherDep,
    orchestrator: OrchestratorDep,
    label: str = Form("Cuenta Zeekr Secundaria"),
    username: str = Form(...),
    password: str = Form(...),
    country_code: str = Form("ES"),
    secrets_json: str = Form(""),
    secrets_file: UploadFile | None = None,
    use_env_secrets_file: str | None = Form(None),
    hmac_access_key: str = Form(""),
    hmac_secret_key: str = Form(""),
    password_public_key: str = Form(""),
    vin_key: str = Form(""),
    vin_iv: str = Form(""),
    prod_secret: str = Form(""),
) -> RedirectResponse:
    """Save encrypted Zeekr credentials + APK secrets and test vehicle sync."""
    gsettings = await get_cached_global_settings(request, db, cfg)
    lang = resolve_request_language(request, gsettings)
    try:
        parsed_secrets = await _parse_apk_secrets_from_form(
            cfg=cfg,
            lang=lang,
            secrets_json=secrets_json,
            secrets_file=secrets_file,
            use_env_secrets_file=use_env_secrets_file,
            hmac_access_key=hmac_access_key,
            hmac_secret_key=hmac_secret_key,
            password_public_key=password_public_key,
            vin_key=vin_key,
            vin_iv=vin_iv,
            prod_secret=prod_secret,
            allow_empty=False,
        )
        assert parsed_secrets is not None
    except (json.JSONDecodeError, UnicodeDecodeError):
        err = quote(translate("accounts.secrets_json_invalid", lang=lang))
        return RedirectResponse(f"/accounts?error={err}", status_code=status.HTTP_303_SEE_OTHER)
    except Exception as exc:
        err = quote(redact_sensitive_text(exc, max_len=180))
        return RedirectResponse(f"/accounts?error={err}", status_code=status.HTTP_303_SEE_OTHER)

    existing = (
        await db.execute(select(ZeekrAccount).where(ZeekrAccount.username == username.strip()))
    ).scalar_one_or_none()
    if existing is None:
        account = ZeekrAccount(
            label=label.strip() or username.strip(),
            username=username.strip(),
            country_code=country_code.strip().upper() or "ES",
            encrypted_password=cipher.encrypt_str(password),
            encrypted_apk_secrets=cipher.encrypt_json(parsed_secrets.to_dict()),
            status="pending",
            enabled=True,
        )
        db.add(account)
    else:
        account = existing
        account.label = label.strip() or account.label
        account.country_code = country_code.strip().upper() or account.country_code
        account.encrypted_password = cipher.encrypt_str(password)
        account.encrypted_apk_secrets = cipher.encrypt_json(parsed_secrets.to_dict())
        account.encrypted_session_json = None
        account.enabled = True
        account.status = "pending"

    await db.commit()
    orchestrator.reset_relogin_state(account.id)
    orchestrator.invalidate_adapter(account.id)

    try:
        cars = await orchestrator.sync_account_vehicles(account.id)
        await orchestrator.reload_accounts()
        msg = quote(translate("accounts.connected_vehicles", lang=lang, count=len(cars)))
        return RedirectResponse(f"/accounts?message={msg}", status_code=status.HTTP_303_SEE_OTHER)
    except Exception as exc:
        account.status = "error"
        account.last_error = redact_sensitive_text(exc, max_len=500)
        await db.commit()
        safe_msg = redact_sensitive_text(exc, max_len=180)
        err = quote(translate("accounts.connect_error", lang=lang, error=safe_msg))
        return RedirectResponse(
            f"/accounts?error={err}",
            status_code=status.HTTP_303_SEE_OTHER,
        )


@router.post("/accounts/{account_id}/sync")
async def sync_account(
    account_id: int,
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    orchestrator: OrchestratorDep,
) -> RedirectResponse:
    """Sync vehicles for an existing account."""
    gsettings = await get_cached_global_settings(request, db, cfg)
    lang = resolve_request_language(request, gsettings)
    orchestrator.reset_relogin_state(account_id)
    try:
        cars = await orchestrator.sync_account_vehicles(account_id)
        msg = quote(translate("accounts.vehicles_synced", lang=lang, count=len(cars)))
        return RedirectResponse(
            f"/accounts?message={msg}",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    except Exception as exc:
        err = quote(redact_sensitive_text(exc, max_len=180))
        return RedirectResponse(f"/accounts?error={err}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/accounts/{account_id}/relogin")
async def relogin_account(
    account_id: int,
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    orchestrator: OrchestratorDep,
) -> RedirectResponse:
    """Force fresh login for account_id."""
    account = await db.get(ZeekrAccount, account_id)
    if account is None:
        return RedirectResponse("/accounts", status_code=status.HTTP_303_SEE_OTHER)
    gsettings = await get_cached_global_settings(request, db, cfg)
    lang = resolve_request_language(request, gsettings)
    orchestrator.reset_relogin_state(account_id)
    try:
        adapter = orchestrator.get_or_create_adapter(account)
        await adapter.force_relogin()
        account.status = "connected"
        account.last_error = None
        await db.commit()
        msg = quote(translate("accounts.session_renewed", lang=lang))
        return RedirectResponse(
            f"/accounts?message={msg}",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    except Exception as exc:
        account.status = "error"
        account.last_error = redact_sensitive_text(exc, max_len=500)
        await db.commit()
        err = quote(redact_sensitive_text(exc, max_len=180))
        return RedirectResponse(f"/accounts?error={err}", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/accounts/{account_id}/edit", response_class=HTMLResponse, response_model=None)
async def edit_account_page(
    account_id: int,
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
) -> HTMLResponse | RedirectResponse:
    """Render form to edit an existing Zeekr account."""
    account = await db.get(ZeekrAccount, account_id)
    if account is None:
        return RedirectResponse("/accounts", status_code=status.HTTP_303_SEE_OTHER)
    gsettings = await get_cached_global_settings(request, db, cfg)
    lang = resolve_request_language(request, gsettings)
    has_secrets_file = (await _load_env_secrets_if_configured(cfg)) is not None
    return templates.TemplateResponse(
        request,
        "accounts_edit.html",
        base_template_context(
            request,
            gsettings,
            account=account,
            has_secrets_file=has_secrets_file,
            country_groups=get_country_groups(lang),
            error=request.query_params.get("error"),
            message=request.query_params.get("message"),
        ),
    )


@router.post("/accounts/{account_id}/edit")
async def update_account(
    account_id: int,
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    cipher: CipherDep,
    orchestrator: OrchestratorDep,
    label: str = Form(...),
    username: str = Form(...),
    country_code: str = Form("ES"),
    password: str = Form(""),
    enabled: str | None = Form(None),
    secrets_json: str = Form(""),
    secrets_file: UploadFile | None = None,
    use_env_secrets_file: str | None = Form(None),
    hmac_access_key: str = Form(""),
    hmac_secret_key: str = Form(""),
    password_public_key: str = Form(""),
    vin_key: str = Form(""),
    vin_iv: str = Form(""),
    prod_secret: str = Form(""),
) -> RedirectResponse:
    """Update an existing Zeekr account without requiring re-entry of unchanged secrets."""
    account = await db.get(ZeekrAccount, account_id)
    if account is None:
        return RedirectResponse("/accounts", status_code=status.HTTP_303_SEE_OTHER)

    gsettings = await get_cached_global_settings(request, db, cfg)
    lang = resolve_request_language(request, gsettings)

    clean_username = username.strip()
    if clean_username != account.username:
        conflict = (
            await db.execute(
                select(ZeekrAccount).where(
                    ZeekrAccount.username == clean_username,
                    ZeekrAccount.id != account.id,
                )
            )
        ).scalar_one_or_none()
        if conflict is not None:
            err = quote(translate("accounts.username_taken", lang=lang))
            return RedirectResponse(
                f"/accounts/{account_id}/edit?error={err}",
                status_code=status.HTTP_303_SEE_OTHER,
            )

    try:
        parsed_secrets = await _parse_apk_secrets_from_form(
            cfg=cfg,
            lang=lang,
            secrets_json=secrets_json,
            secrets_file=secrets_file,
            use_env_secrets_file=use_env_secrets_file,
            hmac_access_key=hmac_access_key,
            hmac_secret_key=hmac_secret_key,
            password_public_key=password_public_key,
            vin_key=vin_key,
            vin_iv=vin_iv,
            prod_secret=prod_secret,
            allow_empty=True,
        )
    except (json.JSONDecodeError, UnicodeDecodeError):
        err = quote(translate("accounts.secrets_json_invalid", lang=lang))
        return RedirectResponse(
            f"/accounts/{account_id}/edit?error={err}",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    except Exception as exc:
        err = quote(redact_sensitive_text(exc, max_len=180))
        return RedirectResponse(
            f"/accounts/{account_id}/edit?error={err}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    clean_country = country_code.strip().upper() or account.country_code
    creds_changed = (
        bool(password)
        or clean_username != account.username
        or clean_country != account.country_code
        or parsed_secrets is not None
    )

    account.label = label.strip() or account.label
    account.username = clean_username
    account.country_code = clean_country
    account.enabled = enabled is not None
    if password:
        account.encrypted_password = cipher.encrypt_str(password)
    if parsed_secrets is not None:
        account.encrypted_apk_secrets = cipher.encrypt_json(parsed_secrets.to_dict())
    if creds_changed:
        account.encrypted_session_json = None
        account.status = "pending"
        account.last_error = None

    await db.commit()
    orchestrator.reset_relogin_state(account.id)
    orchestrator.invalidate_adapter(account.id)

    if creds_changed and account.enabled:
        try:
            cars = await orchestrator.sync_account_vehicles(account.id)
            await orchestrator.reload_accounts()
            msg = quote(translate("accounts.connected_vehicles", lang=lang, count=len(cars)))
            return RedirectResponse(
                f"/accounts?message={msg}",
                status_code=status.HTTP_303_SEE_OTHER,
            )
        except Exception as exc:
            account.status = "error"
            account.last_error = redact_sensitive_text(exc, max_len=500)
            await db.commit()
            await orchestrator.reload_accounts()
            safe_msg = redact_sensitive_text(exc, max_len=180)
            err = quote(translate("accounts.connect_error", lang=lang, error=safe_msg))
            return RedirectResponse(
                f"/accounts?error={err}",
                status_code=status.HTTP_303_SEE_OTHER,
            )

    await orchestrator.reload_accounts()
    msg = quote(translate("accounts.updated", lang=lang))
    return RedirectResponse(
        f"/accounts?message={msg}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post("/accounts/{account_id}/delete")
async def delete_account(
    account_id: int,
    db: DbDep,
    orchestrator: OrchestratorDep,
) -> RedirectResponse:
    """Delete Zeekr account and reload worker tasks."""
    account = await db.get(ZeekrAccount, account_id)
    if account is not None:
        await db.delete(account)
        await db.commit()
        await orchestrator.reload_accounts()
    return RedirectResponse("/accounts", status_code=status.HTTP_303_SEE_OTHER)
