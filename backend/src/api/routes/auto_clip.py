"""Auto-clip workflow routes: zero-Google-key channel preview, workflow CRUD, and manual runs."""

from __future__ import annotations

import logging
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth_headers import AuthContext, resolve_auth_context
from ...config import get_config
from ...database import get_db
from ...services.auto_clip_service import AutoClipError, AutoClipService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auto-clip", tags=["auto-clip"])


def _service(db: AsyncSession) -> AutoClipService:
    return AutoClipService(db)


async def _auth_context(request: Request, db: AsyncSession) -> AuthContext:
    return await resolve_auth_context(request, db, get_config())


async def _json_body(request: Request) -> Dict[str, Any]:
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001 - empty or invalid body
        return {}
    return payload if isinstance(payload, dict) else {}


def _http_error(exc: AutoClipError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


@router.get("/preview")
async def preview_youtube_channel(
    request: Request,
    q: str = Query(..., min_length=1, max_length=500),
    db: AsyncSession = Depends(get_db),
):
    await _auth_context(request, db)
    try:
        return await _service(db).preview_channel(q)
    except AutoClipError as exc:
        raise _http_error(exc) from exc


@router.post("/schedule-all")
async def apply_schedule_to_all_workflows(
    request: Request, db: AsyncSession = Depends(get_db)
):
    ctx = await _auth_context(request, db)
    data = await _json_body(request)
    try:
        return await _service(db).apply_schedule_to_all(
            ctx.user_id, ctx.team_id, data
        )
    except AutoClipError as exc:
        raise _http_error(exc) from exc


@router.post("/check-all")
async def check_all_workflows_now(
    request: Request, db: AsyncSession = Depends(get_db)
):
    ctx = await _auth_context(request, db)
    try:
        return await _service(db).check_all_workflows_now(
            ctx.user_id, ctx.team_id
        )
    except AutoClipError as exc:
        raise _http_error(exc) from exc


@router.get("")
@router.get("/", include_in_schema=False)
async def list_workflows(request: Request, db: AsyncSession = Depends(get_db)):
    ctx = await _auth_context(request, db)
    workflows = await _service(db).list_workflows(ctx.user_id, ctx.team_id)
    return {"workflows": workflows}


@router.post("")
@router.post("/", include_in_schema=False)
async def create_workflow(request: Request, db: AsyncSession = Depends(get_db)):
    ctx = await _auth_context(request, db)
    data = await _json_body(request)
    channel_url = data.get("channel_url")
    if not isinstance(channel_url, str) or not channel_url.strip():
        raise HTTPException(status_code=422, detail="channel_url is required.")
    options = {k: v for k, v in data.items() if k != "channel_url"}
    try:
        workflow = await _service(db).create_workflow(
            ctx.user_id, ctx.team_id, channel_url, options=options
        )
    except AutoClipError as exc:
        raise _http_error(exc) from exc
    return {"workflow": workflow}


@router.patch("/{workflow_id}")
async def update_workflow(
    workflow_id: str, request: Request, db: AsyncSession = Depends(get_db)
):
    ctx = await _auth_context(request, db)
    data = await _json_body(request)
    try:
        workflow = await _service(db).update_workflow(
            workflow_id, ctx.user_id, ctx.team_id, data
        )
    except AutoClipError as exc:
        raise _http_error(exc) from exc
    return {"workflow": workflow}


@router.post("/{workflow_id}/check")
async def check_workflow_now(
    workflow_id: str, request: Request, db: AsyncSession = Depends(get_db)
):
    ctx = await _auth_context(request, db)
    try:
        return await _service(db).check_workflow_now(
            workflow_id, ctx.user_id, ctx.team_id
        )
    except AutoClipError as exc:
        raise _http_error(exc) from exc


@router.post("/{workflow_id}/clip-video")
async def clip_workflow_video_now(
    workflow_id: str, request: Request, db: AsyncSession = Depends(get_db)
):
    ctx = await _auth_context(request, db)
    data = await _json_body(request)
    raw_vid = data.get("video_id")
    video_id = raw_vid if isinstance(raw_vid, str) else None
    try:
        return await _service(db).clip_video_now(
            workflow_id, ctx.user_id, ctx.team_id, video_id=video_id
        )
    except AutoClipError as exc:
        raise _http_error(exc) from exc


@router.delete("/{workflow_id}")
async def delete_workflow(
    workflow_id: str, request: Request, db: AsyncSession = Depends(get_db)
):
    ctx = await _auth_context(request, db)
    try:
        await _service(db).delete_workflow(workflow_id, ctx.user_id, ctx.team_id)
    except AutoClipError as exc:
        raise _http_error(exc) from exc
    return {"deleted": True}
