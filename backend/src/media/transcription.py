"""Transcription helpers for the video pipeline."""

from typing import Any
from typing import Dict
from typing import List
from typing import Optional
from typing import Tuple
from pathlib import Path
import assemblyai as aai
from ..config import get_config
import httpx
import json
import re
import time
from .common import (
    ANALYSIS_LONG_UTTERANCE_MAX_DURATION_MS,
    ANALYSIS_LONG_UTTERANCE_MAX_WORDS,
    ANALYSIS_SEGMENT_MAX_DURATION_MS,
    ANALYSIS_SEGMENT_MAX_WORDS,
    ANALYSIS_SEGMENT_MIN_WORDS,
    ANALYSIS_UTTERANCE_SPLIT_THRESHOLD_MS,
    ANALYSIS_UTTERANCE_SPLIT_THRESHOLD_WORDS,
    TRANSCRIPT_CACHE_SCHEMA_VERSION,
    _WHISPER_AVAILABLE,
    _WHISPER_MODEL_CACHE,
    _whisper,
    apply_cpu_core_limit,
    logger,
)
from .ffmpeg import (
    run_ffmpeg_command,
    select_audio_stream_index,
)


def _prepare_audio_for_transcription(video_path: Path) -> Path:
    """Extract a compact audio-only file for transcription."""
    audio_path = video_path.with_name(f"{video_path.stem}.transcription.mp3")
    if audio_path.exists() and audio_path.stat().st_size > 0:
        return audio_path

    # Transcribe the same track the renderer cuts, not ffmpeg's implicit pick.
    audio_stream = select_audio_stream_index(video_path)
    command = [
        "ffmpeg",
        "-y",
        "-i",
        str(video_path),
        *(["-map", f"0:a:{audio_stream}"] if audio_stream is not None else []),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-b:a",
        "64k",
        str(audio_path),
    ]
    try:
        result = run_ffmpeg_command(command, timeout=900)
    except FileNotFoundError:
        logger.warning(
            "ffmpeg is not available; falling back to source video for transcription"
        )
        return video_path

    if result.returncode != 0 or not audio_path.exists() or audio_path.stat().st_size == 0:
        logger.warning(
            "Failed to extract transcription audio with ffmpeg; falling back to source video"
        )
        return video_path

    logger.info(
        "Prepared transcription audio: %s (%.2f MB)",
        audio_path,
        audio_path.stat().st_size / (1024 * 1024),
    )
    return audio_path


GROQ_TRANSCRIPTION_MAX_UPLOAD_BYTES = 25 * 1024 * 1024
GROQ_AUDIO_SAMPLE_RATE = 16000
GROQ_AUDIO_BITRATE = "32k"


def _prepare_groq_audio(video_path: Path) -> Path:
    """Extract a tiny mono MP3 that fits Groq's 25 MB free-tier upload cap."""
    audio_path = video_path.with_name(f"{video_path.stem}.groq.mp3")
    if audio_path.exists() and audio_path.stat().st_size > 0:
        return audio_path

    audio_stream = select_audio_stream_index(video_path)
    command = [
        "ffmpeg",
        "-y",
        "-i",
        str(video_path),
        *(["-map", f"0:a:{audio_stream}"] if audio_stream is not None else []),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(GROQ_AUDIO_SAMPLE_RATE),
        "-b:a",
        GROQ_AUDIO_BITRATE,
        str(audio_path),
    ]
    try:
        result = run_ffmpeg_command(command, timeout=900)
    except FileNotFoundError:
        logger.warning(
            "ffmpeg is not available; falling back to the standard transcription audio"
        )
        return _prepare_audio_for_transcription(video_path)

    if result.returncode != 0 or not audio_path.exists() or audio_path.stat().st_size == 0:
        logger.warning(
            "Failed to extract Groq transcription audio with ffmpeg; using the standard audio"
        )
        return _prepare_audio_for_transcription(video_path)

    logger.info(
        "Prepared Groq transcription audio: %s (%.2f MB)",
        audio_path,
        audio_path.stat().st_size / (1024 * 1024),
    )
    return audio_path


def remove_transcription_audio_sidecars(video_path: Path) -> List[Path]:
    """Delete cached transcription audio for a source (both provider variants)."""
    candidates = [
        video_path.with_name(f"{video_path.stem}.transcription.mp3"),
        video_path.with_name(f"{video_path.stem}.groq.mp3"),
    ]
    candidates.extend(video_path.parent.glob(f"{video_path.stem}.groq.part*.mp3"))

    removed: List[Path] = []
    for candidate in candidates:
        try:
            if candidate.exists():
                candidate.unlink()
                removed.append(candidate)
        except OSError:
            continue
    return removed


def _probe_audio_duration_seconds(audio_path: Path) -> float:
    """Duration of an audio file in seconds; 0.0 when ffprobe cannot tell."""
    command = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(audio_path),
    ]
    try:
        result = run_ffmpeg_command(command, timeout=120)
    except FileNotFoundError:
        return 0.0
    if result.returncode != 0:
        return 0.0
    for line in reversed((result.stdout or "").strip().splitlines()):
        try:
            value = float(line.strip())
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    return 0.0


