"""Global and per-vehicle settings routes."""

from __future__ import annotations

from decimal import Decimal
from urllib.parse import quote

from fastapi import APIRouter, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from zeekrmate.db.models import Car, CarSettings, Position, State, ZeekrAccount, as_utc
from zeekrmate.i18n import normalize_language, translate
from zeekrmate.security import DecryptionError
from zeekrmate.web.auth_security import parse_finite_decimal, validate_http_url
from zeekrmate.web.deps import (
    AbrpDep,
    CipherDep,
    ConfigDep,
    DbDep,
    MqttDep,
    OrchestratorDep,
    base_template_context,
    ensure_global_settings,
    get_cached_global_settings,
    invalidate_global_settings_cache,
    resolve_request_language,
    templates,
)
from zeekrmate.zeekr.presets import ZEEKR_MODEL_PRESETS, get_preset
from zeekrmate.zeekr.types import TelemetrySnapshot

router = APIRouter()


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    mqtt: MqttDep,
    abrp: AbrpDep,
) -> HTMLResponse:
    """Render global settings, per-car settings, and integration status."""
    gsettings = await get_cached_global_settings(request, db, cfg)
    car_rows = (
        await db.execute(
            select(Car, CarSettings)
            .join(CarSettings, Car.settings_id == CarSettings.id)
            .order_by(Car.display_priority, Car.id)
        )
    ).all()
    accounts = (await db.execute(select(ZeekrAccount))).scalars().all()
    abrp_active_cars = sum(
        1 for _, ccfg in car_rows if ccfg.abrp_enabled and bool(ccfg.encrypted_abrp_token)
    )
    return templates.TemplateResponse(
        request,
        "settings.html",
        base_template_context(
            request,
            gsettings,
            car_rows=car_rows,
            presets=ZEEKR_MODEL_PRESETS,
            mqtt_stats=mqtt.snapshot_stats(),
            abrp_stats=abrp.snapshot_stats(),
            abrp_active_cars=abrp_active_cars,
            accounts=accounts,
            backup_max_compressed_mb=cfg.backup_max_compressed_mb,
            message=request.query_params.get("message"),
            error=request.query_params.get("error"),
        ),
    )


@router.post("/settings/global")
async def update_global_settings(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    unit_of_length: str = Form("km"),
    unit_of_temperature: str = Form("C"),
    unit_of_pressure: str = Form("bar"),
    preferred_range: str = Form("rated"),
    currency: str = Form("EUR"),
    grafana_url: str = Form(""),
    base_url: str = Form(""),
    language: str = Form("es"),
) -> RedirectResponse:
    """Persist global display units, currency, and Grafana URL."""
    gsettings = await ensure_global_settings(db, cfg)
    active_lang = resolve_request_language(request, gsettings)
    try:
        validated_grafana = validate_http_url(grafana_url, lang=active_lang)
        validated_base = validate_http_url(base_url, lang=active_lang)
    except ValueError as exc:
        err = quote(str(exc))
        return RedirectResponse(f"/settings?error={err}", status_code=status.HTTP_303_SEE_OTHER)

    gsettings.unit_of_length = unit_of_length if unit_of_length in {"km", "mi"} else "km"
    gsettings.unit_of_temperature = (
        unit_of_temperature if unit_of_temperature in {"C", "F"} else "C"
    )
    gsettings.unit_of_pressure = unit_of_pressure if unit_of_pressure in {"bar", "psi"} else "bar"
    gsettings.preferred_range = (
        preferred_range if preferred_range in {"rated", "ideal"} else "rated"
    )
    gsettings.currency = currency.strip().upper()[:8] or "EUR"
    gsettings.grafana_url = validated_grafana
    gsettings.base_url = validated_base
    new_lang = normalize_language(language)
    gsettings.language = new_lang
    await db.commit()
    invalidate_global_settings_cache(request, gsettings)
    msg = quote(translate("settings.global_saved", lang=new_lang))
    return RedirectResponse(f"/settings?message={msg}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/settings/car/{car_id}")
