"""TeslaMateApi v1 compatible REST endpoints for third-party mobile apps."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from zeekrmate.db.models import Car, CarSettings, ChargingProcess, Drive
from zeekrmate.web.deps import (
    ConfigDep,
    DbDep,
    OrchestratorDep,
    get_cached_global_settings,
    require_api_auth,
    require_api_csrf,
)
from zeekrmate.web.teslamate_api import (
    parse_date_param,
    serialize_battery_health,
    serialize_car_status,
    serialize_cars,
    serialize_charge_details,
    serialize_charges,
    serialize_current_charge,
    serialize_drive_details,
    serialize_drives,
    serialize_global_settings,
    serialize_updates,
)

probe_router = APIRouter()
v1_router = APIRouter(
    prefix="/api/v1",
    dependencies=[Depends(require_api_auth), Depends(require_api_csrf)],
)

CarIdPath = Path(..., gt=0)
DriveIdPath = Path(..., gt=0)
ChargeIdPath = Path(..., gt=0)


def _err(status_code: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": message})


async def _get_car_and_settings(
    db: AsyncSession,
    car_id: int,
) -> tuple[Car, CarSettings] | None:
    row = (
        await db.execute(
            select(Car, CarSettings)
            .join(CarSettings, Car.settings_id == CarSettings.id)
            .where(Car.id == car_id)
            .limit(1)
        )
    ).first()
    return (row[0], row[1]) if row is not None else None


@probe_router.get("/api/ping")
async def api_ping() -> dict[str, dict[str, str]]:
    """Lightweight liveness check matching TeslaMateApi /api/ping."""
    return {"data": {"message": "pong"}}


@probe_router.get("/api/healthz")
async def api_healthz(response: Response, db: DbDep) -> dict[str, str]:
    """Database-backed health probe matching TeslaMateApi /api/healthz."""
    try:
        await db.execute(text("SELECT 1"))
    except Exception:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "unhealthy"}
    return {"status": "ok"}


@probe_router.get("/api/readyz")
async def api_readyz(response: Response, db: DbDep) -> dict[str, str]:
    """Readiness probe matching TeslaMateApi /api/readyz."""
    try:
        await db.execute(text("SELECT 1"))
    except Exception:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "not ready"}
    return {"status": "ready"}


@probe_router.get("/api", dependencies=[Depends(require_api_auth)])
@probe_router.get("/api/", dependencies=[Depends(require_api_auth)])
async def api_root() -> dict[str, dict[str, str]]:
    """Authenticated API root info."""
    return {"data": {"message": "ZeekrMate TeslaMateApi running"}}


@v1_router.get("")
@v1_router.get("/")
async def api_v1_root() -> dict[str, dict[str, str]]:
    """Return API v1 root status payload."""
    return {"data": {"message": "ZeekrMate TeslaMateApi v1 running"}}


@v1_router.get("/globalsettings")
async def get_global_settings_v1(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
) -> dict[str, Any]:
    """Return global unit, range, and URL preferences."""
    gsettings = await get_cached_global_settings(request, db, cfg)
    return serialize_global_settings(gsettings, cfg)


@v1_router.get("/cars")
async def list_cars_v1(db: DbDep, cfg: ConfigDep) -> dict[str, Any]:
    """Return all tracked vehicles with settings and aggregate counts."""
    rows = (
        await db.execute(
            select(Car, CarSettings)
            .join(CarSettings, Car.settings_id == CarSettings.id)
            .order_by(Car.display_priority, Car.id)
        )
    ).all()
    cars = [(row[0], row[1]) for row in rows]
    return await serialize_cars(db, cars, cfg.tz)


@v1_router.get("/cars/{car_id}", response_model=None)
async def get_car_v1(
    db: DbDep,
    cfg: ConfigDep,
    car_id: int = CarIdPath,
) -> dict[str, Any] | JSONResponse:
    """Return metadata and stats for a single vehicle."""
    pair = await _get_car_and_settings(db, car_id)
    if pair is None:
        return _err(status.HTTP_404_NOT_FOUND, "Unable to load cars.")
    return await serialize_cars(db, [pair], cfg.tz)


@v1_router.get("/cars/{car_id}/status", response_model=None)
async def get_car_status_v1(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    orchestrator: OrchestratorDep,
    car_id: int = CarIdPath,
) -> dict[str, Any] | JSONResponse:
    """Return live + last-persisted telemetry snapshot matching /cars/{id}/status."""
    pair = await _get_car_and_settings(db, car_id)
    if pair is None:
        return _err(status.HTTP_404_NOT_FOUND, "Unable to load cars.")
    gsettings = await get_cached_global_settings(request, db, cfg)
    return await serialize_car_status(db, pair[0], pair[1], gsettings, orchestrator, cfg.tz)


@v1_router.get("/cars/{car_id}/battery-health", response_model=None)
async def get_battery_health_v1(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    car_id: int = CarIdPath,
) -> dict[str, Any] | JSONResponse:
    """Return estimated battery capacity, range, and health percentage."""
    pair = await _get_car_and_settings(db, car_id)
    if pair is None:
        return _err(status.HTTP_404_NOT_FOUND, "Unable to load battery health data.")
    gsettings = await get_cached_global_settings(request, db, cfg)
    return await serialize_battery_health(db, pair[0], pair[1], gsettings)


@v1_router.get("/cars/{car_id}/drives", response_model=None)
async def list_drives_v1(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    car_id: int = CarIdPath,
    page: int = Query(1, ge=1, le=10000),
    show: int = Query(100, ge=1, le=200),
    startDate: str | None = Query(None),
    endDate: str | None = Query(None),
    minDistance: float | None = Query(None, ge=0),
    maxDistance: float | None = Query(None, ge=0),
    location: str | None = Query(None, max_length=120),
) -> dict[str, Any] | JSONResponse:
    """Return paginated drive list with optional date, distance, and location filters."""
    pair = await _get_car_and_settings(db, car_id)
    if pair is None:
        return _err(status.HTTP_404_NOT_FOUND, "Unable to load drives.")
    try:
        parsed_start = parse_date_param(startDate, cfg.tz)
        parsed_end = parse_date_param(endDate, cfg.tz)
    except ValueError as exc:
        return _err(status.HTTP_400_BAD_REQUEST, str(exc))

    gsettings = await get_cached_global_settings(request, db, cfg)
    return await serialize_drives(
        db,
        pair[0],
        pair[1],
        gsettings,
        cfg.tz,
        page=page,
        show=show,
        start_date=parsed_start,
        end_date=parsed_end,
        min_distance=minDistance,
        max_distance=maxDistance,
        location=location,
    )


@v1_router.get("/cars/{car_id}/drives/{drive_id}", response_model=None)
async def get_drive_details_v1(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    car_id: int = CarIdPath,
    drive_id: int = DriveIdPath,
) -> dict[str, Any] | JSONResponse:
    """Return detailed drive metadata and chronological Position points."""
    pair = await _get_car_and_settings(db, car_id)
    if pair is None:
        return _err(status.HTTP_404_NOT_FOUND, "Unable to load drive.")
    drive = (
        await db.execute(select(Drive).where(Drive.id == drive_id, Drive.car_id == car_id))
    ).scalar_one_or_none()
    if drive is None:
        return _err(status.HTTP_404_NOT_FOUND, "Unable to load drive.")
    gsettings = await get_cached_global_settings(request, db, cfg)
    return await serialize_drive_details(db, pair[0], pair[1], drive, gsettings, cfg.tz)


@v1_router.get("/cars/{car_id}/charges", response_model=None)
async def list_charges_v1(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    car_id: int = CarIdPath,
    page: int = Query(1, ge=1, le=10000),
    show: int = Query(100, ge=1, le=200),
    startDate: str | None = Query(None),
    endDate: str | None = Query(None),
    minEnergy: float | None = Query(None, ge=0),
    maxEnergy: float | None = Query(None, ge=0),
    location: str | None = Query(None, max_length=120),
) -> dict[str, Any] | JSONResponse:
    """Return paginated charging sessions with optional date, energy, and location filters."""
    pair = await _get_car_and_settings(db, car_id)
    if pair is None:
        return _err(status.HTTP_404_NOT_FOUND, "Unable to load charges.")
    try:
        parsed_start = parse_date_param(startDate, cfg.tz)
        parsed_end = parse_date_param(endDate, cfg.tz)
    except ValueError as exc:
        return _err(status.HTTP_400_BAD_REQUEST, str(exc))

    gsettings = await get_cached_global_settings(request, db, cfg)
    return await serialize_charges(
        db,
        pair[0],
        gsettings,
        cfg.tz,
        page=page,
        show=show,
        start_date=parsed_start,
        end_date=parsed_end,
        min_energy=minEnergy,
        max_energy=maxEnergy,
        location=location,
    )


@v1_router.get("/cars/{car_id}/charges/current", response_model=None)
async def get_current_charge_v1(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    car_id: int = CarIdPath,
) -> dict[str, Any] | JSONResponse:
    """Return active charging session or 404 when no charge is in progress."""
    pair = await _get_car_and_settings(db, car_id)
    if pair is None:
        return _err(status.HTTP_404_NOT_FOUND, "Unable to load current charge.")
    gsettings = await get_cached_global_settings(request, db, cfg)
    payload = await serialize_current_charge(db, pair[0], gsettings, cfg.tz)
    if payload is None:
        return _err(status.HTTP_404_NOT_FOUND, "No active charging in progress.")
    return payload


@v1_router.get("/cars/{car_id}/charges/{charge_id}", response_model=None)
async def get_charge_details_v1(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    car_id: int = CarIdPath,
    charge_id: int = ChargeIdPath,
) -> dict[str, Any] | JSONResponse:
    """Return charging session details and granular Charge samples."""
    pair = await _get_car_and_settings(db, car_id)
    if pair is None:
        return _err(status.HTTP_404_NOT_FOUND, "Unable to load charge.")
    proc = (
        await db.execute(
            select(ChargingProcess).where(
                ChargingProcess.id == charge_id,
                ChargingProcess.car_id == car_id,
            )
        )
    ).scalar_one_or_none()
    if proc is None:
        return _err(status.HTTP_404_NOT_FOUND, "Unable to load charge.")
    gsettings = await get_cached_global_settings(request, db, cfg)
    return await serialize_charge_details(db, pair[0], proc, gsettings, cfg.tz)


@v1_router.get("/cars/{car_id}/updates", response_model=None)
async def list_updates_v1(
    db: DbDep,
    car_id: int = CarIdPath,
    page: int = Query(1, ge=1, le=10000),
    show: int = Query(100, ge=1, le=200),
) -> dict[str, Any] | JSONResponse:
    """Return empty firmware update history (not tracked by ZeekrMate)."""
    del page, show
    pair = await _get_car_and_settings(db, car_id)
    if pair is None:
        return _err(status.HTTP_404_NOT_FOUND, "Unable to load updates.")
    return serialize_updates(pair[0])


@v1_router.get("/cars/{car_id}/logging", response_model=None)
async def get_logging_status_v1(
    db: DbDep,
    orchestrator: OrchestratorDep,
    car_id: int = CarIdPath,
) -> dict[str, Any] | JSONResponse:
    """Return allowed logging commands and current pause state for a vehicle."""
    pair = await _get_car_and_settings(db, car_id)
    if pair is None:
        return _err(status.HTTP_404_NOT_FOUND, "Unable to load cars.")
    return {
        "data": {
            "car_id": car_id,
            "suspended": orchestrator.is_paused(car_id),
            "enabled_commands": ["/logging/resume", "/logging/suspend"],
        }
    }


@v1_router.put("/cars/{car_id}/logging/{command}", response_model=None)
async def set_logging_state_v1(
    db: DbDep,
    orchestrator: OrchestratorDep,
    command: str,
    car_id: int = CarIdPath,
) -> dict[str, Any] | JSONResponse:
    """Suspend or resume ZeekrMate polling for a specific vehicle."""
    pair = await _get_car_and_settings(db, car_id)
    if pair is None:
        return _err(status.HTTP_404_NOT_FOUND, "Unable to load cars.")

    action = command.strip().lower()
    if action == "suspend":
        orchestrator.pause_car(car_id)
        return {"data": {"car_id": car_id, "logging": "suspended", "suspended": True}}
    if action == "resume":
        orchestrator.resume_car(car_id)
        return {"data": {"car_id": car_id, "logging": "resumed", "suspended": False}}
    return _err(status.HTTP_400_BAD_REQUEST, "Unsupported logging command.")


@v1_router.get("/cars/{car_id}/command")
@v1_router.get("/cars/{car_id}/commands")
@v1_router.post("/cars/{car_id}/command")
@v1_router.post("/cars/{car_id}/command/{command:path}")
@v1_router.post("/cars/{car_id}/wake_up")
async def reject_vehicle_commands_v1(car_id: int = CarIdPath) -> JSONResponse:
    """Strictly block remote vehicle commands in read-only mode."""
    del car_id
    return _err(
        status.HTTP_403_FORBIDDEN,
        "Read-only mode: remote vehicle commands are disabled.",
    )