def _plan_groq_chunks(
    total_bytes: int,
    duration_seconds: float,
    chunk_seconds: int,
    max_bytes: int = GROQ_TRANSCRIPTION_MAX_UPLOAD_BYTES,
) -> List[Tuple[int, int]]:
    """Return ``(offset_seconds, length_seconds)`` pairs that fit one upload.

    The upload ceiling is the binding free-tier limit, so a chunk window is
    shrunk until the estimated size fits. Durations are whole seconds because
    they double as ffmpeg ``-ss``/``-t`` arguments.
    """
    if duration_seconds <= 0:
        return [(0, int(chunk_seconds))]
    if total_bytes <= max_bytes and duration_seconds <= chunk_seconds:
        return [(0, int(round(duration_seconds)))]

    bytes_per_second = total_bytes / duration_seconds
    window = float(chunk_seconds)
    while window > 60 and bytes_per_second * window > max_bytes:
        window = max(60.0, window / 2)

    plan: List[Tuple[int, int]] = []
    offset = 0.0
    while offset < duration_seconds - 0.5:
        length = min(window, duration_seconds - offset)
        plan.append((int(round(offset)), int(round(length))))
        offset += length
    return plan


def _split_groq_audio(
    audio_path: Path, plan: List[Tuple[int, int]]
) -> List[Tuple[Path, int]]:
    """Cut the audio into ``plan`` windows; returns ``(path, offset_seconds)``."""
    if len(plan) == 1 and plan[0][0] == 0:
        return [(audio_path, 0)]

    chunks: List[Tuple[Path, int]] = []
    for index, (offset, length) in enumerate(plan):
        chunk_path = audio_path.with_name(f"{audio_path.stem}.part{index:03d}.mp3")
        command = [
            "ffmpeg",
            "-y",
            "-ss",
            str(offset),
            "-t",
            str(length),
            "-i",
            str(audio_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(GROQ_AUDIO_SAMPLE_RATE),
            "-b:a",
            GROQ_AUDIO_BITRATE,
            str(chunk_path),
        ]
        result = run_ffmpeg_command(command, timeout=900)
        if result.returncode != 0 or not chunk_path.exists() or chunk_path.stat().st_size == 0:
            raise RuntimeError(
                f"Failed to split audio for Groq at offset {offset}s"
            )
        chunks.append((chunk_path, offset))
    return chunks


def _seconds_to_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _normalise_groq_word(word: Dict[str, Any], offset_seconds: int) -> Dict[str, Any]:
    """Shift a Groq word into the full-audio timeline (seconds stay seconds)."""
    return {
        "word": str(word.get("word") or word.get("text") or ""),
        "start": _seconds_to_float(word.get("start")) + offset_seconds,
        "end": _seconds_to_float(word.get("end")) + offset_seconds,
        "probability": _seconds_to_float(word.get("probability") or 1.0),
    }


def _groq_payloads_to_whisper_result(
    payloads: List[Tuple[Dict[str, Any], int]],
) -> Dict[str, Any]:
    """Merge chunk responses into one Whisper-shaped result with real timings.

    Each chunk reports timings relative to its own start, so the chunk offset is
    added before the segments are used for captions or analysis.
    """
    segments: List[Dict[str, Any]] = []
    texts: List[str] = []
    language: Optional[str] = None

    for payload, offset in payloads:
        if not language:
            detected = payload.get("language")
            language = detected if isinstance(detected, str) else None

        chunk_words = [
            _normalise_groq_word(word, offset)
            for word in payload.get("words") or []
            if isinstance(word, dict)
        ]
        chunk_segments = [seg for seg in payload.get("segments") or [] if isinstance(seg, dict)]

        if not chunk_segments:
            if chunk_words:
                segments.append(
                    {
                        "start": chunk_words[0]["start"],
                        "end": chunk_words[-1]["end"],
                        "text": str(payload.get("text") or "").strip(),
                        "words": chunk_words,
                    }
                )
        else:
            for segment in chunk_segments:
                start = _seconds_to_float(segment.get("start")) + offset
                end = _seconds_to_float(segment.get("end")) + offset
                segment_words = [
                    _normalise_groq_word(word, offset)
                    for word in segment.get("words") or []
                    if isinstance(word, dict)
                ]
                if not segment_words and chunk_words:
                    segment_words = [
                        word for word in chunk_words if start <= word["start"] < end
                    ]
                segments.append(
                    {
                        "start": start,
                        "end": end,
                        "text": str(segment.get("text") or "").strip(),
                        "words": segment_words,
                    }
                )

        text = str(payload.get("text") or "").strip()
        if text:
            texts.append(text)

    return {
        "text": " ".join(texts).strip(),
        "language": language,
        "segments": segments,
    }


def _groq_retry_wait_seconds(response, attempt: int, max_wait: float) -> float:
    """Honour ``Retry-After`` when Groq sends one, then fall back to backoff."""
    header = ""
    try:
        header = (response.headers.get("retry-after") or "").strip()
    except AttributeError:
        header = ""
    if header:
        try:
            return max(0.0, min(float(header), max_wait))
        except (TypeError, ValueError):
            pass
    return min(float(2**attempt), max_wait)


def _request_groq_transcript(chunk_path: Path, runtime_config) -> Dict[str, Any]:
    """Upload one chunk to Groq's OpenAI-compatible transcription endpoint."""
    url = f"{runtime_config.groq_transcription_base_url}/audio/transcriptions"
    headers = {"Authorization": f"Bearer {runtime_config.groq_api_key}"}
    language = (runtime_config.transcription_language or "").split("_", 1)[0]
    data: List[Tuple[str, str]] = [
        ("model", runtime_config.groq_transcription_model),
        ("response_format", "verbose_json"),
        ("temperature", "0"),
        ("timestamp_granularities[]", "word"),
        ("timestamp_granularities[]", "segment"),
    ]
    if language:
        data.append(("language", language))

    attempts = max(1, int(getattr(runtime_config, "groq_transcription_max_attempts", 4)))
    max_wait = float(getattr(runtime_config, "groq_transcription_max_retry_wait_seconds", 60))
    timeout = float(getattr(runtime_config, "groq_transcription_timeout_seconds", 300))

    for attempt in range(1, attempts + 1):
        try:
            with open(chunk_path, "rb") as handle:
                response = httpx.post(
                    url,
                    headers=headers,
                    data=data,
                    files={"file": (chunk_path.name, handle, "audio/mpeg")},
                    timeout=timeout,
                )
        except httpx.TransportError as error:
            if attempt == attempts:
                raise RuntimeError(
                    f"Groq transcription upload failed after {attempts} attempts: {error}"
                ) from None
            wait = min(float(2**attempt), max_wait)
            logger.warning(
                "Groq transcription upload failed (%s); retrying in %.0fs (%d/%d)",
                error,
                wait,
                attempt,
                attempts,
            )
            time.sleep(wait)
            continue

        if response.status_code == 200:
            try:
                return response.json()
            except ValueError:
                raise RuntimeError("Groq returned a malformed transcription response") from None

        if response.status_code in {408, 409, 425, 429, 500, 502, 503, 504}:
            if attempt == attempts:
                raise RuntimeError(
                    f"Groq transcription unavailable (HTTP {response.status_code}) "
                    f"after {attempts} attempts"
                )
            wait = _groq_retry_wait_seconds(response, attempt, max_wait)
            logger.warning(
                "Groq transcription unavailable (HTTP %s); retrying in %.0fs (%d/%d)",
                response.status_code,
                wait,
                attempt,
                attempts,
            )
            time.sleep(wait)
            continue

        body = (getattr(response, "text", "") or "")[:300]
        raise RuntimeError(
            f"Groq rejected the transcription request (HTTP {response.status_code}): {body}"
        )

    raise RuntimeError("Groq transcription failed without a response")


def _submit_and_wait_for_assemblyai_transcript(
    transcriber,
    media_path: Path,
    config_obj,
    timeout_seconds: int,
):
    """Submit a transcript job and poll with a total timeout."""
    # Uploads are safe to retry: they do not create a paid transcript. Keep the
    # transcript POST outside this loop because a timeout may hide its success.
    for attempt in range(1, 4):
        try:
            audio_url = transcriber.upload_file(str(media_path))
            break
        except (httpx.TransportError, aai.AssemblyAIError) as error:
            status = getattr(error, "status_code", None)
            retryable = isinstance(error, httpx.TransportError) or status in {408, 429, 500, 502, 503, 504}
            if not retryable:
                raise
            if attempt == 3:
                raise RuntimeError(
                    "AssemblyAI audio upload unavailable after 3 attempts"
                    + (f" (HTTP {status})." if status else ".")
                ) from None
            logger.warning("AssemblyAI audio upload failed (HTTP %s); retrying upload (%s/3)", status, attempt)
            time.sleep(2.0 ** attempt)
    submitted = transcriber.submit(audio_url, config=config_obj)
    if not submitted.id:
        raise RuntimeError("AssemblyAI did not return a transcript ID")

    logger.info("AssemblyAI transcript submitted: %s", submitted.id)
    deadline = time.monotonic() + timeout_seconds
    next_log_at = 0.0
    consecutive_failures = 0

    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(
                f"AssemblyAI transcript {submitted.id} did not complete within {timeout_seconds}s"
            )
        # The SDK poller uses the upload timeout (often 900s) for every GET.
        # Bound each poll without changing the shared client's timeout.
        try:
            response = submitted._client.http_client.get(  # noqa: SLF001
                f"{aai.api.ENDPOINT_TRANSCRIPT}/{submitted.id}",
                timeout=min(30.0, remaining),
            )
            response.raise_for_status()
            response = aai.types.TranscriptResponse(**response.json())
            consecutive_failures = 0
        except (httpx.TransportError, httpx.HTTPStatusError) as error:
            if isinstance(error, httpx.HTTPStatusError) and error.response.status_code not in {408, 429, 500, 502, 503, 504}:
                raise
            consecutive_failures += 1
            logger.warning("AssemblyAI status polling unavailable; retrying the existing transcript")
            time.sleep(min(30.0, 2.0 ** min(consecutive_failures, 4),
                           max(0.0, deadline - time.monotonic())))
            continue
        transcript = aai.Transcript.from_response(
            client=submitted._client,  # noqa: SLF001
            response=response,
        )

        if transcript.status in (
            aai.TranscriptStatus.completed,
            aai.TranscriptStatus.error,
        ):
            return transcript

        now = time.monotonic()
        if now >= deadline:
            raise TimeoutError(
                f"AssemblyAI transcript {submitted.id} did not complete within {timeout_seconds}s"
            )

        if now >= next_log_at:
            logger.info(
                "AssemblyAI transcript %s still %s",
                submitted.id,
                transcript.status,
            )
            next_log_at = now + 30

        time.sleep(min(aai.settings.polling_interval, max(0.0, deadline - now)))


def _assemblyai_speech_models_value(speech_model: str) -> List[str]:
    """Prefer Universal-3.5 Pro; retain Universal-2 for unsupported languages.

    Explicit low-cost aliases remain available for self-hosted configurations.
    Legacy quality aliases upgrade to the current Pro model.
    """
    normalized = (speech_model or "universal-3-5-pro").strip().lower()
    if normalized in {"nano", "universal-2"}:
        return ["universal-2"]
    return ["universal-3-5-pro", "universal-2"]


def _get_whisper_model(model_name: str = "base"):
    """Load and cache a Whisper model by name."""
    if not _WHISPER_AVAILABLE:
        raise RuntimeError(
            "Whisper is not installed. Install it with: uv add openai-whisper"
        )
    if model_name not in _WHISPER_MODEL_CACHE:
        apply_cpu_core_limit()
        logger.info("Loading Whisper model: %s", model_name)
        _WHISPER_MODEL_CACHE[model_name] = _whisper.load_model(model_name)
    return _WHISPER_MODEL_CACHE[model_name]


def transcribe_with_whisper(
    video_path: Path, model_name: str = "base", language: Optional[str] = None
) -> Dict[str, Any]:
    """Transcribe video using local Whisper with word-level timestamps.

    ``language`` None lets Whisper detect it; AssemblyAI-style codes such as
    ``en_us`` are reduced to the ISO 639-1 base Whisper expects.
    """
    apply_cpu_core_limit()
    audio_path = _prepare_audio_for_transcription(video_path)
    model = _get_whisper_model(model_name)
    whisper_language = language.split("_", 1)[0] if language else None
    logger.info(
        "Starting Whisper transcription with model: %s (language: %s)",
        model_name,
        whisper_language or "auto",
    )
    return model.transcribe(str(audio_path), word_timestamps=True, language=whisper_language)


def _whisper_result_to_transcript_data(whisper_result: Dict[str, Any]) -> Dict[str, Any]:
    """Convert a Whisper result dict to the standard transcript-cache format.

    Whisper reports timings in seconds; the cache (and AssemblyAI path) stores
    milliseconds, so each timestamp is multiplied by 1000 here.
    """
    words_data: List[Dict[str, Any]] = []
    utterances_data: List[Dict[str, Any]] = []

    for segment in whisper_result.get("segments") or []:
        seg_words = [
            {
                "text": w.get("word", w.get("text", "")),
                "start": int(w["start"] * 1000) if isinstance(w.get("start"), float) else int(w.get("start", 0)),
                "end": int(w["end"] * 1000) if isinstance(w.get("end"), float) else int(w.get("end", 0)),
                "confidence": w.get("probability", w.get("confidence", 1.0)),
                "speaker": None,
            }
            for w in segment.get("words") or []
        ]
        utterances_data.append(
            {
                "text": segment.get("text", ""),
                "start": int(segment["start"] * 1000) if "start" in segment else 0,
                "end": int(segment["end"] * 1000) if "end" in segment else 0,
                "speaker": None,
                "words": seg_words,
            }
        )
        words_data.extend(seg_words)

    return {
        "version": TRANSCRIPT_CACHE_SCHEMA_VERSION,
        "words": words_data,
        "utterances": utterances_data,
        "text": whisper_result.get("text", ""),
        "language_code": whisper_result.get("language"),
    }


def transcribe_with_youtube_captions(video_url: str) -> Optional[str]:
    """Extract a plain-text transcript from a YouTube video's captions via yt-dlp.

    Only valid for YouTube-sourced videos. Returns plain text without word-level
    timestamps, so subtitle generation is not supported on this path.
    """
    try:
        import yt_dlp
    except ImportError:
        logger.error("yt-dlp is required for YouTube caption extraction")
        return None

    video_id = None
    match = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})", video_url)
    if match:
        video_id = match.group(1)

    if not video_id:
        logger.error("Could not extract YouTube video ID from URL: %s", video_url)
        return None

    temp_dir = Path(get_config().temp_dir)
    temp_dir.mkdir(parents=True, exist_ok=True)
    subs_path = temp_dir / f"{video_id}.en.vtt"

    try:
        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "writesubtitles": True,
            "writeautomaticsub": True,
            "subtitleslangs": ["en"],
            "subtitlesformat": "vtt",
            "skip_download": True,
            "outtmpl": str(temp_dir / video_id),
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([video_url])

        if subs_path.exists():
            text = subs_path.read_text(encoding="utf-8")
            lines = []
            for line in text.splitlines():
                stripped = line.strip()
                if (
                    stripped
                    and not stripped.startswith("WEBVTT")
                    and not stripped.startswith("Kind:")
                    and not stripped.startswith("Language:")
                    and "-->" not in line
                    and not stripped.startswith("NOTE")
                    and not re.match(r"^\d+$", stripped)
                ):
                    lines.append(stripped)
            return " ".join(lines)

        logger.warning("No English captions found for video %s", video_id)
        return None

    except Exception as e:
        logger.error("Failed to extract YouTube captions: %s", e)
        return None
    finally:
        for f in temp_dir.glob(f"{video_id}.*"):
            if f.suffix in (".vtt", ".srt", ".ttml", ".json"):
                try:
                    f.unlink()
                except OSError:
                    pass


