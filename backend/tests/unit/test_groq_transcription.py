"""Groq is the default transcription provider; local Whisper is disabled.

The Groq path must keep word-level timings across chunk boundaries, because the
caption renderer builds karaoke word timing from the transcript cache.
"""

from types import SimpleNamespace

import pytest

from src.config import Config
from src.media import transcription as tr

GROQ_ENV_NAMES = (
    "GROQ_API_KEY",
    "GROQ_KEY",
    "GROQ_API_TOKEN",
    "GROQ_TOKEN",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "TRANSCRIPTION_PROVIDER",
    "TRANSCRIPTION_FALLBACK_PROVIDER",
    "SUPOCLIP_FORCE_LOCAL_WHISPER",
)


def isolate_groq_env(monkeypatch):
    for name in GROQ_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def make_config(**overrides):
    values = {
        "transcription_provider": "groq",
        "transcription_fallback_provider": "none",
        "transcription_language": "",
        "groq_api_key": "gsk-test",
        "groq_transcription_model": "whisper-large-v3-turbo",
        "groq_transcription_base_url": "https://api.groq.com/openai/v1",
        "groq_transcription_chunk_seconds": 1800,
        "groq_transcription_timeout_seconds": 300,
        "groq_transcription_max_attempts": 1,
        "groq_transcription_max_retry_wait_seconds": 60,
        "assembly_ai_api_key": None,
        "whisper_model": "base",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("groq", "groq"),
        ("  GROQ ", "groq"),
        ("AssemblyAI", "assemblyai"),
        ("assembly-ai", "assemblyai"),
        ("whisper", "groq"),
        ("local-whisper", "groq"),
        ("youtube-captions", "youtube_captions"),
        ("", "groq"),
        ("something-else", "groq"),
    ],
)
def test_transcription_provider_defaults_to_groq(raw, expected):
    assert Config._normalize_transcription_provider(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("", "none"),
        ("WHISPER", "none"),
        ("assemblyai", "assemblyai"),
        ("groq", "groq"),
        ("none", "none"),
        ("off", "none"),
        ("bogus", "none"),
    ],
)
def test_fallback_provider_normalisation(raw, expected):
    assert Config._normalize_transcription_fallback_provider(raw) == expected


def test_provider_defaults_to_groq_without_keys():
    assert Config._resolve_transcription_provider(None) == "groq"


def test_legacy_assemblyai_deployments_keep_their_provider():
    # No provider set, no Groq key, but an AssemblyAI key: keep AssemblyAI
    # instead of failing without a usable cloud provider.
    assert (
        Config._resolve_transcription_provider(
            "", groq_api_key=None, assembly_ai_api_key="aai-key"
        )
        == "assemblyai"
    )


def test_stale_assemblyai_setting_falls_over_to_groq():
    # Old .env files still say assemblyai; without an AssemblyAI key the Groq
    # key must be used instead of failing.
    assert (
        Config._resolve_transcription_provider(
            "assemblyai", groq_api_key="gsk", assembly_ai_api_key=None
        )
        == "groq"
    )


def test_groq_without_key_falls_over_to_assemblyai():
    assert (
        Config._resolve_transcription_provider(
            "groq", groq_api_key=None, assembly_ai_api_key="aai-key"
        )
        == "assemblyai"
    )


def test_explicit_cloud_provider_wins_over_stored_keys():
    assert (
        Config._resolve_transcription_provider(
            "assemblyai", groq_api_key="gsk", assembly_ai_api_key="aai-key"
        )
        == "assemblyai"
    )


def test_legacy_whisper_provider_is_never_selected():
    assert (
        Config._resolve_transcription_provider(
            "whisper", groq_api_key="gsk", assembly_ai_api_key="aai-key"
        )
        == "groq"
    )


def test_legacy_whisper_fallback_env_is_disabled(monkeypatch):
    isolate_groq_env(monkeypatch)
    monkeypatch.setenv("TRANSCRIPTION_FALLBACK_PROVIDER", "whisper")

    assert Config().transcription_fallback_provider == "none"


