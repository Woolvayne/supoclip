"""Sequential multi-link batch workflow ('Workschleife') with CPU cooldown & auto-posting.

Allows queuing multiple video URLs to be processed strictly one after another
(never overlapping), with an optional configurable cooldown pause between videos
so the VPS CPU can cool down, plus automatic immediate or staggered scheduled
social/Buffer publishing for unattended overnight workflows.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..caption_templates import CAPTION_TEMPLATES, FX_CAPTION_TEMPLATES_DICT
from ..clip_duration import CLIP_DURATIONS
from ..config import Config, get_config
from ..models import WorkLoopBatch, WorkLoopItem
from ..repositories.clip_repository import ClipRepository
from ..repositories.task_repository import TaskRepository
from ..source_identity import source_key_for_url
from ..utils.async_helpers import run_in_thread
from ..video_utils import VALID_OUTPUT_FORMATS
from ..workers.job_queue import DuplicateJobError, JobQueue
from ..youtube_utils import async_get_youtube_video_info, canonical_youtube_url
from .auto_clip_service import _post_webhook_sync, validate_webhook_url
from .billing_service import BillingLimitExceeded, BillingService
from .task_service import TaskService

logger = logging.getLogger(__name__)

MAX_ITEMS_PER_BATCH = 100
MAX_PARALLEL_ITEMS = 4
MAX_COOLDOWN_SECONDS = 24 * 3600  # up to 24 hours between videos
DEFAULT_COOLDOWN_SECONDS = 300  # 5 minutes default CPU cooldown
VALID_PUBLISH_MODES = {"off", "scheduled", "immediate"}
VALID_PROCESSING_MODES = {"fast", "balanced", "quality"}
ALL_CAPTION_TEMPLATES = set(CAPTION_TEMPLATES.keys()) | set(FX_CAPTION_TEMPLATES_DICT.keys())
ADVANCE_WORK_LOOP_JOB = "advance_work_loop_batch"

_URL_TOKEN_RE = re.compile(r"https?://[^\s,;\"'<>]+", re.IGNORECASE)


class WorkLoopError(Exception):
    """User-facing error carrying an HTTP status code."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _trim_err(text: Any, limit: int = 500) -> str:
    cleaned = " ".join(str(text or "").split())
    return cleaned[:limit] if len(cleaned) > limit else cleaned


