"""Fixed clock-time posting: "19:00, then 20:00, then tomorrow 19:00 again"."""

from datetime import datetime, timezone

import pytest

from src.services.publish_schedule import (
    next_publish_slots,
    normalize_publish_times,
    resolve_timezone,
)


def test_normalize_publish_times_accepts_lists_strings_and_sorts():
    assert normalize_publish_times(["20:00", "19:00"]) == ["19:00", "20:00"]
    assert normalize_publish_times("19:00, 20:00;21:30") == ["19:00", "20:00", "21:30"]
    assert normalize_publish_times(["9:05"]) == ["09:05"]
    # Duplicates, junk and out-of-range values are dropped.
    assert normalize_publish_times(["19:00", "19:00", "24:00", "19:60", "abc"]) == ["19:00"]
    assert normalize_publish_times(None) == []
    assert normalize_publish_times("") == []


def test_resolve_timezone_falls_back_to_utc():
    assert str(resolve_timezone("Europe/Berlin")) == "Europe/Berlin"
    assert str(resolve_timezone("Nope/Nowhere")) == "UTC"
    assert str(resolve_timezone(None)) == "UTC"


def test_next_publish_slots_walks_the_configured_times():
    # 18:10 in Berlin on 2026-11-22 (= 17:10 UTC).
    now = datetime(2026, 11, 22, 17, 10, tzinfo=timezone.utc)
    slots = next_publish_slots(
        ["19:00", "20:00"], 4, timezone_name="Europe/Berlin", now=now
    )

    local = [slot.astimezone(resolve_timezone("Europe/Berlin")) for slot in slots]
    assert [(s.day, s.hour, s.minute) for s in local] == [
        (22, 19, 0),
        (22, 20, 0),
        (23, 19, 0),
        (23, 20, 0),
    ]
    assert all(slot.tzinfo is not None for slot in slots)


def test_next_publish_slots_starts_at_the_next_time_not_the_first_one():
    # 21:30 Berlin: both today's slots have passed, so the first slot is tomorrow 19:00.
    now = datetime(2026, 11, 22, 20, 30, tzinfo=timezone.utc)
    slots = next_publish_slots(
        ["19:00", "20:00"], 2, timezone_name="Europe/Berlin", now=now
    )
    local = [slot.astimezone(resolve_timezone("Europe/Berlin")) for slot in slots]
    assert [(s.day, s.hour) for s in local] == [(23, 19), (23, 20)]


def test_next_publish_slots_keeps_the_timezone_and_returns_utc():
    now = datetime(2026, 11, 22, 17, 10, tzinfo=timezone.utc)
    slots = next_publish_slots(["19:00"], 1, timezone_name="Europe/Berlin", now=now)
    assert slots[0].utcoffset() == timezone.utc.utcoffset(None)
    assert slots[0].hour == 18  # 19:00 Berlin in winter is 18:00 UTC


def test_next_publish_slots_without_times_or_count_is_empty():
    now = datetime(2026, 11, 22, 17, 10, tzinfo=timezone.utc)
    assert next_publish_slots([], 3, now=now) == []
    assert next_publish_slots(["19:00"], 0, now=now) == []
    assert next_publish_slots("nonsense", 3, now=now) == []


@pytest.mark.parametrize("count", [1, 5, 12])
def test_next_publish_slots_are_strictly_increasing(count):
    now = datetime(2026, 11, 22, 17, 10, tzinfo=timezone.utc)
    slots = next_publish_slots(["07:00", "12:00", "19:00"], count, now=now)
    assert len(slots) == count
    assert slots == sorted(slots)
    assert len(set(slots)) == len(slots)
    assert all(slot > now for slot in slots)