def test_legacy_whisper_env_runs_groq_end_to_end(monkeypatch):
    """An old .env must not reach the retained local implementation."""
    isolate_groq_env(monkeypatch)
    monkeypatch.setenv("TRANSCRIPTION_PROVIDER", "whisper")
    monkeypatch.setenv("TRANSCRIPTION_FALLBACK_PROVIDER", "whisper")
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test")
    monkeypatch.setattr("src.config.get_cached_setting", lambda name: None)
    monkeypatch.setattr("src.config.setting_prefers_admin", lambda name: False)
    config = Config()
    assert config.transcription_provider == "groq"
    assert config.transcription_fallback_provider == "none"

    monkeypatch.setattr(tr, "get_config", lambda: config)
    monkeypatch.setattr(tr, "_get_transcript_with_groq", lambda *_: "groq transcript")

    def fail_if_called(*_):
        raise AssertionError("local Whisper must not run")

    monkeypatch.setattr(tr, "_get_transcript_with_whisper", fail_if_called)

    assert tr.get_video_transcript("video.mp4") == "groq transcript"


def test_small_audio_is_sent_as_a_single_chunk():
    plan = tr._plan_groq_chunks(total_bytes=8 * 1024 * 1024, duration_seconds=1500, chunk_seconds=1800)
    assert plan == [(0, 1500)]


def test_long_audio_is_split_into_contiguous_offsets():
    duration = 3 * 60 * 60
    plan = tr._plan_groq_chunks(
        total_bytes=43 * 1024 * 1024, duration_seconds=duration, chunk_seconds=1800
    )
    assert len(plan) == 6
    assert plan[0] == (0, 1800)
    # Every chunk starts where the previous one ended, and the last one closes
    # the file: otherwise every timestamp after a cut would drift.
    for (offset, length), (next_offset, _) in zip(plan, plan[1:]):
        assert offset + length == next_offset
    last_offset, last_length = plan[-1]
    assert last_offset + last_length == duration


def test_chunk_window_shrinks_when_audio_exceeds_the_upload_cap():
    # 2 hours at 64 kbit/s: 30-minute windows, but the byte estimate must fit.
    duration = 7200
    total_bytes = 58 * 1024 * 1024
    plan = tr._plan_groq_chunks(total_bytes, duration, chunk_seconds=3300, max_bytes=25 * 1024 * 1024)
    bytes_per_second = total_bytes / duration
    assert all(bytes_per_second * length <= 25 * 1024 * 1024 for _, length in plan)
    assert sum(length for _, length in plan) == duration


def test_payloads_merge_with_chunk_offsets():
    first = {
        "text": "Erster Teil.",
        "language": "de",
        "words": [
            {"word": "Erster", "start": 0.0, "end": 0.4},
            {"word": "Teil.", "start": 0.5, "end": 0.9},
        ],
        "segments": [
            {
                "start": 0.0,
                "end": 0.9,
                "text": "Erster Teil.",
                "words": [
                    {"word": "Erster", "start": 0.0, "end": 0.4},
                    {"word": "Teil.", "start": 0.5, "end": 0.9},
                ],
            }
        ],
    }
    second = {
        "text": "Zweiter Teil.",
        "language": "de",
        "words": [],
        "segments": [
            {"start": 0.0, "end": 1.5, "text": "Zweiter Teil.", "words": [
                {"word": "Zweiter", "start": 0.0, "end": 0.6},
                {"word": "Teil.", "start": 0.7, "end": 1.5},
            ]},
        ],
    }

    merged = tr._groq_payloads_to_whisper_result([(first, 0), (second, 1800)])

    assert merged["language"] == "de"
    assert merged["text"] == "Erster Teil. Zweiter Teil."
    assert len(merged["segments"]) == 2
    second_segment = merged["segments"][1]
    assert second_segment["start"] == pytest.approx(1800.0)
    assert second_segment["end"] == pytest.approx(1801.5)
    assert [word["start"] for word in second_segment["words"]] == pytest.approx(
        [1800.0, 1800.7]
    )


def test_segment_words_are_recovered_from_top_level_words():
    payload = {
        "text": "Hallo Welt.",
        "language": "de",
        "words": [
            {"word": "Hallo", "start": 0.0, "end": 0.5},
            {"word": "Welt.", "start": 0.6, "end": 1.1},
        ],
        "segments": [{"start": 0.0, "end": 1.1, "text": "Hallo Welt."}],
    }

    merged = tr._groq_payloads_to_whisper_result([(payload, 600)])
    words = merged["segments"][0]["words"]

    assert [word["word"] for word in words] == ["Hallo", "Welt."]
    assert [word["start"] for word in words] == pytest.approx([600.0, 600.6])


