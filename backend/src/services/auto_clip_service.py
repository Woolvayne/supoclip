"""Auto-clip workflows: watch a YouTube channel, preview uploads, and optionally schedule/publish clips.

A workflow stores the channel to watch, rich preview metadata (avatar, @handle,
subscriber count), clip generation preferences, and optional post-render
scheduling/publishing (via Buffer / connected accounts OR a zero-setup webhook
such as Discord / n8n / Make — requiring zero Google Cloud or API keys).
"""

from __future__ import annotations

import ipaddress
import logging
import math
import re
import secrets
import socket
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..caption_templates import CAPTION_TEMPLATES, FX_CAPTION_TEMPLATES_DICT
from ..clip_duration import CLIP_DURATIONS
from ..config import Config, get_config
from ..models import AutoClipWorkflow
from ..repositories.clip_repository import ClipRepository
from ..repositories.task_repository import TaskRepository
from ..source_identity import source_key_for_url
from ..utils.async_helpers import run_in_thread
from ..workers.job_queue import JobQueue
from ..youtube_channels import (
    ChannelFeedEntry,
    ChannelFeedError,
    ChannelResolutionError,
    ChannelSearchCandidate,
    ResolvedChannel,
    default_video_thumbnail,
    fetch_channel_feed,
    preview_channel_query,
    resolve_channel,
    select_new_entries,
    watch_url,
)
from .billing_service import BillingLimitExceeded, BillingService
from .task_service import TaskService

logger = logging.getLogger(__name__)

MAX_CLIPS_PER_CHECK = 3
LAST_ERROR_MAX_CHARS = 500

VALID_PUBLISH_MODES = {"off", "scheduled", "immediate"}
VALID_CHECK_MODES = {"continuous", "scheduled_times"}
DEFAULT_CHECK_TIMEZONE = "Europe/Berlin"
DEFAULT_CHECK_TIMES = ["21:00"]
CONTINUOUS_MIN_INTERVAL_SECONDS = 270
SCHEDULED_WINDOW_GRACE_SECONDS = 3600
_HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
ALL_CAPTION_TEMPLATES = set(CAPTION_TEMPLATES.keys()) | set(FX_CAPTION_TEMPLATES_DICT.keys())


