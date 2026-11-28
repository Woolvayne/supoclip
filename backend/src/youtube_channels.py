"""Watch YouTube channels for new uploads — 100% without Google API keys or OAuth.

The auto-clip feature resolves handles (`@name` or bare `name`), channel URLs,
video URLs, and free-text channel searches using public YouTube pages (with EU
consent-bypass cookies) and polls a channel's public Atom/RSS feed. No Google
Cloud project, no YouTube Data API key, and no quota are required.

Everything here is synchronous network I/O or pure parsing; async callers wrap
it with ``run_in_thread``.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

ATOM_NS = "{http://www.w3.org/2005/Atom}"
YT_NS = "{http://www.youtube.com/xml/schemas/2015}"
MEDIA_NS = "{http://search.yahoo.com/mrss/}"

_CHANNEL_ID_RE = re.compile(r"UC[A-Za-z0-9_-]{22}")
_CHANNEL_URL_ID_RE = re.compile(r"youtube\.com/channel/(UC[A-Za-z0-9_-]{22})")
# Present in the initial HTML of @handle, /c/, /user/, and /watch?v= pages.
_PAGE_CHANNEL_ID_PATTERNS = (
    re.compile(r'"externalId":"(UC[A-Za-z0-9_-]{22})"'),
    re.compile(r'"browseId":"(UC[A-Za-z0-9_-]{22})"'),
    re.compile(r'"channelId":"(UC[A-Za-z0-9_-]{22})"'),
    _CHANNEL_URL_ID_RE,
)

_META_OG_IMAGE_RE = re.compile(
    r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_META_OG_TITLE_RE = re.compile(
    r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_META_OG_DESC_RE = re.compile(
    r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_CANONICAL_HANDLE_PATTERNS = (
    re.compile(r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\']https?://[^/"\']+/(@[A-Za-z0-9_.-]+)["\']'),
    re.compile(r'"vanityChannelUrl":"https?://[^/"]+/(@[A-Za-z0-9_.-]+)"'),
    re.compile(r'"canonicalBaseUrl":"(/(@[A-Za-z0-9_.-]+))"'),
)
_SUBSCRIBER_PATTERNS = (
    re.compile(r'"subscriberCountText":\{"simpleText":"([^"]+)"\}'),
    re.compile(
        r'"content":"([0-9][0-9.,\s]*(?:[KMBkmb]|Mio\.?|Tsd\.?|Mrd\.?)?\s*(?:subscribers|subscriber|Abonnenten|Abonnent))"'
    ),
)
_YT_INITIAL_DATA_RE = re.compile(
    r"(?:var\s+ytInitialData|window\[['\"]ytInitialData['\"]\])\s*=\s*(\{.*?\});\s*</script>",
    re.DOTALL,
)

_KNOWN_YOUTUBE_HOSTS = (
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
)

_FETCH_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9,de;q=0.8",
}
# Bypasses YouTube's EU/GDPR consent wall ("consent.youtube.com") on European VPS IPs
# without needing any Google account or login session.
_FETCH_COOKIES = {
    "SOCS": "CAISHAgCEhJnd3NfMjAyNDAxMDEtMF9SQzIaAmVuIAEaBgiA_LyaBg",
    "CONSENT": "YES+cb.20240101-00-p0.en+FX+999",
}
_FETCH_TIMEOUT = (10, 20)

_PIPED_FALLBACK_INSTANCES = (
    "https://pipedapi.kavin.rocks",
    "https://api.piped.private.coffee",
)


class ChannelResolutionError(Exception):
    """The URL or handle does not point at a findable YouTube channel."""


class ChannelFeedError(Exception):
    """The channel's upload feed could not be fetched or parsed."""


@dataclass(frozen=True)
class ChannelFeedEntry:
    video_id: str
    title: str
    published_at: datetime
    thumbnail_url: Optional[str] = None
    views: Optional[int] = None


