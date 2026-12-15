"""Charging session history and manual cost/energy editing routes."""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zeekrmate.db.models import Address, Car, ChargingProcess, GeoFence
from zeekrmate.web.deps import (
    base_template_context,
    ensure_global_settings,
    get_app_config,
    get_db,
    templates,
)

router = APIRouter()


def _opt_dec(val: str) -> Decimal | None:
    cleaned = val.strip()
    return Decimal(cleaned) if cleaned else None


@router.get("/charges", response_class=HTMLResponse)
async def list_charges(
    request: Request,
    car_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    cfg=Depends(get_app_config),
) -> HTMLResponse:
    """Render charging history with inline cost/energy adjustment."""
    gsettings = await ensure_global_settings(db, cfg)
    cars = (await db.execute(select(Car).order_by(Car.display_priority, Car.id))).scalars().all()

    stmt = (
        select(ChargingProcess, Car, GeoFence, Address)
        .join(Car, ChargingProcess.car_id == Car.id)
        .outerjoin(GeoFence, ChargingProcess.geofence_id == GeoFence.id)
        .outerjoin(Address, ChargingProcess.address_id == Address.id)
        .order_by(ChargingProcess.start_date.desc())
        .limit(100)
    )
    if car_id is not None:
        stmt = stmt.where(ChargingProcess.car_id == car_id)

    rows = (await db.execute(stmt)).all()
    return templates.TemplateResponse(
        request,
        "charges.html",
        base_template_context(
            request,
            gsettings,
            rows=rows,
            cars=cars,
            selected_car_id=car_id,
            message=request.query_params.get("message"),
        ),
    )


@router.get("/charge-cost/{charge_id}", response_class=HTMLResponse)
async def edit_charge_cost_page(
    charge_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    cfg=Depends(get_app_config),
) -> HTMLResponse:
    """Grafana deep-link compatible endpoint highlighting one charge."""
    gsettings = await ensure_global_settings(db, cfg)
    cp = await db.get(ChargingProcess, charge_id)
    if cp is None:
        return RedirectResponse("/charges", status_code=status.HTTP_303_SEE_OTHER)
    car = await db.get(Car, cp.car_id)
    return templates.TemplateResponse(
        request,
        "charges.html",
        base_template_context(
            request,
            gsettings,
            rows=[(cp, car, None, None)],
            cars=[car] if car else [],
            selected_car_id=cp.car_id,
            highlight_id=charge_id,
        ),
    )


@router.post("/charge-cost/{charge_id}")
async def update_charge_cost(
    charge_id: int,
    cost: str = Form(""),
    charge_energy_used: str = Form(""),
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """Update real billed cost and energy used for a charging session."""
    cp = await db.get(ChargingProcess, charge_id)
    if cp is not None:
        cp.cost = _opt_dec(cost)
        cp.cost_manual = cp.cost is not None
        used = _opt_dec(charge_energy_used)
        if used is not None:
            cp.charge_energy_used = used
        await db.commit()
    return RedirectResponse(
        "/charges?message=Coste de carga actualizado", status_code=status.HTTP_303_SEE_OTHER
    )
