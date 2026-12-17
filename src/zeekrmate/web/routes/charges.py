"""Charging session history and manual cost/energy editing routes."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Form, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BeforeValidator
from sqlalchemy import select

from zeekrmate.db.models import Address, Car, ChargingProcess, GeoFence
from zeekrmate.i18n import translate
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


def _empty_to_none(val: object) -> object:
    """Coerce blank query parameter strings (e.g. ``?car_id=``) to ``None``."""
    if isinstance(val, str) and not val.strip():
        return None
    return val


@router.get("/charges", response_class=HTMLResponse)
async def list_charges(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    car_id: Annotated[int | None, BeforeValidator(_empty_to_none)] = None,
) -> HTMLResponse:
    """Render charging history with inline cost/energy adjustment."""
    gsettings = await get_cached_global_settings(request, db, cfg)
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
            error=request.query_params.get("error"),
        ),
    )


@router.get("/charge-cost/{charge_id}", response_class=HTMLResponse)
async def edit_charge_cost_page(
    charge_id: int,
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
) -> Response:
    """Grafana deep-link compatible endpoint highlighting one charge."""
    gsettings = await get_cached_global_settings(request, db, cfg)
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
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    cost: str = Form(""),
    charge_energy_used: str = Form(""),
) -> RedirectResponse:
    """Update real billed cost and energy used for a charging session."""
    gsettings = await get_cached_global_settings(request, db, cfg)
    lang = resolve_request_language(request, gsettings)
    try:
        parsed_cost = parse_finite_decimal(
            cost,
            field_name=translate("charges.field_cost", lang=lang),
            allow_none=True,
            min_value=Decimal("0"),
            max_value=Decimal("100000"),
            lang=lang,
        )
        parsed_energy = parse_finite_decimal(
            charge_energy_used,
            field_name=translate("charges.field_energy_billed", lang=lang),
            allow_none=True,
            min_value=Decimal("0"),
            max_value=Decimal("10000"),
            lang=lang,
        )
    except ValueError as exc:
        err = quote(str(exc))
        return RedirectResponse(f"/charges?error={err}", status_code=status.HTTP_303_SEE_OTHER)

    cp = await db.get(ChargingProcess, charge_id)
    if cp is not None:
        cp.cost = parsed_cost
        cp.cost_manual = cp.cost is not None
        if parsed_energy is not None:
            cp.charge_energy_used = parsed_energy
        await db.commit()
    msg = quote(translate("charges.cost_updated", lang=lang))
    return RedirectResponse(f"/charges?message={msg}", status_code=status.HTTP_303_SEE_OTHER)