def get_video_transcript(
    video_path: Path,
    speech_model: str = "universal",
    source_url: Optional[str] = None,
) -> str:
    """Get a video transcript using the configured provider.

    Dispatches to AssemblyAI, local Whisper, or YouTube captions based on
    ``TRANSCRIPTION_PROVIDER``. ``source_url`` enables the youtube_captions
    provider, which needs the original URL rather than a local file path.
    """
    logger.info(f"Getting transcript for: {video_path}")
    runtime_config = get_config()
    provider = runtime_config.transcription_provider

    try:
        return _run_provider_timed(
            provider, video_path, speech_model, source_url, runtime_config
        )
    except ValueError:
        # Configuration errors (for example a missing source URL) must surface
        # immediately instead of silently switching providers.
        raise
    except Exception as error:
        fallback = _resolve_transcription_fallback(provider, runtime_config)
        if not fallback:
            raise
        logger.warning(
            "%s transcription failed (%s); falling back to %s",
            provider,
            error,
            fallback,
        )
        return _run_provider_timed(
            fallback, video_path, speech_model, source_url, runtime_config
        )


def local_whisper_available() -> bool:
    """True when a local Whisper model can run (the slow, CPU-only path)."""
    return bool(_WHISPER_AVAILABLE)


def _run_provider_timed(
    provider: str,
    video_path: Path,
    speech_model: str,
    source_url: Optional[str],
    runtime_config,
) -> str:
    """Run one provider and log how long it took.

    Without this, "the task is slow" is unattributable: local Whisper and Groq
    look identical in the log except for the elapsed time.
    """
    started = time.perf_counter()
    transcript = _run_transcription_provider(
        provider, video_path, speech_model, source_url, runtime_config
    )
    elapsed = time.perf_counter() - started
    if provider == "whisper":
        logger.warning(
            "[transcription] local Whisper took %.1fs - this is the slow path. "
            "A Groq key (GROQ_API_KEY) transcribes the same audio roughly 100x faster.",
            elapsed,
        )
    else:
        logger.info("[transcription] %s took %.1fs", provider, elapsed)
    return transcript