@dataclass(frozen=True)
class ChannelSearchCandidate:
    channel_id: str
    channel_title: str
    channel_handle: Optional[str] = None
    channel_url: str = ""
    avatar_url: Optional[str] = None
    subscriber_text: Optional[str] = None
    description: Optional[str] = None


@dataclass(frozen=True)
class ResolvedChannel:
    channel_id: str
    channel_title: Optional[str]
    entries: List[ChannelFeedEntry] = field(default_factory=list)  # newest first
    channel_handle: Optional[str] = None
    channel_url: Optional[str] = None
    avatar_url: Optional[str] = None
    subscriber_text: Optional[str] = None
    description: Optional[str] = None


def _looks_like_url_without_scheme(value: str) -> bool:
    lowered = value.lower()
    if any(lowered.startswith(host) for host in _KNOWN_YOUTUBE_HOSTS):
        return True
    if "/" in value:
        first_part = value.split("/", 1)[0].lower()
        if "." in first_part and not first_part.startswith("@"):
            return True
    return False


def normalize_channel_url(url: str) -> str:
    """Turn ``@handle``, bare ``handle``, ``UC…`` id, or host-less path into a full YouTube URL."""
    cleaned = (url or "").strip()
    if not cleaned:
        raise ChannelResolutionError("Enter a YouTube channel handle or link.")
    if _CHANNEL_ID_RE.fullmatch(cleaned):
        return f"https://www.youtube.com/channel/{cleaned}"
    if cleaned.startswith("@"):
        handle_part = cleaned.split("/", 1)[0]
        return f"https://www.youtube.com/{handle_part}"
    if "://" in cleaned:
        return cleaned
    if _looks_like_url_without_scheme(cleaned):
        return f"https://{cleaned}"
    # Bare handle without @ (e.g. "MrBeast", "Papaplatte", "mr.beast")
    if " " not in cleaned and "/" not in cleaned:
        return f"https://www.youtube.com/@{cleaned}"
    return f"https://{cleaned}"


def channel_id_from_url(url: str) -> Optional[str]:
    """The channel id in a /channel/UC… URL, or None for handles and custom URLs."""
    match = _CHANNEL_URL_ID_RE.search(url or "")
    return match.group(1) if match else None


def channel_id_from_page_html(html: str) -> Optional[str]:
    """The channel id embedded in a channel or video page's initial HTML."""
    for pattern in _PAGE_CHANNEL_ID_PATTERNS:
        match = pattern.search(html or "")
        if match:
            candidate = match.group(1)
            if _CHANNEL_ID_RE.fullmatch(candidate):
                return candidate
    return None