def test_missing_segments_fall_back_to_a_single_word_span():
    payload = {
        "text": "Nur Woerter.",
        "language": "de",
        "words": [{"word": "Nur", "start": 2.0, "end": 2.3}],
        "segments": [],
    }

    merged = tr._groq_payloads_to_whisper_result([(payload, 0)])

    assert len(merged["segments"]) == 1
    assert merged["segments"][0]["start"] == pytest.approx(2.0)


def test_merged_result_feeds_the_transcript_cache():
    payload = {
        "text": "Hallo Welt.",
        "language": "de",
        "words": [{"word": "Hallo", "start": 1.0, "end": 1.4}],
        "segments": [
            {
                "start": 1.0,
                "end": 1.4,
                "text": "Hallo Welt.",
                "words": [{"word": "Hallo", "start": 1.0, "end": 1.4}],
            }
        ],
    }

    cache = tr._whisper_result_to_transcript_data(
        tr._groq_payloads_to_whisper_result([(payload, 0)])
    )

    assert cache["words"][0] == {
        "text": "Hallo",
        "start": 1000,
        "end": 1400,
        "confidence": 1.0,
        "speaker": None,
    }
    assert cache["language_code"] == "de"


def test_retry_after_header_wins_over_backoff():
    response = SimpleNamespace(headers={"retry-after": "12"})
    assert tr._groq_retry_wait_seconds(response, attempt=3, max_wait=60) == 12
    assert tr._groq_retry_wait_seconds(response, attempt=3, max_wait=5) == 5


def test_retry_wait_falls_back_to_exponential_backoff():
    response = SimpleNamespace(headers={})
    assert tr._groq_retry_wait_seconds(response, attempt=2, max_wait=60) == 4


def test_legacy_whisper_fallback_is_disabled(monkeypatch):
    monkeypatch.setattr(tr, "_WHISPER_AVAILABLE", True)
    config = make_config(transcription_fallback_provider="whisper")
    assert tr._resolve_transcription_fallback("groq", config) is None


def test_fallback_resolution_skips_missing_keys():
    config = make_config(
        transcription_fallback_provider="assemblyai", assembly_ai_api_key=None
    )
    assert tr._resolve_transcription_fallback("groq", config) is None


def test_fallback_resolution_uses_assemblyai_when_configured():
    config = make_config(
        transcription_fallback_provider="assemblyai", assembly_ai_api_key="aai-key"
    )
    assert tr._resolve_transcription_fallback("groq", config) == "assemblyai"


def test_fallback_can_be_disabled():
    config = make_config(transcription_fallback_provider="none")
    assert tr._resolve_transcription_fallback("groq", config) is None


def test_primary_provider_failure_falls_back_to_assemblyai(monkeypatch):
    config = make_config(
        transcription_fallback_provider="assemblyai", assembly_ai_api_key="aai-key"
    )
    monkeypatch.setattr(tr, "get_config", lambda: config)
    monkeypatch.setattr(
        tr, "_get_transcript_with_groq", lambda *_: (_ for _ in ()).throw(RuntimeError("HTTP 429"))
    )
    monkeypatch.setattr(tr, "_get_transcript_with_assemblyai", lambda *_: "assembly transcript")

    assert tr.get_video_transcript("video.mp4") == "assembly transcript"


def test_primary_provider_failure_never_uses_local_whisper(monkeypatch):
    config = make_config(transcription_fallback_provider="whisper")
    monkeypatch.setattr(tr, "get_config", lambda: config)
    monkeypatch.setattr(
        tr, "_get_transcript_with_groq", lambda *_: (_ for _ in ()).throw(RuntimeError("HTTP 429"))
    )
    monkeypatch.setattr(tr, "_WHISPER_AVAILABLE", True)

    def fail_if_called(*_):
        raise AssertionError("local Whisper must not run")

    monkeypatch.setattr(tr, "_get_transcript_with_whisper", fail_if_called)

    with pytest.raises(RuntimeError, match="HTTP 429"):
        tr.get_video_transcript("video.mp4")