def _run_transcription_provider(
    provider: str,
    video_path: Path,
    speech_model: str,
    source_url: Optional[str],
    runtime_config,
) -> str:
    """Run one transcription provider by name."""
    if provider == "groq":
        return _get_transcript_with_groq(video_path, runtime_config)
    if provider == "whisper":
        return _get_transcript_with_whisper(video_path, runtime_config)
    if provider == "youtube_captions":
        if not source_url:
            raise ValueError(
                "youtube_captions provider requires a YouTube URL. "
                "Pass source_url to get_video_transcript()."
            )
        return _get_transcript_with_youtube_captions(source_url)
    return _get_transcript_with_assemblyai(video_path, speech_model, runtime_config)


def _resolve_transcription_fallback(provider: str, runtime_config) -> Optional[str]:
    """Backup provider for a failed primary attempt, or None when unusable."""
    configured = getattr(runtime_config, "transcription_fallback_provider", "whisper")
    if configured in (None, "", "none"):
        return None

    candidates = [configured]
    if configured == "whisper":
        candidates.append("assemblyai")
    elif configured == "assemblyai":
        candidates.append("whisper")

    for candidate in candidates:
        if candidate == provider:
            continue
        if candidate == "whisper":
            if _WHISPER_AVAILABLE:
                return "whisper"
            logger.warning(
                "Whisper is the configured fallback but the package is not installed"
            )
            continue
        if candidate == "assemblyai":
            if getattr(runtime_config, "assembly_ai_api_key", None):
                return "assemblyai"
            logger.warning(
                "AssemblyAI is the configured fallback but ASSEMBLY_AI_API_KEY is empty"
            )
            continue
        if candidate == "groq":
            if getattr(runtime_config, "groq_api_key", None):
                return "groq"
            logger.warning("Groq is the configured fallback but GROQ_API_KEY is empty")
            continue
    return None