class AutoClipError(Exception):
    """User-visible failure with the HTTP status the route should answer."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _serialize_entry(entry: ChannelFeedEntry) -> Dict[str, Any]:
    return {
        "video_id": entry.video_id,
        "title": entry.title,
        "published_at": entry.published_at.isoformat(),
        "thumbnail_url": entry.thumbnail_url or default_video_thumbnail(entry.video_id),
        "views": entry.views,
        "watch_url": f"https://www.youtube.com/watch?v={entry.video_id}",
    }


def _serialize_candidate(cand: ChannelSearchCandidate) -> Dict[str, Any]:
    return {
        "channel_id": cand.channel_id,
        "channel_title": cand.channel_title,
        "channel_handle": cand.channel_handle,
        "channel_url": cand.channel_url or watch_url(cand.channel_id),
        "avatar_url": cand.avatar_url,
        "subscriber_text": cand.subscriber_text,
        "description": cand.description,
    }


def _serialize_resolved_channel(resolved: ResolvedChannel, max_videos: int = 6) -> Dict[str, Any]:
    return {
        "channel_id": resolved.channel_id,
        "channel_title": resolved.channel_title,
        "channel_handle": resolved.channel_handle,
        "channel_url": resolved.channel_url or watch_url(resolved.channel_id),
        "avatar_url": resolved.avatar_url,
        "subscriber_text": resolved.subscriber_text,
        "description": resolved.description,
        "recent_videos": [_serialize_entry(item) for item in resolved.entries[:max_videos]],
    }


def normalize_check_times(raw_times: Any, *, allow_empty: bool = False) -> List[str]:
    """Validate and sort daily HH:MM strings (e.g. ['09:00', '21:00'])."""
    if raw_times is None:
        return [] if allow_empty else list(DEFAULT_CHECK_TIMES)
    if isinstance(raw_times, str):
        items = [part.strip() for part in raw_times.split(",") if part.strip()]
    elif isinstance(raw_times, list) and all(isinstance(x, str) for x in raw_times):
        items = [x.strip() for x in raw_times if x.strip()]
    else:
        raise AutoClipError(422, "check_times must be a list of HH:MM times (e.g. ['21:00']).")

    cleaned: set[str] = set()
    for item in items:
        m = _HHMM_RE.match(item)
        if not m:
            raise AutoClipError(
                422, f"Invalid clock time '{item}'. Use 24-hour HH:MM format (e.g. 21:00)."
            )
        cleaned.add(f"{int(m.group(1)):02d}:{int(m.group(2)):02d}")

    sorted_times = sorted(cleaned)[:12]
    if not sorted_times and not allow_empty:
        raise AutoClipError(422, "Select at least one daily check time (e.g. 21:00).")
    return sorted_times


def normalize_check_timezone(raw_tz: Any) -> str:
    """Validate an IANA timezone name, defaulting to Europe/Berlin."""
    tz_name = str(raw_tz or DEFAULT_CHECK_TIMEZONE).strip() or DEFAULT_CHECK_TIMEZONE
    if tz_name.upper() == "UTC":
        return "UTC"
    try:
        ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
        raise AutoClipError(422, f"Unknown timezone '{tz_name}'.") from exc
    return tz_name


def _safe_zoneinfo(tz_name: Optional[str]):
    cleaned = (tz_name or DEFAULT_CHECK_TIMEZONE).strip() or DEFAULT_CHECK_TIMEZONE
    if cleaned.upper() == "UTC":
        return timezone.utc, "UTC"
    try:
        return ZoneInfo(cleaned), cleaned
    except Exception:
        return timezone.utc, "UTC"


def _find_active_window_slot(
    now_utc: datetime,
    check_times: List[str],
    check_timezone: Optional[str],
) -> Tuple[Optional[str], Optional[float]]:
    """Return (slot_key, elapsed_seconds) if now_utc falls within [slot, slot + 60m)."""
    tz, tz_label = _safe_zoneinfo(check_timezone)
    now_local = now_utc.astimezone(tz)
    best_slot: Optional[str] = None
    best_elapsed: Optional[float] = None

    for day_offset in (-1, 0):
        day = now_local.date() + timedelta(days=day_offset)
        for hhmm in check_times:
            m = _HHMM_RE.match(hhmm)
            if not m:
                continue
            slot_local = datetime(
                day.year,
                day.month,
                day.day,
                int(m.group(1)),
                int(m.group(2)),
                0,
                tzinfo=tz,
            )
            elapsed = (now_local - slot_local).total_seconds()
            if 0 <= elapsed < SCHEDULED_WINDOW_GRACE_SECONDS:
                if best_elapsed is None or elapsed < best_elapsed:
                    best_elapsed = elapsed
                    best_slot = f"{slot_local.strftime('%Y-%m-%dT%H:%M')}@{tz_label}"
    return best_slot, best_elapsed


def initial_slot_for_saved_schedule(
    now_utc: datetime,
    check_mode: str,
    check_times: List[str],
    check_timezone: str,
) -> Optional[str]:
    """If saved >60s after an active daily time, mark that window done so next run is tomorrow."""
    if check_mode != "scheduled_times":
        return None
    slot_key, elapsed = _find_active_window_slot(now_utc, check_times, check_timezone)
    if slot_key is not None and elapsed is not None and elapsed >= 60:
        return slot_key
    return None


def evaluate_workflow_due(
    row: Any, now_utc: Optional[datetime] = None
) -> Tuple[bool, Optional[str]]:
    """Return (is_due, slot_key) for the 1-minute cron tick."""
    now = now_utc or datetime.now(timezone.utc)
    mode = str(getattr(row, "check_mode", None) or "continuous").strip().lower()

    if mode == "scheduled_times":
        raw_times = getattr(row, "check_times", None)
        times = (
            [str(x) for x in raw_times if isinstance(x, str)]
            if isinstance(raw_times, list) and raw_times
            else list(DEFAULT_CHECK_TIMES)
        )
        tz_name = getattr(row, "check_timezone", None) or DEFAULT_CHECK_TIMEZONE
        slot_key, _elapsed = _find_active_window_slot(now, times, tz_name)
        if slot_key is None:
            return False, None
        if getattr(row, "last_window_slot", None) == slot_key:
            return False, None
        return True, slot_key

    # Continuous mode: throttle to ~5-minute intervals
    last_checked = getattr(row, "last_checked_at", None)
    if last_checked is None:
        return True, None
    if last_checked.tzinfo is None:
        last_checked = last_checked.replace(tzinfo=timezone.utc)
    if (now - last_checked).total_seconds() >= CONTINUOUS_MIN_INTERVAL_SECONDS:
        return True, None
    return False, None


def compute_next_scheduled_check_iso(
    check_mode: str,
    check_times: List[str],
    check_timezone: Optional[str],
    last_window_slot: Optional[str] = None,
    now_utc: Optional[datetime] = None,
) -> Optional[str]:
    """Compute the next scheduled check timestamp in ISO-8601 UTC."""
    if check_mode != "scheduled_times" or not check_times:
        return None
    now = now_utc or datetime.now(timezone.utc)
    tz, tz_label = _safe_zoneinfo(check_timezone)
    now_local = now.astimezone(tz)

    # If currently inside an unexecuted window, it is due on the very next minute tick
    slot_key, _elapsed = _find_active_window_slot(now, check_times, check_timezone)
    if slot_key is not None and last_window_slot != slot_key:
        return now.isoformat()

    candidates: List[datetime] = []
    for day_offset in (0, 1, 2):
        day = now_local.date() + timedelta(days=day_offset)
        for hhmm in check_times:
            m = _HHMM_RE.match(hhmm)
            if not m:
                continue
            slot_local = datetime(
                day.year,
                day.month,
                day.day,
                int(m.group(1)),
                int(m.group(2)),
                0,
                tzinfo=tz,
            )
            candidate_key = f"{slot_local.strftime('%Y-%m-%dT%H:%M')}@{tz_label}"
            if slot_local > now_local and candidate_key != last_window_slot:
                candidates.append(slot_local)
    if not candidates:
        return None
    return min(candidates).astimezone(timezone.utc).isoformat()


def _public_workflow(row: Any) -> Dict[str, Any]:
    def iso(value: Optional[datetime]) -> Optional[str]:
        return value.isoformat() if value else None

    raw_accounts = getattr(row, "target_account_ids", None)
    account_ids = (
        [str(x) for x in raw_accounts if isinstance(x, str) and x.strip()]
        if isinstance(raw_accounts, list)
        else []
    )
    check_mode = str(getattr(row, "check_mode", None) or "continuous").strip().lower()
    raw_times = getattr(row, "check_times", None)
    check_times = (
        [str(x) for x in raw_times if isinstance(x, str) and _HHMM_RE.match(x)]
        if isinstance(raw_times, list) and raw_times
        else list(DEFAULT_CHECK_TIMES)
    )
    check_timezone = str(getattr(row, "check_timezone", None) or DEFAULT_CHECK_TIMEZONE)
    last_window_slot = getattr(row, "last_window_slot", None)

    return {
        "id": row.id,
        "channel_url": row.channel_url,
        "channel_id": row.channel_id,
        "channel_title": row.channel_title,
        "channel_handle": getattr(row, "channel_handle", None),
        "channel_avatar_url": getattr(row, "channel_avatar_url", None),
        "subscriber_text": getattr(row, "subscriber_text", None),
        "enabled": bool(row.enabled),
        "check_mode": check_mode,
        "check_times": check_times,
        "check_timezone": check_timezone,
        "next_scheduled_check_at": compute_next_scheduled_check_iso(
            check_mode, check_times, check_timezone, last_window_slot
        ),
        "publish_mode": getattr(row, "publish_mode", None) or "off",
        "schedule_interval_minutes": int(getattr(row, "schedule_interval_minutes", 120) or 120),
        "initial_delay_minutes": int(getattr(row, "initial_delay_minutes", 0) or 0),
        "max_clips_to_publish": int(
            getattr(row, "max_clips_to_publish", 3)
            if getattr(row, "max_clips_to_publish", None) is not None
            else 3
        ),
        "publish_times": [
            str(value) for value in (getattr(row, "publish_times", None) or [])
        ],
        "target_account_ids": account_ids,
        "clip_length": getattr(row, "clip_length", None) or "auto",
        "caption_template": getattr(row, "caption_template", None) or "default",
        "add_subtitles": bool(getattr(row, "add_subtitles", True)),
        "source_watermark": bool(getattr(row, "source_watermark", True)),
        "webhook_url": getattr(row, "webhook_url", None),
        "last_checked_at": iso(row.last_checked_at),
        "last_triggered_at": iso(row.last_triggered_at),
        "videos_clipped": int(row.videos_clipped or 0),
        "last_error": row.last_error,
        "created_at": iso(getattr(row, "created_at", None)),
    }


def _trim_error(message: str) -> str:
    return message[:LAST_ERROR_MAX_CHARS]


def validate_webhook_url(raw_url: Any) -> Optional[str]:
    """Validate optional HTTPS webhook URL and block private/loopback SSRF targets."""
    if raw_url is None:
        return None
    if not isinstance(raw_url, str):
        raise AutoClipError(422, "webhook_url must be a valid https:// URL.")
    cleaned = raw_url.strip()
    if not cleaned:
        return None
    if len(cleaned) > 1000:
        raise AutoClipError(422, "webhook_url is too long.")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise AutoClipError(422, "Webhook URL must start with https://.")
    host = parsed.hostname.strip().lower()
    if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local"):
        raise AutoClipError(422, "Webhook URL cannot target local addresses.")
    try:
        ip_obj = ipaddress.ip_address(host)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_reserved
            or ip_obj.is_multicast
        ):
            raise AutoClipError(422, "Webhook URL cannot target private IP addresses.")
    except ValueError:
        pass
    return cleaned


def _parse_workflow_options(data: Dict[str, Any], *, partial: bool = False) -> Dict[str, Any]:
    out: Dict[str, Any] = {}

    if "publish_mode" in data or not partial:
        mode = str(data.get("publish_mode") or "off").strip().lower()
        if mode not in VALID_PUBLISH_MODES:
            raise AutoClipError(
                422, "publish_mode must be off, scheduled, or immediate."
            )
        out["publish_mode"] = mode

    if "schedule_interval_minutes" in data or not partial:
        try:
            interval = int(data.get("schedule_interval_minutes", 120))
        except (TypeError, ValueError) as exc:
            raise AutoClipError(422, "schedule_interval_minutes must be an integer.") from exc
        out["schedule_interval_minutes"] = max(15, min(1440, interval))

    if "initial_delay_minutes" in data or not partial:
        try:
            delay = int(data.get("initial_delay_minutes", 0))
        except (TypeError, ValueError) as exc:
            raise AutoClipError(422, "initial_delay_minutes must be an integer.") from exc
        out["initial_delay_minutes"] = max(0, min(1440, delay))

    if "publish_times" in data or not partial:
        from .publish_schedule import normalize_publish_times

        raw_times = data.get("publish_times")
        times = normalize_publish_times(raw_times)
        if raw_times and not times:
            raise AutoClipError(422, "publish_times must contain 24h times such as 19:00.")
        out["publish_times"] = times

    if "max_clips_to_publish" in data or not partial:
        try:
            max_clips = int(
                data["max_clips_to_publish"]
                if "max_clips_to_publish" in data and data["max_clips_to_publish"] is not None
                else 3
            )
        except (TypeError, ValueError) as exc:
            raise AutoClipError(422, "max_clips_to_publish must be an integer.") from exc
        out["max_clips_to_publish"] = max(0, min(20, max_clips))

    if "target_account_ids" in data or not partial:
        raw_ids = data.get("target_account_ids")
        if raw_ids is None:
            out["target_account_ids"] = []
        elif isinstance(raw_ids, list) and all(isinstance(x, str) for x in raw_ids):
            out["target_account_ids"] = [x.strip() for x in raw_ids if x.strip()][:25]
        else:
            raise AutoClipError(422, "target_account_ids must be a list of account IDs.")

    if "clip_length" in data or not partial:
        clip_len = str(data.get("clip_length") or "auto").strip().lower()
        if clip_len not in CLIP_DURATIONS:
            raise AutoClipError(422, "clip_length must be auto, short, medium, or long.")
        out["clip_length"] = clip_len

    if "caption_template" in data or not partial:
        tpl = str(data.get("caption_template") or "default").strip()
        if tpl not in ALL_CAPTION_TEMPLATES:
            tpl = "default"
        out["caption_template"] = tpl

    if "add_subtitles" in data or not partial:
        val = data.get("add_subtitles", True)
        if not isinstance(val, bool):
            raise AutoClipError(422, "add_subtitles must be true or false.")
        out["add_subtitles"] = val

    if "source_watermark" in data or not partial:
        val = data.get("source_watermark", True)
        if not isinstance(val, bool):
            raise AutoClipError(422, "source_watermark must be true or false.")
        out["source_watermark"] = val

    if "webhook_url" in data or not partial:
        out["webhook_url"] = validate_webhook_url(data.get("webhook_url"))

    if "check_mode" in data or not partial:
        cmode = str(data.get("check_mode") or "continuous").strip().lower()
        if cmode not in VALID_CHECK_MODES:
            raise AutoClipError(
                422, "check_mode must be continuous or scheduled_times."
            )
        out["check_mode"] = cmode

    if "check_times" in data or not partial:
        effective_mode = out.get("check_mode") or str(data.get("check_mode") or "continuous").strip().lower()
        out["check_times"] = normalize_check_times(
            data.get("check_times"),
            allow_empty=(effective_mode != "scheduled_times"),
        ) or list(DEFAULT_CHECK_TIMES)

    if "check_timezone" in data or not partial:
        out["check_timezone"] = normalize_check_timezone(data.get("check_timezone"))

    return out


def _post_webhook_sync(webhook_url: str, payload: Dict[str, Any]) -> None:
    """Deliver post-render notification to Discord / n8n / Make / custom HTTPS webhook."""
    parsed = urllib.parse.urlparse(webhook_url)
    host = (parsed.hostname or "").strip().lower()
    # DNS resolution SSRF check right before connecting
    for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM):
        addr = info[4][0]
        ip_obj = ipaddress.ip_address(addr)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_reserved
            or ip_obj.is_multicast
        ):
            raise ValueError("Blocked webhook destination IP.")

    is_discord = host in {"discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"} and "/api/webhooks/" in parsed.path
    if is_discord:
        clips = payload.get("clips") or []
        embeds = []
        for idx, clip in enumerate(clips[:5], 1):
            hashtags_str = " ".join(f"#{h.lstrip('#')}" for h in (clip.get("hashtags") or []))
            desc_parts = []
            if clip.get("caption"):
                desc_parts.append(str(clip["caption"]))
            if hashtags_str:
                desc_parts.append(hashtags_str)
            if clip.get("download_url"):
                desc_parts.append(f"\n[MP4 direkt herunterladen]({clip['download_url']})")
            embeds.append(
                {
                    "title": f"Clip #{idx}: {clip.get('title') or 'Neuer Clip'}",
                    "url": clip.get("task_url") or payload.get("task_url"),
                    "description": "\n\n".join(desc_parts)[:3800],
                    "color": 0x22C55E,
                }
            )
        channel_label = payload.get("source_channel") or "YouTube-Kanal"
        body: Dict[str, Any] = {
            "content": f"🎬 **{len(clips)} neue Clips fertig** aus **{channel_label}** ({payload.get('video_title') or 'Neuer Upload'})!",
            "embeds": embeds,
        }
    else:
        body = payload

    resp = requests.post(
        webhook_url,
        json=body,
        headers={"User-Agent": "SupoClip-Workflow-Webhook/1.0"},
        timeout=(8, 15),
    )
    resp.raise_for_status()


class AutoClipService:
    def __init__(
        self,
        db: AsyncSession,
        config: Optional[Config] = None,
        queue_adapter=None,
    ):
        self.db = db
        self.config = config or get_config()
        self.queue_adapter = queue_adapter or JobQueue

    # ------------------------------------------------------------------
    # Zero-Key Channel Preview & Search
    # ------------------------------------------------------------------

    async def preview_channel(self, query: str) -> Dict[str, Any]:
        cleaned = (query or "").strip()
        if not cleaned:
            raise AutoClipError(422, "Enter a YouTube @handle, channel name, or link.")
        if len(cleaned) > 500:
            raise AutoClipError(422, "Query is too long.")
        try:
            resolved, candidates = await run_in_thread(preview_channel_query, cleaned)
        except ChannelResolutionError as exc:
            raise AutoClipError(422, str(exc)) from exc
        except ChannelFeedError as exc:
            raise AutoClipError(502, str(exc)) from exc

        return {
            "channel": _serialize_resolved_channel(resolved, max_videos=6),
            "candidates": [_serialize_candidate(c) for c in candidates],
        }

    # ------------------------------------------------------------------
    # Workflows CRUD
    # ------------------------------------------------------------------

    @staticmethod
    def _workspace_filter(user_id: str, team_id: Optional[str]):
        """One workspace's workflows: the team's, or the user's own."""
        if team_id:
            return AutoClipWorkflow.team_id == team_id
        return (AutoClipWorkflow.user_id == user_id) & (
            AutoClipWorkflow.team_id.is_(None)
        )

    async def list_workflows(
        self, user_id: str, team_id: Optional[str]
    ) -> List[Dict[str, Any]]:
        rows = (
            await self.db.execute(
                select(AutoClipWorkflow)
                .where(self._workspace_filter(user_id, team_id))
                .order_by(AutoClipWorkflow.created_at.desc())
            )
        ).scalars().all()
        return [_public_workflow(row) for row in rows]

    async def create_workflow(
        self,
        user_id: str,
        team_id: Optional[str],
        channel_url: str,
        options: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        raw = (channel_url or "").strip()
        if not raw:
            raise AutoClipError(422, "Enter a YouTube @handle, channel name, or link.")
        if len(raw) > 500:
            raise AutoClipError(422, "That channel link is too long.")

        opts = _parse_workflow_options(options or {}, partial=False)
        clip_latest_now = bool((options or {}).get("clip_latest_now", False))

        # Inherit the workspace's existing daily check schedule if caller didn't specify one
        if not options or "check_mode" not in options:
            existing_sched = (
                await self.db.execute(
                    select(AutoClipWorkflow)
                    .where(self._workspace_filter(user_id, team_id))
                    .order_by(AutoClipWorkflow.updated_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if existing_sched is not None:
                opts["check_mode"] = getattr(existing_sched, "check_mode", None) or "continuous"
                opts["check_times"] = list(getattr(existing_sched, "check_times", None) or DEFAULT_CHECK_TIMES)
                opts["check_timezone"] = getattr(existing_sched, "check_timezone", None) or DEFAULT_CHECK_TIMEZONE

        try:
            resolved = await run_in_thread(
                lambda: resolve_channel(raw, include_page_metadata=True)
            )
        except TypeError:
            # Compatibility if tests monkeypatch resolve_channel(raw) with 1 arg
            try:
                resolved = await run_in_thread(resolve_channel, raw)
            except ChannelResolutionError as exc:
                raise AutoClipError(422, str(exc)) from exc
            except ChannelFeedError as exc:
                raise AutoClipError(502, str(exc)) from exc
        except ChannelResolutionError as exc:
            raise AutoClipError(422, str(exc)) from exc
        except ChannelFeedError as exc:
            raise AutoClipError(502, str(exc)) from exc

        now = datetime.now(timezone.utc)
        newest = resolved.entries[0] if resolved.entries else None
        canonical_url = getattr(resolved, "channel_url", None) or (
            raw if "://" in raw else f"https://www.youtube.com/channel/{resolved.channel_id}"
        )

        row = AutoClipWorkflow(
            user_id=user_id,
            team_id=team_id,
            channel_url=canonical_url[:500],
            channel_id=resolved.channel_id,
            channel_title=resolved.channel_title,
            channel_handle=getattr(resolved, "channel_handle", None),
            channel_avatar_url=getattr(resolved, "avatar_url", None),
            subscriber_text=getattr(resolved, "subscriber_text", None),
            enabled=True,
            publish_mode=opts["publish_mode"],
            schedule_interval_minutes=opts["schedule_interval_minutes"],
            initial_delay_minutes=opts["initial_delay_minutes"],
            max_clips_to_publish=opts["max_clips_to_publish"],
            publish_times=opts["publish_times"],
            target_account_ids=opts["target_account_ids"],
            clip_length=opts["clip_length"],
            caption_template=opts["caption_template"],
            add_subtitles=opts["add_subtitles"],
            source_watermark=opts["source_watermark"],
            webhook_url=opts["webhook_url"],
            check_mode=opts["check_mode"],
            check_times=opts["check_times"],
            check_timezone=opts["check_timezone"],
            last_window_slot=initial_slot_for_saved_schedule(
                now,
                opts["check_mode"],
                opts["check_times"],
                opts["check_timezone"],
            ),
            last_video_id=newest.video_id if newest else None,
            last_video_published_at=(newest.published_at if newest else now),
            last_checked_at=now,
        )
        self.db.add(row)
        await self.db.commit()
        await self.db.refresh(row)

        if clip_latest_now and newest is not None:
            await self._clip_entry(row, newest)
            await self.db.commit()
            await self.db.refresh(row)

        logger.info(
            "Auto-clip workflow %s watches channel %s (publish_mode=%s)",
            row.id,
            resolved.channel_id,
            row.publish_mode,
        )
        return _public_workflow(row)

    async def _get_owned(
        self, workflow_id: str, user_id: str, team_id: Optional[str]
    ) -> Any:
        row = (
            await self.db.execute(
                select(AutoClipWorkflow).where(
                    AutoClipWorkflow.id == workflow_id,
                    self._workspace_filter(user_id, team_id),
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise AutoClipError(404, "Workflow not found.")
        return row

    async def update_workflow(
        self,
        workflow_id: str,
        user_id: str,
        team_id: Optional[str],
        data: Dict[str, Any],
    ) -> Dict[str, Any]:
        row = await self._get_owned(workflow_id, user_id, team_id)
        updated_any = False

        if "enabled" in data:
            if not isinstance(data["enabled"], bool):
                raise AutoClipError(422, "enabled must be true or false.")
            row.enabled = data["enabled"]
            updated_any = True

        opts = _parse_workflow_options(data, partial=True)
        for key, val in opts.items():
            setattr(row, key, val)
            updated_any = True

        if any(k in opts for k in ("check_mode", "check_times", "check_timezone")):
            now = datetime.now(timezone.utc)
            row.last_window_slot = initial_slot_for_saved_schedule(
                now,
                row.check_mode or "continuous",
                list(row.check_times or DEFAULT_CHECK_TIMES),
                row.check_timezone or DEFAULT_CHECK_TIMEZONE,
            )

        if not updated_any:
            raise AutoClipError(422, "No valid workflow fields provided.")

        await self.db.commit()
        await self.db.refresh(row)
        return _public_workflow(row)

    async def apply_schedule_to_all(
        self,
        user_id: str,
        team_id: Optional[str],
        data: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Apply check_mode, check_times, and check_timezone to every workflow in the workspace."""
        sched_input = {
            "check_mode": data.get("check_mode", "scheduled_times"),
            "check_times": data.get("check_times", DEFAULT_CHECK_TIMES),
            "check_timezone": data.get("check_timezone", DEFAULT_CHECK_TIMEZONE),
        }
        opts = _parse_workflow_options(sched_input, partial=True)
        now = datetime.now(timezone.utc)
        init_slot = initial_slot_for_saved_schedule(
            now,
            opts["check_mode"],
            opts["check_times"],
            opts["check_timezone"],
        )

        rows = (
            await self.db.execute(
                select(AutoClipWorkflow)
                .where(self._workspace_filter(user_id, team_id))
                .order_by(AutoClipWorkflow.created_at.desc())
            )
        ).scalars().all()

        for row in rows:
            row.check_mode = opts["check_mode"]
            row.check_times = opts["check_times"]
            row.check_timezone = opts["check_timezone"]
            row.last_window_slot = init_slot

        await self.db.commit()
        for row in rows:
            await self.db.refresh(row)

        next_iso = compute_next_scheduled_check_iso(
            opts["check_mode"],
            opts["check_times"],
            opts["check_timezone"],
            init_slot,
            now_utc=now,
        )
        return {
            "workflows": [_public_workflow(row) for row in rows],
            "schedule": {
                "check_mode": opts["check_mode"],
                "check_times": opts["check_times"],
                "check_timezone": opts["check_timezone"],
                "next_scheduled_check_at": next_iso,
            },
        }

    async def check_all_workflows_now(
        self, user_id: str, team_id: Optional[str]
    ) -> Dict[str, Any]:
        """Check every enabled channel in the workspace sequentially and queue videos one after another."""
        rows = (
            await self.db.execute(
                select(AutoClipWorkflow)
                .where(
                    self._workspace_filter(user_id, team_id),
                    AutoClipWorkflow.enabled.is_(True),
                )
                .order_by(AutoClipWorkflow.created_at.asc(), AutoClipWorkflow.id.asc())
            )
        ).scalars().all()

        summary = {"checked": 0, "clipped": 0, "skipped": 0, "failed": 0, "limited": 0}
        for row in rows:
            try:
                outcome = await self._check_workflow(row)
            except Exception:  # noqa: BLE001
                logger.exception("Manual check-all failed for workflow %s", row.id)
                outcome = {"failed": 1}
            summary["checked"] += 1
            for key in ("clipped", "skipped", "failed", "limited"):
                summary[key] += outcome.get(key, 0)

        all_rows = await self.list_workflows(user_id, team_id)
        return {"workflows": all_rows, "summary": summary}

    async def set_enabled(
        self, workflow_id: str, user_id: str, team_id: Optional[str], enabled: bool
    ) -> Dict[str, Any]:
        return await self.update_workflow(
            workflow_id, user_id, team_id, {"enabled": bool(enabled)}
        )

    async def delete_workflow(
        self, workflow_id: str, user_id: str, team_id: Optional[str]
    ) -> None:
        row = await self._get_owned(workflow_id, user_id, team_id)
        await self.db.delete(row)
        await self.db.commit()

    async def check_workflow_now(
        self, workflow_id: str, user_id: str, team_id: Optional[str]
    ) -> Dict[str, Any]:
        """Trigger an immediate live feed check for one workflow and return recent uploads."""
        row = await self._get_owned(workflow_id, user_id, team_id)
        try:
            title, entries = await run_in_thread(fetch_channel_feed, row.channel_id)
        except ChannelFeedError as exc:
            row.last_checked_at = datetime.now(timezone.utc)
            row.last_error = _trim_error(str(exc))
            await self.db.commit()
            await self.db.refresh(row)
            raise AutoClipError(502, str(exc)) from exc

        if title and not row.channel_title:
            row.channel_title = title

        # Backfill avatar/handle once for older workflows created before rich previews
        if not getattr(row, "channel_avatar_url", None):
            try:
                resolved = await run_in_thread(
                    lambda: resolve_channel(row.channel_id, include_page_metadata=True)
                )
                if resolved.avatar_url:
                    row.channel_avatar_url = resolved.avatar_url
                if resolved.channel_handle and not row.channel_handle:
                    row.channel_handle = resolved.channel_handle
                if resolved.subscriber_text and not row.subscriber_text:
                    row.subscriber_text = resolved.subscriber_text
            except Exception:
                pass

        outcome = await self._check_workflow(row, preloaded_entries=entries)
        await self.db.refresh(row)
        return {
            "workflow": _public_workflow(row),
            "outcome": outcome,
            "recent_videos": [_serialize_entry(e) for e in entries[:8]],
        }

    async def clip_video_now(
        self,
        workflow_id: str,
        user_id: str,
        team_id: Optional[str],
        video_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Immediately queue a specific upload (or the latest upload) using this workflow's settings."""
        row = await self._get_owned(workflow_id, user_id, team_id)
        try:
            _title, entries = await run_in_thread(fetch_channel_feed, row.channel_id)
        except ChannelFeedError as exc:
            raise AutoClipError(502, str(exc)) from exc

        target_entry: Optional[ChannelFeedEntry] = None
        cleaned_vid = (video_id or "").strip()
        if cleaned_vid:
            for item in entries:
                if item.video_id == cleaned_vid:
                    target_entry = item
                    break
            if target_entry is None:
                target_entry = ChannelFeedEntry(
                    video_id=cleaned_vid[:32],
                    title=cleaned_vid,
                    published_at=datetime.now(timezone.utc),
                )
        elif entries:
            target_entry = entries[0]

        if target_entry is None:
            raise AutoClipError(422, "This channel has no public uploads to clip yet.")

        prev_vid = row.last_video_id
        prev_pub = row.last_video_published_at
        status = await self._clip_entry(row, target_entry, update_marker=False)
        # Only advance marker forward if target_entry is newer than existing marker
        if prev_pub is None or target_entry.published_at >= prev_pub:
            row.last_video_id = target_entry.video_id
            row.last_video_published_at = target_entry.published_at
        else:
            row.last_video_id = prev_vid
            row.last_video_published_at = prev_pub
        row.last_triggered_at = datetime.now(timezone.utc)
        await self.db.commit()
        await self.db.refresh(row)
        return {
            "workflow": _public_workflow(row),
            "status": status,
            "video": _serialize_entry(target_entry),
        }

    # ------------------------------------------------------------------
    # The cron pass
    # ------------------------------------------------------------------

    async def check_new_uploads(
        self,
        limit: int = 200,
        *,
        now_utc: Optional[datetime] = None,
    ) -> Dict[str, int]:
        """Poll due workflows sequentially (channel 1 -> channel 2 -> ...)."""
        now = now_utc or datetime.now(timezone.utc)
        rows = (
            await self.db.execute(
                select(AutoClipWorkflow)
                .where(AutoClipWorkflow.enabled.is_(True))
                .order_by(AutoClipWorkflow.created_at.asc(), AutoClipWorkflow.id.asc())
                .limit(limit)
            )
        ).scalars().all()

        summary = {"checked": 0, "clipped": 0, "skipped": 0, "failed": 0, "limited": 0}
        for row in rows:
            is_due, slot_key = evaluate_workflow_due(row, now)
            if not is_due:
                continue
            try:
                outcome = await self._check_workflow(row, slot_key=slot_key, now_utc=now)
            except Exception:  # noqa: BLE001 - one broken channel must not stop the rest
                logger.exception("Auto-clip check failed for workflow %s", row.id)
                outcome = {"failed": 1}
            summary["checked"] += 1
            for key in ("clipped", "skipped", "failed", "limited"):
                summary[key] += outcome.get(key, 0)
        return summary

    async def _check_workflow(
        self,
        row: Any,
        *,
        preloaded_entries: Optional[List[ChannelFeedEntry]] = None,
        slot_key: Optional[str] = None,
        now_utc: Optional[datetime] = None,
    ) -> Dict[str, int]:
        row.last_checked_at = now_utc or datetime.now(timezone.utc)
        if slot_key:
            row.last_window_slot = slot_key
        outcome = {"clipped": 0, "skipped": 0, "failed": 0, "limited": 0}
        if preloaded_entries is not None:
            entries = preloaded_entries
        else:
            try:
                _title, entries = await run_in_thread(fetch_channel_feed, row.channel_id)
            except ChannelFeedError as exc:
                row.last_error = _trim_error(str(exc))
                await self.db.commit()
                return outcome

        if row.last_video_id is None and row.last_video_published_at is None:
            if entries:
                row.last_video_id = entries[0].video_id
                row.last_video_published_at = entries[0].published_at
            await self.db.commit()
            return outcome

        new_entries = select_new_entries(
            entries, row.last_video_id, row.last_video_published_at
        )[:MAX_CLIPS_PER_CHECK]

        for entry in new_entries:
            result = await self._clip_entry(row, entry)
            outcome[result] += 1
            if result == "limited":
                break
        await self.db.commit()
        return outcome

    async def _clip_entry(
        self,
        row: Any,
        entry: ChannelFeedEntry,
        *,
        update_marker: bool = True,
    ) -> str:
        """Clip one upload. Returns clipped | skipped | failed | limited."""
        url = f"https://www.youtube.com/watch?v={entry.video_id}"
        try:
            source_key = await source_key_for_url(self.db, row.user_id, url)
            if source_key:
                active = await TaskRepository.find_active_source_task(
                    self.db, row.user_id, source_key, team_id=row.team_id
                )
                if active is not None:
                    if update_marker:
                        self._advance(row, entry)
                    return "skipped"

            task_service = TaskService(self.db)
            try:
                duration = await task_service.video_service.measure_source_duration(
                    url, row.user_id
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Auto-clip could not measure %s (%s)", entry.video_id, exc
                )
                row.last_error = _trim_error(
                    f"Could not read the duration of “{entry.title or entry.video_id}”."
                )
                if update_marker:
                    self._advance(row, entry)
                return "failed"

            try:
                await BillingService(self.db).assert_can_create_task(
                    row.user_id,
                    math.ceil(duration),
                    team_id=row.team_id,
                )
            except BillingLimitExceeded as exc:
                row.last_error = _trim_error(
                    exc.summary.get("reason")
                    or "Your plan's video limit is reached."
                )
                return "limited"

            task_id = await task_service.create_task_with_source(
                user_id=row.user_id,
                url=url,
                title=entry.title or None,
                source_duration_seconds=math.ceil(duration),
                processing_mode=self.config.default_processing_mode,
                team_id=row.team_id,
            )
            await self._enqueue_task(task_id, url, row.user_id, source_key, row=row)
            if update_marker:
                self._advance(row, entry)
            row.videos_clipped = int(row.videos_clipped or 0) + 1
            row.last_error = None
            logger.info(
                "Auto-clip workflow %s queued task %s for video %s",
                row.id,
                task_id,
                entry.video_id,
            )
            return "clipped"
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "Auto-clip workflow %s failed on video %s", row.id, entry.video_id
            )
            row.last_error = _trim_error(
                f"Could not clip “{entry.title or entry.video_id}”: {exc}"
            )
            if update_marker:
                self._advance(row, entry)
            return "failed"

    async def _enqueue_task(
        self,
        task_id: str,
        url: str,
        user_id: str,
        source_key: Optional[str],
        *,
        row: Optional[Any] = None,
    ) -> None:
        """Queue the task with all workflow style, watermark & post-render scheduling settings."""
        processing_mode = self.config.default_processing_mode
        processing_job_id = f"{task_id}:{secrets.token_hex(16)}"

        clip_length = getattr(row, "clip_length", None) or "auto"
        if clip_length not in CLIP_DURATIONS:
            clip_length = "auto"
        caption_template = getattr(row, "caption_template", None) or "default"
        if caption_template not in ALL_CAPTION_TEMPLATES:
            caption_template = "default"
        add_subtitles = bool(getattr(row, "add_subtitles", True))
        source_watermark = bool(getattr(row, "source_watermark", True))
        source_channel = (
            getattr(row, "channel_title", None)
            or getattr(row, "channel_handle", None)
            or None
        )
        publish_mode = getattr(row, "publish_mode", None) or "off"
        schedule_interval = int(getattr(row, "schedule_interval_minutes", 120) or 120)
        initial_delay = int(getattr(row, "initial_delay_minutes", 0) or 0)
        publish_times = [
            str(value) for value in (getattr(row, "publish_times", None) or [])
        ]
        publish_timezone = (
            getattr(row, "check_timezone", None) or DEFAULT_CHECK_TIMEZONE
        )
        max_clips = int(
            getattr(row, "max_clips_to_publish", 3)
            if getattr(row, "max_clips_to_publish", None) is not None
            else 3
        )
        raw_accounts = getattr(row, "target_account_ids", None)
        target_account_ids = (
            [str(x) for x in raw_accounts if isinstance(x, str) and x.strip()]
            if isinstance(raw_accounts, list)
            else []
        )
        webhook_url = getattr(row, "webhook_url", None)

        meta: Dict[str, Any] = {
            "processing_job_id": processing_job_id,
            "clip_length": clip_length,
            "caption_template": caption_template,
            "enqueued_at": datetime.now(timezone.utc).isoformat(),
            "url": url,
            "source_type": "youtube",
            "output_format": "vertical",
            "add_subtitles": add_subtitles,
            "source_watermark": source_watermark,
            **({"source_channel": source_channel} if source_channel else {}),
            **({"source_key": source_key} if source_key else {}),
        }
        if row is not None and getattr(row, "id", None):
            meta.update(
                {
                    "auto_clip_workflow_id": row.id,
                    "auto_sequential_queue": True,
                    "auto_publish_mode": publish_mode,
                    "auto_schedule_interval_minutes": schedule_interval,
                    "auto_initial_delay_minutes": initial_delay,
                    "auto_max_clips_to_publish": max_clips,
                    "auto_publish_times": publish_times,
                    "auto_publish_timezone": publish_timezone,
                    "auto_target_account_ids": target_account_ids,
                    **({"auto_webhook_url": webhook_url} if webhook_url else {}),
                }
            )

        await TaskRepository.save_source_metadata(self.db, task_id, meta)
        await self.queue_adapter.enqueue_processing_job(
            "process_video_task",
            processing_mode,
            task_id,
            url,
            "youtube",
            user_id,
            None,  # font_family
            None,  # font_size
            None,  # font_color
            caption_template,
            processing_mode,
            "vertical",
            add_subtitles,
            None,  # cleanup_settings
            clip_length,
            _job_id=processing_job_id,
        )

    def _advance(self, row: Any, entry: ChannelFeedEntry) -> None:
        """Mark the upload as handled so it is never clipped twice."""
        row.last_video_id = entry.video_id
        row.last_video_published_at = entry.published_at
        row.last_triggered_at = datetime.now(timezone.utc)


async def run_post_task_workflow_actions(
    db: AsyncSession,
    *,
    task_id: str,
    user_id: str,
    team_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute post-render auto-scheduling/publishing and/or zero-setup webhook delivery."""
    meta = await TaskRepository.load_source_metadata(db, task_id)
    if not isinstance(meta, dict):
        return {"ran": False}

    workflow_id = meta.get("auto_clip_workflow_id")
    publish_mode = str(meta.get("auto_publish_mode") or "off").strip().lower()
    schedule_interval = int(meta.get("auto_schedule_interval_minutes") or 120)
    initial_delay = int(meta.get("auto_initial_delay_minutes") or 0)
    publish_times = [str(value) for value in (meta.get("auto_publish_times") or [])]
    publish_timezone = str(
        meta.get("auto_publish_timezone") or DEFAULT_CHECK_TIMEZONE
    )
    max_clips = int(
        meta["auto_max_clips_to_publish"]
        if "auto_max_clips_to_publish" in meta and meta["auto_max_clips_to_publish"] is not None
        else 3
    )
    target_account_ids = meta.get("auto_target_account_ids") or []
    webhook_url = meta.get("auto_webhook_url")
    source_channel = meta.get("watermark_text") or meta.get("source_channel")

    # Refresh live settings from the workflow row if it still exists (so edits made
    # while the video was rendering take effect immediately).
    workflow_row = None
    if isinstance(workflow_id, str) and workflow_id:
        workflow_row = (
            await db.execute(
                select(AutoClipWorkflow).where(AutoClipWorkflow.id == workflow_id)
            )
        ).scalar_one_or_none()
        if workflow_row is not None:
            publish_mode = str(workflow_row.publish_mode or "off").strip().lower()
            schedule_interval = int(workflow_row.schedule_interval_minutes or 120)
            initial_delay = int(workflow_row.initial_delay_minutes or 0)
            publish_times = [
                str(value) for value in (workflow_row.publish_times or [])
            ]
            publish_timezone = (
                workflow_row.check_timezone or DEFAULT_CHECK_TIMEZONE
            )
            max_clips = int(
                workflow_row.max_clips_to_publish
                if workflow_row.max_clips_to_publish is not None
                else 3
            )
            target_account_ids = list(workflow_row.target_account_ids or [])
            webhook_url = workflow_row.webhook_url
            source_channel = (
                source_channel
                or workflow_row.channel_title
                or workflow_row.channel_handle
            )

    if publish_mode == "off" and not webhook_url:
        return {"ran": False}

    all_clips = await ClipRepository.get_clips_by_task(db, task_id)
    if not all_clips:
        return {"ran": False, "reason": "no_clips"}

    # Sort clips by viral score descending (best clips first), then clip_order
    sorted_clips = sorted(
        all_clips,
        key=lambda c: (
            -(float(c.get("viral_score") or 0.0)),
            int(c.get("clip_order") if c.get("clip_order") is not None else 999999),
        ),
    )
    selected_clips = sorted_clips[:max_clips] if max_clips > 0 else sorted_clips
    selected_clip_ids = [c["id"] for c in selected_clips]

    summary: Dict[str, Any] = {"ran": True, "selected_clips": len(selected_clip_ids)}

    # 1) Automatic Social / Buffer Publishing or Staggered Scheduling
    if publish_mode in {"scheduled", "immediate"} and selected_clip_ids:
        try:
            from .social_service import SocialService

            social = SocialService(db, get_config())
            pub_res = await social.auto_publish_clips(
                user_id,
                task_id=task_id,
                clip_ids=selected_clip_ids,
                social_account_ids=target_account_ids or None,
                mode="staggered" if publish_mode == "scheduled" else "now",
                interval_minutes=schedule_interval,
                initial_delay_minutes=initial_delay if publish_mode == "scheduled" else 0,
                publish_times=publish_times if publish_mode == "scheduled" else None,
                timezone_name=publish_timezone,
                team_id=team_id,
            )
            summary["social"] = {
                "posts_created": pub_res.get("total_posts", 0),
                "first_scheduled_for": pub_res.get("first_scheduled_for"),
                "last_scheduled_for": pub_res.get("last_scheduled_for"),
            }
            logger.info(
                "Workflow %s auto-published %s posts for task %s (mode=%s)",
                workflow_id,
                pub_res.get("total_posts", 0),
                task_id,
                publish_mode,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Workflow %s auto-publish failed on task %s: %s",
                workflow_id,
                task_id,
                exc,
            )
            summary["social_error"] = str(exc)
            if workflow_row is not None:
                workflow_row.last_error = _trim_error(f"Auto-Post Hinweis: {exc}")
                await db.commit()

    # 2) Zero-Setup HTTPS Webhook (Discord / n8n / Make / Telegram — no OAuth needed)
    if isinstance(webhook_url, str) and webhook_url.strip():
        try:
            from ..social.public_media import build_public_clip_url
            from .social_caption_service import fallback_social_post_metadata

            cfg = get_config()
            base_url = (cfg.app_base_url or "").rstrip("/")
            task_row = await TaskRepository.get_task_by_id(db, task_id)
            task_url = f"{base_url}/tasks/{task_id}" if base_url else None

            webhook_clips = []
            for clip in selected_clips:
                draft = fallback_social_post_metadata(
                    clip,
                    **({"source_channel": source_channel} if source_channel else {}),
                )
                webhook_clips.append(
                    {
                        "clip_id": clip["id"],
                        "title": draft.get("title") or clip.get("title"),
                        "caption": draft.get("caption"),
                        "hashtags": draft.get("hashtags") or [],
                        "duration": clip.get("duration"),
                        "viral_score": clip.get("viral_score"),
                        "public_video_url": build_public_clip_url(clip["id"], cfg),
                        "task_url": task_url,
                    }
                )

            payload = {
                "event": "supoclip.workflow.clips_ready",
                "workflow_id": workflow_id,
                "task_id": task_id,
                "task_url": task_url,
                "source_channel": source_channel,
                "source_url": meta.get("url"),
                "video_title": (task_row or {}).get("title"),
                "publish_mode": publish_mode,
                "clips": webhook_clips,
            }
            await run_in_thread(_post_webhook_sync, webhook_url.strip(), payload)
            summary["webhook"] = "delivered"
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Workflow %s webhook delivery failed for task %s: %s",
                workflow_id,
                task_id,
                exc,
            )
            summary["webhook_error"] = str(exc)

    return summary
