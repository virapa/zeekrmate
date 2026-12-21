"""Geofence CRUD and retroactive charging cost recalculation routes."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Form, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from zeekrmate.db.models import GeoFence, GeoFenceHoliday, GeoFenceTariffRule
from zeekrmate.i18n import DEFAULT_LANGUAGE, translate
from zeekrmate.locations.geofence import recalculate_geofence_costs
from zeekrmate.web.auth_security import parse_finite_decimal
from zeekrmate.web.deps import (
    ConfigDep,
    DbDep,
    base_template_context,
    get_cached_global_settings,
    resolve_request_language,
    templates,
)

router = APIRouter()


def _parse_geofence_fields(
    name: str,
    latitude: str,
    longitude: str,
    cost_per_unit: str,
    session_fee: str,
    *,
    lang: str = DEFAULT_LANGUAGE,
) -> tuple[str, Decimal, Decimal, Decimal | None, Decimal | None]:
    cleaned_name = name.strip()
    if not cleaned_name or len(cleaned_name) > 120:
        raise ValueError(translate("geofences.invalid_name", lang=lang))
    lat = parse_finite_decimal(
        latitude,
        field_name=translate("geofences.latitude", lang=lang),
        allow_none=False,
        min_value=Decimal("-90"),
        max_value=Decimal("90"),
        lang=lang,
    )
    lon = parse_finite_decimal(
        longitude,
        field_name=translate("geofences.longitude", lang=lang),
        allow_none=False,
        min_value=Decimal("-180"),
        max_value=Decimal("180"),
        lang=lang,
    )
    cpu = parse_finite_decimal(
        cost_per_unit,
        field_name=translate("geofences.field_cost_per_unit", lang=lang),
        allow_none=True,
        min_value=Decimal("0"),
        max_value=Decimal("1000"),
        lang=lang,
    )
    fee = parse_finite_decimal(
        session_fee,
        field_name=translate("geofences.field_session_fee", lang=lang),
        allow_none=True,
        min_value=Decimal("0"),
        max_value=Decimal("10000"),
        lang=lang,
    )
    if lat is None or lon is None:
        raise ValueError(translate("geofences.lat_lon_required", lang=lang))
    return cleaned_name, lat, lon, cpu, fee


def _parse_hhmm(raw: str, *, allow_2400: bool, lang: str) -> int:
    text = raw.strip()
    if text == "24:00" and allow_2400:
        return 1440
    parts = text.split(":")
    if len(parts) != 2:
        raise ValueError(translate("geofences.tou_invalid_time", lang=lang, value=raw))
    try:
        hh = int(parts[0])
        mm = int(parts[1])
    except ValueError as exc:
        raise ValueError(translate("geofences.tou_invalid_time", lang=lang, value=raw)) from exc
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        if allow_2400 and hh == 24 and mm == 0:
            return 1440
        raise ValueError(translate("geofences.tou_invalid_time", lang=lang, value=raw))
    return hh * 60 + mm


def _parse_timezone_field(raw: str, *, lang: str) -> str | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        ZoneInfo(cleaned)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(translate("geofences.invalid_timezone", lang=lang, value=cleaned)) from exc
    return cleaned


def _parse_tou_form_lists(
    form: Any,
    *,
    tariff_mode: str,
    lang: str,
) -> tuple[list[GeoFenceTariffRule], list[GeoFenceHoliday]]:
    names = [str(v) for v in form.getlist("rule_name")]
    days_list = [str(v) for v in form.getlist("rule_days")]
    months_list = [str(v) for v in form.getlist("rule_months")]
    starts = [str(v) for v in form.getlist("rule_start")]
    ends = [str(v) for v in form.getlist("rule_end")]
    costs = [str(v) for v in form.getlist("rule_cost")]

    rules: list[GeoFenceTariffRule] = []
    n_rules = max(len(names), len(starts), len(ends), len(costs))
    for idx in range(n_rules):
        r_name = (names[idx] if idx < len(names) else "").strip() or f"T{idx + 1}"
        r_days = (days_list[idx] if idx < len(days_list) else "").strip() or "0,1,2,3,4,5,6,holiday"
        r_months = (
            months_list[idx] if idx < len(months_list) else ""
        ).strip() or "1,2,3,4,5,6,7,8,9,10,11,12"
        r_start_raw = (starts[idx] if idx < len(starts) else "").strip()
        r_end_raw = (ends[idx] if idx < len(ends) else "").strip()
        r_cost_raw = (costs[idx] if idx < len(costs) else "").strip()
        if not r_start_raw and not r_end_raw and not r_cost_raw:
            continue

        start_min = _parse_hhmm(r_start_raw, allow_2400=False, lang=lang)
        end_min = _parse_hhmm(r_end_raw, allow_2400=True, lang=lang)
        r_cost = parse_finite_decimal(
            r_cost_raw,
            field_name=translate("geofences.tou_col_cost", lang=lang),
            allow_none=False,
            min_value=Decimal("0"),
            max_value=Decimal("1000"),
            lang=lang,
        )
        if r_cost is None:
            raise ValueError(translate("geofences.tou_rules_required", lang=lang))

        if end_min > start_min:
            rules.append(
                GeoFenceTariffRule(
                    name=r_name[:64],
                    days_of_week=r_days[:32],
                    months=r_months[:32],
                    start_minute=start_min,
                    end_minute=end_min,
                    cost_per_unit=r_cost,
                    priority=idx,
                )
            )
        elif end_min < start_min:
            # Overnight rule (e.g. 22:00 -> 08:00): split cleanly at midnight
            rules.append(
                GeoFenceTariffRule(
                    name=r_name[:64],
                    days_of_week=r_days[:32],
                    months=r_months[:32],
                    start_minute=start_min,
                    end_minute=1440,
                    cost_per_unit=r_cost,
                    priority=idx,
                )
            )
            if end_min > 0:
                rules.append(
                    GeoFenceTariffRule(
                        name=r_name[:64],
                        days_of_week=r_days[:32],
                        months=r_months[:32],
                        start_minute=0,
                        end_minute=end_min,
                        cost_per_unit=r_cost,
                        priority=idx,
                    )
                )

    if tariff_mode == "tou" and not rules:
        raise ValueError(translate("geofences.tou_rules_required", lang=lang))

    h_dates = [str(v) for v in form.getlist("holiday_date")]
    h_names = [str(v) for v in form.getlist("holiday_name")]
    seen_dates: set[date] = set()
    holidays: list[GeoFenceHoliday] = []
    for idx, raw_date in enumerate(h_dates):
        cleaned_date = raw_date.strip()
        if not cleaned_date:
            continue
        try:
            parsed_d = date.fromisoformat(cleaned_date)
        except ValueError as exc:
            raise ValueError(
                translate("geofences.tou_invalid_holiday", lang=lang, value=cleaned_date)
            ) from exc
        if parsed_d in seen_dates:
            continue
        seen_dates.add(parsed_d)
        h_name = (h_names[idx] if idx < len(h_names) else "").strip()[:80]
        holidays.append(GeoFenceHoliday(holiday_date=parsed_d, name=h_name))

    return rules, holidays


@router.get("/geo-fences", response_class=HTMLResponse)
async def list_geofences(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
) -> HTMLResponse:
    """List all configured geofences."""
    gsettings = await get_cached_global_settings(request, db, cfg)
    geofences = (await db.execute(select(GeoFence).order_by(GeoFence.name))).scalars().all()
    return templates.TemplateResponse(
        request,
        "geofences/list.html",
        base_template_context(
            request,
            gsettings,
            geofences=geofences,
            message=request.query_params.get("message"),
            error=request.query_params.get("error"),
        ),
    )


@router.get("/geo-fences/new", response_class=HTMLResponse)
async def new_geofence_form(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    lat: float = 40.416775,
    lng: float = -3.703790,
) -> HTMLResponse:
    """Render new geofence form (supports Grafana ?lat=&lng= deep-links)."""
    gsettings = await get_cached_global_settings(request, db, cfg)
    return templates.TemplateResponse(
        request,
        "geofences/form.html",
        base_template_context(
            request,
            gsettings,
            geofence=None,
            initial_lat=lat,
            initial_lng=lng,
        ),
    )


@router.post("/geo-fences")
async def create_geofence(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    name: str = Form(...),
    latitude: str = Form(...),
    longitude: str = Form(...),
    radius: int = Form(50),
    billing_type: str = Form("per_kwh"),
    tariff_mode: str = Form("flat"),
    timezone: str = Form(""),
    cost_per_unit: str = Form(""),
    session_fee: str = Form(""),
    recalculate: str | None = Form(None),
) -> RedirectResponse:
    """Create a geofence and optionally recalculate matching past charges."""
    gsettings = await get_cached_global_settings(request, db, cfg)
    lang = resolve_request_language(request, gsettings)
    mode = tariff_mode if tariff_mode in {"flat", "tou"} else "flat"
    try:
        cleaned_name, lat, lon, cpu, fee = _parse_geofence_fields(
            name, latitude, longitude, cost_per_unit, session_fee, lang=lang
        )
        tz_val = _parse_timezone_field(timezone, lang=lang)
        form = await request.form()
        rules, holidays = _parse_tou_form_lists(form, tariff_mode=mode, lang=lang)
    except ValueError as exc:
        err = quote(str(exc))
        return RedirectResponse(f"/geo-fences?error={err}", status_code=status.HTTP_303_SEE_OTHER)

    gf = GeoFence(
        name=cleaned_name,
        latitude=lat,
        longitude=lon,
        radius=max(10, min(5000, radius)),
        billing_type=billing_type if billing_type in {"per_kwh", "per_minute"} else "per_kwh",
        tariff_mode=mode,
        timezone=tz_val,
        cost_per_unit=cpu,
        session_fee=fee,
        tariff_rules=rules,
        holidays=holidays,
    )
    db.add(gf)
    await db.flush()

    updated = 0
    if recalculate:
        updated = await recalculate_geofence_costs(db, gf, tz_name=cfg.tz)
    await db.commit()

    if updated:
        msg = translate("geofences.created_recalculated", lang=lang, name=gf.name, count=updated)
    else:
        msg = translate("geofences.created", lang=lang, name=gf.name)
    return RedirectResponse(
        f"/geo-fences?message={quote(msg)}", status_code=status.HTTP_303_SEE_OTHER
    )


@router.get("/geo-fences/{geofence_id}/edit", response_class=HTMLResponse)
async def edit_geofence_form(
    geofence_id: int,
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
) -> Response:
    """Render edit form for an existing geofence."""
    gf = await db.get(GeoFence, geofence_id)
    if gf is None:
        return RedirectResponse("/geo-fences", status_code=status.HTTP_303_SEE_OTHER)
    gsettings = await get_cached_global_settings(request, db, cfg)
    return templates.TemplateResponse(
        request,
        "geofences/form.html",
        base_template_context(
            request,
            gsettings,
            geofence=gf,
            initial_lat=float(gf.latitude),
            initial_lng=float(gf.longitude),
        ),
    )


@router.post("/geo-fences/{geofence_id}")
async def update_geofence(
    geofence_id: int,
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    name: str = Form(...),
    latitude: str = Form(...),
    longitude: str = Form(...),
    radius: int = Form(50),
    billing_type: str = Form("per_kwh"),
    tariff_mode: str = Form("flat"),
    timezone: str = Form(""),
    cost_per_unit: str = Form(""),
    session_fee: str = Form(""),
    recalculate: str | None = Form(None),
) -> RedirectResponse:
    """Update geofence parameters and optionally recalculate past charge costs."""
    gf = await db.get(GeoFence, geofence_id)
    if gf is None:
        return RedirectResponse("/geo-fences", status_code=status.HTTP_303_SEE_OTHER)

    gsettings = await get_cached_global_settings(request, db, cfg)
    lang = resolve_request_language(request, gsettings)
    mode = tariff_mode if tariff_mode in {"flat", "tou"} else "flat"
    try:
        cleaned_name, lat, lon, cpu, fee = _parse_geofence_fields(
            name, latitude, longitude, cost_per_unit, session_fee, lang=lang
        )
        tz_val = _parse_timezone_field(timezone, lang=lang)
        form = await request.form()
        rules, holidays = _parse_tou_form_lists(form, tariff_mode=mode, lang=lang)
    except ValueError as exc:
        err = quote(str(exc))
        return RedirectResponse(f"/geo-fences?error={err}", status_code=status.HTTP_303_SEE_OTHER)

    gf.name = cleaned_name
    gf.latitude = lat
    gf.longitude = lon
    gf.radius = max(10, min(5000, radius))
    gf.billing_type = billing_type if billing_type in {"per_kwh", "per_minute"} else "per_kwh"
    gf.tariff_mode = mode
    gf.timezone = tz_val
    gf.cost_per_unit = cpu
    gf.session_fee = fee
    gf.tariff_rules = rules
    gf.holidays = holidays

    updated = 0
    if recalculate:
        updated = await recalculate_geofence_costs(db, gf, tz_name=cfg.tz)
    await db.commit()

    if updated:
        msg = translate("geofences.updated_recalculated", lang=lang, name=gf.name, count=updated)
    else:
        msg = translate("geofences.updated", lang=lang, name=gf.name)
    return RedirectResponse(
        f"/geo-fences?message={quote(msg)}", status_code=status.HTTP_303_SEE_OTHER
    )


@router.post("/geo-fences/{geofence_id}/delete")
async def delete_geofence(
    geofence_id: int,
    db: DbDep,
) -> RedirectResponse:
    """Delete a geofence."""
    gf = await db.get(GeoFence, geofence_id)
    if gf is not None:
        await db.delete(gf)
        await db.commit()
    return RedirectResponse("/geo-fences", status_code=status.HTTP_303_SEE_OTHER)
