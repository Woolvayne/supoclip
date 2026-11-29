"""Public, direct, non-expiring HTTPS media URLs and RFC-9110 byte-range video serving.

Buffer and Instagram fetch video URLs asynchronously from their own servers (sometimes
hours or days later when posts sit in a queue). Every video URL sent to Buffer must be:
1. Public (no cookies, session headers, or API keys)
2. Direct (returns ``video/mp4`` bytes directly — no HTML preview and no 307 redirect
   to short-lived S3 presigned URLs, with ``GET``, ``HEAD``, and ``Range`` support)
3. HTTPS (``https://``)
4. Stable until publication completes (never expiring after 1 hour)
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlparse

import requests
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse

from ..config import Config, get_config

logger = logging.getLogger(__name__)

_RANGE_HEADER_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_CLIP_TOKEN_LEN = 32
_CHUNK_SIZE = 256 * 1024  # 256 KiB streaming chunks
_PROBE_CACHE_TTL_SECONDS = 300.0

# Cache: (tuple_of_candidates) -> (verified_base_url, monotonic_timestamp)
_VERIFIED_BASE_CACHE: Dict[Tuple[str, ...], Tuple[str, float]] = {}

PUBLIC_VIDEO_HEADERS = {
    "Accept-Ranges": "bytes",
    "Cache-Control": "public, max-age=3600",
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
    "Access-Control-Expose-Headers": "Content-Length, Content-Range, Accept-Ranges, Content-Type",
}


def _signing_secret(config: Optional[Config] = None) -> bytes:
    cfg = config or get_config()
    raw = (
        getattr(cfg, "backend_auth_secret", None)
        or os.getenv("BACKEND_AUTH_SECRET")
        or os.getenv("ENCRYPTION_SECRET_KEY")
        or os.getenv("BETTER_AUTH_SECRET")
        or "supoclip-selfhost-public-media-v1"
    )
    return str(raw).encode("utf-8")


def sign_clip_media_token(clip_id: str, config: Optional[Config] = None) -> str:
    """Return a deterministic HMAC token for permanent public `.mp4` access to `clip_id`."""
    cleaned = str(clip_id or "").strip()
    if not cleaned:
        raise ValueError("clip_id is required")
    digest = hmac.new(
        _signing_secret(config),
        f"supoclip-public-clip-v1:{cleaned}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return digest[:_CLIP_TOKEN_LEN]


def verify_clip_media_token(
    clip_id: str, token_or_filename: str, config: Optional[Config] = None
) -> bool:
    """Verify `token` or `{token}.mp4` in constant time."""
    cleaned_clip = str(clip_id or "").strip()
    cleaned_token = str(token_or_filename or "").strip()
    if cleaned_token.lower().endswith(".mp4"):
        cleaned_token = cleaned_token[:-4]
    if not cleaned_clip or len(cleaned_token) != _CLIP_TOKEN_LEN:
        return False
    expected = sign_clip_media_token(cleaned_clip, config)
    return hmac.compare_digest(cleaned_token.lower(), expected.lower())


def build_public_clip_media_path(clip_id: str, config: Optional[Config] = None) -> str:
    """Relative URL path (`/api/social/media/clip/{clip_id}/{sig}.mp4`) for any clip."""
    sig = sign_clip_media_token(clip_id, config)
    return f"/api/social/media/clip/{clip_id}/{sig}.mp4"


def _is_synthetic_or_local_host(hostname: str) -> bool:
    host = (hostname or "").strip().lower()
    if not host:
        return True
    if host in {"localhost", "127.0.0.1", "::1", "0.0.0.0", "testserver"}:
        return True
    if host.endswith((".example", ".example.com", ".example.org", ".invalid", ".test", ".localhost", ".local")):
        return True
    return False


def candidate_public_media_base_urls(config: Optional[Config] = None) -> List[str]:
    """Return deduplicated candidate base URLs in priority order.

    Includes both the configured `SOCIAL_PUBLIC_MEDIA_BASE_URL` and `APP_BASE_URL`
    (e.g. port 443 `https://host.sslip.io` AND `:1978` `https://host.sslip.io:1978`)
    so self-hosted Windows/Linux VPS setups automatically fall back if Port 443 is
    closed or use Port 443 when open.
    """
    cfg = config or get_config()
    raw_candidates: List[str] = []
    for raw in (
        getattr(cfg, "social_public_media_base_url", None),
        getattr(cfg, "app_base_url", None),
    ):
        val = str(raw or "").strip().rstrip("/")
        if val and val.startswith(("https://", "http://")):
            raw_candidates.append(val)

    expanded: List[str] = []
    seen: set[str] = set()

    def _add(url: str) -> None:
        norm = url.rstrip("/")
        if norm and norm not in seen:
            seen.add(norm)
            expanded.append(norm)

    for url in raw_candidates:
        _add(url)
        parsed = urlparse(url)
        if parsed.scheme == "https" and parsed.hostname and parsed.port and parsed.port != 443:
            # Also consider standard HTTPS port 443 on the same host if reachable
            _add(f"https://{parsed.hostname}")

    # Prefer HTTPS candidates ahead of any HTTP candidate
    https_only = [u for u in expanded if u.startswith("https://")]
    http_only = [u for u in expanded if not u.startswith("https://")]
    return https_only + http_only


def build_public_clip_url(clip_id: str, config: Optional[Config] = None) -> Optional[str]:
    """Return the full public `.mp4` URL for `clip_id` using the best known base URL."""
    if not clip_id:
        return None
    cfg = config or get_config()
    candidates = candidate_public_media_base_urls(cfg)
    if not candidates:
        return None
    key = tuple(candidates)
    cached = _VERIFIED_BASE_CACHE.get(key)
    base = (
        cached[0]
        if cached and (time.monotonic() - cached[1]) < _PROBE_CACHE_TTL_SECONDS
        else candidates[0]
    )
    return f"{base}{build_public_clip_media_path(clip_id, cfg)}"


def probe_single_media_url(
    url: str,
    *,
    session: Optional[requests.Session] = None,
    timeout: float = 5.0,
) -> Dict[str, Any]:
    """Check that `url` responds directly (`200`/`206`) with `video/*` and no redirect."""
    http = session or requests
    try:
        resp = http.head(url, allow_redirects=False, timeout=timeout)
        status = resp.status_code
        content_type = (resp.headers.get("Content-Type") or "").lower()
        if status == 405:
            resp = http.get(
                url,
                headers={"Range": "bytes=0-0"},
                allow_redirects=False,
                stream=True,
                timeout=timeout,
            )
            status = resp.status_code
            content_type = (resp.headers.get("Content-Type") or "").lower()
            resp.close()
        ok = status in (200, 206) and content_type.startswith("video/")
        return {
            "url": url,
            "ok": ok,
            "status_code": status,
            "content_type": content_type,
            "redirect_location": resp.headers.get("Location"),
            "error": None if ok else f"HTTP {status} ({content_type or 'no content-type'})",
        }
    except requests.RequestException as exc:
        return {
            "url": url,
            "ok": False,
            "status_code": None,
            "content_type": None,
            "redirect_location": None,
            "error": f"{type(exc).__name__}: {exc}",
        }


def select_reachable_public_media_url(
    relative_path: str,
    *,
    config: Optional[Config] = None,
    session: Optional[requests.Session] = None,
) -> Tuple[str, List[Dict[str, Any]]]:
    """Select a verified reachable HTTPS URL for `relative_path`.

    Returns ``(chosen_url, probe_attempts)``. On synthetic/local test hosts
    (`*.example`, `localhost`, `127.0.0.1`), skips live probing so unit tests
    remain offline and deterministic.
    """
    cfg = config or get_config()
    path = relative_path if relative_path.startswith("/") else f"/{relative_path}"
    candidates = [u for u in candidate_public_media_base_urls(cfg) if u.startswith("https://")]
    if not candidates:
        all_cands = candidate_public_media_base_urls(cfg)
        fallback = f"{all_cands[0]}{path}" if all_cands else path
        return fallback, []

    primary_host = urlparse(candidates[0]).hostname or ""
    if _is_synthetic_or_local_host(primary_host):
        return f"{candidates[0]}{path}", []

    cache_key = tuple(candidates)
    cached = _VERIFIED_BASE_CACHE.get(cache_key)
    if cached and (time.monotonic() - cached[1]) < _PROBE_CACHE_TTL_SECONDS:
        # Re-verify cached base quickly so a stopped port is detected immediately
        cached_url = f"{cached[0]}{path}"
        probe = probe_single_media_url(cached_url, session=session, timeout=4.0)
        if probe["ok"]:
            return cached_url, [probe]
        _VERIFIED_BASE_CACHE.pop(cache_key, None)

    attempts: List[Dict[str, Any]] = []
    for base in candidates:
        full_url = f"{base}{path}"
        result = probe_single_media_url(full_url, session=session, timeout=5.0)
        attempts.append(result)
        if result["ok"]:
            _VERIFIED_BASE_CACHE[cache_key] = (base, time.monotonic())
            if base != candidates[0]:
                logger.info(
                    "Switched public media base URL from %s to reachable %s",
                    candidates[0],
                    base,
                )
            return full_url, attempts

    # Return primary candidate along with failed probe diagnostics so caller can surface a clear error
    return f"{candidates[0]}{path}", attempts


def clear_public_media_probe_cache() -> None:
    _VERIFIED_BASE_CACHE.clear()


def _iter_file_range(file_path: Path, start: int, length: int) -> Iterator[bytes]:
    remaining = length
    with file_path.open("rb") as fh:
        fh.seek(start)
        while remaining > 0:
            chunk = fh.read(min(_CHUNK_SIZE, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def parse_byte_range(range_header: Optional[str], total_size: int) -> Optional[Tuple[int, int]]:
    """Parse single-part `Range: bytes=start-end` into inclusive `(start, end)`.

    Returns `None` when no `Range` header is present. Raises HTTP 416 on unsatisfiable ranges.
    """
    if not range_header:
        return None
    raw = range_header.strip()
    if "," in raw:
        # Multi-range requests are rare for video fetchers; serve full file cleanly
        return None
    match = _RANGE_HEADER_RE.match(raw)
    if not match:
        return None
    if total_size <= 0:
        raise HTTPException(
            status_code=416,
            detail="Requested range not satisfiable",
            headers={"Content-Range": "bytes */0"},
        )

    start_str, end_str = match.group(1), match.group(2)
    if not start_str and not end_str:
        return None
    if not start_str:
        # Suffix byte range: bytes=-500
        suffix_len = int(end_str)
        if suffix_len <= 0:
            raise HTTPException(
                status_code=416,
                detail="Requested range not satisfiable",
                headers={"Content-Range": f"bytes */{total_size}"},
            )
        start = max(0, total_size - suffix_len)
        end = total_size - 1
    else:
        start = int(start_str)
        end = int(end_str) if end_str else total_size - 1
        if start >= total_size or end < start:
            raise HTTPException(
                status_code=416,
                detail="Requested range not satisfiable",
                headers={"Content-Range": f"bytes */{total_size}"},
            )
        end = min(end, total_size - 1)
    return start, end


def serve_video_file_with_ranges(
    request: Request,
    file_path: Path,
    *,
    filename: str = "clip.mp4",
) -> Response:
    """Serve a local `.mp4` with `GET`, `HEAD`, and `206 Partial Content` byte-range support."""
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="Media not found")

    stat = file_path.stat()
    total_size = stat.st_size
    safe_name = re.sub(r'[^A-Za-z0-9._-]', "_", filename or "clip.mp4")
    if not safe_name.lower().endswith(".mp4"):
        safe_name = f"{safe_name}.mp4"

    base_headers = {
        **PUBLIC_VIDEO_HEADERS,
        "Content-Type": "video/mp4",
        "Content-Disposition": f'inline; filename="{safe_name}"',
    }

    method = (request.method or "GET").upper()
    byte_range = parse_byte_range(request.headers.get("range"), total_size)

    if byte_range is not None:
        start, end = byte_range
        content_length = end - start + 1
        headers = {
            **base_headers,
            "Content-Range": f"bytes {start}-{end}/{total_size}",
            "Content-Length": str(content_length),
        }
        if method == "HEAD":
            return Response(content=b"", status_code=206, media_type="video/mp4", headers=headers)
        return StreamingResponse(
            _iter_file_range(file_path, start, content_length),
            status_code=206,
            media_type="video/mp4",
            headers=headers,
        )

    headers = {
        **base_headers,
        "Content-Length": str(total_size),
    }
    if method == "HEAD":
        return Response(content=b"", status_code=200, media_type="video/mp4", headers=headers)

    return FileResponse(
        path=str(file_path),
        media_type="video/mp4",
        headers=base_headers,
    )
