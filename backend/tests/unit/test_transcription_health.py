"""The transcription health endpoint reports only enabled providers."""

from unittest.mock import patch

import httpx
import pytest

from src.config import Config
from src.main import create_app


def _config(provider: str, groq_key: str | None) -> Config:
    config = Config()
    config.transcription_provider = provider
    config.transcription_fallback_provider = "none"
    config.groq_transcription_model = "whisper-large-v3-turbo"
    config.groq_api_key = groq_key
    return config


async def _fetch(config: Config) -> dict:
    app = create_app(config=config)
    with patch("src.main.get_config", return_value=config):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/health/transcription")
    assert response.status_code == 200
    return response.json()


async def test_groq_is_reported_as_fast_path():
    body = await _fetch(_config("groq", "gsk_secret_value"))

    assert body["provider"] == "groq"
    assert body["groq_key"] is True
    assert body["slow"] is False
    assert body["hint"] is None


async def test_legacy_whisper_provider_is_flagged_as_disabled():
    body = await _fetch(_config("whisper", None))

    assert body["slow"] is True
    assert body["local_whisper"] is False
    assert body["groq_key"] is False
    assert "disabled" in body["hint"]
    assert "GROQ_API_KEY" in body["hint"]


async def test_groq_without_a_key_says_local_fallback_is_unavailable():
    body = await _fetch(_config("groq", None))

    assert body["slow"] is False
    assert body["local_whisper"] is False
    assert "not available as a fallback" in body["hint"]


@pytest.mark.parametrize("provider", ["groq", "whisper"])
async def test_key_value_never_leaves_the_process(provider):
    body = await _fetch(_config(provider, "gsk_secret_value"))

    assert "gsk_secret_value" not in str(body)