def _get_transcript_with_groq(video_path: Path, runtime_config) -> str:
    """Transcribe with Groq's hosted Whisper, chunked under the upload cap.

    Groq returns word-level timings, so the merged result feeds the same
    transcript cache and caption pipeline the local Whisper provider uses.
    """
    if not getattr(runtime_config, "groq_api_key", None):
        raise RuntimeError(
            "GROQ_API_KEY is not configured (required when TRANSCRIPTION_PROVIDER=groq)"
        )

    model = runtime_config.groq_transcription_model
    chunk_seconds = int(getattr(runtime_config, "groq_transcription_chunk_seconds", 1800))
    logger.info("Starting Groq transcription with model: %s", model)

    audio_path = _prepare_groq_audio(video_path)
    duration_seconds = _probe_audio_duration_seconds(audio_path)
    total_bytes = audio_path.stat().st_size
    if total_bytes > GROQ_TRANSCRIPTION_MAX_UPLOAD_BYTES and duration_seconds <= 0:
        raise RuntimeError(
            "Groq needs the audio duration to split a file over 25 MB, but ffprobe "
            "did not return one"
        )

    plan = _plan_groq_chunks(total_bytes, duration_seconds, chunk_seconds)
    logger.info(
        "Groq transcription plan: %d chunk(s) from %.2f MB of audio",
        len(plan),
        total_bytes / (1024 * 1024),
    )

    created_chunks: List[Path] = []
    started = time.monotonic()
    try:
        chunks = _split_groq_audio(audio_path, plan)
        created_chunks = [path for path, _ in chunks if path != audio_path]
        payloads: List[Tuple[Dict[str, Any], int]] = []
        for index, (chunk_path, offset) in enumerate(chunks, start=1):
            chunk_started = time.monotonic()
            payload = _request_groq_transcript(chunk_path, runtime_config)
            word_count = len(payload.get("words") or [])
            logger.info(
                "Groq chunk %d/%d transcribed in %.1fs (%.2f MB, %d words)",
                index,
                len(chunks),
                time.monotonic() - chunk_started,
                chunk_path.stat().st_size / (1024 * 1024),
                word_count,
            )
            payloads.append((payload, offset))
    finally:
        for chunk_path in created_chunks:
            try:
                chunk_path.unlink(missing_ok=True)
            except OSError:
                pass

    merged = _groq_payloads_to_whisper_result(payloads)
    if not merged["segments"]:
        raise RuntimeError("Groq returned no transcript segments")

    formatted_lines = format_transcript_for_analysis(merged)
    cache_transcript_data(video_path, merged)

    result = "\n".join(formatted_lines)
    logger.info(
        "Groq transcript formatted: %d segments, %d chars in %.1fs",
        len(formatted_lines),
        len(result),
        time.monotonic() - started,
    )
    return result