def test_local_whisper_dispatch_is_rejected():
    with pytest.raises(ValueError, match="disabled"):
        tr._run_transcription_provider(
            "whisper", "video.mp4", "best", None, make_config()
        )


def test_missing_groq_key_is_a_configuration_error(monkeypatch):
    config = make_config(groq_api_key=None)
    with pytest.raises(RuntimeError, match="GROQ_API_KEY"):
        tr._get_transcript_with_groq("video.mp4", config)


def test_configuration_errors_do_not_silently_switch_provider(monkeypatch):
    config = make_config(
        transcription_fallback_provider="assemblyai", assembly_ai_api_key="aai-key"
    )
    monkeypatch.setattr(tr, "get_config", lambda: config)
    monkeypatch.setattr(
        tr, "_get_transcript_with_groq", lambda *_: (_ for _ in ()).throw(ValueError("bad config"))
    )
    monkeypatch.setattr(
        tr, "_get_transcript_with_assemblyai", lambda *_: "should not run"
    )

    with pytest.raises(ValueError):
        tr.get_video_transcript("video.mp4")


def test_groq_transcription_chunks_merge_and_cache(monkeypatch, tmp_path):
    video_path = tmp_path / "source.mp4"
    video_path.write_bytes(b"video")
    audio_path = tmp_path / "source.groq.mp3"
    audio_path.write_bytes(b"0" * 1024)

    calls = []

    def fake_request(chunk_path, runtime_config):
        chunk_index = int(chunk_path.stem.rsplit("part", 1)[1])
        calls.append(chunk_index)
        return {
            "text": f"Teil {chunk_index}.",
            "language": "de",
            "words": [{"word": f"Teil{chunk_index}", "start": 0.0, "end": 0.5}],
            "segments": [
                {
                    "start": 0.0,
                    "end": 0.5,
                    "text": f"Teil {chunk_index}.",
                    "words": [{"word": f"Teil{chunk_index}", "start": 0.0, "end": 0.5}],
                }
            ],
        }

    monkeypatch.setattr(tr, "_prepare_groq_audio", lambda _: audio_path)
    monkeypatch.setattr(tr, "_probe_audio_duration_seconds", lambda _: 3600.0)

    def fake_split(_audio, plan):
        chunks = []
        for index, (offset, _length) in enumerate(plan):
            chunk = audio_path.with_name(f"{audio_path.stem}.part{index:03d}.mp3")
            chunk.write_bytes(b"0" * 512)
            chunks.append((chunk, offset))
        return chunks

    monkeypatch.setattr(tr, "_split_groq_audio", fake_split)
    monkeypatch.setattr(tr, "_request_groq_transcript", fake_request)

    transcript = tr._get_transcript_with_groq(video_path, make_config())

    assert calls == [0, 1]
    assert "Teil 0." in transcript and "Teil 1." in transcript

    cache = tr.load_cached_transcript_data(video_path)
    assert cache is not None
    # The second chunk starts at 1800s, so its word must not land at 0s.
    assert [word["start"] for word in cache["words"]] == [0, 1800000]
    assert cache["language_code"] == "de"


def test_groq_transcription_requires_known_duration_for_large_files(monkeypatch, tmp_path):
    video_path = tmp_path / "source.mp4"
    video_path.write_bytes(b"video")
    audio_path = tmp_path / "source.groq.mp3"
    audio_path.write_bytes(b"0" * (26 * 1024 * 1024))

    monkeypatch.setattr(tr, "_prepare_groq_audio", lambda _: audio_path)
    monkeypatch.setattr(tr, "_probe_audio_duration_seconds", lambda _: 0.0)

    with pytest.raises(RuntimeError, match="ffprobe"):
        tr._get_transcript_with_groq(video_path, make_config())


def test_transcription_audio_sidecars_include_groq_chunks(tmp_path):
    video_path = tmp_path / "source.mp4"
    video_path.write_bytes(b"video")
    (tmp_path / "source.transcription.mp3").write_bytes(b"a")
    (tmp_path / "source.groq.mp3").write_bytes(b"b")
    (tmp_path / "source.groq.part000.mp3").write_bytes(b"c")
    (tmp_path / "source.groq.part001.mp3").write_bytes(b"d")
    unrelated = tmp_path / "other.groq.mp3"
    unrelated.write_bytes(b"e")

    removed = tr.remove_transcription_audio_sidecars(video_path)

    assert sorted(path.name for path in removed) == [
        "source.groq.mp3",
        "source.groq.part000.mp3",
        "source.groq.part001.mp3",
        "source.transcription.mp3",
    ]
    assert unrelated.exists()


