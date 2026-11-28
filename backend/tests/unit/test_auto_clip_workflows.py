"""Unit tests for the auto-clip workflow building blocks.

Pure parsing/selection logic plus the marker semantics of the clipping step;
network access and the database stay out of these tests.
"""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.auto_clip_service import AutoClipService
from src.youtube_channels import (
    ChannelFeedEntry,
    ChannelFeedError,
    ChannelResolutionError,
    channel_id_from_page_html,
    channel_id_from_url,
    normalize_channel_url,
    parse_channel_feed,
    select_new_entries,
)

FEED_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
      xmlns:media="http://search.yahoo.com/mrss/"
      xmlns="http://www.w3.org/2005/Atom">
  <title>Example Channel</title>
  <entry>
    <id>yt:video:NEWEST00000000000000000</id>
    <yt:videoId>NEWEST00000000000000000</yt:videoId>
    <title>Newest video</title>
    <published>2026-11-27T12:00:00+00:00</published>
  </entry>
  <entry>
    <id>yt:video:MIDDLE00000000000000000</id>
    <yt:videoId>MIDDLE00000000000000000</yt:videoId>
    <title>Middle video</title>
    <published>2026-11-20T12:00:00+00:00</published>
  </entry>
  <entry>
    <id>yt:video:OLDEST00000000000000000</id>
    <title>Oldest video (id only in the entry id)</title>
    <published>2026-11-13T12:00:00+00:00</published>
  </entry>
