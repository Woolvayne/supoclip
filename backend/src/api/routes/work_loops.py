"""Workschleife (sequential multi-link batch loop) REST API routes."""

from __future__ import annotations

import logging
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth_headers import AuthContext, resolve_auth_context
from ...config import get_config
from ...database import get_db
from ...services.work_loop_service import WorkLoopError, WorkLoopService
from ...workers.job_queue import JobQueue

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/work-loops", tags=["work-loops"])


def _service(request: Request, db: AsyncSession) -> WorkLoopService:
    queue_adapter = getattr(request.app.state, "queue_adapter", JobQueue)
    return WorkLoopService(db, get_config(), queue_adapter=queue_adapter)


async def _auth_context(request: Request, db: AsyncSession) -> AuthContext:
    return await resolve_auth_context(request, db, get_config())


async def _json_body(request: Request) -> Dict[str, Any]:
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return {}
    return payload if isinstance(payload, dict) else {}


def _http_error(exc: WorkLoopError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


@router.get("")
async def list_work_loops(
    request: Request,
    limit: int = Query(25, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    ctx = await _auth_context(request, db)
    batches = await _service(request, db).list_batches(ctx.user_id, ctx.team_id, limit=limit)
    return {"batches": batches}


@router.post("", status_code=201)
async def create_work_loop(request: Request, db: AsyncSession = Depends(get_db)):
    ctx = await _auth_context(request, db)
    data = await _json_body(request)
    try:
        batch = await _service(request, db).create_batch(ctx.user_id, ctx.team_id, data)
    except WorkLoopError as exc:
        raise _http_error(exc) from exc
    return {"batch": batch}


@router.get("/{batch_id}")
async def get_work_loop(
    batch_id: str, request: Request, db: AsyncSession = Depends(get_db)
):
    ctx = await _auth_context(request, db)
    try:
        batch = await _service(request, db).get_batch(batch_id, ctx.user_id, ctx.team_id)
    except WorkLoopError as exc:
        raise _http_error(exc) from exc
    return {"batch": batch}


@router.patch("/{batch_id}")
async def update_work_loop(
    batch_id: str, request: Request, db: AsyncSession = Depends(get_db)
):
    ctx = await _auth_context(request, db)
    data = await _json_body(request)
    try:
        batch = await _service(request, db).update_batch_settings(
            batch_id, ctx.user_id, ctx.team_id, data
        )
    except WorkLoopError as exc:
        raise _http_error(exc) from exc
    return {"batch": batch}


@router.post("/{batch_id}/items")
async def append_work_loop_items(
    batch_id: str, request: Request, db: AsyncSession = Depends(get_db)
):
    ctx = await _auth_context(request, db)
    data = await _json_body(request)
    try:
        batch = await _service(request, db).append_items(
            batch_id, ctx.user_id, ctx.team_id, data
        )
    except WorkLoopError as exc:
        raise _http_error(exc) from exc
    return {"batch": batch}


@router.post("/{batch_id}/pause")
async def pause_work_loop(
    batch_id: str, request: Request, db: AsyncSession = Depends(get_db)
):
    ctx = await _auth_context(request, db)
    try:
        batch = await _service(request, db).pause_batch(
            batch_id, ctx.user_id, ctx.team_id
        )
    except WorkLoopError as exc:
        raise _http_error(exc) from exc
    return {"batch": batch}


@router.post("/{batch_id}/resume")
async def resume_work_loop(
    batch_id: str, request: Request, db: AsyncSession = Depends(get_db)
):
    ctx = await _auth_context(request, db)
    data = await _json_body(request)
    try:
        batch = await _service(request, db).resume_batch(
            batch_id,
            ctx.user_id,
            ctx.team_id,
            skip_cooldown=bool(data.get("skip_cooldown", True)),
        )
    except WorkLoopError as exc:
        raise _http_error(exc) from exc
    return {"batch": batch}


@router.post("/{batch_id}/skip-cooldown")
async def skip_work_loop_cooldown(
    batch_id: str, request: Request, db: AsyncSession = Depends(get_db)
):
    ctx = await _auth_context(request, db)
    try:
        batch = await _service(request, db).resume_batch(
            batch_id,
            ctx.user_id,
            ctx.team_id,
            skip_cooldown=True,
        )
    except WorkLoopError as exc:
        raise _http_error(exc) from exc
    return {"batch": batch}


@router.post("/{batch_id}/cancel")
async def cancel_work_loop(
    batch_id: str, request: Request, db: AsyncSession = Depends(get_db)
):
    ctx = await _auth_context(request, db)
    try:
        batch = await _service(request, db).cancel_batch(
            batch_id, ctx.user_id, ctx.team_id
        )
    except WorkLoopError as exc:
        raise _http_error(exc) from exc
    return {"batch": batch}


@router.delete("/{batch_id}")
async def delete_work_loop(
    batch_id: str, request: Request, db: AsyncSession = Depends(get_db)
):
    ctx = await _auth_context(request, db)
    try:
        await _service(request, db).delete_batch(batch_id, ctx.user_id, ctx.team_id)
    except WorkLoopError as exc:
        raise _http_error(exc) from exc
    return {"deleted": True}
