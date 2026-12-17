"""Geofence CRUD and retroactive charging cost recalculation routes."""

from __future__ import annotations

from decimal import Decimal
from urllib.parse import quote

from fastapi import APIRouter, Form, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from zeekrmate.db.models import GeoFence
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
    cost_per_unit: str = Form(""),
    session_fee: str = Form(""),
    recalculate: str | None = Form(None),
) -> RedirectResponse:
    """Create a geofence and optionally recalculate matching past charges."""
    gsettings = await get_cached_global_settings(request, db, cfg)
    lang = resolve_request_language(request, gsettings)
    try:
        cleaned_name, lat, lon, cpu, fee = _parse_geofence_fields(
            name, latitude, longitude, cost_per_unit, session_fee, lang=lang
        )
    except ValueError as exc:
        err = quote(str(exc))
        return RedirectResponse(f"/geo-fences?error={err}", status_code=status.HTTP_303_SEE_OTHER)

    gf = GeoFence(
        name=cleaned_name,
        latitude=lat,
        longitude=lon,
        radius=max(10, min(5000, radius)),
        billing_type=billing_type if billing_type in {"per_kwh", "per_minute"} else "per_kwh",
        cost_per_unit=cpu,
        session_fee=fee,
    )
    db.add(gf)
    await db.flush()

    updated = 0
    if recalculate:
        updated = await recalculate_geofence_costs(db, gf)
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
    try:
        cleaned_name, lat, lon, cpu, fee = _parse_geofence_fields(
            name, latitude, longitude, cost_per_unit, session_fee, lang=lang
        )
    except ValueError as exc:
        err = quote(str(exc))
        return RedirectResponse(f"/geo-fences?error={err}", status_code=status.HTTP_303_SEE_OTHER)

    gf.name = cleaned_name
    gf.latitude = lat
    gf.longitude = lon
    gf.radius = max(10, min(5000, radius))
    gf.billing_type = billing_type if billing_type in {"per_kwh", "per_minute"} else "per_kwh"
    gf.cost_per_unit = cpu
    gf.session_fee = fee

    updated = 0
    if recalculate:
        updated = await recalculate_geofence_costs(db, gf)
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