def _get_transcript_with_assemblyai(
    video_path: Path, speech_model: str, runtime_config
) -> str:
    """Get transcript using AssemblyAI with word-level timing for precise subtitles."""
    # A job owns its client: concurrent jobs must not mutate shared SDK settings.
    client = aai.Client(settings=aai.Settings(
        api_key=runtime_config.assembly_ai_api_key,
        base_url=aai.settings.base_url,
        http_timeout=getattr(runtime_config, "assembly_ai_request_timeout_seconds", 60),
    ))
    transcriber = aai.Transcriber(client=client)

    # AssemblyAI now requires the plural `speech_models` list; the singular
    # `best`/`nano`/`universal` values were deprecated server-side.
    selected_model = getattr(runtime_config, "assembly_ai_speech_model", "") or speech_model
    speech_models_value = _assemblyai_speech_models_value(selected_model)

    # Without a language, AssemblyAI assumes US English and garbles everything
    # else; detection also routes to the first listed model that supports it.
    language = runtime_config.transcription_language
    config_obj = aai.TranscriptionConfig(
        speaker_labels=True,
        punctuate=True,
        format_text=True,
        speech_models=speech_models_value,
        language_code=language or None,
        language_detection=None if language else True,
    )

    try:
        logger.info("Starting AssemblyAI transcription")
        transcription_media_path = _prepare_audio_for_transcription(video_path)
        # Once submitted, a polling timeout must not submit another paid job or
        # restart the full transcription budget. Retry status GETs above instead.
        transcript = _submit_and_wait_for_assemblyai_transcript(
            transcriber,
            transcription_media_path,
            config_obj,
            runtime_config.assembly_ai_http_timeout_seconds,
        )

        if transcript is None:
            raise RuntimeError("AssemblyAI transcription did not return a transcript")

        if transcript.status == aai.TranscriptStatus.error:
            logger.error(f"AssemblyAI transcription failed: {transcript.error}")
            raise Exception(f"Transcription failed: {transcript.error}")

        response = getattr(transcript, "json_response", None) or {}
        logger.info(
            "AssemblyAI transcript language: %s (confidence: %s)",
            response.get("language_code") or language or "unknown",
            response.get("language_confidence"),
        )

        formatted_lines = format_transcript_for_analysis(transcript)
        cache_transcript_data(video_path, transcript)

        result = "\n".join(formatted_lines)
        logger.info(
            f"Transcript formatted: {len(formatted_lines)} segments, {len(result)} chars"
        )
        return result

    except Exception as e:
        logger.error(f"Error in AssemblyAI transcription: {e}")
        raise
    finally:
        client.http_client.close()


