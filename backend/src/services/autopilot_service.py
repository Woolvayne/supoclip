"""The hourly autopilot: popular videos in, one rendered clip per full hour out.

What it does, in order:

1. **Discover** — for the next source in the rotation (a preferred channel's
   *Popular* tab, or YouTube's trending feed for a preferred language) fetch the
   most popular videos. No API key, no OAuth, no quota.
2. **Clip** — queue the best not-yet-used video as a normal SupoClip task, so the
   usual pipeline (transcript, hook finder, captions, render) does the work.
3. **Buffer** — rendered clips wait in a pool, so the next full hour never has
   to wait for a render to finish.
4. **Publish** — at every full hour (24/7 while enabled) exactly one clip goes to
   the connected accounts, and the *next* hour uses the *next* source, which is
   what "abwechselnd" means here.

The hour is guarded by ``AutopilotSetting.last_published_slot``: a restart, a slow
worker or two cron ticks in the same minute can never post twice for one hour.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..caption_templates import CAPTION_TEMPLATES, FX_CAPTION_TEMPLATES_DICT
from ..clip_duration import CLIP_DURATIONS
from ..config import Config, get_config
from ..models import AutopilotPick, AutopilotSetting
from ..popular_discovery import (
    LANGUAGE_LABELS,
    LANGUAGE_REGIONS,
    PopularDiscoveryError,
    PopularVideo,
    discover,
    normalize_language,
)
from ..repositories.clip_repository import ClipRepository
from ..repositories.task_repository import TaskRepository
from ..source_identity import source_key_for_url
from ..utils.async_helpers import run_in_thread
from ..workers.job_queue import JobQueue
from .billing_service import BillingLimitExceeded, BillingService
from .task_service import TaskService

logger = logging.getLogger(__name__)

# Same set the auto-clip workflows accept (kept local to avoid importing it).
ALL_CAPTION_TEMPLATES = set(CAPTION_TEMPLATES) | set(FX_CAPTION_TEMPLATES_DICT)

VALID_SOURCE_TYPES = {"channel", "language"}
MAX_SOURCES = 12
DEFAULT_TIMEZONE = "Europe/Berlin"
# Minutes inside the hour at which autopilot posts. One post per hour = :00.
HOUR_OFFSETS: Dict[int, Tuple[int, ...]] = {1: (0,), 2: (0, 30), 3: (0, 20, 40)}
# A busy worker may notice the full hour a little late. Posting is still "at the
# full hour" as long as it happens this soon after it; afterwards the hour is
# skipped instead of posting an hour late.
PUBLISH_WINDOW_MINUTES = 10
REFILL_MIN_INTERVAL_SECONDS = 240
ERROR_MAX_CHARS = 400


class AutopilotError(Exception):
    """A request the API should reject with a readable message."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


# ---------------------------------------------------------------------------
# Pure helpers (no database, unit-tested directly)
# ---------------------------------------------------------------------------


def _trim(message: Any) -> str:
    text = str(message or "").strip()
    return text[:ERROR_MAX_CHARS]


def normalize_sources(raw: Any) -> List[Dict[str, str]]:
    """Validate the source list: ``channel`` handles/URLs and ``language`` codes."""
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise AutopilotError(422, "sources must be a list.")
    sources: List[Dict[str, str]] = []
    seen: set = set()
    for item in raw:
        if not isinstance(item, dict):
            raise AutopilotError(422, "Each source needs a type and a value.")
        kind = str(item.get("type") or "").strip().lower()
        if kind not in VALID_SOURCE_TYPES:
            raise AutopilotError(422, "A source is either a channel or a language.")
        value = str(item.get("value") or "").strip()
        if kind == "language":
            value = normalize_language(value)
            if value not in LANGUAGE_REGIONS:
                raise AutopilotError(422, f"Unsupported language: {value or 'empty'}.")
        if not value:
            raise AutopilotError(422, "A source needs a channel or a language.")
        if kind == "channel" and len(value) > 300:
            raise AutopilotError(422, "That channel name is too long.")
        key = (kind, value.lower())
        if key in seen:
            continue
        seen.add(key)
        label = str(item.get("label") or "").strip()
        if not label:
            label = LANGUAGE_LABELS.get(value, value) if kind == "language" else value
        sources.append({"type": kind, "value": value, "label": label[:120]})
    if len(sources) > MAX_SOURCES:
        raise AutopilotError(422, f"At most {MAX_SOURCES} sources.")
    return sources