def test_request_builds_the_openai_compatible_payload(monkeypatch, tmp_path):
    chunk = tmp_path / "part000.mp3"
    chunk.write_bytes(b"audio")
    captured = {}

    def fake_post(url, headers=None, data=None, files=None, timeout=None):
        captured.update(url=url, headers=headers, data=dict(data), files=files, timeout=timeout)
        return SimpleNamespace(status_code=200, json=lambda: {"text": "ok"})

    monkeypatch.setattr(tr.httpx, "post", fake_post)
    config = make_config(transcription_language="de_DE")

    payload = tr._request_groq_transcript(chunk, config)

    assert payload == {"text": "ok"}
    assert captured["url"] == "https://api.groq.com/openai/v1/audio/transcriptions"
    assert captured["headers"]["Authorization"] == "Bearer gsk-test"
    assert captured["data"]["response_format"] == "verbose_json"
    assert captured["data"]["model"] == "whisper-large-v3-turbo"
    # AssemblyAI-style codes such as de_DE must reach Groq as plain ISO-639-1.
    assert captured["data"]["language"] == "de"
    assert "file" in captured["files"]


def test_rate_limited_request_retries_then_fails(monkeypatch, tmp_path):
    chunk = tmp_path / "part000.mp3"
    chunk.write_bytes(b"audio")
    attempts = []

    def fake_post(*args, **kwargs):
        attempts.append(1)
        return SimpleNamespace(status_code=429, headers={"retry-after": "0"}, text="slow down")

    monkeypatch.setattr(tr.httpx, "post", fake_post)
    monkeypatch.setattr(tr.time, "sleep", lambda *_: None)
    config = make_config(groq_transcription_max_attempts=2)

    with pytest.raises(RuntimeError, match="HTTP 429"):
        tr._request_groq_transcript(chunk, config)

    assert len(attempts) == 2


def test_rejected_request_is_not_retried(monkeypatch, tmp_path):
    chunk = tmp_path / "part000.mp3"
    chunk.write_bytes(b"audio")
    attempts = []

    def fake_post(*args, **kwargs):
        attempts.append(1)
        return SimpleNamespace(status_code=401, headers={}, text="invalid api key")

    monkeypatch.setattr(tr.httpx, "post", fake_post)

    with pytest.raises(RuntimeError, match="invalid api key"):
        tr._request_groq_transcript(chunk, make_config())

    assert len(attempts) == 1


def test_existing_groq_key_under_an_alias_is_reused(monkeypatch):
    isolate_groq_env(monkeypatch)
    # A key entered earlier under a different name must not have to be copied.
    monkeypatch.setenv("GROQ_KEY", "gsk_alias_key")

    config = Config()

    assert config.groq_api_key == "gsk_alias_key"
    assert config.transcription_provider == "groq"


def test_groq_token_alias_is_reused(monkeypatch):
    isolate_groq_env(monkeypatch)
    monkeypatch.setenv("GROQ_API_TOKEN", "gsk_token_alias")

    assert Config().groq_api_key == "gsk_token_alias"


def test_groq_key_behind_an_openai_compatible_base_url_is_reused(monkeypatch):
    isolate_groq_env(monkeypatch)
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.groq.com/openai/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "gsk_via_openai_compatible")

    assert Config().groq_api_key == "gsk_via_openai_compatible"


def test_canonical_groq_key_wins_over_aliases(monkeypatch):
    isolate_groq_env(monkeypatch)
    monkeypatch.setenv("GROQ_API_KEY", "gsk_canonical")
    monkeypatch.setenv("GROQ_KEY", "gsk_alias")

    assert Config().groq_api_key == "gsk_canonical"


def test_no_groq_key_anywhere_keeps_assemblyai_working(monkeypatch):
    isolate_groq_env(monkeypatch)
    monkeypatch.delenv("TRANSCRIPTION_PROVIDER", raising=False)
    monkeypatch.setenv("ASSEMBLY_AI_API_KEY", "aai-key")

    config = Config()

    assert config.groq_api_key is None
    assert config.transcription_provider == "assemblyai"