def _get_transcript_with_whisper(video_path: Path, runtime_config) -> str:
    """Get transcript using local Whisper with word-level timestamps."""
    model_name = runtime_config.whisper_model
    logger.info("Starting Whisper transcription with model: %s", model_name)
    whisper_result = transcribe_with_whisper(
        video_path, model_name, runtime_config.transcription_language or None
    )

    formatted_lines = format_transcript_for_analysis(whisper_result)
    cache_transcript_data(video_path, whisper_result)

    result = "\n".join(formatted_lines)
    logger.info(
        "Whisper transcript formatted: %d segments, %d chars",
        len(formatted_lines),
        len(result),
    )
    return result


def _get_transcript_with_youtube_captions(source_url: str) -> str:
    """Get transcript from YouTube captions (plain text, no word timings)."""
    logger.info("Extracting YouTube captions for: %s", source_url)
    transcript = transcribe_with_youtube_captions(source_url)
    if not transcript:
        raise RuntimeError(
            "YouTube caption extraction failed or returned no captions. "
            "Falling back requires a different TRANSCRIPTION_PROVIDER."
        )
    logger.info("YouTube caption transcript: %d chars", len(transcript))
    return transcript


def cache_transcript_data(video_path: Path, transcript) -> None:
    """Cache transcript data for subtitle generation.

    Handles both AssemblyAI transcript objects and Whisper result dicts.
    """
    cache_path = video_path.with_suffix(".transcript_cache.json")

    if isinstance(transcript, dict):
        cache_data = _whisper_result_to_transcript_data(transcript)
        with open(cache_path, "w") as f:
            json.dump(cache_data, f)
        logger.info("Cached %d words to %s", len(cache_data["words"]), cache_path)
        return

    words_data = []
    if transcript.words:
        words_data = [_serialize_transcript_word(word) for word in transcript.words]

    utterances_data = []
    if getattr(transcript, "utterances", None):
        utterances_data = [
            {
                "text": utterance.text,
                "start": utterance.start,
                "end": utterance.end,
                "speaker": getattr(utterance, "speaker", None),
                "words": [
                    _serialize_transcript_word(word)
                    for word in getattr(utterance, "words", []) or []
                ],
            }
            for utterance in transcript.utterances
        ]

    response = getattr(transcript, "json_response", None)
    language_code = response.get("language_code") if isinstance(response, dict) else None
    if not language_code:
        language_code = getattr(getattr(transcript, "config", None), "language_code", None)

    cache_data = {
        "version": TRANSCRIPT_CACHE_SCHEMA_VERSION,
        "words": words_data,
        "utterances": utterances_data,
        "text": transcript.text,
        # Lets language-specific cleanup (e.g. default filler words) avoid
        # cutting ordinary words in other languages.
        "language_code": language_code if isinstance(language_code, str) else None,
    }

    with open(cache_path, "w") as f:
        json.dump(cache_data, f)

    logger.info(f"Cached {len(words_data)} words to {cache_path}")


def load_cached_transcript_data(video_path: Path) -> Optional[Dict]:
    """Load cached AssemblyAI transcript data."""
    cache_path = video_path.with_suffix(".transcript_cache.json")

    if not cache_path.exists():
        return None

    try:
        with open(cache_path, "r") as f:
            payload = json.load(f)
            if "version" not in payload:
                payload["version"] = TRANSCRIPT_CACHE_SCHEMA_VERSION
                payload.setdefault("utterances", [])
            return payload
    except Exception as e:
        logger.warning(f"Failed to load transcript cache: {e}")
        return None


def _serialize_transcript_word(word) -> Dict[str, Any]:
    if isinstance(word, dict):
        return {
            "text": word.get("word", word.get("text", "")),
            "start": int(word["start"] * 1000) if isinstance(word.get("start"), float) else int(word.get("start", 0)),
            "end": int(word["end"] * 1000) if isinstance(word.get("end"), float) else int(word.get("end", 0)),
            "confidence": word.get("probability", word.get("confidence", 1.0)),
            "speaker": word.get("speaker"),
        }
    return {
        "text": word.text,
        "start": word.start,
        "end": word.end,
        "confidence": word.confidence if hasattr(word, "confidence") else 1.0,
        "speaker": getattr(word, "speaker", None),
    }