def source_label(source: Dict[str, Any]) -> str:
    label = str(source.get("label") or "").strip()
    if label:
        return label
    kind = str(source.get("type") or "").strip().lower()
    value = str(source.get("value") or "").strip()
    if kind == "language":
        return LANGUAGE_LABELS.get(normalize_language(value), value)
    return value


def next_source(sources: List[Dict[str, Any]], rotation_index: int) -> Optional[Dict[str, Any]]:
    """Round-robin pick: source 1, source 2, … then source 1 again."""
    if not sources:
        return None
    index = rotation_index % len(sources)
    source = sources[index]
    return source if isinstance(source, dict) else None


def hour_offsets(posts_per_hour: int) -> Tuple[int, ...]:
    """Minute offsets inside the hour; anything unknown means "the full hour"."""
    try:
        value = int(posts_per_hour or 1)
    except (TypeError, ValueError):
        value = 1
    return HOUR_OFFSETS.get(value, HOUR_OFFSETS[1])


def _zone(name: Optional[str]) -> ZoneInfo:
    try:
        return ZoneInfo(str(name or DEFAULT_TIMEZONE))
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(DEFAULT_TIMEZONE)


def active_slot(
    now: Optional[datetime],
    *,
    timezone_name: Optional[str] = None,
    posts_per_hour: int = 1,
) -> Dict[str, Any]:
    """The most recent clock slot and the next one, in the workspace timezone.

    ``slot_key`` is stable per hour (``2026-11-22T14:00``), so the publisher can
    tell "already posted for 14:00" from "14:00 still waiting".
    """
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    zone = _zone(timezone_name)
    local = current.astimezone(zone)
    offsets = hour_offsets(posts_per_hour)

    # "Every full hour" means the slot of *this* hour and of the next one, so the
    # candidates have to span the previous and the following hour as well.
    base = local.replace(minute=0, second=0, microsecond=0)
    candidates: List[datetime] = []
    for hours_ahead in (-1, 0, 1):
        hour_start = base + timedelta(hours=hours_ahead)
        candidates.extend(hour_start + timedelta(minutes=offset) for offset in offsets)

    previous = max(moment for moment in candidates if moment <= local)
    upcoming = min(moment for moment in candidates if moment > local)

    return {
        "slot_key": previous.strftime("%Y-%m-%dT%H:%M"),
        "slot_at": previous.astimezone(timezone.utc),
        "minutes_since_slot": (local - previous).total_seconds() / 60.0,
        "next_slot_key": upcoming.strftime("%Y-%m-%dT%H:%M"),
        "next_slot_at": upcoming.astimezone(timezone.utc),
        "timezone": str(getattr(zone, "key", DEFAULT_TIMEZONE)),
    }


def should_publish_now(
    now: Optional[datetime],
    *,
    timezone_name: Optional[str] = None,
    posts_per_hour: int = 1,
    last_published_slot: Optional[str] = None,
    window_minutes: int = PUBLISH_WINDOW_MINUTES,
) -> Tuple[bool, str]:
    """``(due, slot_key)`` — due only inside the window after an unposted slot."""
    slot = active_slot(now, timezone_name=timezone_name, posts_per_hour=posts_per_hour)
    slot_key = str(slot["slot_key"])
    if last_published_slot == slot_key:
        return False, slot_key
    if slot["minutes_since_slot"] > window_minutes:
        return False, slot_key
    return True, slot_key