def _normalize_avatar_url(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    cleaned = html_lib.unescape(url.strip())
    if cleaned.startswith("//"):
        cleaned = f"https:{cleaned}"
    if cleaned.startswith(("http://", "https://")):
        return cleaned
    return None


def extract_channel_page_metadata(html: str) -> Dict[str, Optional[str]]:
    """Extract avatar, @handle, title, subscriber count, and description from channel HTML."""
    if not html:
        return {
            "avatar_url": None,
            "channel_handle": None,
            "channel_title": None,
            "subscriber_text": None,
            "description": None,
        }

    avatar_match = _META_OG_IMAGE_RE.search(html)
    avatar_url = _normalize_avatar_url(avatar_match.group(1) if avatar_match else None)

    title_match = _META_OG_TITLE_RE.search(html)
    raw_title = html_lib.unescape(title_match.group(1)).strip() if title_match else None
    if raw_title and raw_title.endswith(" - YouTube"):
        raw_title = raw_title[: -len(" - YouTube")].strip()

    desc_match = _META_OG_DESC_RE.search(html)
    description = html_lib.unescape(desc_match.group(1)).strip() if desc_match else None

    handle: Optional[str] = None
    for pat in _CANONICAL_HANDLE_PATTERNS:
        m = pat.search(html)
        if m:
            candidate = m.group(m.lastindex or 1)
            if candidate.startswith("/@"):
                candidate = candidate[1:]
            if candidate.startswith("@"):
                handle = urllib.parse.unquote(candidate)
                break

    subscriber_text: Optional[str] = None
    for pat in _SUBSCRIBER_PATTERNS:
        m = pat.search(html)
        if m:
            subscriber_text = html_lib.unescape(m.group(1)).strip()
            break

    return {
        "avatar_url": avatar_url,
        "channel_handle": handle,
        "channel_title": raw_title or None,
        "subscriber_text": subscriber_text,
        "description": description or None,
    }


def feed_url(channel_id: str) -> str:
    return f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"


def default_video_thumbnail(video_id: str) -> str:
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


def _parse_published(value: str) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def parse_channel_feed(xml_text: str) -> Tuple[Optional[str], List[ChannelFeedEntry]]:
    """Channel title and upload entries (newest first) from a feed's XML."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ChannelFeedError(f"Could not parse the channel feed: {exc}") from exc

    title = (root.findtext(f"{ATOM_NS}title") or "").strip() or None
    entries: List[ChannelFeedEntry] = []
    for entry in root.findall(f"{ATOM_NS}entry"):
        video_id = (entry.findtext(f"{YT_NS}videoId") or "").strip()
        if not video_id:
            raw_id = (entry.findtext(f"{ATOM_NS}id") or "").strip()
            if raw_id.startswith("yt:video:"):
                video_id = raw_id[len("yt:video:") :]
        published = _parse_published(entry.findtext(f"{ATOM_NS}published") or "")
        if not video_id or published is None:
            continue
        vid = video_id[:32]
        entry_title = (entry.findtext(f"{ATOM_NS}title") or "").strip()

        thumb_url: Optional[str] = None
        views: Optional[int] = None
        media_group = entry.find(f"{MEDIA_NS}group")
        if media_group is not None:
            thumb_el = media_group.find(f"{MEDIA_NS}thumbnail")
            if thumb_el is not None and thumb_el.attrib.get("url"):
                thumb_url = thumb_el.attrib["url"].strip()
            comm_el = media_group.find(f"{MEDIA_NS}community")
            if comm_el is not None:
                stats_el = comm_el.find(f"{MEDIA_NS}statistics")
                if stats_el is not None and stats_el.attrib.get("views"):
                    try:
                        views = int(stats_el.attrib["views"])
                    except ValueError:
                        views = None

        entries.append(
            ChannelFeedEntry(
                video_id=vid,
                title=entry_title,
                published_at=published,
                thumbnail_url=thumb_url or default_video_thumbnail(vid),
                views=views,
            )
        )

    entries.sort(key=lambda item: item.published_at, reverse=True)
    return title, entries


def select_new_entries(
    entries: List[ChannelFeedEntry],
    last_video_id: Optional[str],
    last_video_published_at: Optional[datetime],
) -> List[ChannelFeedEntry]:
    """Entries to clip, oldest first.

    ``entries`` is newest first. A workflow that never saw the channel
    (no video id and no published cutoff) gets nothing: the caller records the
    current newest video instead of clipping the channel's backlog. When the
    marker video vanished from the feed (deleted, or older than the feed
    keeps), the published cutoff decides instead.
    """
    if not entries:
        return []

    newest_first = list(entries)
    if last_video_id:
        for index, entry in enumerate(newest_first):
            if entry.video_id == last_video_id:
                return list(reversed(newest_first[:index]))
        if last_video_published_at is None:
            return []
    elif last_video_published_at is None:
        return []

    cutoff = last_video_published_at
    if cutoff.tzinfo is None:
        cutoff = cutoff.replace(tzinfo=timezone.utc)
    fresh = [entry for entry in newest_first if entry.published_at > cutoff]
    return list(reversed(fresh))


def _http_get(url: str) -> requests.Response:
    try:
        response = requests.get(
            url,
            headers=_FETCH_HEADERS,
            cookies=_FETCH_COOKIES,
            timeout=_FETCH_TIMEOUT,
            allow_redirects=True,
        )
    except requests.RequestException as exc:
        raise ChannelFeedError(f"Could not reach YouTube: {exc}") from exc
    return response


def fetch_channel_feed(channel_id: str) -> Tuple[Optional[str], List[ChannelFeedEntry]]:
    """Fetch and parse the channel's upload feed (title + entries, newest first)."""
    response = _http_get(feed_url(channel_id))
    if response.status_code == 404:
        raise ChannelFeedError("This channel has no public upload feed.")
    if response.status_code >= 400:
        raise ChannelFeedError(
            f"YouTube returned {response.status_code} for the channel feed."
        )
    return parse_channel_feed(response.text)


def _text_from_yt_node(node: Any) -> Optional[str]:
    if not isinstance(node, dict):
        return None
    if isinstance(node.get("simpleText"), str):
        return node["simpleText"].strip()
    runs = node.get("runs")
    if isinstance(runs, list):
        joined = "".join(
            part.get("text", "") for part in runs if isinstance(part, dict)
        ).strip()
        return joined or None
    return None


def _collect_channel_renderers(node: Any, out: List[Dict[str, Any]]) -> None:
    if isinstance(node, dict):
        cr = node.get("channelRenderer")
        if isinstance(cr, dict) and isinstance(cr.get("channelId"), str):
            out.append(cr)
        for value in node.values():
            _collect_channel_renderers(value, out)
    elif isinstance(node, list):
        for item in node:
            _collect_channel_renderers(item, out)


def _parse_search_candidates_from_html(html: str, limit: int = 6) -> List[ChannelSearchCandidate]:
    match = _YT_INITIAL_DATA_RE.search(html or "")
    if not match:
        return []
    try:
        data = json.loads(match.group(1))
    except Exception:
        return []

    renderers: List[Dict[str, Any]] = []
    _collect_channel_renderers(data, renderers)

    seen = set()
    results: List[ChannelSearchCandidate] = []
    for cr in renderers:
        cid = (cr.get("channelId") or "").strip()
        if not _CHANNEL_ID_RE.fullmatch(cid) or cid in seen:
            continue
        seen.add(cid)

        title = _text_from_yt_node(cr.get("title")) or cid
        base_url = (
            cr.get("navigationEndpoint", {})
            .get("browseEndpoint", {})
            .get("canonicalBaseUrl")
            or ""
        ).strip()

        sub_text_a = _text_from_yt_node(cr.get("subscriberCountText"))
        sub_text_b = _text_from_yt_node(cr.get("videoCountText"))

        handle: Optional[str] = None
        if base_url.startswith("/@"):
            handle = urllib.parse.unquote(base_url[1:])
        elif sub_text_a and sub_text_a.startswith("@"):
            handle = sub_text_a

        subscriber_text: Optional[str] = None
        for candidate_sub in (sub_text_b, sub_text_a):
            if candidate_sub and not candidate_sub.startswith("@"):
                subscriber_text = candidate_sub
                break

        thumbs = cr.get("thumbnail", {}).get("thumbnails") or []
        avatar_url = None
        if isinstance(thumbs, list) and thumbs:
            last_thumb = thumbs[-1]
            if isinstance(last_thumb, dict):
                avatar_url = _normalize_avatar_url(last_thumb.get("url"))

        desc = _text_from_yt_node(cr.get("descriptionSnippet"))
        canonical_url = (
            f"https://www.youtube.com/{handle}"
            if handle
            else f"https://www.youtube.com/channel/{cid}"
        )

        results.append(
            ChannelSearchCandidate(
                channel_id=cid,
                channel_title=title,
                channel_handle=handle,
                channel_url=canonical_url,
                avatar_url=avatar_url,
                subscriber_text=subscriber_text,
                description=desc,
            )
        )
        if len(results) >= limit:
            break
    return results


def _search_piped_fallback(query: str, limit: int = 6) -> List[ChannelSearchCandidate]:
    encoded = urllib.parse.quote_plus(query)
    for base in _PIPED_FALLBACK_INSTANCES:
        try:
            resp = requests.get(
                f"{base}/search?q={encoded}&filter=channels",
                headers={"User-Agent": _FETCH_HEADERS["User-Agent"]},
                timeout=(5, 8),
            )
            if resp.status_code >= 400:
                continue
            payload = resp.json()
            items = payload.get("items") if isinstance(payload, dict) else None
            if not isinstance(items, list):
                continue
            out: List[ChannelSearchCandidate] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                url_path = str(item.get("url") or "")
                cid_match = _CHANNEL_ID_RE.search(url_path)
                if not cid_match:
                    continue
                cid = cid_match.group(0)
                name = str(item.get("name") or cid).strip()
                subs = item.get("subscribers")
                sub_str = f"{subs:,} subscribers" if isinstance(subs, int) and subs > 0 else None
                out.append(
                    ChannelSearchCandidate(
                        channel_id=cid,
                        channel_title=name,
                        channel_handle=None,
                        channel_url=f"https://www.youtube.com/channel/{cid}",
                        avatar_url=_normalize_avatar_url(item.get("thumbnail")),
                        subscriber_text=sub_str,
                        description=str(item.get("description") or "").strip() or None,
                    )
                )
                if len(out) >= limit:
                    break
            if out:
                return out
        except Exception:
            continue
    return []


def search_youtube_channels(query: str, limit: int = 6) -> List[ChannelSearchCandidate]:
    """Search YouTube channels by name or @handle with zero API keys."""
    cleaned = (query or "").strip()
    if not cleaned:
        return []
    encoded = urllib.parse.quote_plus(cleaned)
    # sp=EgIQAg%3D%3D filters YouTube results specifically to channels.
    search_url = f"https://www.youtube.com/results?search_query={encoded}&sp=EgIQAg%253D%253D"
    try:
        response = _http_get(search_url)
        if response.status_code < 400:
            candidates = _parse_search_candidates_from_html(response.text, limit=limit)
            if candidates:
                return candidates
    except ChannelFeedError:
        pass
    return _search_piped_fallback(cleaned, limit=limit)


def resolve_channel(url: str, *, include_page_metadata: bool = False) -> ResolvedChannel:
    """Resolve a channel handle, name, or URL to its id, metadata, and current uploads.

    Raises ``ChannelResolutionError`` when no channel is behind the input and
    ``ChannelFeedError`` when the channel exists but its feed cannot be read.
    """
    raw = (url or "").strip()
    if not raw:
        raise ChannelResolutionError("Enter a YouTube channel handle or link.")

    # Free-text channel name with spaces (e.g. "Lex Fridman" or "Monte Highlights")
    if " " in raw and "://" not in raw:
        candidates = search_youtube_channels(raw, limit=3)
        if not candidates:
            raise ChannelResolutionError(f"Couldn't find a YouTube channel matching “{raw}”.")
        top = candidates[0]
        title, entries = fetch_channel_feed(top.channel_id)
        return ResolvedChannel(
            channel_id=top.channel_id,
            channel_title=top.channel_title or title,
            entries=entries,
            channel_handle=top.channel_handle,
            channel_url=top.channel_url or watch_url(top.channel_id),
            avatar_url=top.avatar_url,
            subscriber_text=top.subscriber_text,
            description=top.description,
        )

    cleaned = normalize_channel_url(raw)
    channel_id = channel_id_from_url(cleaned)
    page_meta: Dict[str, Optional[str]] = {
        "avatar_url": None,
        "channel_handle": None,
        "channel_title": None,
        "subscriber_text": None,
        "description": None,
    }

    if channel_id is None:
        response = _http_get(cleaned)
        if response.status_code < 400:
            channel_id = channel_id_from_page_html(response.text)
            page_meta = extract_channel_page_metadata(response.text)

        # Smart fallback: if @handle didn't resolve directly (e.g. user typed "@Monte"
        # when the real handle is "@MontanaBlack88"), search channels by keyword!
        if channel_id is None and "://" not in raw and "/" not in raw:
            candidates = search_youtube_channels(raw.lstrip("@"), limit=3)
            if candidates:
                top = candidates[0]
                title, entries = fetch_channel_feed(top.channel_id)
                return ResolvedChannel(
                    channel_id=top.channel_id,
                    channel_title=top.channel_title or title,
                    entries=entries,
                    channel_handle=top.channel_handle,
                    channel_url=top.channel_url or watch_url(top.channel_id),
                    avatar_url=top.avatar_url,
                    subscriber_text=top.subscriber_text,
                    description=top.description,
                )

        if channel_id is None:
            raise ChannelResolutionError("Couldn't find a YouTube channel at that handle or link.")
    elif include_page_metadata:
        try:
            response = _http_get(watch_url(channel_id))
            if response.status_code < 400:
                page_meta = extract_channel_page_metadata(response.text)
        except ChannelFeedError:
            pass

    title, entries = fetch_channel_feed(channel_id)
    handle = page_meta.get("channel_handle")
    if not handle:
        m = re.search(r"/(@[A-Za-z0-9_.-]+)", cleaned)
        if m:
            handle = m.group(1)
    canonical_url = (
        f"https://www.youtube.com/{handle}" if handle else watch_url(channel_id)
    )
    return ResolvedChannel(
        channel_id=channel_id,
        channel_title=title or page_meta.get("channel_title"),
        entries=entries,
        channel_handle=handle,
        channel_url=canonical_url,
        avatar_url=page_meta.get("avatar_url"),
        subscriber_text=page_meta.get("subscriber_text"),
        description=page_meta.get("description"),
    )


def preview_channel_query(
    query: str, *, max_candidates: int = 5
) -> Tuple[ResolvedChannel, List[ChannelSearchCandidate]]:
    """Resolve the best-matching channel (with recent uploads) AND return related channel candidates."""
    raw = (query or "").strip()
    if not raw:
        raise ChannelResolutionError("Enter a YouTube @handle, channel name, or link.")

    is_direct_url = "://" in raw or _looks_like_url_without_scheme(raw) or _CHANNEL_ID_RE.fullmatch(raw) is not None
    if is_direct_url:
        resolved = resolve_channel(raw, include_page_metadata=True)
        return resolved, []

    # For @handle or plain channel names, fetch search candidates so the user sees
    # exact + related channels (e.g. "Monte" -> @MontanaBlack88, @DieCrew, etc.)
    search_term = raw.lstrip("@").strip()
    candidates = search_youtube_channels(search_term, limit=max_candidates)

    # If user typed an explicit @handle or single-token handle, try direct handle first
    if " " not in raw:
        try:
            direct = resolve_channel(raw, include_page_metadata=True)
            # If the direct handle matched a real channel with uploads (or no better candidate exists), prefer it;
            # if direct had 0 uploads while search found a major verified match, keep candidates visible!
            if direct.entries or not candidates:
                return direct, candidates
        except (ChannelResolutionError, ChannelFeedError):
            pass

    if not candidates:
        # Final attempt via resolve_channel
        direct = resolve_channel(raw, include_page_metadata=True)
        return direct, []

    top = candidates[0]
    title, entries = fetch_channel_feed(top.channel_id)
    resolved = ResolvedChannel(
        channel_id=top.channel_id,
        channel_title=top.channel_title or title,
        entries=entries,
        channel_handle=top.channel_handle,
        channel_url=top.channel_url or watch_url(top.channel_id),
        avatar_url=top.avatar_url,
        subscriber_text=top.subscriber_text,
        description=top.description,
    )
    return resolved, candidates


def watch_url(channel_id: str) -> str:
    return f"https://www.youtube.com/channel/{channel_id}"