async def update_car_settings(
    car_id: int,
    request: Request,
    db: DbDep,
    app_cfg: ConfigDep,
    cipher: CipherDep,
    abrp: AbrpDep,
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
    abrp_enabled: str | None = Form(None),
    abrp_send_location: str | None = Form(None),
    abrp_idle_only_on_change: str | None = Form(None),
    abrp_token: str = Form(""),
    clear_abrp_token: str | None = Form(None),
) -> RedirectResponse:
    """Update per-car settings, optional preset application, and polling intervals."""
    car = await db.get(Car, car_id)
    if car is None:
        return RedirectResponse("/settings", status_code=status.HTTP_303_SEE_OTHER)
    cfg = await db.get(CarSettings, car.settings_id)
    if cfg is None:
        return RedirectResponse("/settings", status_code=status.HTTP_303_SEE_OTHER)

    gsettings = await get_cached_global_settings(request, db, app_cfg)
    lang = resolve_request_language(request, gsettings)

    cleaned_token = abrp_token.strip()
    wants_abrp = abrp_enabled is not None and clear_abrp_token is None
    has_effective_token = bool(cleaned_token or cfg.encrypted_abrp_token) and (
        clear_abrp_token is None
    )
    if wants_abrp and not has_effective_token:
        err = quote(translate("settings.abrp_token_required", lang=lang))
        return RedirectResponse(f"/settings?error={err}", status_code=status.HTTP_303_SEE_OTHER)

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
        try:
            parsed_kwh = parse_finite_decimal(
                usable_kwh_new or "94.00",
                field_name=translate("settings.field_usable_kwh", lang=lang),
                allow_none=False,
                min_value=Decimal("1"),
                max_value=Decimal("500"),
                lang=lang,
            )
        except ValueError as exc:
            err = quote(str(exc))
            return RedirectResponse(f"/settings?error={err}", status_code=status.HTTP_303_SEE_OTHER)
        cfg.usable_kwh_new = parsed_kwh
        cfg.max_dc_charge_kw = max(10, min(2000, max_dc_charge_kw))
        cfg.max_ac_charge_kw = max(3, min(100, max_ac_charge_kw))
        cfg.lfp_battery = lfp_battery is not None

    cfg.drive_side = drive_side if drive_side in {"lhd", "rhd"} else "lhd"
    cfg.poll_active_s = max(5, poll_active_s)
    cfg.poll_online_s = max(15, poll_online_s)
    cfg.poll_asleep_s = max(30, poll_asleep_s)
    cfg.suspend_after_idle_min = max(1, suspend_after_idle_min)
    cfg.enabled = enabled is not None

    if clear_abrp_token is not None:
        cfg.encrypted_abrp_token = None
        abrp.reset_car_state(car.id)
    elif cleaned_token:
        cfg.encrypted_abrp_token = cipher.encrypt_str(cleaned_token)
        abrp.reset_car_state(car.id)

    cfg.abrp_enabled = wants_abrp
    cfg.abrp_send_location = abrp_send_location is not None
    cfg.abrp_idle_only_on_change = abrp_idle_only_on_change is not None
    await db.commit()
    msg = quote(translate("settings.car_saved", lang=lang))
    return RedirectResponse(
        f"/settings?message={msg}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post("/settings/car/{car_id}/abrp-test")
async def test_car_abrp(
    car_id: int,
    request: Request,
    db: DbDep,
    app_cfg: ConfigDep,
    cipher: CipherDep,
    orchestrator: OrchestratorDep,
    abrp: AbrpDep,
    abrp_token: str = Form(""),
    abrp_send_location: str | None = Form(None),
    abrp_form_submitted: str | None = Form(None),
) -> RedirectResponse:
    """Send an immediate test telemetry frame to ABRP for car_id."""
    car = await db.get(Car, car_id)
    if car is None:
        return RedirectResponse("/settings", status_code=status.HTTP_303_SEE_OTHER)
    cfg = await db.get(CarSettings, car.settings_id)
    if cfg is None:
        return RedirectResponse("/settings", status_code=status.HTTP_303_SEE_OTHER)

    gsettings = await get_cached_global_settings(request, db, app_cfg)
    lang = resolve_request_language(request, gsettings)

    token = abrp_token.strip()
    if not token and cfg.encrypted_abrp_token:
        try:
            token = cipher.decrypt_str(cfg.encrypted_abrp_token).strip()
        except DecryptionError:
            token = ""
    if not token:
        err = quote(translate("settings.abrp_token_required", lang=lang))
        return RedirectResponse(f"/settings?error={err}", status_code=status.HTTP_303_SEE_OTHER)

    rt = orchestrator.tracker.get_runtime(car.id)
    snapshot = rt.last_snapshot
    charging = rt.last_charging_snapshot
    state_name = rt.current_state or "online"
    speed_kmh = rt.last_speed_kmh

    if snapshot is None:
        last_pos = (
            await db.execute(
                select(Position)
                .where(Position.car_id == car.id, Position.battery_level.is_not(None))
                .order_by(Position.date.desc(), Position.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        last_state = (
            await db.execute(
                select(State)
                .where(State.car_id == car.id)
                .order_by(State.start_date.desc(), State.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if last_pos is None:
            err = quote(translate("settings.abrp_no_telemetry", lang=lang))
            return RedirectResponse(
                f"/settings?error={err}",
                status_code=status.HTTP_303_SEE_OTHER,
            )
        if last_state is not None:
            state_name = last_state.state
        speed_kmh = last_pos.speed
        snapshot = TelemetrySnapshot(
            timestamp=as_utc(last_pos.date),
            vin=car.vin,
            usage_mode=last_pos.usage_mode,
            engine_status=last_pos.engine_status,
            latitude=float(last_pos.latitude),
            longitude=float(last_pos.longitude),
            odometer_km=last_pos.odometer,
            battery_level=last_pos.battery_level,
            range_km=(
                float(last_pos.rated_battery_range_km)
                if last_pos.rated_battery_range_km is not None
                else None
            ),
            projected_100_range_km=None,
            projected_20_range_km=None,
            avg_consumption_kwh_100km=None,
            interior_temp_c=(
                float(last_pos.inside_temp) if last_pos.inside_temp is not None else None
            ),
            outside_temp_c=(
                float(last_pos.outside_temp) if last_pos.outside_temp is not None else None
            ),
            aux_battery_voltage=(
                float(last_pos.aux_battery_voltage)
                if last_pos.aux_battery_voltage is not None
                else None
            ),
            is_climate_on=last_pos.is_climate_on,
            plugged_in=None,
            is_charging=state_name == "charging",
            charger_state=None,
            time_to_full_min=None,
            doors_open={},
            trunk_open=None,
            tpms_bar={},
            tpms_temp_c={},
        )

    send_loc = (abrp_send_location is not None) if abrp_form_submitted else cfg.abrp_send_location
    ok, detail = await abrp.send_test_telemetry(
        car_id=car.id,
        token=token,
        snapshot=snapshot,
        charging=charging,
        state_name=state_name,
        speed_kmh=speed_kmh,
        send_location=send_loc,
    )
    if ok:
        msg = quote(translate("settings.abrp_test_ok", lang=lang))
        return RedirectResponse(f"/settings?message={msg}", status_code=status.HTTP_303_SEE_OTHER)
    err = quote(translate("settings.abrp_test_failed", lang=lang, error=detail))
    return RedirectResponse(f"/settings?error={err}", status_code=status.HTTP_303_SEE_OTHER)