def choose_next_video(
    candidates: List[PopularVideo],
    used_video_ids: set,
    *,
    min_seconds: int = 0,
    max_seconds: int = 0,
) -> Optional[PopularVideo]:
    """The most popular candidate that was not used yet, in page order."""
    for video in candidates:
        if video.video_id in used_video_ids:
            continue
        duration = video.duration_seconds or 0
        if min_seconds and duration and duration < min_seconds:
            continue
        if max_seconds and duration and duration > max_seconds:
            continue
        return video
    return None


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if isinstance(value, datetime) else None


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class AutopilotService:
    def __init__(
        self,
        db: AsyncSession,
        config: Optional[Config] = None,
        queue_adapter=None,
    ):
        self.db = db
        self.config = config or get_config()
        self.queue_adapter = queue_adapter or JobQueue

    # -- workspace ---------------------------------------------------------

    @staticmethod
    def _workspace_filter(user_id: str, team_id: Optional[str]):
        if team_id:
            return AutopilotSetting.team_id == team_id
        return (AutopilotSetting.user_id == user_id) & (AutopilotSetting.team_id.is_(None))

    @staticmethod
    def _pick_filter(user_id: str, team_id: Optional[str]):
        if team_id:
            return AutopilotPick.team_id == team_id
        return (AutopilotPick.user_id == user_id) & (AutopilotPick.team_id.is_(None))

    async def _get_settings(self, user_id: str, team_id: Optional[str]) -> Optional[AutopilotSetting]:
        return (
            await self.db.execute(
                select(AutopilotSetting).where(self._workspace_filter(user_id, team_id))
            )
        ).scalars().first()

    async def _get_or_create(self, user_id: str, team_id: Optional[str]) -> AutopilotSetting:
        row = await self._get_settings(user_id, team_id)
        if row is not None:
            return row
        row = AutopilotSetting(
            user_id=user_id,
            team_id=team_id,
            enabled=False,
            sources=[],
            posts_per_hour=1,
            buffer_target=2,
            clips_per_video=1,
            min_source_seconds=480,
            max_source_seconds=10800,
            clip_length="auto",
            caption_template="default",
            add_subtitles=True,
            source_watermark=True,
            target_account_ids=[],
            timezone=DEFAULT_TIMEZONE,
            rotation_index=0,
            published_count=0,
            skipped_count=0,
        )
        self.db.add(row)
        await self.db.commit()
        await self.db.refresh(row)
        return row

    # -- API: settings -----------------------------------------------------

    async def update_settings(
        self, user_id: str, team_id: Optional[str], data: Dict[str, Any]
    ) -> Dict[str, Any]:
        row = await self._get_or_create(user_id, team_id)
        if "enabled" in data:
            row.enabled = bool(data.get("enabled"))
            if row.enabled:
                # A fresh start must not think this hour was already posted.
                row.last_error = None
        if "sources" in data:
            row.sources = normalize_sources(data.get("sources"))
        if "posts_per_hour" in data:
            try:
                row.posts_per_hour = max(1, min(3, int(data.get("posts_per_hour"))))
            except (TypeError, ValueError) as exc:
                raise AutopilotError(422, "posts_per_hour must be 1, 2 or 3.") from exc
        if "buffer_target" in data:
            try:
                row.buffer_target = max(1, min(6, int(data.get("buffer_target"))))
            except (TypeError, ValueError) as exc:
                raise AutopilotError(422, "buffer_target must be a number.") from exc
        if "clips_per_video" in data:
            try:
                row.clips_per_video = max(1, min(10, int(data.get("clips_per_video"))))
            except (TypeError, ValueError) as exc:
                raise AutopilotError(422, "clips_per_video must be a number.") from exc
        if "min_source_seconds" in data:
            try:
                row.min_source_seconds = max(0, min(7200, int(data.get("min_source_seconds"))))
            except (TypeError, ValueError) as exc:
                raise AutopilotError(422, "min_source_seconds must be a number.") from exc
        if "max_source_seconds" in data:
            try:
                row.max_source_seconds = max(
                    row.min_source_seconds or 0, min(86400, int(data.get("max_source_seconds")))
                )
            except (TypeError, ValueError) as exc:
                raise AutopilotError(422, "max_source_seconds must be a number.") from exc
        if "clip_length" in data:
            value = str(data.get("clip_length") or "auto").strip()
            row.clip_length = value if value in CLIP_DURATIONS else "auto"
        if "caption_template" in data:
            value = str(data.get("caption_template") or "default").strip()
            row.caption_template = value if value in ALL_CAPTION_TEMPLATES else "default"
        if "add_subtitles" in data:
            row.add_subtitles = bool(data.get("add_subtitles"))
        if "source_watermark" in data:
            row.source_watermark = bool(data.get("source_watermark"))
        if "target_account_ids" in data:
            raw = data.get("target_account_ids") or []
            if not isinstance(raw, (list, tuple)):
                raise AutopilotError(422, "target_account_ids must be a list.")
            row.target_account_ids = [str(v) for v in raw if str(v).strip()][:20]
        if "timezone" in data:
            name = str(data.get("timezone") or DEFAULT_TIMEZONE).strip()
            _zone(name)  # never store a name we cannot compute slots with
            row.timezone = name

        if row.enabled and not (row.sources or []):
            raise AutopilotError(
                422, "Add at least one channel or language before starting the autopilot."
            )
        await self.db.commit()
        await self.db.refresh(row)
        return await self.status(user_id, team_id)

    async def status(self, user_id: str, team_id: Optional[str]) -> Dict[str, Any]:
        row = await self._get_settings(user_id, team_id)
        picks = await self._recent_picks(user_id, team_id, limit=20)
        counts = {
            "queued": await self._count_by_status(user_id, team_id, "queued"),
            "ready": await self._count_by_status(user_id, team_id, "ready"),
            "failed": await self._count_by_status(user_id, team_id, "failed"),
        }
        published_total = int(getattr(row, "published_count", 0) or 0) if row else 0

        sources = list(getattr(row, "sources", None) or []) if row else []
        slot = active_slot(
            datetime.now(timezone.utc),
            timezone_name=getattr(row, "timezone", DEFAULT_TIMEZONE) if row else DEFAULT_TIMEZONE,
            posts_per_hour=getattr(row, "posts_per_hour", 1) if row else 1,
        )
        next_source_row = next_source(sources, int(getattr(row, "rotation_index", 0) or 0))
        return {
            "enabled": bool(getattr(row, "enabled", False)),
            "sources": [
                {**source, "label": source_label(source)}
                for source in sources
                if isinstance(source, dict)
            ],
            "next_source": (
                {"type": next_source_row.get("type"), "value": next_source_row.get("value"),
                 "label": source_label(next_source_row)}
                if next_source_row
                else None
            ),
            "posts_per_hour": int(getattr(row, "posts_per_hour", 1) or 1) if row else 1,
            "buffer_target": int(getattr(row, "buffer_target", 2) or 2) if row else 2,
            "clips_per_video": int(getattr(row, "clips_per_video", 1) or 1) if row else 1,
            "min_source_seconds": int(getattr(row, "min_source_seconds", 480) or 0) if row else 480,
            "max_source_seconds": int(getattr(row, "max_source_seconds", 10800) or 0) if row else 10800,
            "clip_length": str(getattr(row, "clip_length", "auto") or "auto") if row else "auto",
            "caption_template": str(getattr(row, "caption_template", "default") or "default") if row else "default",
            "add_subtitles": bool(getattr(row, "add_subtitles", True)),
            "source_watermark": bool(getattr(row, "source_watermark", True)),
            "target_account_ids": list(getattr(row, "target_account_ids", None) or []) if row else [],
            "timezone": str(getattr(row, "timezone", DEFAULT_TIMEZONE) or DEFAULT_TIMEZONE) if row else DEFAULT_TIMEZONE,
            "published_count": published_total,
            "skipped_count": int(getattr(row, "skipped_count", 0) or 0) if row else 0,
            "last_error": getattr(row, "last_error", None) if row else None,
            "last_published_at": _iso(getattr(row, "last_published_at", None)) if row else None,
            "last_published_slot": getattr(row, "last_published_slot", None) if row else None,
            "last_refill_at": _iso(getattr(row, "last_refill_at", None)) if row else None,
            "last_tick_at": _iso(getattr(row, "last_tick_at", None)) if row else None,
            "current_slot": {
                "slot_key": slot["slot_key"],
                "slot_at": slot["slot_at"].isoformat(),
                "next_slot_key": slot["next_slot_key"],
                "next_slot_at": slot["next_slot_at"].isoformat(),
                "already_posted": bool(row) and getattr(row, "last_published_slot", None) == slot["slot_key"],
            },
            "pool": {
                "ready": counts["ready"],
                "queued": counts["queued"],
                "failed": counts["failed"],
                "hours_covered": counts["ready"] // max(1, int(getattr(row, "posts_per_hour", 1) or 1)),
            },
            "recent": picks,
            "languages": [
                {"value": code, "label": LANGUAGE_LABELS.get(code, code)}
                for code in sorted(LANGUAGE_REGIONS)
            ],
        }

    async def _recent_picks(
        self, user_id: str, team_id: Optional[str], limit: int = 20
    ) -> List[Dict[str, Any]]:
        rows = (
            await self.db.execute(
                select(AutopilotPick)
                .where(self._pick_filter(user_id, team_id))
                .order_by(AutopilotPick.created_at.desc())
                .limit(limit)
            )
        ).scalars().all()
        return [self._public_pick(row) for row in rows]

    @staticmethod
    def _public_pick(row: Any) -> Dict[str, Any]:
        return {
            "id": row.id,
            "source_type": row.source_type,
            "source_value": row.source_value,
            "source_label": row.source_label,
            "video_id": row.video_id,
            "title": row.title,
            "channel_title": row.channel_title,
            "view_count": int(row.view_count) if row.view_count is not None else None,
            "duration_seconds": row.duration_seconds,
            "thumbnail_url": row.thumbnail_url,
            "watch_url": f"https://www.youtube.com/watch?v={row.video_id}",
            "task_id": row.task_id,
            "status": row.status,
            "clip_ids": list(row.clip_ids or []),
            "published_clip_id": row.published_clip_id,
            "published_clip_ids": list(row.published_clip_ids or []),
            "published_slot": row.published_slot,
            "published_at": _iso(row.published_at),
            "error": row.error,
            "created_at": _iso(row.created_at),
        }

    # -- discovery ---------------------------------------------------------

    async def preview_source(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """What the autopilot would pick right now from one source (UI preview)."""
        try:
            sources = normalize_sources([data])
        except AutopilotError:
            raise
        source = sources[0]
        try:
            videos = await run_in_thread(
                discover,
                source,
                limit=8,
                min_seconds=int(data.get("min_source_seconds") or 0),
            )
        except PopularDiscoveryError as exc:
            raise AutopilotError(502, str(exc)) from exc
        return {
            "source": {**source, "label": source_label(source)},
            "videos": [video.as_dict() for video in videos],
        }

    # -- the pipeline ------------------------------------------------------

    async def refill(
        self, user_id: str, team_id: Optional[str], *, force: bool = False
    ) -> Dict[str, Any]:
        """Keep ``buffer_target`` rendered clips waiting for the next hours."""
        row = await self._get_or_create(user_id, team_id)
        summary: Dict[str, Any] = {"queued": 0, "skipped": 0, "failed": 0, "reason": None}
        if not row.enabled and not force:
            summary["reason"] = "disabled"
            return summary
        sources = [source for source in (row.sources or []) if isinstance(source, dict)]
        if not sources:
            summary["reason"] = "no_sources"
            return summary

        ready = await self._count_by_status(user_id, team_id, "ready")
        queued = await self._count_by_status(user_id, team_id, "queued")
        needed = max(0, int(row.buffer_target or 2) - (ready + queued))
        if needed <= 0:
            summary["reason"] = "pool_full"
            return summary

        now = datetime.now(timezone.utc)
        last_refill = getattr(row, "last_refill_at", None)
        if (
            not force
            and isinstance(last_refill, datetime)
            and (now - last_refill).total_seconds() < REFILL_MIN_INTERVAL_SECONDS
        ):
            summary["reason"] = "cooldown"
            return summary

        for _ in range(needed):
            source = next_source(sources, int(row.rotation_index or 0))
            if source is None:
                break
            try:
                videos = await run_in_thread(
                    discover,
                    source,
                    limit=30,
                    min_seconds=int(row.min_source_seconds or 0),
                )
            except PopularDiscoveryError as exc:
                row.last_error = _trim(f"{source_label(source)}: {exc}")
                row.rotation_index = int(row.rotation_index or 0) + 1
                summary["skipped"] += 1
                await self.db.commit()
                continue

            used = await self._used_video_ids(user_id, team_id)
            video = choose_next_video(
                videos,
                used,
                min_seconds=int(row.min_source_seconds or 0),
                max_seconds=int(row.max_source_seconds or 0),
            )
            row.rotation_index = int(row.rotation_index or 0) + 1
            if video is None:
                row.skipped_count = int(row.skipped_count or 0) + 1
                summary["skipped"] += 1
                await self.db.commit()
                continue

            outcome = await self._queue_video(row, source, video)
            summary[outcome if outcome in {"queued", "skipped"} else "failed"] = (
                summary.get(outcome, 0) + 1
            )
            await self.db.commit()
            if outcome != "queued":
                continue

        row.last_refill_at = now
        await self.db.commit()
        return summary

    async def _used_video_ids(self, user_id: str, team_id: Optional[str]) -> set:
        rows = (
            await self.db.execute(
                select(AutopilotPick.video_id).where(self._pick_filter(user_id, team_id))
            )
        ).scalars().all()
        return {str(value) for value in rows if value}

    async def _count_by_status(
        self, user_id: str, team_id: Optional[str], status: str
    ) -> int:
        from sqlalchemy import func

        total = (
            await self.db.execute(
                select(func.count())
                .select_from(AutopilotPick)
                .where(self._pick_filter(user_id, team_id), AutopilotPick.status == status)
            )
        ).scalar()
        return int(total or 0)

    async def _queue_video(
        self, row: AutopilotSetting, source: Dict[str, Any], video: PopularVideo
    ) -> str:
        """Queue one popular video as a normal clip task. Returns queued|skipped|failed."""
        url = f"https://www.youtube.com/watch?v={video.video_id}"
        task_service = TaskService(self.db)
        try:
            source_key = await source_key_for_url(self.db, row.user_id, url)
            if source_key:
                active = await TaskRepository.find_active_source_task(
                    self.db, row.user_id, source_key, team_id=row.team_id
                )
                if active is not None:
                    return "skipped"
            duration = video.duration_seconds
            if not duration:
                duration = await task_service.video_service.measure_source_duration(
                    url, row.user_id
                )
            await BillingService(self.db).assert_can_create_task(
                row.user_id, math.ceil(duration or 1), team_id=row.team_id
            )
            task_id = await task_service.create_task_with_source(
                user_id=row.user_id,
                url=url,
                title=video.title or None,
                source_duration_seconds=math.ceil(duration or 1),
                processing_mode=self.config.default_processing_mode,
                team_id=row.team_id,
            )
            await self._enqueue_task(task_id, url, row, video, source, source_key)
        except BillingLimitExceeded as exc:
            row.last_error = _trim(
                exc.summary.get("reason") or "Your plan's video limit is reached."
            )
            return "skipped"
        except Exception as exc:  # noqa: BLE001 - one bad source must not stop the rest
            logger.exception("Autopilot could not queue %s", url)
            row.last_error = _trim(f"{video.title or video.video_id}: {exc}")
            return "failed"

        pick = AutopilotPick(
            user_id=row.user_id,
            team_id=row.team_id,
            source_type=str(source.get("type") or "channel"),
            source_value=str(source.get("value") or ""),
            source_label=source_label(source)[:255],
            video_id=video.video_id,
            title=video.title,
            channel_title=(video.channel or None),
            view_count=video.views,
            duration_seconds=video.duration_seconds,
            thumbnail_url=video.thumbnail_url,
            task_id=task_id,
            status="queued",
            clip_ids=[],
        )
        self.db.add(pick)
        row.last_error = None
        logger.info(
            "Autopilot queued %s (%s views) from %s as task %s",
            video.video_id,
            video.views,
            source_label(source),
            task_id,
        )
        return "queued"

    async def _enqueue_task(
        self,
        task_id: str,
        url: str,
        row: AutopilotSetting,
        video: PopularVideo,
        source: Dict[str, Any],
        source_key: Optional[str],
    ) -> None:
        import secrets

        processing_mode = self.config.default_processing_mode
        clip_length = getattr(row, "clip_length", None) or "auto"
        if clip_length not in CLIP_DURATIONS:
            clip_length = "auto"
        caption_template = getattr(row, "caption_template", None) or "default"
        if caption_template not in ALL_CAPTION_TEMPLATES:
            caption_template = "default"
        source_channel = (
            (video.channel or "").strip()
            or (source_label(source) if source.get("type") == "channel" else "")
            or None
        )
        meta: Dict[str, Any] = {
            "processing_job_id": f"{task_id}:{secrets.token_hex(16)}",
            "clip_length": clip_length,
            "caption_template": caption_template,
            "enqueued_at": datetime.now(timezone.utc).isoformat(),
            "url": url,
            "source_type": "youtube",
            "output_format": "vertical",
            "add_subtitles": bool(row.add_subtitles),
            "source_watermark": bool(row.source_watermark),
            "autopilot": True,
            "autopilot_source": source_label(source),
            "autopilot_max_clips": int(row.clips_per_video or 3),
            **( {"source_channel": source_channel} if source_channel else {}),
            **( {"source_key": source_key} if source_key else {}),
        }
        await TaskRepository.save_source_metadata(self.db, task_id, meta)
        await self.queue_adapter.enqueue_processing_job(
            "process_video_task",
            processing_mode,
            task_id,
            url,
            "youtube",
            row.user_id,
            None,
            None,
            None,
            caption_template,
            processing_mode,
            "vertical",
            bool(row.add_subtitles),
            None,
            clip_length,
            _job_id=str(meta["processing_job_id"]),
        )

    # -- ready buffer ------------------------------------------------------

    async def sync_picks(self, user_id: Optional[str] = None, team_id: Optional[str] = None) -> Dict[str, int]:
        """Turn finished renders into ``ready`` picks (and failures into ``failed``)."""
        query = select(AutopilotPick).where(AutopilotPick.status == "queued")
        if user_id is not None:
            query = query.where(self._pick_filter(user_id, team_id))
        rows = (await self.db.execute(query.order_by(AutopilotPick.created_at.asc()))).scalars().all()

        summary = {"ready": 0, "failed": 0}
        for pick in rows:
            if not pick.task_id:
                continue
            task = await TaskRepository.get_task_by_id(self.db, pick.task_id)
            if not task:
                pick.status = "failed"
                pick.error = "Task disappeared."
                summary["failed"] += 1
                continue
            status = str(task.get("status") or "").lower()
            clips = await ClipRepository.get_clips_by_task(self.db, pick.task_id)
            if clips:
                pick.status = "ready"
                pick.clip_ids = [str(clip.get("id")) for clip in clips if clip.get("id")]
                pick.error = None
                summary["ready"] += 1
            elif status in {"failed", "error", "cancelled"}:
                pick.status = "failed"
                pick.error = _trim(task.get("error") or f"Task {status}.")
                summary["failed"] += 1
        await self.db.commit()
        return summary

    async def _ready_picks(self, user_id: str, team_id: Optional[str], limit: int = 10) -> List[AutopilotPick]:
        return (
            await self.db.execute(
                select(AutopilotPick)
                .where(self._pick_filter(user_id, team_id), AutopilotPick.status == "ready")
                .order_by(AutopilotPick.created_at.asc())
                .limit(limit)
            )
        ).scalars().all()

    # -- publishing --------------------------------------------------------

    async def publish_due(
        self,
        user_id: str,
        team_id: Optional[str],
        *,
        now: Optional[datetime] = None,
        force: bool = False,
        synced: bool = False,
    ) -> Dict[str, Any]:
        """Post one clip for the current full hour, at most once per hour."""
        row = await self._get_settings(user_id, team_id)
        if row is None or (not row.enabled and not force):
            return {"published": False, "reason": "disabled"}

        current = now or datetime.now(timezone.utc)
        due, slot_key = should_publish_now(
            current,
            timezone_name=row.timezone,
            posts_per_hour=int(row.posts_per_hour or 1),
            last_published_slot=row.last_published_slot,
        )
        if force:
            # A manual post belongs to the current hour as well, so the regular
            # :00 tick later cannot post a second clip for the same hour.
            due = True
        if not due:
            return {
                "published": False,
                "reason": "not_due" if row.last_published_slot != slot_key else "already_posted",
                "slot_key": slot_key,
            }

        if not synced:
            await self.sync_picks(user_id, team_id)
        picks = await self._ready_picks(user_id, team_id, limit=10)
        if not picks:
            row.last_error = _trim(
                "No finished clip in the buffer yet - the next render is still running."
            )
            await self.db.commit()
            return {"published": False, "reason": "buffer_empty", "slot_key": slot_key}

        pick = picks[0]
        clip_id = await self._best_clip_id(pick)
        if not clip_id:
            pick.status = "failed"
            pick.error = "No clip left to publish."
            await self.db.commit()
            return {"published": False, "reason": "no_clip", "slot_key": slot_key}

        try:
            from .social_service import SocialService

            social = SocialService(self.db, self.config)
            result = await social.auto_publish_clips(
                user_id,
                task_id=str(pick.task_id),
                clip_ids=[clip_id],
                social_account_ids=list(row.target_account_ids or []) or None,
                mode="now",
                team_id=team_id,
            )
        except Exception as exc:  # noqa: BLE001 - surface it on the card, keep ticking
            logger.warning("Autopilot publish failed for pick %s: %s", pick.id, exc)
            row.last_error = _trim(f"Publish failed: {exc}")
            await self.db.commit()
            return {"published": False, "reason": "publish_failed", "error": str(exc)}

        posts = result.get("posts") or []
        if not posts:
            if int(result.get("skipped_clips") or 0) > 0:
                # Every account already has this clip; the hour is served.
                pick.status = "published"
                pick.published_clip_id = clip_id
                pick.published_slot = slot_key
                pick.published_at = current
                row.last_published_slot = slot_key
                row.last_error = None
                await self.db.commit()
                return {"published": False, "reason": "already_posted", "slot_key": slot_key}
            row.last_error = _trim(
                "No connected account accepted the post. Connect a channel under Social first."
            )
            pick.status = "failed"
            pick.error = "No connected social account."
            await self.db.commit()
            return {"published": False, "reason": "no_accounts", "slot_key": slot_key}

        published_clips = [str(value) for value in (pick.published_clip_ids or [])]
        if clip_id not in published_clips:
            published_clips.append(clip_id)
        pick.published_clip_ids = published_clips
        pick.published_clip_id = clip_id
        pick.published_slot = slot_key
        pick.published_at = current
        pick.error = None
        # A long video may fill more than one hour (clips_per_video), otherwise
        # the pick is done and the next source takes its turn.
        remaining_clips = await self._remaining_clip_ids(pick, published_clips)
        limit = max(1, int(getattr(row, "clips_per_video", 1) or 1))
        if not remaining_clips or len(published_clips) >= limit:
            pick.status = "published"
        row.last_published_slot = slot_key
        row.last_published_at = current
        row.published_count = int(row.published_count or 0) + 1
        row.last_error = None
        await self.db.commit()
        logger.info(
            "Autopilot published clip %s from %s at slot %s (%d post(s))",
            clip_id,
            pick.source_label,
            slot_key,
            len(posts),
        )
        return {
            "published": True,
            "slot_key": slot_key,
            "clip_id": clip_id,
            "pick": self._public_pick(pick),
            "posts": len(posts),
        }

    async def _remaining_clip_ids(
        self, pick: AutopilotPick, published: List[str]
    ) -> List[str]:
        if not pick.task_id:
            return []
        clips = await ClipRepository.get_clips_by_task(self.db, pick.task_id)
        done = set(published)
        return [str(clip.get("id")) for clip in clips if str(clip.get("id")) not in done]

    async def _best_clip_id(self, pick: AutopilotPick) -> Optional[str]:
        """Prefer the highest viral score; fall back to the first rendered clip."""
        if not pick.task_id:
            return None
        clips = await ClipRepository.get_clips_by_task(self.db, pick.task_id)
        if not clips:
            return None
        done = {str(value) for value in (pick.published_clip_ids or [])}
        if pick.published_clip_id:
            done.add(str(pick.published_clip_id))
        remaining = [clip for clip in clips if str(clip.get("id")) not in done]
        if not remaining:
            return None
        remaining.sort(
            key=lambda clip: (
                -(float(clip.get("viral_score") or 0.0)),
                int(clip.get("clip_order") if clip.get("clip_order") is not None else 999),
            )
        )
        return str(remaining[0].get("id"))

    # -- cron --------------------------------------------------------------

    async def tick(self, *, now: Optional[datetime] = None) -> Dict[str, int]:
        """One cron pass over every enabled autopilot."""
        current = now or datetime.now(timezone.utc)
        rows = (
            await self.db.execute(
                select(AutopilotSetting).where(AutopilotSetting.enabled.is_(True))
            )
        ).scalars().all()

        summary = {"checked": 0, "published": 0, "queued": 0, "ready": 0, "failed": 0}
        for row in rows:
            summary["checked"] += 1
            try:
                synced = await self.sync_picks(row.user_id, row.team_id)
                summary["ready"] += synced.get("ready", 0)
                summary["failed"] += synced.get("failed", 0)
                result = await self.publish_due(
                    row.user_id, row.team_id, now=current, synced=True
                )
                if result.get("published"):
                    summary["published"] += 1
                refilled = await self.refill(row.user_id, row.team_id)
                summary["queued"] += refilled.get("queued", 0)
                row.last_tick_at = current
                await self.db.commit()
            except Exception:  # noqa: BLE001 - one broken workspace must not stop the rest
                await self.db.rollback()
                logger.exception("Autopilot tick failed for %s", getattr(row, "id", "?"))
                summary["failed"] += 1
        return summary

    # -- housekeeping ------------------------------------------------------

    async def delete_pick(self, pick_id: str, user_id: str, team_id: Optional[str]) -> None:
        row = (
            await self.db.execute(
                select(AutopilotPick).where(
                    AutopilotPick.id == pick_id, self._pick_filter(user_id, team_id)
                )
            )
        ).scalars().first()
        if row is None:
            raise AutopilotError(404, "Pick not found.")
        await self.db.delete(row)
        await self.db.commit()

    async def clear_picks(self, user_id: str, team_id: Optional[str]) -> int:
        rows = (
            await self.db.execute(
                select(AutopilotPick).where(self._pick_filter(user_id, team_id))
            )
        ).scalars().all()
        for row in rows:
            await self.db.delete(row)
        await self.db.commit()
        return len(rows)
