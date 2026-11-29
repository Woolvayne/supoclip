"""Turn raw model output into a plain, publishable social caption.

Caption models sometimes answer a "write me a caption" request with the JSON
payload they were asked to fill (``{"title": ..., "caption": ...}``), often
wrapped in Markdown fences, with trailing commas, single quotes, or cut off
mid-object. Publishing that verbatim puts ``{"title": ...`` into the post
description on Buffer, Instagram, YouTube and friends, so every path that
writes a caption runs the text through this module first.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable, List, Optional

# How many times a caption may itself carry JSON before we give up and treat
# the response as unusable (the caller then falls back to deterministic copy).
_MAX_UNWRAP_DEPTH = 4

_FENCE_RE = re.compile(r"```(?:json|javascript|js|text|markdown)?\s*|\s*```", re.IGNORECASE)

# Keys that hold the human-readable body of a post, most specific first.
_CAPTION_KEYS = (
    "caption",
    "captions",
    "description",
    "text",
    "body",
    "content",
    "post",
    "message",
    "summary",
    "output",
    "result",
)
_TITLE_KEYS = ("title", "headline", "hook")

_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")
_SINGLE_QUOTED_RE = re.compile(r"'((?:[^'\\]|\\.)*)'")
_KEY_HINT_RE = re.compile(r'"\s*(?:caption|description|text|body|title|hashtags?)\s*"\s*:', re.IGNORECASE)
# Any quoted `"key":` pair marks a payload, whichever quotes/keys were used.
_QUOTED_KEY_RE = re.compile(r"[" + chr(39) + r'"]\s*[\w .-]{1,40}\s*["' + chr(39) + r'"]\s*:')


def strip_code_fences(text: str) -> str:
    """Remove Markdown code fences around a model answer."""
    return _FENCE_RE.sub("", str(text or "")).strip()


def looks_like_json_payload(text: str) -> bool:
    """True when `text` is (or embeds) a JSON object/array rather than prose."""
    stripped = str(text or "").strip()
    if not stripped:
        return False
    if stripped[0] in "{[":
        return True
    return bool(_KEY_HINT_RE.search(stripped))


def _looks_like_json_object(text: str) -> bool:
    """True for an object payload, but not for prose that opens with ``[``."""
    stripped = str(text or "").strip()
    if not stripped:
        return False
    if stripped.startswith("{"):
        return True
    return bool(_QUOTED_KEY_RE.search(stripped))


def _json_starts(text: str) -> Iterable[int]:
    """Indexes where a JSON object/array could start, earliest first."""
    for index, char in enumerate(text):
        if char in "[{":
            yield index


def _relaxed_variants(text: str) -> List[str]:
    """The text plus the common near-JSON repairs models produce."""
    variants = [text]
    without_trailing_commas = _TRAILING_COMMA_RE.sub(r"\1", text)
    if without_trailing_commas != text:
        variants.append(without_trailing_commas)
    # Python-style single quotes: 'key': -> "key":
    double_quoted = _SINGLE_QUOTED_RE.sub(
        lambda match: '"' + match.group(1).replace('"', '\\"') + '"', without_trailing_commas
    )
    if double_quoted != without_trailing_commas:
        variants.append(double_quoted)
        variants.append(_TRAILING_COMMA_RE.sub(r"\1", double_quoted))
    return variants


def _decode(text: str) -> Optional[Any]:
    """Decode the first JSON value in `text`, tolerating truncation."""
    decoder = json.JSONDecoder()
    for start in _json_starts(text):
        snippet = text[start:]
        try:
            value, _ = decoder.raw_decode(snippet)
            return value
        except ValueError:
            pass
        # A response cut off mid-object: keep the longest prefix that parses.
        for closing in ("}", "]"):
            end = snippet.rfind(closing)
            while end > 0:
                try:
                    value, _ = decoder.raw_decode(snippet[: end + 1])
                    return value
                except ValueError:
                    end = snippet.rfind(closing, 0, end)
    return None


def parse_json_payload(text: str) -> Optional[Any]:
    """Parse JSON embedded in a model answer, repairing common near-misses."""
    for variant in _relaxed_variants(strip_code_fences(text)):
        value = _decode(variant)
        if isinstance(value, (dict, list)):
            return value
    return None


def _coerce(value: Any, depth: int = 0) -> str:
    """Pull readable prose out of a decoded JSON value."""
    if depth > _MAX_UNWRAP_DEPTH:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        lowered = {str(key).lower(): val for key, val in value.items()}
        for key in _CAPTION_KEYS:
            if key in lowered:
                coerced = _coerce(lowered[key], depth + 1)
                if coerced:
                    return coerced
        for key in _TITLE_KEYS:
            if key in lowered:
                coerced = _coerce(lowered[key], depth + 1)
                if coerced:
                    return coerced
        # Unknown schema: better no caption than a stranger's field text
        # (a hashtag list would otherwise become the post body).
        return ""
    if isinstance(value, list):
        parts = [_coerce(item, depth + 1) for item in value]
        return "\n".join(part for part in parts if part)
    return ""


def _caption_from_json(text: str) -> str:
    """Best-effort read of the caption field out of unparsable JSON text."""
    decoded = parse_json_payload(text)
    if decoded is not None:
        return _coerce(decoded)
    for pattern in (
        r'"(?:caption|description|text|body)"\s*:\s*"((?:[^"\\]|\\.)*)"',
        r"'(?:caption|description|text|body)'\s*:\s*'((?:[^'\\]|\\.)*)'",
    ):
        match = re.search(pattern, text, re.IGNORECASE | re.DOTALL)
        if match:
            raw = match.group(1)
            try:
                return json.loads(f'"{raw}"')
            except ValueError:
                return raw
    return ""


def clean_caption_text(raw: Any) -> str:
    """Return publishable caption prose for `raw`, or ``""`` if unusable.

    Plain text passes through untouched (surrounding whitespace and fences
    aside). JSON-shaped answers are unwrapped to their caption/description
    field; when nothing readable is left the result is empty so callers fall
    back to deterministic copy instead of posting a JSON blob.
    """
    text = strip_code_fences(str(raw or ""))
    if not text:
        return ""
    current = text
    for _ in range(_MAX_UNWRAP_DEPTH):
        if not _looks_like_json_object(current):
            # Plain prose — including text that merely starts with "[Werbung]".
            return current
        candidate = strip_code_fences(_caption_from_json(current))
        if not candidate:
            # Unreadable JSON: post nothing rather than bracket soup.
            return "" if _looks_like_json_object(current) else current
        if candidate == current:
            return ""
        current = candidate
    return "" if looks_like_json_payload(current) else current


def clean_hashtags(raw: Any) -> List[str]:
    """Normalise hashtags that arrived as a JSON-decoded value."""
    if isinstance(raw, str):
        text = strip_code_fences(raw)
        if looks_like_json_payload(text):
            decoded = parse_json_payload(text)
            if isinstance(decoded, (dict, list)):
                return clean_hashtags(decoded)
            return []
        return [text] if text.strip() else []
    if isinstance(raw, list):
        return [tag for item in raw for tag in clean_hashtags(item)]
    if isinstance(raw, dict):
        for key in ("hashtags", "tags", "keywords"):
            for actual, value in raw.items():
                if str(actual).lower() == key:
                    return clean_hashtags(value)
        return []
    return []
