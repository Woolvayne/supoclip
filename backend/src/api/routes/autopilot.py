"""Hourly autopilot routes: popular videos in, one clip per full hour out."""

from __future__ import annotations

import logging
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth_headers import AuthContext, resolve_auth_context
from ...config import get_config
from ...database import get_db
from ...services.autopilot_service import AutopilotError, AutopilotService
from ...workers.job_queue import JobQueue

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/autopilot", tags=["autopilot"])


def _service(request: Request, db: AsyncSession) -> AutopilotService:
    queue_adapter = getattr(request.app.state, "queue_adapter", JobQueue)
    return AutopilotService(db, get_config(), queue_adapter=queue_adapter)


async def _auth_context(request: Request, db: AsyncSession) -> AuthContext:
    return await resolve_auth_context(request, db, get_config())


async def _json_body(request: Request) -> Dict[str, Any]:
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001 - empty or invalid body
        return {}
    return payload if isinstance(payload, dict) else {}


def _http_error(exc: AutopilotError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


@router.get("")
@router.get("/", include_in_schema=False)
async def get_autopilot(request: Request, db: AsyncSession = Depends(get_db)):
    """Everything the tab shows: settings, pool, current slot, last decisions."""
    ctx = await _auth_context(request, db)
    return await _service(request, db).status(ctx.user_id, ctx.team_id)


@router.patch("")
@router.patch("/", include_in_schema=False)
async def update_autopilot(request: Request, db: AsyncSession = Depends(get_db)):
    ctx = await _auth_context(request, db)
    data = await _json_body(request)
    try:
        return await _service(request, db).update_settings(ctx.user_id, ctx.team_id, data)
    except AutopilotError as exc:
        raise _http_error(exc) from exc


@router.post("/preview")
async def preview_source(request: Request, db: AsyncSession = Depends(get_db)):
    """Show the most popular videos of one source before adding it."""
    await _auth_context(request, db)
    data = await _json_body(request)
    try:
        return await _service(request, db).preview_source(data)
    except AutopilotError as exc:
        raise _http_error(exc) from exc


@router.post("/refill")
async def refill_now(request: Request, db: AsyncSession = Depends(get_db)):
    """Queue the next popular video immediately instead of waiting for the tick."""
    ctx = await _auth_context(request, db)
    service = _service(request, db)
    try:
        result = await service.refill(ctx.user_id, ctx.team_id, force=True)
    except AutopilotError as exc:
        raise _http_error(exc) from exc
    return {"result": result, "status": await service.status(ctx.user_id, ctx.team_id)}


@router.post("/publish-now")
async def publish_now(request: Request, db: AsyncSession = Depends(get_db)):
    """Publish the next ready clip right away (does not use up the next hour)."""
    ctx = await _auth_context(request, db)
    service = _service(request, db)
    try:
        result = await service.publish_due(
            ctx.user_id, ctx.team_id, force=True
        )
    except AutopilotError as exc:
        raise _http_error(exc) from exc
    return {"result": result, "status": await service.status(ctx.user_id, ctx.team_id)}


@router.delete("/picks/{pick_id}")
async def delete_pick(
    pick_id: str, request: Request, db: AsyncSession = Depends(get_db)
):
    ctx = await _auth_context(request, db)
    try:
        await _service(request, db).delete_pick(pick_id, ctx.user_id, ctx.team_id)
    except AutopilotError as exc:
        raise _http_error(exc) from exc
    return {"deleted": True}


@router.delete("/picks")
async def clear_picks(request: Request, db: AsyncSession = Depends(get_db)):
    ctx = await _auth_context(request, db)
    removed = await _service(request, db).clear_picks(ctx.user_id, ctx.team_id)
    return {"removed": removed}
