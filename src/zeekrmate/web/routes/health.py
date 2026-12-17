"""Healthcheck and lightweight JSON status API routes."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel
from sqlalchemy import func, select, text

from zeekrmate import __version__
from zeekrmate.db.models import Car, Position, State
from zeekrmate.web.deps import DbDep, OrchestratorDep, require_api_auth

router = APIRouter()


class HealthResponse(BaseModel):
    """Healthcheck response payload."""

    status: Literal["ok", "unhealthy"]
    version: str


class VehicleSummaryResponse(BaseModel):
    """JSON summary representation of a tracked vehicle."""

    id: int
    vin: str
    name: str | None
    model: str | None
    trim: str | None
    state: str
    paused: bool
    battery_level: int | None
    range_km: float | None
    odometer_km: float | None


@router.get("/healthz", response_model=HealthResponse)
async def healthz(response: Response, db: DbDep) -> HealthResponse:
    """Return 200 OK when database connectivity is healthy."""
    try:
        await db.execute(text("SELECT 1"))
    except Exception:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HealthResponse(status="unhealthy", version=__version__)
    return HealthResponse(status="ok", version=__version__)


@router.get(
    "/api/v1/vehicles",
    response_model=list[VehicleSummaryResponse],
    dependencies=[Depends(require_api_auth)],
)
async def list_vehicles_api(
    db: DbDep,
    orchestrator: OrchestratorDep,
) -> list[VehicleSummaryResponse]:
    """Return JSON summary of tracked Zeekr vehicles."""
    cars = (await db.execute(select(Car).order_by(Car.display_priority, Car.id))).scalars().all()
    if not cars:
        return []

    car_ids = [c.id for c in cars]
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

    items: list[VehicleSummaryResponse] = []
    for car in cars:
        rt = orchestrator.tracker.get_runtime(car.id)
        latest_pos = latest_pos_by_car.get(car.id)
        open_state = open_state_by_car.get(car.id)
        items.append(
            VehicleSummaryResponse(
                id=car.id,
                vin=car.vin,
                name=car.name,
                model=car.model,
                trim=car.trim_badging,
                state=rt.current_state or (open_state.state if open_state else "unknown"),
                paused=orchestrator.is_paused(car.id),
                battery_level=latest_pos.battery_level if latest_pos else None,
                range_km=float(latest_pos.rated_battery_range_km)
                if latest_pos and latest_pos.rated_battery_range_km is not None
                else None,
                odometer_km=latest_pos.odometer if latest_pos else None,
            )
        )
    return items