</feed>
"""


def entry(video_id: str, published: str, title: str = "") -> ChannelFeedEntry:
    return ChannelFeedEntry(
        video_id=video_id,
        title=title or video_id,
        published_at=datetime.fromisoformat(published).replace(tzinfo=timezone.utc),
    )


class TestChannelUrls:
    def test_channel_id_from_channel_url(self):
        url = "https://www.youtube.com/channel/UCuAXFkgsw1L7xaCfnd5JJOw"
        assert channel_id_from_url(url) == "UCuAXFkgsw1L7xaCfnd5JJOw"

    def test_handle_urls_have_no_direct_id(self):
        assert channel_id_from_url("https://www.youtube.com/@MrBeast") is None
        assert channel_id_from_url("https://www.youtube.com/c/Vsauce") is None

    def test_normalize_channel_url(self):
        assert normalize_channel_url("@MrBeast") == "https://www.youtube.com/@MrBeast"
        assert (
            normalize_channel_url("www.youtube.com/@MrBeast")
            == "https://www.youtube.com/@MrBeast"
        )
        assert (
            normalize_channel_url("https://www.youtube.com/@MrBeast")
            == "https://www.youtube.com/@MrBeast"
        )

    def test_normalize_rejects_empty(self):
        with pytest.raises(ChannelResolutionError):
            normalize_channel_url("   ")

    def test_channel_id_from_page_html(self):
        html = '<link rel="canonical" href="https://www.youtube.com/@x">"channelId":"UCuAXFkgsw1L7xaCfnd5JJOw"'
        assert channel_id_from_page_html(html) == "UCuAXFkgsw1L7xaCfnd5JJOw"

    def test_channel_id_from_page_html_external_id(self):
        html = 'window.yt = {"externalId":"UC1234567890123456789012"};'
        assert channel_id_from_page_html(html) == "UC1234567890123456789012"

    def test_channel_id_missing_from_page(self):
        assert channel_id_from_page_html("<html>nothing here</html>") is None


class TestFeedParsing:
    def test_parses_title_and_entries_newest_first(self):
        title, entries = parse_channel_feed(FEED_XML)
        assert title == "Example Channel"
        assert [item.video_id for item in entries] == [
            "NEWEST00000000000000000",
            "MIDDLE00000000000000000",
            "OLDEST00000000000000000",
        ]
        assert entries[0].title == "Newest video"

    def test_entry_id_fallback(self):
        _, entries = parse_channel_feed(FEED_XML)
        oldest = entries[-1]
        assert oldest.video_id == "OLDEST00000000000000000"

    def test_broken_xml_raises(self):
        with pytest.raises(ChannelFeedError):
            parse_channel_feed("<feed><entry>")


class TestSelectNewEntries:
    def test_unseeded_workflow_sees_nothing(self):
        entries = [entry("A", "2026-11-27T12:00:00")]
        assert select_new_entries(entries, None, None) == []

    def test_no_entries(self):
        assert (
            select_new_entries([], "A", datetime(2026, 11, 1, tzinfo=timezone.utc)) == []
        )

    def test_marker_video_excludes_the_backlog(self):
        entries = [
            entry("NEW", "2026-11-27T12:00:00"),
            entry("MID", "2026-11-20T12:00:00"),
            entry("OLD", "2026-11-13T12:00:00"),
        ]
        fresh = select_new_entries(
            entries, "MID", datetime(2026, 11, 20, tzinfo=timezone.utc)
        )
        assert [item.video_id for item in fresh] == ["NEW"]

    def test_two_uploads_come_back_oldest_first(self):
        entries = [
            entry("NEW2", "2026-11-27T12:00:00"),
            entry("NEW1", "2026-11-26T12:00:00"),
            entry("OLD", "2026-11-13T12:00:00"),
        ]
        fresh = select_new_entries(
            entries, "OLD", datetime(2026, 11, 13, tzinfo=timezone.utc)
        )
        assert [item.video_id for item in fresh] == ["NEW1", "NEW2"]

    def test_missing_marker_falls_back_to_the_published_cutoff(self):
        entries = [
            entry("NEW", "2026-11-27T12:00:00"),
            entry("OLD", "2026-11-13T12:00:00"),
        ]
        fresh = select_new_entries(
            entries, "DELETED", datetime(2026, 11, 20, tzinfo=timezone.utc)
        )
        assert [item.video_id for item in fresh] == ["NEW"]

    def test_missing_marker_without_cutoff_seeds_only(self):
        entries = [entry("NEW", "2026-11-27T12:00:00")]
        assert select_new_entries(entries, "DELETED", None) == []

    def test_first_upload_after_empty_channel_creation_counts_as_new(self):
        entries = [entry("FIRST", "2026-11-27T12:00:00")]
        fresh = select_new_entries(
            entries, None, datetime(2026, 11, 20, tzinfo=timezone.utc)
        )
        assert [item.video_id for item in fresh] == ["FIRST"]


def make_row(**overrides):
    row = SimpleNamespace(
        id="wf-1",
        user_id="user-1",
        team_id=None,
        channel_id="UC1234567890123456789012",
        last_video_id="OLD",
        last_video_published_at=datetime(2026, 11, 13, tzinfo=timezone.utc),
        last_error=None,
        videos_clipped=0,
    )
    for key, value in overrides.items():
        setattr(row, key, value)
    return row


class TestClipEntryMarker:
    """The marker advances past handled videos, but not past a billing stop."""

    def service(self):
        db = MagicMock()
        db.commit = AsyncMock()
        return AutoClipService(db)

    async def test_clipped_advances_the_marker(self, monkeypatch):
        service = self.service()
        row = make_row()
        item = entry("NEW", "2026-11-27T12:00:00", "Newest video")

        monkeypatch.setattr(
            "src.services.auto_clip_service.source_key_for_url",
            AsyncMock(return_value="key"),
        )
        monkeypatch.setattr(
            "src.services.auto_clip_service.TaskRepository.find_active_source_task",
            AsyncMock(return_value=None),
        )
        fake_task_service = MagicMock()
        fake_task_service.video_service.measure_source_duration = AsyncMock(
            return_value=95.0
        )
        fake_task_service.create_task_with_source = AsyncMock(return_value="task-1")
        monkeypatch.setattr(
            "src.services.auto_clip_service.TaskService",
            lambda _db: fake_task_service,
        )
        monkeypatch.setattr(
            "src.services.auto_clip_service.BillingService",
            lambda _db: MagicMock(
                assert_can_create_task=AsyncMock(return_value={}),
            ),
        )
        monkeypatch.setattr(
            "src.services.auto_clip_service.AutoClipService._enqueue_task",
            AsyncMock(),
        )

        result = await service._clip_entry(row, item)

        assert result == "clipped"
        assert row.last_video_id == "NEW"
        assert row.videos_clipped == 1
        assert row.last_error is None

    async def test_billing_limit_keeps_the_marker_for_later(self, monkeypatch):
        from src.services.billing_service import BillingLimitExceeded

        service = self.service()
        row = make_row()
        item = entry("NEW", "2026-11-27T12:00:00", "Newest video")

        monkeypatch.setattr(
            "src.services.auto_clip_service.source_key_for_url",
            AsyncMock(return_value="key"),
        )
        monkeypatch.setattr(
            "src.services.auto_clip_service.TaskRepository.find_active_source_task",
            AsyncMock(return_value=None),
        )
        fake_task_service = MagicMock()
        fake_task_service.video_service.measure_source_duration = AsyncMock(
            return_value=95.0
        )
        monkeypatch.setattr(
            "src.services.auto_clip_service.TaskService",
            lambda _db: fake_task_service,
        )
        monkeypatch.setattr(
            "src.services.auto_clip_service.BillingService",
            lambda _db: MagicMock(
                assert_can_create_task=AsyncMock(
                    side_effect=BillingLimitExceeded({"reason": "No minutes left."})
                ),
            ),
        )

        result = await service._clip_entry(row, item)

        assert result == "limited"
        assert row.last_video_id == "OLD"
        assert row.last_error == "No minutes left."

    async def test_dead_video_advances_and_reports(self, monkeypatch):
        service = self.service()
        row = make_row()
        item = entry("NEW", "2026-11-27T12:00:00", "Newest video")

        monkeypatch.setattr(
            "src.services.auto_clip_service.source_key_for_url",
            AsyncMock(return_value="key"),
        )
        monkeypatch.setattr(
            "src.services.auto_clip_service.TaskRepository.find_active_source_task",
            AsyncMock(return_value=None),
        )
        fake_task_service = MagicMock()
        fake_task_service.video_service.measure_source_duration = AsyncMock(
            side_effect=RuntimeError("video unavailable")
        )
        monkeypatch.setattr(
            "src.services.auto_clip_service.TaskService",
            lambda _db: fake_task_service,
        )

        result = await service._clip_entry(row, item)

        assert result == "failed"
        assert row.last_video_id == "NEW"
        assert "Newest video" in row.last_error

    async def test_already_processing_video_is_skipped_once(self, monkeypatch):
        service = self.service()
        row = make_row()
        item = entry("NEW", "2026-11-27T12:00:00")

        monkeypatch.setattr(
            "src.services.auto_clip_service.source_key_for_url",
            AsyncMock(return_value="key"),
        )
        monkeypatch.setattr(
            "src.services.auto_clip_service.TaskRepository.find_active_source_task",
            AsyncMock(return_value=SimpleNamespace(id="task-9")),
        )

        result = await service._clip_entry(row, item)

        assert result == "skipped"
        assert row.last_video_id == "NEW"
        assert row.videos_clipped == 0


class TestZeroGoogleSetupPreviewAndScheduling:
    def test_bare_handle_and_metadata_extraction(self):
        from src.youtube_channels import (
            extract_channel_page_metadata,
            normalize_channel_url,
        )

        assert normalize_channel_url("MrBeast") == "https://www.youtube.com/@MrBeast"
        assert normalize_channel_url("@mkbhd") == "https://www.youtube.com/@mkbhd"

        html = """
        <html><head>
        <meta property="og:title" content="MrBeast - YouTube">
        <meta property="og:image" content="https://yt3.googleusercontent.com/avatar=s900">
        <link rel="canonical" href="https://www.youtube.com/@MrBeast">
        <meta property="og:description" content="Subscribe for more!">
        </head><body>
        <script>var ytInitialData = {"subscriberCountText":{"simpleText":"330M subscribers"}};</script>
        </body></html>
        """
        meta = extract_channel_page_metadata(html)
        assert meta["channel_title"] == "MrBeast"
        assert meta["channel_handle"] == "@MrBeast"
        assert meta["avatar_url"] == "https://yt3.googleusercontent.com/avatar=s900"
        assert meta["subscriber_text"] == "330M subscribers"

    def test_search_youtube_channels_parses_yt_initial_data(self, monkeypatch):
        import json as _json
        from src.youtube_channels import search_youtube_channels

        yt_data = {
            "contents": {
                "twoColumnSearchResultsRenderer": {
                    "primaryContents": {
                        "sectionListRenderer": {
                            "contents": [
                                {
                                    "itemSectionRenderer": {
                                        "contents": [
                                            {
                                                "channelRenderer": {
                                                    "channelId": "UCX6OQ3DkcsbYNE6H8uQQuVA",
                                                    "title": {"simpleText": "MrBeast"},
                                                    "subscriberCountText": {
                                                        "simpleText": "@MrBeast"
                                                    },
                                                    "videoCountText": {
                                                        "simpleText": "330M subscribers"
                                                    },
                                                    "navigationEndpoint": {
                                                        "browseEndpoint": {
                                                            "canonicalBaseUrl": "/@MrBeast"
                                                        }
                                                    },
                                                    "thumbnail": {
                                                        "thumbnails": [
                                                            {
                                                                "url": "//yt3.googleusercontent.com/avatar=s176"
                                                            }
                                                        ]
                                                    },
                                                }
                                            }
                                        ]
                                    }
                                }
                            ]
                        }
                    }
                }
            }
        }
        fake_resp = SimpleNamespace(
            status_code=200,
            text=f"<script>var ytInitialData = {_json.dumps(yt_data)};</script>",
        )
        monkeypatch.setattr(
            "src.youtube_channels._http_get",
            lambda _url: fake_resp,
        )

        results = search_youtube_channels("MrBeast")
        assert len(results) == 1
        assert results[0].channel_id == "UCX6OQ3DkcsbYNE6H8uQQuVA"
        assert results[0].channel_title == "MrBeast"
        assert results[0].channel_handle == "@MrBeast"
        assert results[0].avatar_url == "https://yt3.googleusercontent.com/avatar=s176"
        assert results[0].subscriber_text == "330M subscribers"

    def test_validate_webhook_url_blocks_ssrf_and_accepts_https(self):
        from src.services.auto_clip_service import AutoClipError, validate_webhook_url

        assert validate_webhook_url(None) is None
        assert validate_webhook_url("   ") is None
        assert (
            validate_webhook_url("https://discord.com/api/webhooks/123/abc")
            == "https://discord.com/api/webhooks/123/abc"
        )
        with pytest.raises(AutoClipError):
            validate_webhook_url("http://discord.com/api/webhooks/123/abc")
        with pytest.raises(AutoClipError):
            validate_webhook_url("https://127.0.0.1/hook")
        with pytest.raises(AutoClipError):
            validate_webhook_url("https://192.168.1.10/hook")
        with pytest.raises(AutoClipError):
            validate_webhook_url("https://localhost/hook")

    @pytest.mark.asyncio
    async def test_post_task_workflow_actions_schedules_staggered_posts(self, monkeypatch):
        from src.services.auto_clip_service import run_post_task_workflow_actions

        db = MagicMock()
        scalar_result = MagicMock()
        scalar_result.scalar_one_or_none.return_value = None
        db.execute = AsyncMock(return_value=scalar_result)

        monkeypatch.setattr(
            "src.services.auto_clip_service.TaskRepository.load_source_metadata",
            AsyncMock(
                return_value={
                    "auto_clip_workflow_id": "wf-1",
                    "auto_publish_mode": "scheduled",
                    "auto_schedule_interval_minutes": 180,
                    "auto_initial_delay_minutes": 30,
                    "auto_max_clips_to_publish": 2,
                    "auto_target_account_ids": ["acc-buffer-1"],
                    "source_channel": "Marques Brownlee",
                }
            ),
        )
        monkeypatch.setattr(
            "src.services.auto_clip_service.ClipRepository.get_clips_by_task",
            AsyncMock(
                return_value=[
                    {"id": "clip-low", "viral_score": 7.1, "clip_order": 1, "title": "A"},
                    {"id": "clip-top", "viral_score": 9.6, "clip_order": 2, "title": "B"},
                    {"id": "clip-mid", "viral_score": 8.4, "clip_order": 3, "title": "C"},
                ]
            ),
        )

        auto_publish_mock = AsyncMock(
            return_value={
                "total_posts": 2,
                "first_scheduled_for": "2026-11-28T13:00:00+00:00",
                "last_scheduled_for": "2026-11-28T16:00:00+00:00",
            }
        )
        fake_social_cls = MagicMock(
            return_value=MagicMock(auto_publish_clips=auto_publish_mock)
        )
        monkeypatch.setattr(
            "src.services.social_service.SocialService",
            fake_social_cls,
        )

        summary = await run_post_task_workflow_actions(
            db, task_id="task-42", user_id="user-1", team_id=None
        )

        assert summary["ran"] is True
        assert summary["selected_clips"] == 2
        assert summary["social"]["posts_created"] == 2
        call_kwargs = auto_publish_mock.await_args.kwargs
        assert call_kwargs["clip_ids"] == ["clip-top", "clip-mid"]
        assert call_kwargs["social_account_ids"] == ["acc-buffer-1"]
        assert call_kwargs["mode"] == "staggered"
        assert call_kwargs["interval_minutes"] == 180
        assert call_kwargs["initial_delay_minutes"] == 30


class TestScheduledClockTimesAndSequentialBatch:
    def test_scheduled_times_fires_at_21_00_berlin_and_only_once_per_slot(self):
        from src.services.auto_clip_service import evaluate_workflow_due

        row = SimpleNamespace(
            check_mode="scheduled_times",
            check_times=["21:00"],
            check_timezone="Europe/Berlin",
            last_window_slot=None,
            last_checked_at=None,
        )

        # 2026-11-28 is CET (UTC+1): 19:59 UTC == 20:59 Berlin -> NOT due yet
        before_21 = datetime(2026, 11, 28, 19, 59, 25, tzinfo=timezone.utc)
        assert evaluate_workflow_due(row, before_21) == (False, None)

        # 20:00:25 UTC == 21:00:25 Berlin -> DUE!
        at_21 = datetime(2026, 11, 28, 20, 0, 25, tzinfo=timezone.utc)
        is_due, slot_key = evaluate_workflow_due(row, at_21)
        assert is_due is True
        assert slot_key == "2026-11-28T21:00@Europe/Berlin"

        # Mark slot handled -> at 21:15 Berlin it must NOT run a second time
        row.last_window_slot = slot_key
        at_21_15 = datetime(2026, 11, 28, 20, 15, 0, tzinfo=timezone.utc)
        assert evaluate_workflow_due(row, at_21_15) == (False, None)

        # Next evening at 21:00 Berlin -> DUE again!
        next_day_21 = datetime(2026, 11, 29, 20, 0, 25, tzinfo=timezone.utc)
        is_due_next, slot_next = evaluate_workflow_due(row, next_day_21)
        assert is_due_next is True
        assert slot_next == "2026-11-29T21:00@Europe/Berlin"

    def test_initial_slot_and_next_scheduled_check_iso(self):
        from src.services.auto_clip_service import (
            compute_next_scheduled_check_iso,
            initial_slot_for_saved_schedule,
            normalize_check_times,
        )

        assert normalize_check_times(["21:00", "9:05", "21:00"]) == ["09:05", "21:00"]

        # Saved at 21:20 Berlin -> marks today's 21:00 done; next run is tomorrow 21:00 Berlin (20:00 UTC)
        saved_late = datetime(2026, 11, 28, 20, 20, 0, tzinfo=timezone.utc)
        slot = initial_slot_for_saved_schedule(
            saved_late, "scheduled_times", ["21:00"], "Europe/Berlin"
        )
        assert slot == "2026-11-28T21:00@Europe/Berlin"
        next_iso = compute_next_scheduled_check_iso(
            "scheduled_times", ["21:00"], "Europe/Berlin", slot, now_utc=saved_late
        )
        assert next_iso == "2026-11-29T20:00:00+00:00"

        # Saved at 20:45 Berlin -> slot is None; next run is TODAY at 21:00 Berlin (20:00 UTC)
        saved_before = datetime(2026, 11, 28, 19, 45, 0, tzinfo=timezone.utc)
        slot_before = initial_slot_for_saved_schedule(
            saved_before, "scheduled_times", ["21:00"], "Europe/Berlin"
        )
        assert slot_before is None
        next_today = compute_next_scheduled_check_iso(
            "scheduled_times",
            ["21:00"],
            "Europe/Berlin",
            slot_before,
            now_utc=saved_before,
        )
        assert next_today == "2026-11-28T20:00:00+00:00"

    @pytest.mark.asyncio
    async def test_check_new_uploads_runs_due_channels_sequentially_in_order(
        self, monkeypatch
    ):
        from src.services.auto_clip_service import AutoClipService

        wf1 = make_row(id="wf-1", channel_id="UC_CH_1")
        wf1.check_mode = "scheduled_times"
        wf1.check_times = ["21:00"]
        wf1.check_timezone = "Europe/Berlin"
        wf1.last_window_slot = None

        wf2 = make_row(id="wf-2", channel_id="UC_CH_2")
        wf2.check_mode = "scheduled_times"
        wf2.check_times = ["21:00"]
        wf2.check_timezone = "Europe/Berlin"
        wf2.last_window_slot = None

        wf3_not_due = make_row(id="wf-3", channel_id="UC_CH_3")
        wf3_not_due.check_mode = "scheduled_times"
        wf3_not_due.check_times = ["08:00"]
        wf3_not_due.check_timezone = "Europe/Berlin"
        wf3_not_due.last_window_slot = None

        db = MagicMock()
        scalars_obj = MagicMock()
        scalars_obj.all.return_value = [wf1, wf2, wf3_not_due]
        exec_res = MagicMock(scalars=MagicMock(return_value=scalars_obj))
        db.execute = AsyncMock(return_value=exec_res)
        db.commit = AsyncMock()

        service = AutoClipService(
            db,
            config=SimpleNamespace(default_processing_mode="cloud"),
            queue_adapter=MagicMock(enqueue_processing_job=AsyncMock()),
        )

        call_order: list[str] = []

        async def fake_check(row, *, preloaded_entries=None, slot_key=None, now_utc=None):
            call_order.append(row.id)
            if slot_key:
                row.last_window_slot = slot_key
            return {"clipped": 1, "skipped": 0, "failed": 0, "limited": 0}

        monkeypatch.setattr(service, "_check_workflow", fake_check)

        at_21_berlin = datetime(2026, 11, 28, 20, 0, 25, tzinfo=timezone.utc)
        summary = await service.check_new_uploads(now_utc=at_21_berlin)

        assert call_order == ["wf-1", "wf-2"]
        assert summary["checked"] == 2
        assert summary["clipped"] == 2
        assert wf1.last_window_slot == "2026-11-28T21:00@Europe/Berlin"
        assert wf2.last_window_slot == "2026-11-28T21:00@Europe/Berlin"


