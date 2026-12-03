"""Unit & integration tests for:
1. Buffer GraphQL video publishing, error validation, pending status resolution,
   and 365-day public HTTPS .mp4 URL retention.
2. Public HTTPS clip media HMAC signing, probe.mp4, and RFC-9110 byte-range serving.
3. Overnight sequential 'Workschleife' (WorkLoopService) with CPU cooldown pause,
   failure resilience, and staggered auto-publishing.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.requests import Request

from src.config import Config, set_config_override
from src.models import GeneratedClip, Task
from src.services.work_loop_service import WorkLoopService, parse_work_loop_urls
from src.social.base import PublishRequest, SocialProviderError
from src.social.buffer import BufferProvider
from src.social.public_media import (
    build_public_clip_url,
    serve_video_file_with_ranges,
    sign_clip_media_token,
    verify_clip_media_token,
)


def _make_config(**overrides) -> Config:
    cfg = Config()
    for k, v in overrides.items():
        setattr(cfg, k, v)
    return cfg


def _make_request(method: str = "GET", headers: dict[str, str] | None = None) -> Request:
    raw_headers = [
        (k.lower().encode("latin1"), v.encode("latin1"))
        for k, v in (headers or {}).items()
    ]
    return Request(
        {
            "type": "http",
            "method": method,
            "path": "/social/media/sample.mp4",
            "headers": raw_headers,
        }
    )


class _DummyResponse:
    def __init__(self, payload: dict, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict:
        return self._payload


class _FakeHttpSession:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[dict] = []

    def post(self, url, *, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers})
        return self.handler(url, json=json, headers=headers, timeout=timeout)


class _FakeQueue:
    def __init__(self):
        self.jobs: list[dict] = []

    async def enqueue_job(self, function_name: str, *args, **kwargs):
        self.jobs.append(
            {"kind": "job", "fn": function_name, "args": args, "kwargs": kwargs}
        )
        return f"job-{len(self.jobs)}"

    async def enqueue_processing_job(
        self, function_name: str, processing_mode: str, *args, **kwargs
    ):
        self.jobs.append(
            {
                "kind": "processing",
                "fn": function_name,
                "mode": processing_mode,
                "args": args,
                "kwargs": kwargs,
            }
        )
        return f"proc-{len(self.jobs)}"


SQLITE_SCHEMA_STATEMENTS = [
    """
    CREATE TABLE users (
        id VARCHAR(36) PRIMARY KEY,
        name VARCHAR(255) DEFAULT 'Test User',
        email VARCHAR(255) DEFAULT 'test@example.com'
    )
    """,
    "INSERT INTO users (id, name, email) VALUES ('user-1', 'Test User', 'test@example.com')",
    """
    CREATE TABLE tasks (
        id VARCHAR(36) PRIMARY KEY,
        user_id VARCHAR(36) NOT NULL,
        team_id VARCHAR(36),
        source_id VARCHAR(36),
        generated_clips_ids JSON,
        status VARCHAR(20) DEFAULT 'pending',
        progress INTEGER DEFAULT 0,
        progress_message TEXT,
        font_family VARCHAR(100),
        font_size INTEGER,
        font_color VARCHAR(7),
        caption_template VARCHAR(50) DEFAULT 'default',
        include_broll BOOLEAN DEFAULT 0,
        processing_mode VARCHAR(20) DEFAULT 'fast',
        started_at DATETIME,
        completed_at DATETIME,
        cache_hit BOOLEAN DEFAULT 0,
        error_code VARCHAR(80),
        stage_timings_json TEXT,
        source_metadata JSON DEFAULT '{}',
        source_duration_seconds INTEGER,
        completion_notification_sent_at DATETIME,
        share_token VARCHAR(64),
        share_enabled BOOLEAN DEFAULT 0,
        workflow VARCHAR(20) DEFAULT 'highlights',
        workflow_options JSON DEFAULT '{}',
        workflow_plan JSON,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE sources (
        id VARCHAR(36) PRIMARY KEY,
        type VARCHAR(20) NOT NULL,
        title VARCHAR(500) NOT NULL,
        url VARCHAR(1000),
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE generated_clips (
        id VARCHAR(36) PRIMARY KEY,
        task_id VARCHAR(36) NOT NULL,
        filename VARCHAR(255) NOT NULL,
        file_path VARCHAR(500) NOT NULL,
        start_time VARCHAR(20) NOT NULL,
        end_time VARCHAR(20) NOT NULL,
        duration FLOAT NOT NULL,
        text TEXT,
        relevance_score FLOAT NOT NULL,
        reasoning TEXT,
        clip_order INTEGER NOT NULL,
        virality_score INTEGER DEFAULT 0,
        hook_score INTEGER DEFAULT 0,
        engagement_score INTEGER DEFAULT 0,
        value_score INTEGER DEFAULT 0,
        shareability_score INTEGER DEFAULT 0,
        hook_type VARCHAR(50),
        hook_title TEXT,
        workflow_role VARCHAR(20),
        part_number INTEGER,
        workflow_meta JSON DEFAULT '{}',
        fx_meta JSON,
        source_map JSON,
        edit_plan JSON,
        render_spec JSON,
        broll_placements JSON,
        render_metrics JSON,
        editor_draft JSON,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE work_loop_batches (
        id VARCHAR(36) PRIMARY KEY,
        user_id VARCHAR(36) NOT NULL,
        team_id VARCHAR(36),
        name VARCHAR(200) NOT NULL,
        status VARCHAR(24) NOT NULL DEFAULT 'running',
        cooldown_enabled BOOLEAN NOT NULL DEFAULT 1,
        cooldown_seconds INTEGER NOT NULL DEFAULT 300,
        scheduled_start_at DATETIME,
        max_parallel INTEGER NOT NULL DEFAULT 1,
        next_item_not_before DATETIME,
        clip_length VARCHAR(24) NOT NULL DEFAULT 'auto',
        caption_template VARCHAR(64) NOT NULL DEFAULT 'default',
        output_format VARCHAR(20) NOT NULL DEFAULT 'vertical',
        processing_mode VARCHAR(20) NOT NULL DEFAULT 'fast',
        add_subtitles BOOLEAN NOT NULL DEFAULT 1,
        source_watermark BOOLEAN NOT NULL DEFAULT 1,
        publish_mode VARCHAR(24) NOT NULL DEFAULT 'off',
        schedule_interval_minutes INTEGER NOT NULL DEFAULT 120,
        initial_delay_minutes INTEGER NOT NULL DEFAULT 0,
        max_clips_to_publish INTEGER NOT NULL DEFAULT 3,
        target_account_ids JSON NOT NULL DEFAULT '[]',
        webhook_url TEXT,
        total_items INTEGER NOT NULL DEFAULT 0,
        completed_items INTEGER NOT NULL DEFAULT 0,
        failed_items INTEGER NOT NULL DEFAULT 0,
        total_clips_created INTEGER NOT NULL DEFAULT 0,
        total_posts_created INTEGER NOT NULL DEFAULT 0,
        last_error TEXT,
        started_at DATETIME,
        finished_at DATETIME,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE work_loop_items (
        id VARCHAR(36) PRIMARY KEY,
        batch_id VARCHAR(36) NOT NULL,
        position INTEGER NOT NULL,
        source_url TEXT NOT NULL,
        title VARCHAR(500),
        status VARCHAR(24) NOT NULL DEFAULT 'pending',
        task_id VARCHAR(36),
        clips_created INTEGER NOT NULL DEFAULT 0,
        posts_created INTEGER NOT NULL DEFAULT 0,
        post_action_done BOOLEAN NOT NULL DEFAULT 0,
        error_message TEXT,
        started_at DATETIME,
        finished_at DATETIME,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
    """,
]


# ---------------------------------------------------------------------------
# 1. Buffer GraphQL validation, notification channels & pending resolution
# ---------------------------------------------------------------------------


class TestBufferVideoPublishing:
    def _provider(self, handler=None) -> tuple[BufferProvider, _FakeHttpSession]:
        cfg = _make_config(
            buffer_enabled=True,
            buffer_default_mode="shareNow",
            social_public_media_base_url="https://clips.example.com:1978",
            backend_auth_secret="unit-test-secret-key-1234567890",
        )
        sess = _FakeHttpSession(handler or (lambda *a, **kw: _DummyResponse({})))
        return BufferProvider(cfg, session=sess), sess

    def test_mutation_error_raises_instead_of_false_positive_success(self):
        provider, _ = self._provider(
            lambda *a, **kw: _DummyResponse(
                {
                    "data": {
                        "createPost": {
                            "__typename": "InvalidInputError",
                            "message": "Video URL could not be fetched from https://bad.example/video.mp4",
                        }
                    }
                }
            )
        )
        req = PublishRequest(
            file_path=None,
            title="Clip 1",
            caption="Great clip",
            hashtags=["shorts"],
            privacy_level="public",
            public_media_url="https://clips.example.com:1978/api/social/media/tok123.mp4",
            account_metadata={"channel_id": "ch_1", "service": "instagram"},
        )
        with pytest.raises(SocialProviderError, match="Video URL could not be fetched"):
            provider.publish("buf_tok", req)

    def test_sending_status_returns_pending_handle_until_buffer_confirms(self):
        provider, _ = self._provider(
            lambda *a, **kw: _DummyResponse(
                {
                    "data": {
                        "createPost": {
                            "__typename": "PostActionSuccess",
                            "post": {
                                "id": "buf_post_99",
                                "status": "sending",
                                "externalLink": None,
                                "assets": [
                                    {
                                        "id": "asset_1",
                                        "mimeType": "video/mp4",
                                    }
                                ],
                                "error": None,
                            },
                        }
                    }
                }
            )
        )
        req = PublishRequest(
            file_path=None,
            title="Clip 1",
            caption="Great clip",
            hashtags=[],
            privacy_level="public",
            public_media_url="https://clips.example.com:1978/api/social/media/tok123.mp4",
            account_metadata={"channel_id": "ch_1", "service": "tiktok"},
        )
        res = provider.publish("buf_tok", req)
        assert res.external_post_id == "buf_post_99"
        assert res.pending_handle == "buffer:buf_post_99"

    def test_resolve_pending_detects_async_buffer_video_fetch_failure(self):
        provider, _ = self._provider(
            lambda *a, **kw: _DummyResponse(
                {
                    "data": {
                        "post": {
                            "id": "buf_post_99",
                            "status": "error",
                            "externalLink": None,
                            "error": {
                                "message": "Failed to download video from source URL",
                                "rawError": "ECONNREFUSED :443",
                            },
                        }
                    }
                }
            )
        )
        with pytest.raises(
            SocialProviderError, match="Failed to download video"
        ) as exc_info:
            provider.resolve_pending("buf_tok", "buffer:buf_post_99")
        assert exc_info.value.rejected is True
        assert "ECONNREFUSED" in str(exc_info.value)

    def test_resolve_pending_completes_when_buffer_marks_sent(self):
        provider, _ = self._provider(
            lambda *a, **kw: _DummyResponse(
                {
                    "data": {
                        "post": {
                            "id": "buf_post_99",
                            "status": "sent",
                            "externalLink": "https://www.tiktok.com/@creator/video/123",
                            "error": None,
                        }
                    }
                }
            )
        )
        res = provider.resolve_pending("buf_tok", "buffer:buf_post_99")
        assert res is not None
        assert res.external_post_id == "buf_post_99"
        assert res.external_url == "https://www.tiktok.com/@creator/video/123"

    def test_instagram_personal_profile_auto_uses_notification_scheduling_type(self):
        provider, sess = self._provider(
            lambda *a, **kw: _DummyResponse(
                {
                    "data": {
                        "createPost": {
                            "__typename": "PostActionSuccess",
                            "post": {
                                "id": "buf_ig_1",
                                "status": "scheduled",
                                "externalLink": None,
                            },
                        }
                    }
                }
            )
        )
        req = PublishRequest(
            file_path=None,
            title="IG Reel",
            caption="Body",
            hashtags=[],
            privacy_level="public",
            public_media_url="https://clips.example.com:1978/api/social/media/tok.mp4",
            account_metadata={
                "channel_id": "ch_ig_personal",
                "service": "instagram",
                "channel_type": "profile",
            },
        )
        provider.publish("buf_tok", req)
        assert sess.calls[0]["json"]["variables"]["input"]["schedulingType"] == "notification"

    def test_non_https_media_url_is_rejected_before_network_call(self):
        provider, sess = self._provider()
        req = PublishRequest(
            file_path=None,
            title="Clip",
            caption="Body",
            hashtags=[],
            privacy_level="public",
            public_media_url="http://clips.example.com/api/social/media/tok.mp4",
            account_metadata={"channel_id": "ch_1", "service": "tiktok"},
        )
        with pytest.raises(SocialProviderError, match="HTTPS"):
            provider.publish("buf_tok", req)
        assert len(sess.calls) == 0


# ---------------------------------------------------------------------------
# 2. Public HTTPS MP4 signing & RFC-9110 byte-range responses
# ---------------------------------------------------------------------------


class TestPublicClipMedia:
    def test_hmac_clip_url_signing_and_tamper_rejection(self):
        cfg = _make_config(
            social_public_media_base_url="https://89-144-42-185.sslip.io:1978",
            backend_auth_secret="super-secret-signing-key",
        )
        url = build_public_clip_url("clip-abc-123", cfg)
        assert url is not None
        assert url.startswith(
            "https://89-144-42-185.sslip.io:1978/api/social/media/clip/clip-abc-123/"
        )
        assert url.endswith(".mp4")

        sig = sign_clip_media_token("clip-abc-123", cfg)
        assert verify_clip_media_token("clip-abc-123", f"{sig}.mp4", cfg) is True
        assert verify_clip_media_token("clip-other", f"{sig}.mp4", cfg) is False
        assert verify_clip_media_token("clip-abc-123", "0" * 32 + ".mp4", cfg) is False

    @pytest.mark.asyncio
    async def test_byte_range_and_head_streaming(self, tmp_path):
        mp4 = tmp_path / "sample.mp4"
        payload = b"\x00\x00\x00\x18ftypmp42" + b"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        mp4.write_bytes(payload)

        head_resp = serve_video_file_with_ranges(
            _make_request("HEAD"), mp4, filename="sample.mp4"
        )
        assert head_resp.status_code == 200
        assert head_resp.headers["content-type"] == "video/mp4"
        assert head_resp.headers["accept-ranges"] == "bytes"
        assert head_resp.headers["content-length"] == str(len(payload))
        assert head_resp.body == b""

        range_resp = serve_video_file_with_ranges(
            _make_request("GET", {"Range": "bytes=0-15"}),
            mp4,
            filename="sample.mp4",
        )
        assert range_resp.status_code == 206
        assert range_resp.headers["content-range"] == f"bytes 0-15/{len(payload)}"
        chunks = [chunk async for chunk in range_resp.body_iterator]
        assert b"".join(chunks) == payload[:16]


# ---------------------------------------------------------------------------
# 3. Sequential Overnight Workschleife (WorkLoopService)
# ---------------------------------------------------------------------------


class TestWorkLoopService:
    def test_parse_work_loop_urls_deduplicates_and_preserves_youtube_case(self):
        raw = """
        https://www.youtube.com/watch?v=dQw4w9WgXcQ
        https://youtu.be/9bZkp7q19f0, https://youtu.be/dQw4w9WgXcQ
        https://www.twitch.tv/videos/123456789
        """
        urls = parse_work_loop_urls(raw)
        assert urls == [
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "https://www.youtube.com/watch?v=9bZkp7q19f0",
            "https://www.twitch.tv/videos/123456789",
        ]

    @pytest.mark.asyncio
    async def test_sequential_processing_cpu_cooldown_and_failure_resilience(
        self, monkeypatch
    ):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")

        @event.listens_for(engine.sync_engine, "connect")
        def _register_sqlite_now(dbapi_conn, _conn_record):
            from datetime import datetime, timezone

            dbapi_conn.create_function(
                "NOW", 0, lambda: datetime.now(timezone.utc).isoformat()
            )

        async with engine.begin() as conn:
            for ddl in SQLITE_SCHEMA_STATEMENTS:
                await conn.exec_driver_sql(ddl)
        SessionLocal = async_sessionmaker(
            engine, class_=AsyncSession, expire_on_commit=False
        )
        queue = _FakeQueue()
        cfg = _make_config(backend_auth_secret="test-secret")
        set_config_override(cfg)

        async def fake_yt_info(_url: str):
            return {"title": "Mock Video Title", "duration": 600}

        async def fake_assert_billing(*_a, **_kw):
            return None

        monkeypatch.setattr(
            "src.services.work_loop_service.async_get_youtube_video_info",
            fake_yt_info,
        )
        monkeypatch.setattr(
            "src.services.billing_service.BillingService.assert_can_create_task",
            fake_assert_billing,
        )

        clips_by_task: dict[str, list[dict]] = {}

        async def fake_get_clips_by_task(_db, tid: str):
            return clips_by_task.get(tid, [])

        monkeypatch.setattr(
            "src.repositories.clip_repository.ClipRepository.get_clips_by_task",
            fake_get_clips_by_task,
        )

        published_calls: list[dict] = []

        async def fake_auto_publish(self_social, user_id, **kwargs):
            published_calls.append(
                {
                    "user_id": user_id,
                    **kwargs,
                }
            )
            return {"total_posts": 2}

        monkeypatch.setattr(
            "src.services.social_service.SocialService.auto_publish_clips",
            fake_auto_publish,
        )

        async with SessionLocal() as db:
            svc = WorkLoopService(db, cfg, queue_adapter=queue)
            batch = await svc.create_batch(
                "user-1",
                None,
                {
                    "name": "Nachtlauf Test",
                    "urls": [
                        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                        "https://www.youtube.com/watch?v=9bZkp7q19f0",
                        "https://www.youtube.com/watch?v=jNQXAC9IVRw",
                    ],
                    "cooldown_enabled": True,
                    "cooldown_minutes": 5,
                    "publish_mode": "scheduled",
                    "schedule_interval_minutes": 120,
                    "max_clips_to_publish": 2,
                },
            )

            # Strictly 1 video starts immediately; #2 and #3 remain pending
            assert batch["status"] == "running"
            assert [it["status"] for it in batch["items"]] == [
                "processing",
                "pending",
                "pending",
            ]
            task1_id = batch["items"][0]["task_id"]
            assert task1_id is not None
            processing_jobs = [j for j in queue.jobs if j["kind"] == "processing"]
            assert len(processing_jobs) == 1

            # Simulate Video #1 finishing with 1 generated clip
            await db.execute(
                text("UPDATE tasks SET status = 'completed', source_metadata = '{}' WHERE id = :id"),
                {"id": task1_id},
            )
            clips_by_task[task1_id] = [
                {
                    "id": "clip-1a",
                    "task_id": task1_id,
                    "filename": "c1.mp4",
                    "file_path": "/tmp/c1.mp4",
                    "start_time": "00:00",
                    "end_time": "00:30",
                    "duration": 30.0,
                    "relevance_score": 0.95,
                    "clip_order": 1,
                    "virality_score": 92,
                    "video_url": f"/tasks/{task1_id}/clips/clip-1a/file",
                }
            ]
            await db.commit()

            await svc.on_task_finished(task1_id)
            after_v1 = await svc.get_batch(batch["id"], "user-1", None)
            assert after_v1["status"] == "cooling_down"
            assert after_v1["completed_items"] == 1
            assert after_v1["clips_created"] == 1
            assert after_v1["posts_created"] == 2
            assert len(published_calls) == 1
            # Video #2 MUST NOT be running yet during CPU cooldown!
            assert [it["status"] for it in after_v1["items"]] == [
                "completed",
                "pending",
                "pending",
            ]
            assert after_v1["cooldown_remaining_seconds"] > 0
            wake_jobs = [
                j for j in queue.jobs if j["fn"] == "advance_work_loop_batch"
            ]
            assert len(wake_jobs) == 1

            # Skip cooldown -> Video #2 starts immediately, Video #3 still waits
            after_skip = await svc.resume_batch(
                batch["id"], "user-1", None, skip_cooldown=True
            )
            assert after_skip["status"] == "running"
            assert [it["status"] for it in after_skip["items"]] == [
                "completed",
                "processing",
                "pending",
            ]
            task2_id = after_skip["items"][1]["task_id"]
            assert task2_id is not None

            # Simulate Video #2 failing (e.g. private video) -> loop resiliently cools down & continues to Video #3!
            await db.execute(
                text("UPDATE tasks SET status = 'failed', progress_message = 'Video is private', source_metadata = '{}' WHERE id = :id"),
                {"id": task2_id},
            )
            await db.commit()

            await svc.on_task_finished(task2_id)
            after_v2_fail = await svc.get_batch(batch["id"], "user-1", None)
            assert after_v2_fail["failed_items"] == 1
            assert after_v2_fail["status"] == "cooling_down"

            # Skip second cooldown -> Video #3 starts!
            after_skip2 = await svc.resume_batch(
                batch["id"], "user-1", None, skip_cooldown=True
            )
            assert [it["status"] for it in after_skip2["items"]] == [
                "completed",
                "failed",
                "processing",
            ]
            task3_id = after_skip2["items"][2]["task_id"]

            # Complete Video #3 -> entire Workschleife completes cleanly!
            await db.execute(
                text("UPDATE tasks SET status = 'completed', source_metadata = '{}' WHERE id = :id"),
                {"id": task3_id},
            )
            await db.commit()

            await svc.on_task_finished(task3_id)
            finished = await svc.get_batch(batch["id"], "user-1", None)
            assert finished["status"] == "completed"
            assert finished["completed_items"] == 2
            assert finished["failed_items"] == 1

        await engine.dispose()


class TestWorkLoopSchedulingAndParallel:
    """Scheduled starts and parallel cloud batches must not block the queue."""

    async def _setup(self, monkeypatch):
        from datetime import datetime, timedelta, timezone

        engine = create_async_engine("sqlite+aiosqlite:///:memory:")

        @event.listens_for(engine.sync_engine, "connect")
        def _register_sqlite_now(dbapi_conn, _conn_record):
            dbapi_conn.create_function(
                "NOW", 0, lambda: datetime.now(timezone.utc).isoformat()
            )

        async with engine.begin() as conn:
            for ddl in SQLITE_SCHEMA_STATEMENTS:
                await conn.exec_driver_sql(ddl)
        SessionLocal = async_sessionmaker(
            engine, class_=AsyncSession, expire_on_commit=False
        )
        queue = _FakeQueue()
        set_config_override(_make_config(backend_auth_secret="test-secret"))

        async def fake_yt_info(_url: str):
            return {"title": "Mock Video", "duration": 600}

        async def fake_assert_billing(*_a, **_kw):
            return None

        async def fake_clips(_db, _tid: str):
            return []

        monkeypatch.setattr(
            "src.services.work_loop_service.async_get_youtube_video_info", fake_yt_info
        )
        monkeypatch.setattr(
            "src.services.billing_service.BillingService.assert_can_create_task",
            fake_assert_billing,
        )
        monkeypatch.setattr(
            "src.repositories.clip_repository.ClipRepository.get_clips_by_task", fake_clips
        )
        return engine, SessionLocal, queue, datetime, timedelta, timezone

    @pytest.mark.asyncio
    async def test_scheduled_start_waits_then_starts(self, monkeypatch):
        (
            engine,
            SessionLocal,
            queue,
            datetime,
            timedelta,
            timezone,
        ) = await self._setup(monkeypatch)
        async with SessionLocal() as db:
            svc = WorkLoopService(db, _make_config(), queue_adapter=queue)
            start_at = datetime.now(timezone.utc) + timedelta(hours=2)
            batch = await svc.create_batch(
                "user-1",
                None,
                {
                    "urls": ["https://www.youtube.com/watch?v=dQw4w9WgXcQ"],
                    "scheduled_start_at": start_at.isoformat(),
                },
            )
            assert batch["status"] == "scheduled"
            assert [it["status"] for it in batch["items"]] == ["pending"]
            assert not [j for j in queue.jobs if j["kind"] == "processing"]

            still_waiting = await svc.advance_batch(batch["id"])
            assert still_waiting["status"] == "scheduled"

            started = await svc.resume_batch(
                batch["id"], "user-1", None, skip_cooldown=True
            )
            assert started["status"] == "running"
            assert [it["status"] for it in started["items"]] == ["processing"]
            assert started["scheduled_start_at"] is None
        await engine.dispose()

    @pytest.mark.asyncio
    async def test_parallel_batch_continues_after_cancelled_task(self, monkeypatch):
        (
            engine,
            SessionLocal,
            queue,
            _datetime,
            _timedelta,
            _timezone,
        ) = await self._setup(monkeypatch)
        async with SessionLocal() as db:
            svc = WorkLoopService(db, _make_config(), queue_adapter=queue)
            batch = await svc.create_batch(
                "user-1",
                None,
                {
                    "urls": [
                        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                        "https://www.youtube.com/watch?v=9bZkp7q19f0",
                        "https://www.youtube.com/watch?v=jNQXAC9IVRw",
                    ],
                    "cooldown_enabled": False,
                    "max_parallel": 2,
                },
            )
            assert batch["status"] == "running"
            assert batch["max_parallel"] == 2
            assert [it["status"] for it in batch["items"]] == [
                "processing",
                "processing",
                "pending",
            ]
            assert len([j for j in queue.jobs if j["kind"] == "processing"]) == 2

            stopped_task_id = batch["items"][1]["task_id"]
            await db.execute(
                text(
                    "UPDATE tasks SET status = 'cancelled', "
                    "progress_message = 'Cancelled by user', source_metadata = '{}' "
                    "WHERE id = :id"
                ),
                {"id": stopped_task_id},
            )
            await db.commit()

            await svc.on_task_finished(stopped_task_id)
            after_stop = await svc.get_batch(batch["id"], "user-1", None)
            assert [it["status"] for it in after_stop["items"]] == [
                "processing",
                "failed",
                "processing",
            ]
            assert after_stop["failed_items"] == 1
        await engine.dispose()