def _join_transcript_tokens(tokens: List[str]) -> str:
    text = " ".join(token.strip() for token in tokens if token and token.strip())
    for before, after in (
        (" ,", ","),
        (" .", "."),
        (" !", "!"),
        (" ?", "?"),
        (" ;", ";"),
        (" :", ":"),
        (" n't", "n't"),
        (" 're", "'re"),
        (" 've", "'ve"),
        (" 'll", "'ll"),
        (" 'd", "'d"),
        (" 'm", "'m"),
        (" 's", "'s"),
    ):
        text = text.replace(before, after)
    return text.strip()


def _format_words_for_analysis(
    words: List[Any],
    speaker: Optional[str] = None,
    *,
    min_words_per_segment: int = ANALYSIS_SEGMENT_MIN_WORDS,
    max_words_per_segment: int = ANALYSIS_SEGMENT_MAX_WORDS,
    max_duration_ms: int = ANALYSIS_SEGMENT_MAX_DURATION_MS,
) -> List[str]:
    if not words:
        return []

    formatted_lines: List[str] = []
    current_words: List[Any] = []
    current_start: Optional[int] = None

    def flush_segment() -> None:
        nonlocal current_words, current_start
        if not current_words:
            return
        start_time = format_ms_to_timestamp(current_words[0].start)
        end_time = format_ms_to_timestamp(current_words[-1].end)
        text = _join_transcript_tokens([word.text for word in current_words])
        if text:
            speaker_prefix = f"Speaker {speaker}: " if speaker else ""
            formatted_lines.append(f"[{start_time} - {end_time}] {speaker_prefix}{text}")
        current_words = []
        current_start = None

    for word in words:
        if current_start is None:
            current_start = word.start

        current_words.append(word)
        duration_ms = word.end - current_start
        segment_word_count = len(current_words)
        ends_sentence = str(word.text).endswith((".", "!", "?"))

        should_flush = False
        if segment_word_count >= max_words_per_segment:
            should_flush = True
        elif (
            ends_sentence
            and segment_word_count >= min_words_per_segment
        ):
            should_flush = True
        elif (
            duration_ms >= max_duration_ms
            and segment_word_count >= min_words_per_segment
        ):
            should_flush = True

        if should_flush:
            flush_segment()

    flush_segment()
    return formatted_lines


def format_transcript_for_analysis(transcript) -> List[str]:
    """Format transcripts into readable timestamped segments for AI analysis.

    Handles both AssemblyAI transcript objects (utterances/words with ms
    timings) and Whisper result dicts (segments with second-based timings).
    """
    # Whisper result dict: treat each segment as an utterance, converting the
    # second-based timings to milliseconds to match the timestamp formatter.
    if isinstance(transcript, dict):
        formatted_lines = []
        for segment in transcript.get("segments") or []:
            start_ms = int(segment.get("start", 0) * 1000)
            end_ms = int(segment.get("end", 0) * 1000)
            formatted_lines.append(
                f"[{format_ms_to_timestamp(start_ms)} - {format_ms_to_timestamp(end_ms)}] "
                f"{segment.get('text', '').strip()}"
            )
        return formatted_lines

    utterances = getattr(transcript, "utterances", None) or []
    if utterances:
        formatted_lines = []
        for utterance in utterances:
            utterance_words = list(getattr(utterance, "words", []) or [])
            utterance_duration = max(0, int(utterance.end) - int(utterance.start))
            if utterance_words and (
                utterance_duration > ANALYSIS_UTTERANCE_SPLIT_THRESHOLD_MS
                or len(utterance_words) > ANALYSIS_UTTERANCE_SPLIT_THRESHOLD_WORDS
            ):
                formatted_lines.extend(
                    _format_words_for_analysis(
                        utterance_words,
                        getattr(utterance, "speaker", None),
                        max_words_per_segment=ANALYSIS_LONG_UTTERANCE_MAX_WORDS,
                        max_duration_ms=ANALYSIS_LONG_UTTERANCE_MAX_DURATION_MS,
                    )
                )
                continue

            start_time = format_ms_to_timestamp(utterance.start)
            end_time = format_ms_to_timestamp(utterance.end)
            speaker = getattr(utterance, "speaker", None)
            speaker_prefix = f"Speaker {speaker}: " if speaker else ""
            formatted_lines.append(
                f"[{start_time} - {end_time}] {speaker_prefix}{utterance.text}"
            )
        return formatted_lines

    formatted_lines = []
    words = getattr(transcript, "words", None) or []
    if not words:
        return formatted_lines

    logger.info(f"Processing {len(words)} words with precise timing")
    return _format_words_for_analysis(words)


def format_ms_to_timestamp(ms: int) -> str:
    """Format milliseconds to MM:SS format."""
    seconds = ms // 1000
    minutes = seconds // 60
    seconds = seconds % 60
    return f"{minutes:02d}:{seconds:02d}"
