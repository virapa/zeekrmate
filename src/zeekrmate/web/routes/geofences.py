"""Geofence CRUD and retroactive charging cost recalculation routes."""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zeekrmate.db.models import GeoFence
from zeekrmate.locations.geofence import recalculate_geofence_costs
from zeekrmate.web.deps import (
    base_template_context,
    ensure_global_settings,
    get_app_config,
    get_db,
    templates,
)

router = APIRouter()


def _opt_decimal(val: str) -> Decimal | None:
    cleaned = val.strip()
    if not cleaned:
        return None
    return Decimal(cleaned)


@router.get("/geo-fences", response_class=HTMLResponse)
async def list_geofences(
    request: Request,
    db: AsyncSession = Depends(get_db),
    cfg=Depends(get_app_config),
) -> HTMLResponse:
    """List all configured geofences."""
    gsettings = await ensure_global_settings(db, cfg)
    geofences = (await db.execute(select(GeoFence).order_by(GeoFence.name))).scalars().all()
    return templates.TemplateResponse(
        request,
        "geofences/list.html",
        base_template_context(
            request,
            gsettings,
            geofences=geofences,
            message=request.query_params.get("message"),
        ),
    )


@router.get("/geo-fences/new", response_class=HTMLResponse)
async def new_geofence_form(
    request: Request,
    lat: float = 40.416775,
    lng: float = -3.703790,
    db: AsyncSession = Depends(get_db),
    cfg=Depends(get_app_config),
) -> HTMLResponse:
    """Render new geofence form (supports Grafana ?lat=&lng= deep-links)."""
    gsettings = await ensure_global_settings(db, cfg)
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
    name: str = Form(...),
    latitude: Decimal = Form(...),
    longitude: Decimal = Form(...),
    radius: int = Form(50),
    billing_type: str = Form("per_kwh"),
    cost_per_unit: str = Form(""),
    session_fee: str = Form(""),
    recalculate: str | None = Form(None),
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """Create a geofence and optionally recalculate matching past charges."""
    gf = GeoFence(
        name=name.strip(),
        latitude=latitude,
        longitude=longitude,
        radius=max(10, min(5000, radius)),
        billing_type=billing_type if billing_type in {"per_kwh", "per_minute"} else "per_kwh",
        cost_per_unit=_opt_decimal(cost_per_unit),
        session_fee=_opt_decimal(session_fee),
    )
    db.add(gf)
    await db.flush()

    updated = 0
    if recalculate:
        updated = await recalculate_geofence_costs(db, gf)
    await db.commit()

    msg = f"Geocerca '{gf.name}' creada"
    if updated:
        msg += f" ({updated} cargas recalculadas)"
    return RedirectResponse(f"/geo-fences?message={msg}", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/geo-fences/{geofence_id}/edit", response_class=HTMLResponse)
async def edit_geofence_form(
    geofence_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    cfg=Depends(get_app_config),
) -> HTMLResponse:
    """Render edit form for an existing geofence."""
    gf = await db.get(GeoFence, geofence_id)
    if gf is None:
        return RedirectResponse("/geo-fences", status_code=status.HTTP_303_SEE_OTHER)
    gsettings = await ensure_global_settings(db, cfg)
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
    name: str = Form(...),
    latitude: Decimal = Form(...),
    longitude: Decimal = Form(...),
    radius: int = Form(50),
    billing_type: str = Form("per_kwh"),
    cost_per_unit: str = Form(""),
    session_fee: str = Form(""),
    recalculate: str | None = Form(None),
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """Update geofence parameters and optionally recalculate past charge costs."""
    gf = await db.get(GeoFence, geofence_id)
    if gf is None:
        return RedirectResponse("/geo-fences", status_code=status.HTTP_303_SEE_OTHER)

    gf.name = name.strip()
    gf.latitude = latitude
    gf.longitude = longitude
    gf.radius = max(10, min(5000, radius))
    gf.billing_type = billing_type if billing_type in {"per_kwh", "per_minute"} else "per_kwh"
    gf.cost_per_unit = _opt_decimal(cost_per_unit)
    gf.session_fee = _opt_decimal(session_fee)

    updated = 0
    if recalculate:
        updated = await recalculate_geofence_costs(db, gf)
    await db.commit()

    msg = f"Geocerca '{gf.name}' actualizada"
    if updated:
        msg += f" ({updated} cargas recalculadas)"
    return RedirectResponse(f"/geo-fences?message={msg}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/geo-fences/{geofence_id}/delete")
async def delete_geofence(
    geofence_id: int,
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """Delete a geofence."""
    gf = await db.get(GeoFence, geofence_id)
    if gf is not None:
        await db.delete(gf)
        await db.commit()
    return RedirectResponse("/geo-fences", status_code=status.HTTP_303_SEE_OTHER)
