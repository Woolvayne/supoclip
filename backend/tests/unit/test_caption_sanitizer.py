"""Captions must never reach a platform as a raw JSON model answer."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.services import social_caption_service as captions
from src.social.base import build_caption
from src.social.caption_text import (
    clean_caption_text,
    clean_hashtags,
    looks_like_json_payload,
    parse_json_payload,
)

PROSE = "Der häufigste Fehler kostet dich Jahre an Rendite. So vermeidest du ihn."


@pytest.mark.parametrize(
    "raw",
    [
        PROSE,
        f"  {PROSE}  ",
        "Zeile eins\n\nZeile zwei mit {Klammern} im Text",
        "Caption: ohne JSON",
    ],
)
def test_plain_prose_passes_through(raw):
    assert clean_caption_text(raw) == raw.strip()


@pytest.mark.parametrize(
    "raw",
    [
        # Fenced, well-formed JSON straight from the metadata prompt
        "```json\n" + json.dumps({"title": "T", "caption": PROSE, "hashtags": ["a"]}) + "\n```",
        # No fences
        json.dumps({"caption": PROSE}),
        # Trailing commas (models love them)
        '{"title": "T", "caption": "%s",}' % PROSE,
        # Single quotes
        "{'title': 'T', 'caption': '%s'}" % PROSE,
        # Truncated mid-object
        '{"title": "T", "caption": "%s", "hashtags": [' % PROSE,
        # Nested payload
        json.dumps({"caption": {"text": PROSE}}),
        # JSON wrapped in chatter
        'Hier ist dein Post: {"caption": "%s"}' % PROSE,
        # Unparsable but still carries the caption field
        '{"caption": "%s" "hashtags": oops}' % PROSE,
    ],
)
def test_json_payloads_unwrap_to_their_caption(raw):
    cleaned = clean_caption_text(raw)
    assert cleaned == PROSE
    assert not looks_like_json_payload(cleaned)


def test_unusable_json_yields_nothing_rather_than_the_payload():
    assert clean_caption_text('{"hashtags": [], "meta": {"score": 3}}') == ""
    assert clean_caption_text("{}") == ""
    assert clean_caption_text("```json\n{]}\n```") == ""
    assert clean_caption_text(None) == ""
    assert clean_caption_text("   ") == ""


def test_parse_json_payload_repairs_model_json():
    assert parse_json_payload("```json\n{'a': 1,}\n```") == {"a": 1}
    assert parse_json_payload("kein json hier") is None


def test_clean_hashtags_accepts_json_and_lists():
    assert clean_hashtags('["#Finanzen", "aktien"]') == ["#Finanzen", "aktien"]
    assert clean_hashtags({"hashtags": ["finanzen"]}) == ["finanzen"]
    assert clean_hashtags("finanzen") == ["finanzen"]
    assert clean_hashtags(None) == []


def test_build_caption_never_publishes_the_json_blob():
    caption = json.dumps({"title": "T", "caption": PROSE, "hashtags": ["x"]})
    built = build_caption(caption, ["finanzen"], 2200)
    assert built == f"{PROSE}\n\n#finanzen"
    assert "{" not in built and '"caption"' not in built


def test_build_caption_keeps_hashtags_when_caption_is_unusable_json():
    assert build_caption('{"hashtags": ["x"]}', ["finanzen"], 2200) == "#finanzen"


def test_metadata_parser_repairs_trailing_comma_payload():
    meta = captions._parse_metadata_output(
        '{"title": "Warum 90%% scheitern", "caption": "%s", "hashtags": ["#Finanzen", "aktien",],}'
        % PROSE,
        {"hook_title": "Hook", "text": "Transkript"},
    )
    assert meta["caption"] == PROSE
    assert meta["hashtags"] == ["finanzen", "aktien"]


def test_metadata_parser_without_caption_field_uses_deterministic_copy():
    meta = captions._parse_metadata_output(
        '{"hashtags": ["a"]}', {"text": "Transkript"}
    )
    assert meta["caption"]
    assert not looks_like_json_payload(meta["caption"])


async def test_generate_social_post_metadata_falls_back_to_clean_copy(monkeypatch):
    monkeypatch.setattr(
        captions,
        "Agent",
        lambda *args, **kwargs: SimpleNamespace(
            run=AsyncMock(return_value=SimpleNamespace(output='{"caption": "oops"'))
        ),
    )
    meta = await captions.generate_social_post_metadata(
        "test-key",
        {"hook_title": "Drei Tricks", "text": "Starte jeden Morgen mit Fokus."},
        "buffer",
    )
    assert meta["caption"]
    assert not looks_like_json_payload(meta["caption"])


async def test_generate_social_caption_unwraps_json_answers(monkeypatch):
    payload = json.dumps({"caption": PROSE, "hashtags": ["finanzen"]})
    monkeypatch.setattr(
        captions,
        "Agent",
        lambda *args, **kwargs: SimpleNamespace(
            run=AsyncMock(return_value=SimpleNamespace(output=f"```json\n{payload}\n```"))
        ),
    )
    caption = await captions.generate_social_caption(
        "test-key", {"hook_title": "Hook", "text": "Transkript"}, "buffer"
    )
    assert caption == PROSE
