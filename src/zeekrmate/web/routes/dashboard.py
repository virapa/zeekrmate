"""Dashboard and HTMX live car card routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zeekrmate.db.models import Car, CarSettings, ChargingProcess, Drive, Position, State
from zeekrmate.web.deps import (
    base_template_context,
    ensure_global_settings,
    get_app_config,
    get_db,
    get_orchestrator,
    templates,
)

router = APIRouter()


async def _build_car_view(
    db: AsyncSession,
    orchestrator: Any,
    car: Car,
) -> dict[str, Any]:
    cfg = await db.get(CarSettings, car.settings_id)
    rt = orchestrator.tracker.get_runtime(car.id)
    latest_pos = (
        await db.execute(
            select(Position)
            .where(Position.car_id == car.id)
            .order_by(Position.date.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    open_state = (
        await db.execute(select(State).where(State.car_id == car.id, State.end_date.is_(None)))
    ).scalar_one_or_none()
    active_charge = (
        await db.execute(
            select(ChargingProcess)
            .where(ChargingProcess.car_id == car.id, ChargingProcess.end_date.is_(None))
            .order_by(ChargingProcess.start_date.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    recent_drives = (
        (
            await db.execute(
                select(Drive)
                .where(Drive.car_id == car.id)
                .order_by(Drive.start_date.desc())
                .limit(5)
            )
        )
        .scalars()
        .all()
    )

    state_name = rt.current_state or (open_state.state if open_state else "asleep")
    return {
        "car": car,
        "car_settings": cfg,
        "state": state_name,
        "state_since": rt.state_since or (open_state.start_date if open_state else None),
        "paused": orchestrator.is_paused(car.id),
        "pos": latest_pos,
        "geofence_name": rt.last_geofence_name,
        "charging_snapshot": rt.last_charging_snapshot,
        "active_charge": active_charge,
        "charge_energy_added": rt.charge_energy_kwh if active_charge else None,
        "recent_drives": recent_drives,
        "snapshot": rt.last_snapshot,
    }


@router.get("/", response_class=HTMLResponse)
async def index(
    request: Request,
    db: AsyncSession = Depends(get_db),
    cfg=Depends(get_app_config),
    orchestrator=Depends(get_orchestrator),
) -> HTMLResponse:
    """Render main dashboard with live car cards."""
    gsettings = await ensure_global_settings(db, cfg)
    cars = (await db.execute(select(Car).order_by(Car.display_priority, Car.id))).scalars().all()
    car_views = [await _build_car_view(db, orchestrator, car) for car in cars]
    return templates.TemplateResponse(
        request,
        "index.html",
        base_template_context(request, gsettings, car_views=car_views),
    )


@router.get("/partials/car/{car_id}", response_class=HTMLResponse)
async def car_card_partial(
    car_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    cfg=Depends(get_app_config),
    orchestrator=Depends(get_orchestrator),
) -> Response:
    """HTMX partial endpoint refreshing a single car card."""
    car = await db.get(Car, car_id)
    if car is None:
        return Response(status_code=status.HTTP_404_NOT_FOUND)
    gsettings = await ensure_global_settings(db, cfg)
    view = await _build_car_view(db, orchestrator, car)
    return templates.TemplateResponse(
        request,
        "partials/car_card.html",
        base_template_context(request, gsettings, view=view),
    )


@router.post("/cars/{car_id}/pause")
async def pause_car(
    car_id: int,
    orchestrator=Depends(get_orchestrator),
) -> RedirectResponse:
    """Pause polling for a specific car."""
    orchestrator.pause_car(car_id)
    return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/cars/{car_id}/resume")
async def resume_car(
    car_id: int,
    orchestrator=Depends(get_orchestrator),
) -> RedirectResponse:
    """Resume polling for a specific car."""
    orchestrator.resume_car(car_id)
    return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/cars/{car_id}/backfill")
async def backfill_car(
    car_id: int,
    orchestrator=Depends(get_orchestrator),
) -> RedirectResponse:
    """Trigger 30-day Journey Log backfill for a car."""
    try:
        await orchestrator.trigger_backfill(car_id, days_back=30)
    except Exception:
        pass
    return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