def _parse_start_at(value: Any) -> Optional[datetime]:
    """Parse an optional ISO start time; naive values are interpreted as UTC."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    text = str(value).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise WorkLoopError(422, "Startzeit muss ein gültiger ISO-Zeitpunkt sein.") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_work_loop_urls(
    raw_urls: Any,
    *,
    deduplicate: bool = True,
) -> List[str]:
    """Extract and validate video URLs from a list of strings or multi-line text."""
    tokens: List[str] = []
    if isinstance(raw_urls, str):
        tokens = _URL_TOKEN_RE.findall(raw_urls)
        if not tokens and raw_urls.strip():
            tokens = [part.strip() for part in re.split(r"[\r\n,\s]+", raw_urls) if part.strip()]
    elif isinstance(raw_urls, list):
        for entry in raw_urls:
            if not isinstance(entry, str):
                continue
            matched = _URL_TOKEN_RE.findall(entry)
            if matched:
                tokens.extend(matched)
            elif entry.strip():
                tokens.append(entry.strip())
    else:
        raise WorkLoopError(422, "Provide video URLs as a list or multi-line text.")

    from .video_service import VideoService

    cleaned_urls: List[str] = []
    seen: set[str] = set()
    for raw in tokens:
        candidate = raw.strip().rstrip(").,;]>")
        if not candidate:
            continue
        if not candidate.lower().startswith(("http://", "https://")):
            raise WorkLoopError(
                422,
                f"Ungültige URL '{candidate[:120]}'. Bitte vollständige https:// Video-Links einfügen.",
            )
        try:
            source_type = VideoService.determine_source_type(candidate)
        except ValueError as exc:
            raise WorkLoopError(
                422,
                f"Nicht unterstützter Video-Link '{candidate[:120]}': {exc}",
            ) from exc
        if source_type == "youtube":
            candidate = canonical_youtube_url(candidate) or candidate
        key = candidate
        if deduplicate and key in seen:
            continue
        seen.add(key)
        cleaned_urls.append(candidate)

    if not cleaned_urls:
        raise WorkLoopError(422, "Mindestens ein gültiger Video-Link ist erforderlich.")
    if len(cleaned_urls) > MAX_ITEMS_PER_BATCH:
        raise WorkLoopError(
            422,
            f"Maximal {MAX_ITEMS_PER_BATCH} Video-Links pro Workschleife möglich.",
        )
    return cleaned_urls


def serialize_work_loop_item(item: WorkLoopItem) -> Dict[str, Any]:
    return {
        "id": item.id,
        "batch_id": item.batch_id,
        "position": int(item.position or 0),
        "url": item.source_url,
        "source_url": item.source_url,
        "title": item.title,
        "status": item.status,
        "task_id": item.task_id,
        "clips_created": int(item.clips_created or 0),
        "posts_created": int(item.posts_created or 0),
        "error": item.error_message,
        "error_message": item.error_message,
        "started_at": _iso(item.started_at),
        "finished_at": _iso(item.finished_at),
        "created_at": _iso(item.created_at),
    }


def serialize_work_loop_batch(
    batch: WorkLoopBatch, items: Optional[List[WorkLoopItem]] = None
) -> Dict[str, Any]:
    now = datetime.now(timezone.utc)
    not_before = batch.next_item_not_before
    if not_before is not None and not_before.tzinfo is None:
        not_before = not_before.replace(tzinfo=timezone.utc)
    cooldown_remaining_seconds = (
        max(0, int(math.ceil((not_before - now).total_seconds())))
        if batch.status == "cooling_down" and not_before and not_before > now
        else 0
    )
    raw_accounts = batch.target_account_ids
    account_ids = (
        [str(x) for x in raw_accounts if isinstance(x, str) and x.strip()]
        if isinstance(raw_accounts, list)
        else []
    )
    payload: Dict[str, Any] = {
        "id": batch.id,
        "name": batch.name,
        "status": batch.status,
        "cooldown_enabled": bool(batch.cooldown_enabled),
        "cooldown_seconds": int(batch.cooldown_seconds or 0),
        "cooldown_minutes": round(int(batch.cooldown_seconds or 0) / 60, 2),
        "scheduled_start_at": _iso(batch.scheduled_start_at),
        "max_parallel": max(1, int(batch.max_parallel or 1)),
        "next_item_not_before": _iso(not_before),
        "cooldown_remaining_seconds": cooldown_remaining_seconds,
        "clip_length": batch.clip_length or "auto",
        "caption_template": batch.caption_template or "default",
        "output_format": batch.output_format or "vertical",
        "processing_mode": batch.processing_mode or "fast",
        "add_subtitles": bool(batch.add_subtitles),
        "source_watermark": bool(batch.source_watermark),
        "publish_mode": batch.publish_mode or "off",
        "schedule_interval_minutes": int(batch.schedule_interval_minutes or 120),
        "initial_delay_minutes": int(batch.initial_delay_minutes or 0),
        "max_clips_to_publish": int(
            batch.max_clips_to_publish if batch.max_clips_to_publish is not None else 3
        ),
        "target_account_ids": account_ids,
        "webhook_url": batch.webhook_url,
        "total_items": int(batch.total_items or 0),
        "completed_items": int(batch.completed_items or 0),
        "failed_items": int(batch.failed_items or 0),
        "clips_created": int(batch.total_clips_created or 0),
        "posts_created": int(batch.total_posts_created or 0),
        "total_clips_created": int(batch.total_clips_created or 0),
        "total_posts_created": int(batch.total_posts_created or 0),
        "last_error": batch.last_error,
        "started_at": _iso(batch.started_at),
        "finished_at": _iso(batch.finished_at),
        "created_at": _iso(batch.created_at),
        "updated_at": _iso(batch.updated_at),
    }
    if items is not None:
        payload["items"] = [serialize_work_loop_item(i) for i in items]
    return payload


class WorkLoopService:
    def __init__(
        self,
        db: AsyncSession,
        config: Optional[Config] = None,
        queue_adapter: Any = JobQueue,
    ):
        self.db = db
        self.config = config or get_config()
        self.queue_adapter = queue_adapter

    def _scope_clause(self, user_id: str, team_id: Optional[str]):
        if team_id:
            return WorkLoopBatch.team_id == team_id
        return (WorkLoopBatch.user_id == user_id) & WorkLoopBatch.team_id.is_(None)

    async def _get_owned_batch(
        self, batch_id: str, user_id: str, team_id: Optional[str]
    ) -> WorkLoopBatch:
        row = (
            await self.db.execute(
                select(WorkLoopBatch).where(
                    WorkLoopBatch.id == batch_id,
                    self._scope_clause(user_id, team_id),
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise WorkLoopError(404, "Workschleife nicht gefunden.")
        return row

    async def _load_items(self, batch_id: str) -> List[WorkLoopItem]:
        rows = (
            await self.db.execute(
                select(WorkLoopItem)
                .where(WorkLoopItem.batch_id == batch_id)
                .order_by(WorkLoopItem.position.asc(), WorkLoopItem.created_at.asc())
            )
        ).scalars().all()
        return list(rows)

    def _normalize_options(self, data: Dict[str, Any]) -> Dict[str, Any]:
        cooldown_enabled = bool(data.get("cooldown_enabled", True))
        if "cooldown_seconds" in data and data["cooldown_seconds"] is not None:
            try:
                cooldown_seconds = int(data["cooldown_seconds"])
            except (TypeError, ValueError) as exc:
                raise WorkLoopError(422, "cooldown_seconds must be an integer.") from exc
        elif "cooldown_minutes" in data and data["cooldown_minutes"] is not None:
            try:
                cooldown_seconds = int(round(float(data["cooldown_minutes"]) * 60))
            except (TypeError, ValueError) as exc:
                raise WorkLoopError(422, "cooldown_minutes must be a number.") from exc
        else:
            cooldown_seconds = DEFAULT_COOLDOWN_SECONDS

        if cooldown_seconds < 0 or cooldown_seconds > MAX_COOLDOWN_SECONDS:
            raise WorkLoopError(
                422, "CPU-Pause muss zwischen 0 Minuten und 24 Stunden liegen."
            )

        try:
            max_parallel = int(data.get("max_parallel", 1))
        except (TypeError, ValueError) as exc:
            raise WorkLoopError(422, "max_parallel must be an integer.") from exc
        max_parallel = max(1, min(MAX_PARALLEL_ITEMS, max_parallel))
        scheduled_start_at = _parse_start_at(
            data.get("scheduled_start_at", data.get("start_at"))
        )

        clip_length = str(data.get("clip_length") or "auto").strip()
        if clip_length not in CLIP_DURATIONS:
            raise WorkLoopError(422, f"Ungültige Clip-Länge '{clip_length}'.")

        caption_template = str(data.get("caption_template") or "default").strip()
        if caption_template not in ALL_CAPTION_TEMPLATES:
            caption_template = "default"

        output_format = str(data.get("output_format") or "vertical").strip().lower()
        if output_format not in VALID_OUTPUT_FORMATS:
            output_format = "vertical"

        processing_mode = str(
            data.get("processing_mode") or self.config.default_processing_mode or "fast"
        ).strip().lower()
        if processing_mode not in VALID_PROCESSING_MODES:
            processing_mode = "fast"

        add_subtitles = bool(data.get("add_subtitles", True))
        source_watermark = bool(data.get("source_watermark", True))

        publish_mode = str(data.get("publish_mode") or "off").strip().lower()
        if publish_mode not in VALID_PUBLISH_MODES:
            raise WorkLoopError(
                422, "publish_mode muss 'off', 'scheduled' oder 'immediate' sein."
            )

        try:
            schedule_interval = max(5, min(10080, int(data.get("schedule_interval_minutes", 120))))
            initial_delay = max(0, min(10080, int(data.get("initial_delay_minutes", 0))))
            max_clips = max(0, min(30, int(data.get("max_clips_to_publish", 3))))
        except (TypeError, ValueError) as exc:
            raise WorkLoopError(422, "Ungültige Zeitplan-Parameter.") from exc

        raw_accounts = data.get("target_account_ids") or []
        if not isinstance(raw_accounts, list):
            raise WorkLoopError(422, "target_account_ids muss eine Liste sein.")
        target_account_ids = [
            str(item).strip() for item in raw_accounts if isinstance(item, str) and item.strip()
        ]

        raw_webhook = data.get("webhook_url")
        try:
            webhook_url = validate_webhook_url(raw_webhook) if raw_webhook else None
        except Exception as exc:
            raise WorkLoopError(422, str(getattr(exc, "detail", exc))) from exc

        return {
            "cooldown_enabled": cooldown_enabled,
            "cooldown_seconds": cooldown_seconds,
            "scheduled_start_at": scheduled_start_at,
            "max_parallel": max_parallel,
            "clip_length": clip_length,
            "caption_template": caption_template,
            "output_format": output_format,
            "processing_mode": processing_mode,
            "add_subtitles": add_subtitles,
            "source_watermark": source_watermark,
            "publish_mode": publish_mode,
            "schedule_interval_minutes": schedule_interval,
            "initial_delay_minutes": initial_delay,
            "max_clips_to_publish": max_clips,
            "target_account_ids": target_account_ids,
            "webhook_url": webhook_url,
        }

    async def create_batch(
        self,
        user_id: str,
        team_id: Optional[str],
        data: Dict[str, Any],
    ) -> Dict[str, Any]:
        raw_urls = data.get("urls") if "urls" in data else data.get("urls_text")
        deduplicate = bool(data.get("deduplicate", True))
        urls = parse_work_loop_urls(raw_urls, deduplicate=deduplicate)
        opts = self._normalize_options(data)
        start_immediately = bool(data.get("start_immediately", True))

        custom_name = str(data.get("name") or "").strip()
        if not custom_name:
            now_str = datetime.now(timezone.utc).strftime("%d.%m. %H:%M")
            custom_name = f"Workschleife ({len(urls)} Videos · {now_str})"

        now = datetime.now(timezone.utc)
        scheduled_start_at = opts.get("scheduled_start_at")
        if scheduled_start_at is not None and scheduled_start_at > now:
            initial_status = "scheduled"
        elif start_immediately:
            initial_status = "running"
        else:
            initial_status = "paused"
        batch = WorkLoopBatch(
            user_id=user_id,
            team_id=team_id,
            name=custom_name[:200],
            status=initial_status,
            total_items=len(urls),
            started_at=now if initial_status == "running" else None,
            **opts,
        )
        self.db.add(batch)
        await self.db.flush()

        items: List[WorkLoopItem] = []
        for idx, url in enumerate(urls):
            item = WorkLoopItem(
                batch_id=batch.id,
                position=idx,
                source_url=url,
                status="pending",
            )
            self.db.add(item)
            items.append(item)

        await self.db.commit()

        if initial_status == "running":
            await self.advance_batch(batch.id)

        await self.db.refresh(batch)
        fresh_items = await self._load_items(batch.id)
        return serialize_work_loop_batch(batch, fresh_items)

    async def list_batches(
        self,
        user_id: str,
        team_id: Optional[str],
        *,
        limit: int = 25,
    ) -> List[Dict[str, Any]]:
        # Opportunistically reconcile active batches so the UI is always up to date
        active_ids = (
            await self.db.execute(
                select(WorkLoopBatch.id)
                .where(
                    self._scope_clause(user_id, team_id),
                    WorkLoopBatch.status.in_(("scheduled", "running", "cooling_down")),
                )
                .limit(10)
            )
        ).scalars().all()
        for active_id in active_ids:
            try:
                await self.advance_batch(active_id)
            except Exception:  # noqa: BLE001
                logger.warning("Reconcile failed for work loop %s", active_id, exc_info=True)

        batches = (
            await self.db.execute(
                select(WorkLoopBatch)
                .where(self._scope_clause(user_id, team_id))
                .order_by(WorkLoopBatch.created_at.desc())
                .limit(max(1, min(limit, 100)))
            )
        ).scalars().all()

        result: List[Dict[str, Any]] = []
        for b in batches:
            items = await self._load_items(b.id)
            result.append(serialize_work_loop_batch(b, items))
        return result

    async def get_batch(
        self, batch_id: str, user_id: str, team_id: Optional[str]
    ) -> Dict[str, Any]:
        batch = await self._get_owned_batch(batch_id, user_id, team_id)
        if batch.status in {"scheduled", "running", "cooling_down"}:
            await self.advance_batch(batch.id)
            await self.db.refresh(batch)
        items = await self._load_items(batch.id)
        return serialize_work_loop_batch(batch, items)

    async def update_batch_settings(
        self,
        batch_id: str,
        user_id: str,
        team_id: Optional[str],
        data: Dict[str, Any],
    ) -> Dict[str, Any]:
        batch = await self._get_owned_batch(batch_id, user_id, team_id)
        merged = {
            "cooldown_enabled": data.get("cooldown_enabled", batch.cooldown_enabled),
            "cooldown_seconds": (
                data["cooldown_seconds"]
                if "cooldown_seconds" in data
                else (
                    int(round(float(data["cooldown_minutes"]) * 60))
                    if "cooldown_minutes" in data
                    else batch.cooldown_seconds
                )
            ),
            "scheduled_start_at": (
                data.get("scheduled_start_at")
                if "scheduled_start_at" in data or "start_at" in data
                else batch.scheduled_start_at
            ),
            "max_parallel": data.get("max_parallel", batch.max_parallel),
            "clip_length": data.get("clip_length", batch.clip_length),
            "caption_template": data.get("caption_template", batch.caption_template),
            "output_format": data.get("output_format", batch.output_format),
            "processing_mode": data.get("processing_mode", batch.processing_mode),
            "add_subtitles": data.get("add_subtitles", batch.add_subtitles),
            "source_watermark": data.get("source_watermark", batch.source_watermark),
            "publish_mode": data.get("publish_mode", batch.publish_mode),
            "schedule_interval_minutes": data.get(
                "schedule_interval_minutes", batch.schedule_interval_minutes
            ),
            "initial_delay_minutes": data.get(
                "initial_delay_minutes", batch.initial_delay_minutes
            ),
            "max_clips_to_publish": data.get(
                "max_clips_to_publish", batch.max_clips_to_publish
            ),
            "target_account_ids": data.get(
                "target_account_ids", batch.target_account_ids
            ),
            "webhook_url": data.get("webhook_url", batch.webhook_url),
        }
        opts = self._normalize_options(merged)
        for key, value in opts.items():
            setattr(batch, key, value)
        if "name" in data and str(data["name"] or "").strip():
            batch.name = str(data["name"]).strip()[:200]
        if not batch.cooldown_enabled and batch.status == "cooling_down":
            batch.next_item_not_before = None
            batch.status = "running"
        if "scheduled_start_at" in data or "start_at" in data:
            start_at = batch.scheduled_start_at
            now = datetime.now(timezone.utc)
            if start_at is not None and start_at.tzinfo is None:
                start_at = start_at.replace(tzinfo=timezone.utc)
            if start_at is not None and start_at > now:
                if batch.status in {"scheduled", "paused"}:
                    batch.status = "scheduled"
                    batch.started_at = None
                    batch.next_item_not_before = None
            elif batch.status == "scheduled":
                batch.status = "paused"
        await self.db.commit()
        if batch.status == "running":
            await self.advance_batch(batch.id)
            await self.db.refresh(batch)
        items = await self._load_items(batch.id)
        return serialize_work_loop_batch(batch, items)

    async def append_items(
        self,
        batch_id: str,
        user_id: str,
        team_id: Optional[str],
        data: Dict[str, Any],
    ) -> Dict[str, Any]:
        batch = await self._get_owned_batch(batch_id, user_id, team_id)
        if batch.status == "cancelled":
            raise WorkLoopError(422, "Abgebrochene Workschleifen können nicht erweitert werden.")

        raw_urls = data.get("urls") if "urls" in data else data.get("urls_text")
        new_urls = parse_work_loop_urls(raw_urls, deduplicate=bool(data.get("deduplicate", True)))
        existing_items = await self._load_items(batch.id)
        if len(existing_items) + len(new_urls) > MAX_ITEMS_PER_BATCH:
            raise WorkLoopError(
                422, f"Maximal {MAX_ITEMS_PER_BATCH} Videos pro Workschleife möglich."
            )

        max_pos = max((int(i.position or 0) for i in existing_items), default=-1)
        for offset, url in enumerate(new_urls, start=1):
            self.db.add(
                WorkLoopItem(
                    batch_id=batch.id,
                    position=max_pos + offset,
                    source_url=url,
                    status="pending",
                )
            )
        batch.total_items = len(existing_items) + len(new_urls)
        if batch.status in {"completed", "failed"}:
            batch.status = "running"
            batch.finished_at = None
        await self.db.commit()

        if batch.status in {"running", "cooling_down"}:
            await self.advance_batch(batch.id)
            await self.db.refresh(batch)
        items = await self._load_items(batch.id)
        return serialize_work_loop_batch(batch, items)

    async def pause_batch(
        self, batch_id: str, user_id: str, team_id: Optional[str]
    ) -> Dict[str, Any]:
        batch = await self._get_owned_batch(batch_id, user_id, team_id)
        if batch.status not in {"scheduled", "running", "cooling_down"}:
            raise WorkLoopError(422, f"Workschleife kann im Status '{batch.status}' nicht pausiert werden.")
        batch.status = "paused"
        batch.next_item_not_before = None
        await self.db.commit()
        items = await self._load_items(batch.id)
        return serialize_work_loop_batch(batch, items)

    async def resume_batch(
        self,
        batch_id: str,
        user_id: str,
        team_id: Optional[str],
        *,
        skip_cooldown: bool = False,
    ) -> Dict[str, Any]:
        batch = await self._get_owned_batch(batch_id, user_id, team_id)
        if batch.status not in {"scheduled", "paused", "cooling_down", "failed"}:
            if batch.status == "running" and skip_cooldown:
                batch.next_item_not_before = None
            else:
                raise WorkLoopError(
                    422, f"Workschleife ist bereits im Status '{batch.status}'."
                )
        # "Jetzt starten" for a scheduled batch, or a normal resume.
        batch.scheduled_start_at = None
        if batch.status == "failed":
            # Reset failed items without tasks back to pending on resume
            items = await self._load_items(batch.id)
            reset_any = False
            for item in items:
                if item.status == "failed":
                    item.status = "pending"
                    item.error_message = None
                    item.task_id = None
                    item.post_action_done = False
                    reset_any = True
            if reset_any:
                batch.failed_items = 0
                batch.finished_at = None
        batch.status = "running"
        batch.next_item_not_before = None
        if batch.started_at is None:
            batch.started_at = datetime.now(timezone.utc)
        await self.db.commit()
        await self.advance_batch(batch.id)
        await self.db.refresh(batch)
        items = await self._load_items(batch.id)
        return serialize_work_loop_batch(batch, items)

    async def cancel_batch(
        self, batch_id: str, user_id: str, team_id: Optional[str]
    ) -> Dict[str, Any]:
        batch = await self._get_owned_batch(batch_id, user_id, team_id)
        items = await self._load_items(batch.id)
        now = datetime.now(timezone.utc)
        for item in items:
            if item.status == "pending":
                item.status = "cancelled"
                item.finished_at = now
        batch.status = "cancelled"
        batch.next_item_not_before = None
        batch.finished_at = now
        await self.db.commit()
        return serialize_work_loop_batch(batch, items)

    async def delete_batch(
        self, batch_id: str, user_id: str, team_id: Optional[str]
    ) -> bool:
        batch = await self._get_owned_batch(batch_id, user_id, team_id)
        await self.db.delete(batch)
        await self.db.commit()
        return True

    # ------------------------------------------------------------------
    # Sequential execution engine + CPU cooldown state machine
    # ------------------------------------------------------------------
    async def on_task_finished(self, task_id: str) -> Optional[Dict[str, Any]]:
        """Called when a worker task completes or fails; advances its parent Workschleife."""
        item = (
            await self.db.execute(
                select(WorkLoopItem).where(WorkLoopItem.task_id == task_id).limit(1)
            )
        ).scalar_one_or_none()
        if item is None:
            return None
        return await self.advance_batch(item.batch_id)

    async def advance_due_batches(self, limit: int = 50) -> Dict[str, int]:
        """Cron pass: reconcile running batches and wake batches whose CPU cooldown elapsed."""
        rows = (
            await self.db.execute(
                select(WorkLoopBatch.id)
                .where(WorkLoopBatch.status.in_(("scheduled", "running", "cooling_down")))
                .order_by(WorkLoopBatch.created_at.asc())
                .limit(limit)
            )
        ).scalars().all()

        checked = 0
        started_next = 0
        for batch_id in rows:
            try:
                res = await self.advance_batch(batch_id)
                checked += 1
                if res and res.get("started_item_id"):
                    started_next += 1
            except Exception:  # noqa: BLE001
                logger.exception("Failed advancing work loop batch %s", batch_id)
        return {"checked": checked, "started_next": started_next}

    async def _claim_item_for_start(self, item_id: str) -> bool:
        """Atomically claim a pending item so concurrent advances cannot start it twice."""
        now = datetime.now(timezone.utc)
        result = await self.db.execute(
            text(
                "UPDATE work_loop_items "
                "SET status = 'starting', started_at = :now, updated_at = :now "
                "WHERE id = :id AND status = 'pending'"
            ),
            {"id": item_id, "now": now},
        )
        await self.db.commit()
        return result.rowcount == 1

    async def advance_batch(self, batch_id: str) -> Dict[str, Any]:
        """Advance a WorkLoopBatch, starting up to ``max_parallel`` videos at once."""
        stmt = select(WorkLoopBatch).where(WorkLoopBatch.id == batch_id)
        try:
            stmt = stmt.with_for_update()
        except Exception:  # pragma: no cover
            pass

        batch = (await self.db.execute(stmt)).scalar_one_or_none()
        if batch is None:
            return {"status": "missing"}

        items = await self._load_items(batch.id)
        now = datetime.now(timezone.utc)
        max_parallel = max(1, min(MAX_PARALLEL_ITEMS, int(batch.max_parallel or 1)))

        # A scheduled batch waits for its start time. The cron worker and the
        # list/get endpoints call this, so it starts without a separate timer.
        if batch.status == "scheduled":
            start_at = batch.scheduled_start_at
            if start_at is not None:
                if start_at.tzinfo is None:
                    start_at = start_at.replace(tzinfo=timezone.utc)
                if now < start_at:
                    await self.db.commit()
                    return {
                        "status": "scheduled",
                        "next_item_not_before": _iso(start_at),
                    }
            batch.status = "running"
            batch.started_at = batch.started_at or now

        just_finished_an_item = False
        active_count = 0

        # A worker can die between claiming an item and creating its task.
        # Release such stale claims so they cannot block the rest of the loop.
        stale_before = now - timedelta(minutes=10)
        for item in items:
            if item.status != "starting":
                continue
            claimed_at = item.started_at or item.updated_at
            if claimed_at is not None:
                if claimed_at.tzinfo is None:
                    claimed_at = claimed_at.replace(tzinfo=timezone.utc)
                if claimed_at < stale_before:
                    item.status = "failed"
                    item.error_message = "Start wurde unterbrochen."
                    item.finished_at = now
                    batch.last_error = item.error_message
                    just_finished_an_item = True

        # 1) Reconcile every 'processing' item against its underlying Task.
        processing_items = [i for i in items if i.status == "processing"]
        for item in processing_items:
            if not item.task_id:
                item.status = "failed"
                item.error_message = "Task-Referenz verloren."
                item.finished_at = now
                just_finished_an_item = True
                continue

            task = await TaskRepository.get_task_by_id(self.db, item.task_id)
            t_status = str((task or {}).get("status") or "").lower()
            if task and t_status in {"queued", "processing"}:
                if task.get("source_title") and not item.title:
                    item.title = str(task["source_title"])[:500]
                active_count += 1
                continue

            if task and t_status == "completed":
                if task.get("source_title") and not item.title:
                    item.title = str(task["source_title"])[:500]
                if not item.post_action_done:
                    clips_count, posts_count, post_err = await self._run_item_post_actions(
                        batch, item
                    )
                    item.clips_created = clips_count
                    item.posts_created = posts_count
                    item.post_action_done = True
                    if post_err:
                        batch.last_error = _trim_err(post_err)
                item.status = "completed"
                item.finished_at = now
                just_finished_an_item = True
            else:
                err_msg = (
                    (task or {}).get("progress_message")
                    or (task or {}).get("error_message")
                    or f"Video-Verarbeitung beendet mit Status '{t_status or 'unbekannt'}'."
                )
                item.status = "failed"
                item.error_message = _trim_err(err_msg)
                item.finished_at = now
                batch.last_error = item.error_message
                just_finished_an_item = True

        self._recompute_counters(batch, items)

        if batch.status in {"paused", "cancelled"}:
            await self.db.commit()
            return {"status": batch.status}

        starting_count = sum(1 for i in items if i.status == "starting")
        pending_items = [i for i in items if i.status == "pending"]
        if not pending_items:
            if active_count or starting_count:
                await self.db.commit()
                return {"status": batch.status, "active": True}
            batch.next_item_not_before = None
            batch.finished_at = batch.finished_at or now
            batch.status = (
                "failed"
                if batch.completed_items == 0 and batch.failed_items > 0
                else "completed"
            )
            await self.db.commit()
            return {"status": batch.status}

        # All parallel slots are busy.
        if active_count + starting_count >= max_parallel:
            await self.db.commit()
            return {"status": batch.status, "active": True}

        # 2) An already running cooldown is never extended by another item
        # finishing; the next start happens when the original wake time is due.
        not_before = batch.next_item_not_before
        if not_before is not None:
            if not_before.tzinfo is None:
                not_before = not_before.replace(tzinfo=timezone.utc)
            if now < not_before:
                batch.status = "cooling_down"
                await self.db.commit()
                return {"status": "cooling_down", "next_item_not_before": _iso(not_before)}

        # 3) A finished video starts the configured CPU cooldown before a free
        # slot is filled again. Cancelled/failed videos follow the same path so
        # the loop never stalls on a stopped generation.
        if (
            just_finished_an_item
            and batch.cooldown_enabled
            and int(batch.cooldown_seconds or 0) > 0
        ):
            wake_at = now + timedelta(seconds=int(batch.cooldown_seconds))
            batch.status = "cooling_down"
            batch.next_item_not_before = wake_at
            await self.db.commit()
            await self._schedule_wake_job(batch.id, int(batch.cooldown_seconds))
            logger.info(
                "Work loop %s entering CPU cooldown for %ss before next video",
                batch.id,
                batch.cooldown_seconds,
            )
            return {"status": "cooling_down", "next_item_not_before": _iso(wake_at)}

        # 4) Fill every free parallel slot, skipping items that fail preflight.
        batch.next_item_not_before = None
        batch.status = "running"
        batch.started_at = batch.started_at or now

        started_item_id: Optional[str] = None
        started_count = 0
        for next_item in pending_items:
            if active_count + starting_count + started_count >= max_parallel:
                break
            next_item_id = str(next_item.id)
            # Claim before any network/preflight work. A concurrent cron or
            # worker callback may also be advancing this batch.
            if not await self._claim_item_for_start(next_item_id):
                continue
            claimed_item = await self.db.get(WorkLoopItem, next_item_id)
            if claimed_item is None:
                continue
            ok = await self._start_single_item(batch, claimed_item)
            if not ok:
                batch = await self.db.get(WorkLoopBatch, batch_id)
                items = await self._load_items(batch_id)
                if batch is None:
                    return {"status": "not_found"}
            self._recompute_counters(batch, items)
            if ok:
                await self.db.commit()
                started_count += 1
                started_item_id = next_item_id
            if batch.status == "paused":
                break

        # Check if all items exhausted on immediate preflight errors
        if started_item_id is None and not any(
            i.status in {"pending", "starting", "processing"} for i in items
        ):
            batch.finished_at = datetime.now(timezone.utc)
            batch.status = (
                "failed"
                if batch.completed_items == 0 and batch.failed_items > 0
                else "completed"
            )

        await self.db.commit()
        return {"status": batch.status, "started_item_id": started_item_id}

    @staticmethod
    def _recompute_counters(batch: WorkLoopBatch, items: List[WorkLoopItem]) -> None:
        batch.total_items = len(items)
        batch.completed_items = sum(1 for i in items if i.status == "completed")
        batch.failed_items = sum(1 for i in items if i.status == "failed")
        batch.total_clips_created = sum(int(i.clips_created or 0) for i in items)
        batch.total_posts_created = sum(int(i.posts_created or 0) for i in items)

    async def _schedule_wake_job(self, batch_id: str, delay_seconds: int) -> None:
        try:
            job_id = f"workloop:{batch_id}:{int(datetime.now(timezone.utc).timestamp()) + delay_seconds}"
            await self.queue_adapter.enqueue_job(
                ADVANCE_WORK_LOOP_JOB,
                batch_id,
                _job_id=job_id,
                _defer_by=timedelta(seconds=max(1, delay_seconds)),
            )
        except DuplicateJobError:
            pass
        except Exception:  # noqa: BLE001 - cron_worker is our automatic fallback
            logger.debug("Could not schedule immediate wake job for work loop %s", batch_id)

    async def _start_single_item(
        self, batch: WorkLoopBatch, item: WorkLoopItem
    ) -> bool:
        now = datetime.now(timezone.utc)
        batch_id_str = str(batch.id)
        item_id_str = str(item.id)
        item_pos = int(item.position or 0)
        url = item.source_url
        task_service = TaskService(self.db)
        try:
            source_type = task_service.video_service.determine_source_type(url)
            title: Optional[str] = item.title
            source_channel: Optional[str] = None
            duration_seconds = 60

            if source_type == "youtube":
                url = canonical_youtube_url(url) or url
                item.source_url = url
                info = await asyncio.wait_for(
                    async_get_youtube_video_info(url),
                    timeout=self.config.youtube_preflight_timeout_seconds,
                )
                if isinstance(info, dict):
                    title = title or (str(info.get("title") or "").strip() or None)
                    uploader = str(info.get("uploader") or "").strip()
                    if uploader:
                        source_channel = uploader
                    raw_dur = info.get("duration")
                    if raw_dur:
                        duration_seconds = max(1, math.ceil(float(raw_dur)))
                else:
                    duration_seconds = await task_service.video_service.measure_source_duration(
                        url, batch.user_id
                    )
            else:
                duration_seconds = await task_service.video_service.measure_source_duration(
                    url, batch.user_id
                )

            try:
                await BillingService(self.db).assert_can_create_task(
                    batch.user_id,
                    math.ceil(duration_seconds),
                    team_id=batch.team_id,
                )
            except BillingLimitExceeded as exc:
                reason = _trim_err(
                    exc.summary.get("reason")
                    or "Minuten-Kontingent erreicht — Workschleife pausiert."
                )
                batch.last_error = reason
                batch.status = "paused"
                return False

            source_key = await source_key_for_url(self.db, batch.user_id, url)
            processing_mode = batch.processing_mode or self.config.default_processing_mode or "fast"
            max_parallel = max(1, min(MAX_PARALLEL_ITEMS, int(batch.max_parallel or 1)))
            task_id = await task_service.create_task_with_source(
                user_id=batch.user_id,
                url=url,
                title=title,
                source_duration_seconds=math.ceil(duration_seconds),
                processing_mode=processing_mode,
                team_id=batch.team_id,
            )

            processing_job_id = f"{task_id}:{secrets.token_hex(16)}"
            meta: Dict[str, Any] = {
                "processing_job_id": processing_job_id,
                "clip_length": batch.clip_length or "auto",
                "caption_template": batch.caption_template or "default",
                "enqueued_at": now.isoformat(),
                "url": url,
                "source_type": source_type,
                "output_format": batch.output_format or "vertical",
                "add_subtitles": bool(batch.add_subtitles),
                "source_watermark": bool(batch.source_watermark),
                # A parallel cloud batch must not force the account back to one
                # render. Sequential batches keep the old protective flag.
                "auto_sequential_queue": max_parallel <= 1,
                "work_loop_parallelism": max_parallel,
                "work_loop_batch_id": batch.id,
                "work_loop_item_id": item.id,
                **({"source_channel": source_channel} if source_channel else {}),
                **({"source_key": source_key} if source_key else {}),
            }
            await TaskRepository.save_source_metadata(self.db, task_id, meta)

            await self.queue_adapter.enqueue_processing_job(
                "process_video_task",
                processing_mode,
                task_id,
                url,
                source_type,
                batch.user_id,
                None,
                None,
                None,
                batch.caption_template or "default",
                processing_mode,
                batch.output_format or "vertical",
                bool(batch.add_subtitles),
                None,
                batch.clip_length or "auto",
                _job_id=processing_job_id,
            )

            item.title = (title or url)[:500]
            item.task_id = task_id
            item.status = "processing"
            item.started_at = now
            item.error_message = None
            batch.last_error = None
            logger.info(
                "Work loop %s started item %s (#%s) -> task %s",
                batch_id_str,
                item_id_str,
                item_pos + 1,
                task_id,
            )
            return True
        except Exception as exc:  # noqa: BLE001
            err_text = _trim_err(str(exc))
            logger.warning(
                "Work loop %s failed starting item %s (%s): %s",
                batch_id_str,
                item_id_str,
                url,
                exc,
            )
            try:
                await self.db.rollback()
            except Exception:  # noqa: BLE001
                pass
            fresh_item = await self.db.get(WorkLoopItem, item_id_str)
            fresh_batch = await self.db.get(WorkLoopBatch, batch_id_str)
            if fresh_item is not None:
                fresh_item.status = "failed"
                fresh_item.error_message = err_text
                fresh_item.finished_at = now
            if fresh_batch is not None:
                fresh_batch.last_error = err_text
            await self.db.commit()
            return False

    async def _run_item_post_actions(
        self, batch: WorkLoopBatch, item: WorkLoopItem
    ) -> tuple[int, int, Optional[str]]:
        """Auto-publish/schedule top clips & fire optional webhook after an item completes."""
        if not item.task_id:
            return 0, 0, None

        all_clips = await ClipRepository.get_clips_by_task(self.db, item.task_id)
        if not all_clips:
            return 0, 0, None

        max_clips = int(
            batch.max_clips_to_publish if batch.max_clips_to_publish is not None else 3
        )
        sorted_clips = sorted(
            all_clips,
            key=lambda c: (
                -(float(c.get("virality_score") or c.get("viral_score") or 0.0)),
                int(c.get("clip_order") if c.get("clip_order") is not None else 999999),
            ),
        )
        selected_clips = sorted_clips[:max_clips] if max_clips > 0 else sorted_clips
        selected_clip_ids = [c["id"] for c in selected_clips]

        posts_created = 0
        error_note: Optional[str] = None
        publish_mode = str(batch.publish_mode or "off").strip().lower()

        if publish_mode in {"scheduled", "immediate"} and selected_clip_ids:
            try:
                from .social_service import SocialService

                social = SocialService(self.db, self.config, queue_adapter=self.queue_adapter)
                target_accounts = (
                    [str(x) for x in batch.target_account_ids if isinstance(x, str) and x.strip()]
                    if isinstance(batch.target_account_ids, list)
                    else []
                )
                pub_res = await social.auto_publish_clips(
                    batch.user_id,
                    task_id=item.task_id,
                    clip_ids=selected_clip_ids,
                    social_account_ids=target_accounts or None,
                    mode="staggered" if publish_mode == "scheduled" else "now",
                    interval_minutes=int(batch.schedule_interval_minutes or 120),
                    initial_delay_minutes=(
                        int(batch.initial_delay_minutes or 0)
                        if publish_mode == "scheduled"
                        else 0
                    ),
                    team_id=batch.team_id,
                )
                posts_created = int(pub_res.get("total_posts") or 0)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Work loop %s auto-publish failed for task %s: %s",
                    batch.id,
                    item.task_id,
                    exc,
                )
                error_note = f"Auto-Post Hinweis: {exc}"

        if isinstance(batch.webhook_url, str) and batch.webhook_url.strip():
            try:
                from ..social.public_media import build_public_clip_url
                from .social_caption_service import fallback_social_post_metadata

                base_url = (self.config.app_base_url or "").rstrip("/")
                task_url = f"{base_url}/tasks/{item.task_id}" if base_url else None
                webhook_clips = []
                for clip in selected_clips:
                    draft = fallback_social_post_metadata(clip)
                    webhook_clips.append(
                        {
                            "clip_id": clip["id"],
                            "title": draft.get("title") or clip.get("hook_title"),
                            "caption": draft.get("caption"),
                            "hashtags": draft.get("hashtags") or [],
                            "duration": clip.get("duration"),
                            "public_video_url": build_public_clip_url(clip["id"], self.config),
                            "task_url": task_url,
                        }
                    )
                payload = {
                    "event": "supoclip.work_loop.item_completed",
                    "batch_id": batch.id,
                    "batch_name": batch.name,
                    "item_id": item.id,
                    "item_position": item.position,
                    "task_id": item.task_id,
                    "task_url": task_url,
                    "source_url": item.source_url,
                    "video_title": item.title,
                    "publish_mode": publish_mode,
                    "clips": webhook_clips,
                }
                await run_in_thread(_post_webhook_sync, batch.webhook_url.strip(), payload)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Work loop %s webhook delivery failed for task %s: %s",
                    batch.id,
                    item.task_id,
                    exc,
                )

        return len(all_clips), posts_created, error_note
