"""Dashboard and HTMX live car card routes."""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zeekrmate.db.models import Car, CarSettings, ChargingProcess, Drive, Position, State
from zeekrmate.engine.worker import PollingOrchestrator
from zeekrmate.i18n import translate
from zeekrmate.web.auth_security import redact_sensitive_text
from zeekrmate.web.deps import (
    ConfigDep,
    DbDep,
    OrchestratorDep,
    base_template_context,
    get_cached_global_settings,
    resolve_request_language,
    templates,
)
from zeekrmate.zeekr.adapter import JourneyLogUnauthorizedError

router = APIRouter()


async def _build_car_views(
    db: AsyncSession,
    orchestrator: PollingOrchestrator,
    cars: list[Car],
) -> list[dict[str, Any]]:
    if not cars:
        return []

    car_ids = [c.id for c in cars]
    settings_ids = [c.settings_id for c in cars]

    cfgs_by_id = {
        cs.id: cs
        for cs in (await db.execute(select(CarSettings).where(CarSettings.id.in_(settings_ids))))
        .scalars()
        .all()
    }

    pos_rn = (
        select(
            Position.id.label("pos_id"),
            func.row_number()
            .over(
                partition_by=Position.car_id,
                order_by=(Position.date.desc(), Position.id.desc()),
            )
            .label("rn"),
        )
        .where(Position.car_id.in_(car_ids))
        .subquery()
    )
    latest_pos_by_car = {
        p.car_id: p
        for p in (
            await db.execute(
                select(Position)
                .join(pos_rn, Position.id == pos_rn.c.pos_id)
                .where(pos_rn.c.rn == 1)
            )
        )
        .scalars()
        .all()
    }

    open_state_by_car = {
        st.car_id: st
        for st in (
            await db.execute(
                select(State).where(State.car_id.in_(car_ids), State.end_date.is_(None))
            )
        )
        .scalars()
        .all()
    }

    active_charge_by_car = {
        cp.car_id: cp
        for cp in (
            await db.execute(
                select(ChargingProcess)
                .where(
                    ChargingProcess.car_id.in_(car_ids),
                    ChargingProcess.end_date.is_(None),
                )
                .order_by(ChargingProcess.start_date.asc())
            )
        )
        .scalars()
        .all()
    }

    drv_rn = (
        select(
            Drive.id.label("drive_id"),
            func.row_number()
            .over(
                partition_by=Drive.car_id,
                order_by=(Drive.start_date.desc(), Drive.id.desc()),
            )
            .label("rn"),
        )
        .where(Drive.car_id.in_(car_ids))
        .subquery()
    )
    recent_drives_by_car: dict[int, list[Drive]] = {cid: [] for cid in car_ids}
    for drv in (
        await db.execute(
            select(Drive)
            .join(drv_rn, Drive.id == drv_rn.c.drive_id)
            .where(drv_rn.c.rn <= 5)
            .order_by(Drive.car_id, drv_rn.c.rn)
        )
    ).scalars():
        recent_drives_by_car[drv.car_id].append(drv)

    views: list[dict[str, Any]] = []
    for car in cars:
        rt = orchestrator.tracker.get_runtime(car.id)
        open_state = open_state_by_car.get(car.id)
        active_charge = active_charge_by_car.get(car.id)
        state_name = rt.current_state or (open_state.state if open_state else "asleep")
        views.append(
            {
                "car": car,
                "car_settings": cfgs_by_id.get(car.settings_id),
                "state": state_name,
                "state_since": rt.state_since or (open_state.start_date if open_state else None),
                "paused": orchestrator.is_paused(car.id),
                "pos": latest_pos_by_car.get(car.id),
                "geofence_name": rt.last_geofence_name,
                "charging_snapshot": rt.last_charging_snapshot,
                "active_charge": active_charge,
                "charge_energy_added": rt.charge_energy_kwh if active_charge else None,
                "recent_drives": recent_drives_by_car.get(car.id, []),
                "snapshot": rt.last_snapshot,
            }
        )
    return views


