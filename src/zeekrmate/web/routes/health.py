"""Healthcheck and lightweight JSON status API routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from zeekrmate import __version__
from zeekrmate.db.models import Car, Position, State
from zeekrmate.web.deps import get_db, get_orchestrator

router = APIRouter()


@router.get("/healthz")
async def healthz(response: Response, db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    """Return 200 OK when database connectivity is healthy."""
    try:
        await db.execute(text("SELECT 1"))
    except Exception:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "unhealthy", "version": __version__}
    return {"status": "ok", "version": __version__}


@router.get("/api/v1/vehicles")
async def list_vehicles_api(
    db: AsyncSession = Depends(get_db),
    orchestrator=Depends(get_orchestrator),
) -> list[dict[str, object]]:
    """Return JSON summary of tracked Zeekr vehicles."""
    cars = (await db.execute(select(Car).order_by(Car.display_priority, Car.id))).scalars().all()
    items: list[dict[str, object]] = []
    for car in cars:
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
        items.append(
            {
                "id": car.id,
                "vin": car.vin,
                "name": car.name,
                "model": car.model,
                "trim": car.trim_badging,
                "state": rt.current_state or (open_state.state if open_state else "unknown"),
                "paused": orchestrator.is_paused(car.id),
                "battery_level": latest_pos.battery_level if latest_pos else None,
                "range_km": float(latest_pos.rated_battery_range_km)
                if latest_pos and latest_pos.rated_battery_range_km is not None
                else None,
                "odometer_km": latest_pos.odometer if latest_pos else None,
            }
        )
    return items
