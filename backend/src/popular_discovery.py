"""Find the most popular videos on YouTube — without an API key, OAuth or quota.

The autopilot needs two keyless sources:

* a channel's *Popular* tab (``/videos?view=0&sort=p``), and
* YouTube's trending feed for a language/region (``/feed/trending?gl=DE&hl=de``).
  That feed is per country; ``gl`` comes from the language map below.

Both pages embed ``ytInitialData``. YouTube renames its renderer objects every
few months (``videoRenderer`` → ``richItemRenderer`` → ``lockupViewModel``), so
instead of matching one exact path this module walks the whole tree and reads
any node that looks like a video: an id plus a title. Whatever is missing
(group, views, length) stays ``None``; the caller ranks by views when it has
them and falls back to feed order when it does not.

Everything here is synchronous network I/O or pure parsing; async callers wrap
it with ``run_in_thread``, exactly like :mod:`src.youtube_channels`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .youtube_channels import (
    ChannelFeedError,
    _YT_INITIAL_DATA_RE,
    _http_get,
    _text_from_yt_node,
    fetch_channel_feed,
)

MAX_CANDIDATES = 40

# Language -> (interface language, country whose trending feed to read).
# The trending page is per country, so a language pick always maps to the
# country where that language is the default (German -> Germany, and so on).
LANGUAGE_REGIONS: Dict[str, Tuple[str, str]] = {
    "de": ("de", "DE"),
    "en": ("en", "US"),
    "es": ("es", "ES"),
    "pt": ("pt", "BR"),
    "id": ("id", "ID"),
    "zh": ("zh-Hans", "CN"),
    "fr": ("fr", "FR"),
    "it": ("it", "IT"),
    "tr": ("tr", "TR"),
    "pl": ("pl", "PL"),
    "ru": ("ru", "RU"),
    "ar": ("ar", "EG"),
    "hi": ("hi", "IN"),
    "ja": ("ja", "JP"),
    "ko": ("ko", "KR"),
    "nl": ("nl", "NL"),
}

LANGUAGE_LABELS = {
    "de": "Deutsch",
    "en": "English",
    "es": "Español",
    "pt": "Português",
    "id": "Bahasa Indonesia",
    "zh": "中文",
    "fr": "Français",
    "it": "Italiano",
    "tr": "Türkçe",
    "pl": "Polski",
    "ru": "Русский",
    "ar": "العربية",
    "hi": "हिन्दी",
    "ja": "日本語",
    "ko": "한국어",
    "nl": "Nederlands",
}

# Words that mark a metadata line as a view counter, across the languages the
# app ships plus the big ones. A number without one of these is never views.
_VIEW_WORDS = (
    "view",
    "views",
    "aufruf",
    "visualiza",
    "tayangan",
    "ditonton",
    "观看",
    "觀看",
    "просмотр",
    "görüntülenme",
    "izlenme",
    "wyświetl",
    "просмотр",
    "lượt xem",
    "ครั้ง",
    "مشاهدة",
    "बार देखा",
    "回視聴",
    "조회",
    "weergaven",
    "keer bekeken",
    "visualizzazioni",
    "vues",
    "просмотров",
)

_NUMBER_RE = re.compile(r"(\d+(?:[.,]\d+)*)\s*([KkMmBb千万億])?")
_DURATION_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
# "vor 2 Tagen" / "2 days ago" / "hace 3 días" / "2 天前" - only used to find the
# publish-age line between the channel name and the view count.
_AGE_WORDS_RE = re.compile(
    r"(ago|vor\s+\d|hace|atrás|atras|atrãs|yang lalu|\d\s*(天|時間|小时|時間|前)|전|trước|قبل|पहले|geleden|fa|il y a|temu lalu)",
    re.IGNORECASE,
)

_SUFFIX_FACTORS = {
    "k": 1_000,
    "m": 1_000_000,
    "b": 1_000_000_000,
    "千": 1_000,
    "万": 10_000,
    "億": 100_000_000,
}


class PopularDiscoveryError(Exception):
    """A popular/trending list could not be read."""


@dataclass
class PopularVideo:
    """One candidate from a popular/trending list."""

    video_id: str
    title: str
    channel: Optional[str] = None
    views: Optional[int] = None
    duration_seconds: Optional[int] = None
    published_text: Optional[str] = None
    thumbnail_url: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "video_id": self.video_id,
            "title": self.title,
            "channel": self.channel,
            "views": self.views,
            "duration_seconds": self.duration_seconds,
            "published_text": self.published_text,
            "thumbnail_url": self.thumbnail_url,
            "watch_url": f"https://www.youtube.com/watch?v={self.video_id}",
        }


def normalize_language(value: Optional[str]) -> str:
    """``de-DE`` / ``DE`` / ``deutsch`` -> ``de``; unknown values stay as given."""
    candidate = (value or "").strip().lower().replace("_", "-")
    if not candidate:
        return ""
    base = candidate.split("-", 1)[0]
    if base == "zh":
        return "zh"
    return base if base in LANGUAGE_REGIONS else base


def region_for_language(language: Optional[str]) -> Tuple[str, str]:
    """Interface language and country for a trending read."""
    base = normalize_language(language) or "en"
    return LANGUAGE_REGIONS.get(base, (base or "en", "US"))


def parse_count(value: Optional[str]) -> Optional[int]:
    """Read ``1,2 Mio. Aufrufe`` / ``1.2M views`` / ``12K views`` as an int.

    Only strings that name views at all are accepted, so a duration or a date
    never turns into a view count. Suffixes (K/M/B, 千/万/億) and the words
    YouTube prints next to them in German (``Tsd.``/``Mio.``/``Mrd.``) both work.
    """
    if not value:
        return None
    text = str(value).strip().lower()
    if not any(word in text for word in _VIEW_WORDS):
        return None
    match = _NUMBER_RE.search(text)
    if not match:
        return None

    raw, suffix = match.group(1), (match.group(2) or "").lower()
    rest = text[match.end() :].strip()
    # Thousands separators: 1.234 / 1,234 / 1.234.567. Everything else is a
    # decimal comma (1,2 Mio.) or a decimal point (1.2M).
    raw = re.sub(r"[.,](?=\d{3}(?:\D|$))", "", raw)
    try:
        number = float(raw.replace(",", "."))
    except ValueError:
        return None

    factor = 1
    if suffix in _SUFFIX_FACTORS:
        factor = _SUFFIX_FACTORS[suffix]
    elif rest.startswith(("mrd", "billion")):
        factor = 1_000_000_000
    elif rest.startswith(("mio", "million", "millón", "milhão", "juta")):
        factor = 1_000_000
    elif rest.startswith(("tsd", "thousand", "ribu", "mil", "nghìn")):
        factor = 1_000
    return int(number * factor)


def parse_duration_label(value: Optional[str]) -> Optional[int]:
    """``12:34`` -> 754, ``1:02:03`` -> 3723, anything else -> None."""
    if not value:
        return None
    match = _DURATION_RE.match(str(value).strip())
    if not match:
        return None
    first, second, third = match.group(1), match.group(2), match.group(3)
    if third is None:
        return int(first) * 60 + int(second)
    return int(first) * 3600 + int(second) * 60 + int(third)


def _thumbnail(video_id: str) -> str:
    return f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg"


def _first_text(*candidates: Any) -> Optional[str]:
    for candidate in candidates:
        if isinstance(candidate, dict) and isinstance(candidate.get("content"), str):
            text: Optional[str] = candidate["content"]
        else:
            text = _text_from_yt_node(candidate) if isinstance(candidate, dict) else candidate
        if isinstance(text, str) and text.strip():
            return text.strip()
    return None


def _metadata_parts(node: Any) -> List[str]:
    """Every short text line inside a node (``{"text": {"content": ...}}``)."""
    found: List[str] = []

    def walk(value: Any, depth: int = 0) -> None:
        if depth > 12:
            return
        if isinstance(value, dict):
            for key, child in value.items():
                if key in {"content", "simpleText", "text", "label"} and isinstance(child, str):
                    found.append(child)
                else:
                    walk(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                walk(child, depth + 1)

    walk(node)
    return found


def _video_from_renderer(renderer: Dict[str, Any]) -> Optional[PopularVideo]:
    """Read a legacy ``videoRenderer``/``gridVideoRenderer``-style node."""
    video_id = renderer.get("videoId")
    if not isinstance(video_id, str) or len(video_id.strip()) != 11:
        return None
    title = _first_text(renderer.get("title"), renderer.get("headline"))
    if not title:
        return None
    channel = _first_text(
        renderer.get("ownerText"),
        renderer.get("longBylineText"),
        renderer.get("shortBylineText"),
        renderer.get("channelName"),
    )
    views = parse_count(
        _first_text(renderer.get("viewCountText"), renderer.get("shortViewCountText"))
    )
    duration = parse_duration_label(_first_text(renderer.get("lengthText")))
    published = _first_text(
        renderer.get("publishedTimeText"), renderer.get("videoInfo")
    )
    return PopularVideo(
        video_id=video_id.strip(),
        title=title,
        channel=channel,
        views=views,
        duration_seconds=duration,
        published_text=published,
        thumbnail_url=_thumbnail(video_id.strip()),
    )


def _video_from_lockup(lockup: Dict[str, Any]) -> Optional[PopularVideo]:
    """Read a modern ``lockupViewModel`` (used by the trending and channel tabs)."""
    video_id = lockup.get("contentId")
    if not isinstance(video_id, str):
        return None
    video_id = video_id.strip()
    # YouTube video ids are 11 characters; longer ids are playlists/mixes.
    if len(video_id) != 11:
        return None

    metadata_root = lockup.get("metadata") or {}
    title: Optional[str] = None
    rows: Any = None
    if isinstance(metadata_root, dict):
        lockup_meta = metadata_root.get("lockupMetadataViewModel") or {}
        if isinstance(lockup_meta, dict):
            title = _first_text(lockup_meta.get("title"))
            rows = lockup_meta.get("metadata")

    parts = [part.strip() for part in _metadata_parts(rows) if part.strip()]
    views = next((value for value in (parse_count(part) for part in parts) if value is not None), None)
    channel = next(
        (
            part
            for part in parts
            if parse_count(part) is None and not _AGE_WORDS_RE.search(part) and len(part) <= 120
        ),
        None,
    )
    published = next((part for part in parts if _AGE_WORDS_RE.search(part)), None)

    duration = None
    for part in _metadata_parts(lockup.get("thumbnail") or {}):
        duration = parse_duration_label(part)
        if duration is not None:
            break

    if not title:
        return None
    return PopularVideo(
        video_id=video_id,
        title=title,
        channel=channel,
        views=views,
        duration_seconds=duration,
        published_text=published,
        thumbnail_url=_thumbnail(video_id),
    )


_VIDEO_RENDERER_KEYS = {
    "videoRenderer",
    "gridVideoRenderer",
    "compactVideoRenderer",
    "playlistVideoRenderer",
    "richItemRenderer",
    "reelItemRenderer",
}


def _walk_videos(node: Any, out: List[PopularVideo], seen: set) -> None:
    """Collect every video card anywhere in the tree, in page order.

    Recursion has to descend into lists as well: the interesting items always
    sit inside ``{"...": [{"videoRenderer": {...}}]}`` somewhere.
    """
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(value, dict):
                video: Optional[PopularVideo] = None
                if key in _VIDEO_RENDERER_KEYS:
                    video = _video_from_renderer(value)
                elif key == "lockupViewModel":
                    video = _video_from_lockup(value)
                if video is not None and video.video_id not in seen:
                    seen.add(video.video_id)
                    out.append(video)
            _walk_videos(value, out, seen)
    elif isinstance(node, list):
        for item in node:
            _walk_videos(item, out, seen)


def parse_popular_videos(html: str, limit: int = MAX_CANDIDATES) -> List[PopularVideo]:
    """Every video card in a YouTube page, in page order (i.e. by popularity)."""
    match = _YT_INITIAL_DATA_RE.search(html or "")
    if not match:
        return []
    import json

    try:
        payload = json.loads(match.group(1))
    except json.JSONDecodeError:
        return []
    out: List[PopularVideo] = []
    _walk_videos(payload, out, set())
    return out[: max(1, limit)]


def rank_by_popularity(
    videos: Iterable[PopularVideo], *, min_seconds: int = 0, limit: int = MAX_CANDIDATES
) -> List[PopularVideo]:
    """Long-enough videos first by views, then the rest in feed order.

    YouTube's own Popular tab is already sorted; the sort only matters for the
    trending feed, which mixes Shorts, music videos and hour-long streams.
    """
    usable = [v for v in videos if (v.duration_seconds or 0) >= min_seconds]
    ranked = sorted(
        usable,
        key=lambda v: (-(v.views or 0), v.duration_seconds or 0),
    )
    return ranked[: max(1, limit)]


def _get(url: str) -> str:
    try:
        response = _http_get(url)
    except ChannelFeedError as exc:
        raise PopularDiscoveryError(str(exc)) from exc
    if response.status_code >= 400:
        raise PopularDiscoveryError(
            f"YouTube returned {response.status_code} for {url}"
        )
    return response.text


def fetch_channel_popular(
    channel: str, limit: int = MAX_CANDIDATES
) -> List[PopularVideo]:
    """A channel's most popular videos, keyless.

    ``channel`` may be a channel id, a ``/@handle``, a channel URL or a plain
    handle. Falls back to the RSS upload feed if YouTube returns a page we
    cannot read, so the autopilot never goes dark because of a markup change.
    """
    cleaned = (channel or "").strip()
    if not cleaned:
        raise PopularDiscoveryError("No channel given.")

    channel_id: Optional[str] = cleaned if (cleaned.startswith("UC") and len(cleaned) == 24) else None
    if channel_id is None and "youtube.com/channel/" in cleaned:
        match = re.search(r"youtube\.com/channel/(UC[A-Za-z0-9_-]{22})", cleaned)
        channel_id = match.group(1) if match else None

    if channel_id:
        base = f"https://www.youtube.com/channel/{channel_id}"
    else:
        handle = cleaned
        if "youtube.com" in handle:
            match = re.search(
                r"youtube\.com/(@[A-Za-z0-9_.-]+|c/[A-Za-z0-9_.-]+|user/[A-Za-z0-9_.-]+)",
                handle,
            )
            if match:
                handle = match.group(1)
        if not handle.startswith(("@", "c/", "user/")):
            handle = f"@{handle.lstrip('@')}"
        base = f"https://www.youtube.com/{handle}"

    last_error: Optional[Exception] = None
    try:
        html = _get(f"{base}/videos?view=0&sort=p&flow=grid")
        videos = parse_popular_videos(html, limit=MAX_CANDIDATES)
        if videos:
            return videos[: max(1, limit)]
        last_error = PopularDiscoveryError("YouTube returned no video cards.")
    except PopularDiscoveryError as exc:
        last_error = exc

    # Last resort: the public upload feed (newest first, no view counts).
    if channel_id:
        try:
            title, entries = fetch_channel_feed(channel_id)
        except ChannelFeedError as exc:
            raise PopularDiscoveryError(str(exc)) from exc
        videos = [
            PopularVideo(
                video_id=entry.video_id,
                title=entry.title,
                channel=title,
                thumbnail_url=getattr(entry, "thumbnail_url", None)
                or _thumbnail(entry.video_id),
            )
            for entry in entries
        ]
        if videos:
            return videos[: max(1, limit)]

    raise PopularDiscoveryError(
        str(last_error) if last_error else "Could not read this channel's popular videos."
    )


def fetch_language_trending(
    language: str, limit: int = MAX_CANDIDATES
) -> List[PopularVideo]:
    """YouTube's trending videos for a language/region, keyless."""
    hl, gl = region_for_language(language)
    urls = (
        f"https://www.youtube.com/feed/trending?gl={gl}&hl={hl}&persist_gl=1&persist_hl=1",
        f"https://www.youtube.com/?gl={gl}&hl={hl}",
    )
    last_error: Optional[Exception] = None
    for url in urls:
        try:
            html = _get(url)
        except PopularDiscoveryError as exc:
            last_error = exc
            continue
        videos = parse_popular_videos(html, limit=MAX_CANDIDATES)
        if videos:
            return videos
        last_error = PopularDiscoveryError("YouTube returned no trending cards.")
    raise PopularDiscoveryError(
        str(last_error) if last_error else "Could not read the trending page."
    )


def discover(
    source: Dict[str, Any],
    *,
    limit: int = MAX_CANDIDATES,
    min_seconds: int = 0,
) -> List[PopularVideo]:
    """Resolve one autopilot source dict (``{"type": ..., "value": ...}``)."""
    kind = str(source.get("type") or "").strip().lower()
    value = str(source.get("value") or "").strip()
    if kind == "channel":
        videos = fetch_channel_popular(value, limit=MAX_CANDIDATES)
        return rank_by_popularity(videos, min_seconds=min_seconds, limit=limit)
    if kind == "language":
        videos = fetch_language_trending(value, limit=MAX_CANDIDATES)
        return rank_by_popularity(videos, min_seconds=min_seconds, limit=limit)
    raise PopularDiscoveryError(f"Unknown source type: {kind or 'empty'}")
