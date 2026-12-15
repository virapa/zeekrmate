"""Zeekr account onboarding, APK secret management, and vehicle sync routes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Form, Request, UploadFile, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zeekrmate.config import AppConfig
from zeekrmate.db.models import ZeekrAccount
from zeekrmate.web.deps import (
    base_template_context,
    ensure_global_settings,
    get_app_config,
    get_cipher,
    get_db,
    get_orchestrator,
    templates,
)
from zeekrmate.zeekr.types import ApkSecrets

router = APIRouter()

ZEEKR_COUNTRY_GROUPS: list[tuple[str, list[tuple[str, str]]]] = [
    (
        "Europa (EU)",
        [
            ("ES", "España (ES)"),
            ("SE", "Suecia (SE)"),
            ("NL", "Países Bajos (NL)"),
            ("NO", "Noruega (NO)"),
            ("DE", "Alemania (DE)"),
            ("DK", "Dinamarca (DK)"),
            ("CH", "Suiza (CH)"),
            ("BE", "Bélgica (BE)"),
            ("FR", "Francia (FR)"),
            ("IT", "Italia (IT)"),
            ("PT", "Portugal (PT)"),
            ("AT", "Austria (AT)"),
            ("GR", "Grecia (GR)"),
            ("PL", "Polonia (PL)"),
            ("GB", "Reino Unido (GB)"),
        ],
    ),
    (
        "Asia-Pacífico / Oceanía (SEA)",
        [
            ("AU", "Australia (AU)"),
            ("NZ", "Nueva Zelanda (NZ)"),
            ("TH", "Tailandia (TH)"),
            ("SG", "Singapur (SG)"),
            ("MY", "Malasia (MY)"),
            ("PH", "Filipinas (PH)"),
            ("ID", "Indonesia (ID)"),
            ("HK", "Hong Kong (HK)"),
            ("KZ", "Kazajistán (KZ)"),
        ],
    ),
    (
        "Oriente Medio (UAE)",
        [
            ("AE", "Emiratos Árabes Unidos (AE)"),
            ("SA", "Arabia Saudí (SA)"),
            ("QA", "Catar (QA)"),
            ("KW", "Kuwait (KW)"),
            ("BH", "Baréin (BH)"),
            ("IL", "Israel (IL)"),
        ],
    ),
    (
        "Latinoamérica (LA)",
        [
            ("MX", "México (MX)"),
            ("BR", "Brasil (BR)"),
            ("CO", "Colombia (CO)"),
            ("CR", "Costa Rica (CR)"),
            ("UY", "Uruguay (UY)"),
            ("CL", "Chile (CL)"),
        ],
    ),
]


def _load_env_secrets_if_configured(config: AppConfig) -> dict[str, Any] | None:
    if not config.zeekr_secrets_file:
        return None
    path = Path(config.zeekr_secrets_file)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


@router.get("/accounts", response_class=HTMLResponse)
async def list_accounts(
    request: Request,
    db: AsyncSession = Depends(get_db),
    cfg=Depends(get_app_config),
) -> HTMLResponse:
    """Render Zeekr accounts and onboarding form."""
    gsettings = await ensure_global_settings(db, cfg)
    accounts = (await db.execute(select(ZeekrAccount).order_by(ZeekrAccount.id))).scalars().all()
    has_secrets_file = _load_env_secrets_if_configured(cfg) is not None
    return templates.TemplateResponse(
        request,
        "accounts.html",
        base_template_context(
            request,
            gsettings,
            accounts=accounts,
            has_secrets_file=has_secrets_file,
            country_groups=ZEEKR_COUNTRY_GROUPS,
            default_country_code=(cfg.default_country_code or "ES").upper(),
            error=request.query_params.get("error"),
            message=request.query_params.get("message"),
        ),
    )


@router.post("/accounts")
async def create_or_update_account(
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
    db: AsyncSession = Depends(get_db),
    cfg=Depends(get_app_config),
    cipher=Depends(get_cipher),
    orchestrator=Depends(get_orchestrator),
) -> RedirectResponse:
    """Save encrypted Zeekr credentials + APK secrets and test vehicle sync."""
    raw_secrets: dict[str, Any] = {}
    if secrets_file is not None and secrets_file.filename:
        raw_bytes = await secrets_file.read()
        if raw_bytes.strip():
            raw_secrets = json.loads(raw_bytes.decode("utf-8"))
    elif secrets_json.strip():
        raw_secrets = json.loads(secrets_json)
    elif use_env_secrets_file and (env_data := _load_env_secrets_if_configured(cfg)):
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

    try:
        parsed_secrets = ApkSecrets.from_json_dict(raw_secrets)
    except Exception as exc:
        return RedirectResponse(
            f"/accounts?error={str(exc)}", status_code=status.HTTP_303_SEE_OTHER
        )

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

    try:
        cars = await orchestrator.sync_account_vehicles(account.id)
        await orchestrator.reload_accounts()
        msg = f"Conectado correctamente. Vehículos detectados: {len(cars)}"
        return RedirectResponse(f"/accounts?message={msg}", status_code=status.HTTP_303_SEE_OTHER)
    except Exception as exc:
        account.status = "error"
        account.last_error = str(exc)[:500]
        await db.commit()
        return RedirectResponse(
            f"/accounts?error=Error al conectar: {str(exc)[:180]}",
            status_code=status.HTTP_303_SEE_OTHER,
        )


@router.post("/accounts/{account_id}/sync")
async def sync_account(
    account_id: int,
    orchestrator=Depends(get_orchestrator),
) -> RedirectResponse:
    """Sync vehicles for an existing account."""
    try:
        cars = await orchestrator.sync_account_vehicles(account_id)
        return RedirectResponse(
            f"/accounts?message=Vehículos sincronizados: {len(cars)}",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    except Exception as exc:
        return RedirectResponse(
            f"/accounts?error={str(exc)[:180]}", status_code=status.HTTP_303_SEE_OTHER
        )


@router.post("/accounts/{account_id}/relogin")
async def relogin_account(
    account_id: int,
    db: AsyncSession = Depends(get_db),
    orchestrator=Depends(get_orchestrator),
) -> RedirectResponse:
    """Force fresh login for account_id."""
    account = await db.get(ZeekrAccount, account_id)
    if account is None:
        return RedirectResponse("/accounts", status_code=status.HTTP_303_SEE_OTHER)
    try:
        adapter = orchestrator._adapters.get(account_id) or orchestrator.build_adapter_for_account(
            account
        )
        orchestrator._adapters[account_id] = adapter
        await adapter.force_relogin()
        return RedirectResponse(
            "/accounts?message=Sesión renovada correctamente",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    except Exception as exc:
        return RedirectResponse(
            f"/accounts?error={str(exc)[:180]}", status_code=status.HTTP_303_SEE_OTHER
        )


@router.post("/accounts/{account_id}/delete")
async def delete_account(
    account_id: int,
    db: AsyncSession = Depends(get_db),
    orchestrator=Depends(get_orchestrator),
) -> RedirectResponse:
    """Delete Zeekr account and reload worker tasks."""
    account = await db.get(ZeekrAccount, account_id)
    if account is not None:
        await db.delete(account)
        await db.commit()
        await orchestrator.reload_accounts()
    return RedirectResponse("/accounts", status_code=status.HTTP_303_SEE_OTHER)
