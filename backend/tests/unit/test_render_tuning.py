"""Rendering speed knobs stay overridable so a CPU-only box can render faster.

The self-host launcher used to pin every worker to two cores and always encode
with x264 ``medium`` at CRF 19, which is the slowest part of the pipeline on a
small machine. ``SUPOCLIP_MAX_CPU_CORES`` now sizes the worker to the host, and
``SUPOCLIP_X264_PRESET`` / ``SUPOCLIP_FINAL_CRF`` pick the encoder speed.
"""

from __future__ import annotations

from src.media.common import FINAL_VIDEO_CRF, FINAL_VIDEO_PRESET, _int_env

X264_PRESETS = {
    "ultrafast",
    "superfast",
    "veryfast",
    "faster",
    "fast",
    "medium",
    "slow",
    "slower",
    "veryslow",
    "placebo",
}


def test_int_env_falls_back_to_the_default(monkeypatch):
    monkeypatch.delenv("SUPOCLIP_TEST_CRF", raising=False)

    assert _int_env("SUPOCLIP_TEST_CRF", 19, 14, 32) == 19


def test_int_env_clamps_out_of_range_values(monkeypatch):
    monkeypatch.setenv("SUPOCLIP_TEST_CRF", "99")

    assert _int_env("SUPOCLIP_TEST_CRF", 19, 14, 32) == 32

    monkeypatch.setenv("SUPOCLIP_TEST_CRF", "5")

    assert _int_env("SUPOCLIP_TEST_CRF", 19, 14, 32) == 14


def test_int_env_ignores_junk_instead_of_raising(monkeypatch):
    for junk in ("", "   ", "abc", "19.5", "CRF19"):
        monkeypatch.setenv("SUPOCLIP_TEST_CRF", junk)

        assert _int_env("SUPOCLIP_TEST_CRF", 19, 14, 32) == 19


def test_render_constants_keep_their_documented_shape():
    # Quality-first defaults, but a valid override from the launcher must not
    # be able to produce an encoder setting ffmpeg rejects.
    assert isinstance(FINAL_VIDEO_CRF, int)
    assert 14 <= FINAL_VIDEO_CRF <= 32
    assert FINAL_VIDEO_PRESET in X264_PRESETS
