"""The transcription health endpoint has to expose the slow path, not hide it."""

from unittest.mock import patch

import httpx
import pytest

from src.config import Config
from src.main import create_app


def _config(provider: str, groq_key: str | None) -> Config:
    config = Config()
    config.transcription_provider = provider
    config.transcription_fallback_provider = "whisper"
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


async def test_local_whisper_is_flagged_and_asks_for_a_groq_key():
    body = await _fetch(_config("whisper", None))

    assert body["slow"] is True
    assert body["groq_key"] is False
    assert "GROQ_API_KEY" in body["hint"]


async def test_local_whisper_with_a_key_points_at_the_configuration():
    body = await _fetch(_config("whisper", "gsk_secret_value"))

    assert body["slow"] is True
    assert body["groq_key"] is True
    assert "TRANSCRIPTION_PROVIDER" in body["hint"]


@pytest.mark.parametrize("provider", ["groq", "whisper"])
async def test_key_value_never_leaves_the_process(provider):
    body = await _fetch(_config(provider, "gsk_secret_value"))

    assert "gsk_secret_value" not in str(body)
