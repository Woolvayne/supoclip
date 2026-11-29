"""Fixed clock times for scheduled posts ("19:00", then "20:00", then …).

A workflow that clips a channel overnight usually wants its posts to land at
times viewers actually read them. Staggering by an interval can only say "one
hour apart from whenever the render finished"; these helpers turn a list of
wall-clock times into concrete UTC slots.
"""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta, timezone
from typing import Any, Iterable, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_PUBLISH_TIMEZONE = "UTC"
MAX_PUBLISH_TIMES = 24

_TIME_RE = re.compile(r"^\s*(\d{1,2})[:.](\d{2})\s*$")


def resolve_timezone(name: Optional[str]) -> ZoneInfo:
    """Return `name` as a timezone, falling back to UTC for anything unknown."""
    candidate = str(name or "").strip()
    if not candidate or candidate.upper() in {"UTC", "GMT", "Z"}:
        return ZoneInfo("UTC")
    try:
        return ZoneInfo(candidate)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def normalize_publish_times(raw: Any) -> List[str]:
    """Normalise ``"19:00, 20:00"`` / ``["19:00", "20:00"]`` to sorted ``HH:MM``."""
    if raw is None:
        return []
    if isinstance(raw, str):
        items: Iterable[Any] = re.split(r"[,;\s]+", raw)
    elif isinstance(raw, (list, tuple, set)):
        items = raw
    else:
        return []

    slots: List[time] = []
    for item in items:
        match = _TIME_RE.match(str(item or ""))
        if not match:
            continue
        hour, minute = int(match.group(1)), int(match.group(2))
        if hour > 23 or minute > 59:
            continue
        slots.append(time(hour=hour, minute=minute))

    unique = sorted({slot for slot in slots})
    return [slot.strftime("%H:%M") for slot in unique[:MAX_PUBLISH_TIMES]]


def next_publish_slots(
    publish_times: Any,
    count: int,
    *,
    timezone_name: Optional[str] = None,
    now: Optional[datetime] = None,
) -> List[datetime]:
    """Return the next `count` UTC datetimes that match the configured times.

    Each slot is the earliest configured time of day strictly after the previous
    one, starting after `now`. When the list runs out the schedule rolls into the
    following day, so three times and ten posts spread evenly over four days.
    """
    times = normalize_publish_times(publish_times)
    if not times or count <= 0:
        return []

    tz = resolve_timezone(timezone_name)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    cursor = current.astimezone(tz)

    parsed = [
        time(hour=int(value.split(":")[0]), minute=int(value.split(":")[1]))
        for value in times
    ]

    slots: List[datetime] = []
    for _ in range(count):
        upcoming = _next_after(parsed, cursor)
        slots.append(upcoming.astimezone(timezone.utc))
        cursor = upcoming
    return slots


def _next_after(times: List[time], cursor: datetime) -> datetime:
    """The first configured time strictly after `cursor` with room to schedule."""
    for slot in times:
        candidate = cursor.replace(
            hour=slot.hour, minute=slot.minute, second=0, microsecond=0
        )
        if candidate > cursor:
            return candidate
    # Every time has passed today: take the first one tomorrow.
    first = times[0]
    tomorrow = cursor + timedelta(days=1)
    return tomorrow.replace(hour=first.hour, minute=first.minute, second=0, microsecond=0)
