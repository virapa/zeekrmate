"""Global and per-vehicle settings routes."""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zeekrmate.db.models import Car, CarSettings, ZeekrAccount
from zeekrmate.web.deps import (
    base_template_context,
    ensure_global_settings,
    get_app_config,
    get_db,
    get_mqtt_publisher,
    templates,
)
from zeekrmate.zeekr.presets import ZEEKR_MODEL_PRESETS, get_preset

router = APIRouter()


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(
    request: Request,
    db: AsyncSession = Depends(get_db),
    cfg=Depends(get_app_config),
    mqtt=Depends(get_mqtt_publisher),
) -> HTMLResponse:
    """Render global settings, per-car settings, and integration status."""
    gsettings = await ensure_global_settings(db, cfg)
    car_rows = (
        await db.execute(
            select(Car, CarSettings)
            .join(CarSettings, Car.settings_id == CarSettings.id)
            .order_by(Car.display_priority, Car.id)
        )
    ).all()
    accounts = (await db.execute(select(ZeekrAccount))).scalars().all()
    return templates.TemplateResponse(
        request,
        "settings.html",
        base_template_context(
            request,
            gsettings,
            car_rows=car_rows,
            presets=ZEEKR_MODEL_PRESETS,
            mqtt_stats=mqtt.snapshot_stats(),
            accounts=accounts,
            message=request.query_params.get("message"),
        ),
    )


@router.post("/settings/global")
async def update_global_settings(
    unit_of_length: str = Form("km"),
    unit_of_temperature: str = Form("C"),
    unit_of_pressure: str = Form("bar"),
    preferred_range: str = Form("rated"),
    currency: str = Form("EUR"),
    grafana_url: str = Form(""),
    base_url: str = Form(""),
    language: str = Form("es"),
    db: AsyncSession = Depends(get_db),
    cfg=Depends(get_app_config),
) -> RedirectResponse:
    """Persist global display units, currency, and Grafana URL."""
    gsettings = await ensure_global_settings(db, cfg)
    gsettings.unit_of_length = unit_of_length if unit_of_length in {"km", "mi"} else "km"
    gsettings.unit_of_temperature = (
        unit_of_temperature if unit_of_temperature in {"C", "F"} else "C"
    )
    gsettings.unit_of_pressure = unit_of_pressure if unit_of_pressure in {"bar", "psi"} else "bar"
    gsettings.preferred_range = (
        preferred_range if preferred_range in {"rated", "ideal"} else "rated"
    )
    gsettings.currency = currency.strip().upper()[:8] or "EUR"
    gsettings.grafana_url = grafana_url.strip() or None
    gsettings.base_url = base_url.strip() or None
    gsettings.language = language.strip() or "es"
    await db.commit()
    return RedirectResponse(
        "/settings?message=Ajustes globales guardados", status_code=status.HTTP_303_SEE_OTHER
    )


@router.post("/settings/car/{car_id}")
async def update_car_settings(
    car_id: int,
    name: str = Form(""),
    preset_key: str = Form("zeekr_7x_lr"),
    apply_preset: str | None = Form(None),
    usable_kwh_new: str = Form("94.00"),
    max_dc_charge_kw: int = Form(400),
    max_ac_charge_kw: int = Form(22),
    lfp_battery: str | None = Form(None),
    drive_side: str = Form("lhd"),
    poll_active_s: int = Form(20),
    poll_online_s: int = Form(60),
    poll_asleep_s: int = Form(300),
    suspend_after_idle_min: int = Form(15),
    enabled: str | None = Form(None),
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """Update per-car settings, optional preset application, and polling intervals."""
    car = await db.get(Car, car_id)
    if car is None:
        return RedirectResponse("/settings", status_code=status.HTTP_303_SEE_OTHER)
    cfg = await db.get(CarSettings, car.settings_id)
    if cfg is None:
        return RedirectResponse("/settings", status_code=status.HTTP_303_SEE_OTHER)

    if name.strip():
        car.name = name.strip()

    cfg.preset_key = preset_key
    if apply_preset:
        preset = get_preset(preset_key)
        cfg.usable_kwh_new = preset.usable_kwh_new
        cfg.max_dc_charge_kw = preset.max_dc_charge_kw
        cfg.max_ac_charge_kw = preset.max_ac_charge_kw
        cfg.lfp_battery = preset.lfp_battery
        car.efficiency = preset.efficiency
        car.model = preset.model
        car.trim_badging = preset.trim_badging
    else:
        cfg.usable_kwh_new = Decimal(usable_kwh_new.strip() or "94.00")
        cfg.max_dc_charge_kw = max(10, max_dc_charge_kw)
        cfg.max_ac_charge_kw = max(3, max_ac_charge_kw)
        cfg.lfp_battery = lfp_battery is not None

    cfg.drive_side = drive_side if drive_side in {"lhd", "rhd"} else "lhd"
    cfg.poll_active_s = max(5, poll_active_s)
    cfg.poll_online_s = max(15, poll_online_s)
    cfg.poll_asleep_s = max(30, poll_asleep_s)
    cfg.suspend_after_idle_min = max(1, suspend_after_idle_min)
    cfg.enabled = enabled is not None
    await db.commit()
    return RedirectResponse(
        "/settings?message=Ajustes del vehículo guardados",
        status_code=status.HTTP_303_SEE_OTHER,
    )
