"""Groq can serve the analysis LLM with the same key as transcription."""

from types import SimpleNamespace

from pydantic_ai.models.groq import GroqModel

from src import ai
from src.config import Config


def test_groq_is_a_supported_llm_provider():
    runtime_config = SimpleNamespace(groq_api_key=None)
    assert "GROQ_API_KEY" in ai._get_missing_llm_key_error(
        "groq:llama-3.3-70b-versatile", runtime_config
    )

    runtime_config.groq_api_key = "gsk_test_key"
    assert (
        ai._get_missing_llm_key_error("groq:llama-3.3-70b-versatile", runtime_config)
        is None
    )


def test_groq_model_is_built_from_the_shared_key():
    runtime_config = SimpleNamespace(groq_api_key="gsk_test_key")
    model = ai._build_transcript_model(
        runtime_config, "groq:llama-3.3-70b-versatile"
    )
    assert isinstance(model, GroqModel)
    assert model.model_name == "llama-3.3-70b-versatile"


def test_groq_only_config_infers_a_groq_llm(monkeypatch):
    for name in (
        "GOOGLE_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "OPENROUTER_API_KEY",
        "LLM",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_key")
    cfg = Config()
    assert cfg.llm == "groq:llama-3.3-70b-versatile"