class TestLegacyWhisperProviderIsRetired:
    """Old ``TRANSCRIPTION_PROVIDER=whisper`` config must never use the CPU.

    The pre-2026-12 self-host script exported that value when it could not see
    a key itself. Local Whisper is now disabled, so every spelling of the old
    setting resolves to an enabled cloud provider.
    """

    def _config(self, monkeypatch, *, admin_key: str | None, force_local: bool = False):
        isolate_groq_env(monkeypatch)
        monkeypatch.setenv("TRANSCRIPTION_PROVIDER", "whisper")
        if force_local:
            monkeypatch.setenv("SUPOCLIP_FORCE_LOCAL_WHISPER", "1")
        else:
            monkeypatch.delenv("SUPOCLIP_FORCE_LOCAL_WHISPER", raising=False)
        calls: dict[str, str | None] = {}

        def fake_cached(name: str):
            calls[name] = admin_key
            return admin_key if name == "GROQ_API_KEY" else None

        monkeypatch.setattr("src.config.get_cached_setting", fake_cached)
        monkeypatch.setattr("src.config.setting_prefers_admin", lambda name: False)
        return Config()

    def test_admin_key_switches_the_stored_whisper_default_to_groq(self, monkeypatch):
        config = self._config(monkeypatch, admin_key="gsk-from-admin")

        assert config.transcription_provider == "groq"
        assert config.groq_api_key == "gsk-from-admin"

    def test_force_local_env_does_not_enable_whisper(self, monkeypatch):
        config = self._config(monkeypatch, admin_key="gsk-from-admin", force_local=True)

        assert config.transcription_provider == "groq"

    def test_without_a_stored_key_the_legacy_value_still_uses_groq(self, monkeypatch):
        config = self._config(monkeypatch, admin_key=None)

        assert config.transcription_provider == "groq"


class TestGroqKeyFile:
    """`GroqKey-setzen.bat` writes the key to a file outside the checkout."""

    def _config(self, monkeypatch, tmp_path, content: str | None, provider_env: str | None = None):
        isolate_groq_env(monkeypatch)
        key_file = tmp_path / "groq.key"
        if content is not None:
            key_file.write_text(content, encoding="utf-8")
        monkeypatch.setenv("GROQ_API_KEY_FILE", str(key_file))
        monkeypatch.delenv("SUPOCLIP_FORCE_LOCAL_WHISPER", raising=False)
        if provider_env is None:
            monkeypatch.delenv("TRANSCRIPTION_PROVIDER", raising=False)
        else:
            monkeypatch.setenv("TRANSCRIPTION_PROVIDER", provider_env)
        monkeypatch.setattr("src.config.get_cached_setting", lambda name: None)
        monkeypatch.setattr("src.config.setting_prefers_admin", lambda name: False)
        return Config()

    def test_key_file_is_used_and_reported_as_the_source(self, monkeypatch, tmp_path):
        config = self._config(monkeypatch, tmp_path, "gsk_from_the_key_file_0123456789\n")

        assert config.groq_api_key == "gsk_from_the_key_file_0123456789"
        assert config.groq_api_key_source == "key_file"
        assert config.transcription_provider == "groq"

    def test_assignment_syntax_and_quotes_are_tolerated(self, monkeypatch, tmp_path):
        config = self._config(
            monkeypatch, tmp_path, 'GROQ_API_KEY="gsk_quoted_key_0123456789abcdef"\n'
        )

        assert config.groq_api_key == "gsk_quoted_key_0123456789abcdef"

    def test_key_file_with_legacy_whisper_env_uses_groq(self, monkeypatch, tmp_path):
        config = self._config(
            monkeypatch, tmp_path, "gsk_from_the_key_file_0123456789\n", provider_env="whisper"
        )

        assert config.transcription_provider == "groq"

    def test_missing_or_junk_file_changes_nothing(self, monkeypatch, tmp_path):
        assert self._config(monkeypatch, tmp_path, None).groq_api_key is None
        assert self._config(monkeypatch, tmp_path, "not a key\n").groq_api_key is None