async def _build_car_view(
    db: AsyncSession,
    orchestrator: PollingOrchestrator,
    car: Car,
) -> dict[str, Any]:
    return (await _build_car_views(db, orchestrator, [car]))[0]


@router.get("/", response_class=HTMLResponse)
async def index(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    orchestrator: OrchestratorDep,
) -> HTMLResponse:
    """Render main dashboard with live car cards."""
    gsettings = await get_cached_global_settings(request, db, cfg)
    cars = (await db.execute(select(Car).order_by(Car.display_priority, Car.id))).scalars().all()
    car_views = await _build_car_views(db, orchestrator, list(cars))
    return templates.TemplateResponse(
        request,
        "index.html",
        base_template_context(
            request,
            gsettings,
            car_views=car_views,
            message=request.query_params.get("message"),
            error=request.query_params.get("error"),
            journey_log_restricted=request.query_params.get("journey_log_restricted") == "1",
        ),
    )


@router.get("/partials/car/{car_id}", response_class=HTMLResponse)
async def car_card_partial(
    car_id: int,
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    orchestrator: OrchestratorDep,
) -> Response:
    """HTMX partial endpoint refreshing a single car card."""
    car = await db.get(Car, car_id)
    if car is None:
        return Response(status_code=status.HTTP_404_NOT_FOUND)
    gsettings = await get_cached_global_settings(request, db, cfg)
    view = await _build_car_view(db, orchestrator, car)
    return templates.TemplateResponse(
        request,
        "partials/car_card.html",
        base_template_context(request, gsettings, view=view),
    )


@router.post("/cars/{car_id}/pause")
async def pause_car(
    car_id: int,
    orchestrator: OrchestratorDep,
) -> RedirectResponse:
    """Pause polling for a specific car."""
    orchestrator.pause_car(car_id)
    return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/cars/{car_id}/resume")
async def resume_car(
    car_id: int,
    orchestrator: OrchestratorDep,
) -> RedirectResponse:
    """Resume polling for a specific car."""
    orchestrator.resume_car(car_id)
    return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/cars/{car_id}/backfill")
async def backfill_car(
    car_id: int,
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    orchestrator: OrchestratorDep,
) -> RedirectResponse:
    """Trigger 30-day Journey Log backfill for a car without risking HTTP gateway timeout."""
    gsettings = await get_cached_global_settings(request, db, cfg)
    lang = resolve_request_language(request, gsettings)
    if orchestrator.is_backfill_running(car_id):
        msg = quote(translate("dashboard.backfill_already_running", lang=lang))
        return RedirectResponse(f"/?message={msg}", status_code=status.HTTP_303_SEE_OTHER)

    task = orchestrator.start_backfill(car_id, days_back=30)
    try:
        synced = await asyncio.wait_for(
            asyncio.shield(task),
            timeout=max(0.05, float(cfg.backfill_http_timeout_s)),
        )
        msg = quote(translate("dashboard.backfill_synced", lang=lang, count=synced))
        return RedirectResponse(f"/?message={msg}", status_code=status.HTTP_303_SEE_OTHER)
    except TimeoutError:
        msg = quote(translate("dashboard.backfill_started_background", lang=lang))
        return RedirectResponse(f"/?message={msg}", status_code=status.HTTP_303_SEE_OTHER)
    except JourneyLogUnauthorizedError:
        return RedirectResponse("/?journey_log_restricted=1", status_code=status.HTTP_303_SEE_OTHER)
    except Exception as exc:
        safe_msg = redact_sensitive_text(exc, max_len=180)
        err = quote(translate("dashboard.backfill_error", lang=lang, error=safe_msg))
        return RedirectResponse(f"/?error={err}", status_code=status.HTTP_303_SEE_OTHER)
