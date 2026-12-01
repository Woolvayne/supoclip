"""The autopilot's clock and rotation rules, without a database."""

from datetime import datetime, timezone

import pytest

from src.popular_discovery import PopularVideo
from src.services.autopilot_service import (
    AutopilotError,
    active_slot,
    choose_next_video,
    hour_offsets,
    next_source,
    normalize_sources,
    should_publish_now,
)


def test_sources_are_deduplicated_and_labelled():
    sources = normalize_sources(
        [
            {"type": "channel", "value": "@KanalEins"},
            {"type": "channel", "value": "@kanaleins"},
            {"type": "language", "value": "de-DE"},
        ]
    )

    assert [source["value"] for source in sources] == ["@KanalEins", "de"]
    assert sources[1]["label"] == "Deutsch"


@pytest.mark.parametrize(
    "raw",
    [
        [{"type": "podcast", "value": "x"}],
        [{"type": "channel", "value": "   "}],
        [{"type": "language", "value": "klingon"}],
        "not-a-list",
    ],
)
def test_bad_sources_are_rejected(raw):
    with pytest.raises(AutopilotError):
        normalize_sources(raw)


def test_at_most_twelve_sources():
    with pytest.raises(AutopilotError):
        normalize_sources([{"type": "channel", "value": f"@c{index}"} for index in range(13)])


def test_rotation_alternates_and_wraps():
    sources = [
        {"type": "channel", "value": "@a"},
        {"type": "channel", "value": "@b"},
        {"type": "language", "value": "de"},
    ]

    picked = [next_source(sources, index)["value"] for index in range(7)]

    assert picked == ["@a", "@b", "de", "@a", "@b", "de", "@a"]
    assert next_source([], 0) is None


def test_one_post_per_hour_means_the_top_of_every_hour():
    assert hour_offsets(1) == (0,)
    assert hour_offsets(2) == (0, 30)
    assert hour_offsets(3) == (0, 20, 40)
    assert hour_offsets(99) == (0,)


def test_slot_is_the_current_full_hour_in_the_workspace_timezone():
    now = datetime(2026, 11, 22, 14, 0, 30, tzinfo=timezone.utc)  # 15:00:30 Berlin

    slot = active_slot(now, timezone_name="Europe/Berlin")

    assert slot["slot_key"] == "2026-11-22T15:00"
    assert slot["next_slot_key"] == "2026-11-22T16:00"
    assert slot["next_slot_at"] == datetime(2026, 11, 22, 15, 0, tzinfo=timezone.utc)
    assert slot["minutes_since_slot"] == pytest.approx(0.5)


def test_slot_rolls_over_midnight_utc():
    now = datetime(2026, 11, 22, 23, 59, 59, tzinfo=timezone.utc)  # 00:59:59 Berlin

    slot = active_slot(now, timezone_name="Europe/Berlin")

    assert slot["slot_key"] == "2026-11-23T00:00"
    assert slot["next_slot_key"] == "2026-11-23T01:00"


def test_unknown_timezone_falls_back_instead_of_crashing():
    now = datetime(2026, 11, 22, 14, 0, tzinfo=timezone.utc)

    slot = active_slot(now, timezone_name="Mars/Olympus")

    # Falls back to the product default instead of raising.
    assert slot["slot_key"] == active_slot(now, timezone_name="Europe/Berlin")["slot_key"]


def test_publishing_is_due_only_inside_the_window_after_a_slot():
    just_after = datetime(2026, 11, 22, 14, 0, 20, tzinfo=timezone.utc)
    late = datetime(2026, 11, 22, 14, 30, tzinfo=timezone.utc)

    assert should_publish_now(just_after, timezone_name="Europe/Berlin") == (True, "2026-11-22T15:00")
    assert should_publish_now(late, timezone_name="Europe/Berlin") == (False, "2026-11-22T15:00")


def test_the_same_hour_is_never_published_twice():
    now = datetime(2026, 11, 22, 14, 1, tzinfo=timezone.utc)

    due, slot_key = should_publish_now(
        now, timezone_name="Europe/Berlin", last_published_slot="2026-11-22T15:00"
    )

    assert (due, slot_key) == (False, "2026-11-22T15:00")


def test_two_posts_per_hour_use_the_half_hour_slot():
    slot = active_slot(
        datetime(2026, 11, 22, 14, 10, tzinfo=timezone.utc),
        timezone_name="Europe/Berlin",
        posts_per_hour=2,
    )

    assert slot["slot_key"] == "2026-11-22T15:00"
    assert slot["next_slot_key"] == "2026-11-22T15:30"


def test_choosing_the_next_video_skips_used_and_short_sources():
    videos = [
        PopularVideo("useduseduse", "Schon geclippt", views=9_000_000, duration_seconds=1800),
        PopularVideo("shortshort1", "Short", views=8_000_000, duration_seconds=40),
        PopularVideo("longlonglon", "Podcast", views=1_200_000, duration_seconds=3600),
        PopularVideo("toolongtool", "Marathon", views=900_000, duration_seconds=20_000),
    ]

    picked = choose_next_video(
        videos, {"useduseduse"}, min_seconds=480, max_seconds=10800
    )

    assert picked is not None and picked.video_id == "longlonglon"
    assert choose_next_video(videos, {"useduseduse", "shortshort1", "longlonglon", "toolongtool"}) is None
