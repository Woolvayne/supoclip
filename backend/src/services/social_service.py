"""
Social publishing service.

Owns the OAuth handshake for connecting accounts, publishing clips through a
provider, pulling engagement metrics back, and turning those metrics into the
"performance context" that is fed back into AI clip selection.

Provider HTTP calls are blocking (``requests``) and always run through
``run_in_thread`` so the event loop stays free.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import re
import secrets
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..analytics import capture_event
from ..config import Config, get_config
from .. import feature_flags
from ..feature_flags import INSTAGRAM_PUBLISHING, PLATFORMS, TIKTOK_PUBLISHING, Platform
from .billing_service import BillingService
from .social_publish_email_service import (
    SocialPublishEmailService,
    SocialPublishRecipient,
)
from ..media_storage import STORAGE_ERRORS, MediaStorage, is_s3, media_work
from ..repositories.clip_repository import ClipRepository
from ..repositories.social_repository import SocialRepository, TERMINAL_POST_STATUSES
from ..repositories.task_repository import TaskRepository
from ..runtime_settings import decrypt_setting_value, encrypt_setting_value
from ..social import (
    PublishRequest,
    SocialProvider,
    SocialProviderError,
    SUPPORTED_PROVIDERS,
    get_provider,
    list_provider_status,
)
from ..social.base import OUTCOME_UNKNOWN_MESSAGE, PRIVACY_LEVELS, redact, redacted_errors
from ..social.caption_text import clean_caption_text
from ..utils.async_helpers import run_in_thread
from ..workers.job_queue import DuplicateJobError, JobQueue

logger = logging.getLogger(__name__)

TIKTOK_PAUSED_MESSAGE = (
    "TikTok publishing is paused while we fix an issue with TikTok. "
    "Your other platforms work as usual."
)
INSTAGRAM_UNAVAILABLE_MESSAGE = (
    "Instagram Reels publishing is not available on your account yet."
)
_PROVIDER_FLAG_GATES: dict[str, tuple[str, str]] = {
    "tiktok": (TIKTOK_PUBLISHING, TIKTOK_PAUSED_MESSAGE),
    "instagram": (INSTAGRAM_PUBLISHING, INSTAGRAM_UNAVAILABLE_MESSAGE),
}

PUBLISH_JOB_NAME = "publish_social_post"
OAUTH_STATE_TTL_SECONDS = 600
MEDIA_TOKEN_TTL_HOURS = 3
# Buffer fetches media asynchronously when a queued or scheduled post goes live,
# which can be days or weeks after createPost. Keep Buffer tokens valid for 1 year.
BUFFER_MEDIA_TOKEN_TTL_HOURS = 24 * 365
# Instagram fetches the video while it processes the container (polled for up
# to 10 minutes), so presigned S3 URLs outlive one publish attempt comfortably.
PUBLIC_MEDIA_URL_TTL_SECONDS = MEDIA_TOKEN_TTL_HOURS * 3600
PENDING_PUBLISH_TIMEOUT_MINUTES = 45
# arq job timeout for one publish attempt (see WorkerSettings).
PUBLISH_JOB_TIMEOUT_SECONDS = 3600
# A post still ``publishing`` without an upload handle this long after its
# claim lost its worker (crash, deploy, timeout). Comfortably above the job
# timeout so a live upload is never swept.
STALE_PUBLISHING_SECONDS = 2 * PUBLISH_JOB_TIMEOUT_SECONDS
MAX_HASHTAGS = 30
# The views chart only appears once there are this many days of measurements.
VIEWS_CHART_MIN_DAYS = 3
# OAuth states started from the native app carry this prefix, so the web
# callback hands the code back to the app instead of finishing it in a browser
# session the app's web sheet doesn't have.
MOBILE_STATE_PREFIX = "m."
MOBILE_CLIENTS = frozenset({"ios"})
MAX_TITLE_LENGTH = 255
MAX_CAPTION_LENGTH = 2200
_HASHTAG_RE = re.compile(r"[^0-9A-Za-z_À-￿]+")


class SocialError(Exception):
    """Base class for user-facing social publishing errors."""

    status_code = 400


class SocialNotFound(SocialError):
    status_code = 404


class SocialProviderUnavailable(SocialError):
    status_code = 503


class SocialValidationError(SocialError):
    status_code = 400


class SocialPlanRequired(SocialError):
    status_code = 402


class SocialService:
    """Business logic for social connections, posts and the performance loop."""

    def __init__(
        self,
        db: AsyncSession,
        config: Optional[Config] = None,
        queue_adapter=None,
        platform: Platform = "web",
    ):
        self.db = db
        self.platform = platform
        self.config = config or get_config()
        self.queue_adapter = queue_adapter or JobQueue
        self.repo = SocialRepository
        self.clip_repo = ClipRepository
        self.task_repo = TaskRepository
        self.storage = MediaStorage(self.config)

    # ------------------------------------------------------------------
    # Providers & connections
    # ------------------------------------------------------------------
    def list_providers(self) -> List[Dict[str, Any]]:
        return list_provider_status(self.config)

    async def has_access(self, user_id: str) -> bool:
        """Whether this user may use social publishing under the rollout setting."""
        access = self.config.social_publishing_access
        if access == "all":
            return True
        if access == "off":
            return False
        row = (
            await self.db.execute(
                text("SELECT is_admin, email FROM users WHERE id = :user_id"),
                {"user_id": user_id},
            )
        ).fetchone()
        if not row:
            return False
        email = (row.email or "").strip().lower()
        return bool(row.is_admin) or email in self.config.social_publishing_allowed_emails

    async def can_schedule(
        self, user_id: str, *, team_id: Optional[str] = None
    ) -> bool:
        """Plan entitlement, plus admin testing during the restricted rollout."""
        if self.config.social_publishing_access == "admins":
            row = (
                await self.db.execute(
                    text("SELECT is_admin FROM users WHERE id = :user_id"),
                    {"user_id": user_id},
                )
            ).fetchone()
            if row and row.is_admin:
                return True
        summary = await BillingService(self.db, self.config).get_usage_summary(
            user_id, **_team_kw(team_id)
        )
        return bool(summary.get("can_schedule_posts"))

    async def provider_flag_enabled(self, name: str, user_id: Optional[str]) -> bool:
        """Whether a provider's feature flag (if any) allows this caller on this platform."""
        gate = _PROVIDER_FLAG_GATES.get((name or "").strip().lower())
        if gate is None:
            return True
        flag_key, _ = gate
        return await feature_flags.is_enabled(
            self.db, flag_key, platform=self.platform, user_id=user_id
        )

    async def provider_paused(self, name: str, user_id: Optional[str]) -> bool:
        """TikTok is paused by the ``tiktok_publishing`` feature flag (switched in /admin)."""
        if (name or "").strip().lower() != "tiktok":
            return False
        return not await self.provider_flag_enabled("tiktok", user_id)

    async def _ensure_not_paused(
        self, name: str, user_id: Optional[str], *, any_platform: bool = False
    ) -> None:
        """Refuse a disabled/paused platform. The worker has no platform, so either one being on lets it publish."""
        gate = _PROVIDER_FLAG_GATES.get((name or "").strip().lower())
        if gate is None:
            return
        flag_key, message = gate
        platforms = PLATFORMS if any_platform else (self.platform,)
        for platform in platforms:
            if await feature_flags.is_enabled(
                self.db, flag_key, platform=platform, user_id=user_id
            ):
                return
        raise SocialProviderUnavailable(message)

    def _provider(self, name: str) -> SocialProvider:
        normalized = (name or "").strip().lower()
        if normalized not in SUPPORTED_PROVIDERS:
            raise SocialNotFound(f"Unknown provider '{name}'")
        if normalized not in self.config.social_publishing_providers:
            raise SocialProviderUnavailable(
                f"{normalized.capitalize()} publishing is disabled on this server."
            )
        provider = get_provider(normalized, self.config)
        if not provider.is_configured:
            raise SocialProviderUnavailable(
                f"{provider.display_name} publishing is not configured on this server."
            )
        return provider

    @staticmethod
    async def _call_provider(func, *args, **kwargs):
        """Run a blocking provider call; any failure comes back redacted."""
        return await run_in_thread(redacted_errors(func), *args, **kwargs)

    def redirect_uri_for(self, provider_name: str) -> str:
        return f"{self.config.social_oauth_redirect_base_url}/api/social/callback/{provider_name}"

    async def list_connections(
        self, user_id: str, *, team_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        return await self.repo.list_accounts(self.db, user_id, **_team_kw(team_id))

    async def publishing_options(
        self, user_id: str, account_id: str, *, team_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Current account-specific choices; never expose credentials to the client."""
        account = await self.repo.get_account_with_tokens(self.db, account_id)
        belongs = (
            account is not None
            and not account.get("revoked_at")
            and (
                account.get("team_id") == team_id
                if team_id
                else account.get("team_id") is None and account.get("user_id") == user_id
            )
        )
        if not belongs:
            raise SocialNotFound("Connected account not found")
        if account.get("status") == "reauth_required":
            raise SocialValidationError("Reconnect this account before publishing.")
        provider = self._provider(account["provider"])
        await self._ensure_not_paused(account["provider"], user_id)
        levels = list(provider.supported_privacy_levels)
        if provider.name == "tiktok":
            from ..social.tiktok import PRIVACY_MAP
            try:
                token = await self._get_valid_access_token(account)
                info = await self._call_provider(provider.query_creator_info, token)
            except SocialProviderError as exc:
                if exc.reauth:
                    await self.repo.set_account_status(self.db, account_id, "reauth_required", str(exc))
                raise SocialValidationError(str(exc)) from exc
            allowed = info.get("privacy_level_options") or []
            if not isinstance(allowed, list):
                raise SocialValidationError("TikTok returned invalid publishing options. Try refreshing the account.")
            levels = [level for level in levels if PRIVACY_MAP.get(level) in allowed]
            if not provider.audited:
                levels = [level for level in levels if level == "private"]
            if not levels:
                raise SocialValidationError("TikTok did not return any supported posting privacy options. Try refreshing or reconnecting the account.")
        return {
            "privacy_levels": levels,
            "requires_privacy_selection": provider.name == "tiktok",
            # TikTok rejects unaudited apps' posts unless the account itself is private.
            "requires_private_account": provider.name == "tiktok" and not provider.audited,
        }

    async def start_connection(
        self,
        user_id: str,
        provider_name: str,
        *,
        client: Optional[str] = None,
        team_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        provider = self._provider(provider_name)
        await self._ensure_not_paused(provider_name, user_id)
        state = secrets.token_urlsafe(32)
        if client in MOBILE_CLIENTS:
            state = MOBILE_STATE_PREFIX + state
        code_verifier = None
        code_challenge = None
        if provider.uses_pkce:
            code_verifier = secrets.token_urlsafe(64)[:128]
            digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
            code_challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        redirect_uri = self.redirect_uri_for(provider.name)
        await self.repo.create_oauth_state(
            self.db,
            state=state,
            user_id=user_id,
            provider=provider.name,
            code_verifier=code_verifier,
            redirect_uri=redirect_uri,
            ttl_seconds=OAUTH_STATE_TTL_SECONDS,
            **_team_kw(team_id),
        )
        authorize_url = provider.build_authorize_url(
            state=state, redirect_uri=redirect_uri, code_challenge=code_challenge
        )
        return {"provider": provider.name, "authorize_url": authorize_url, "state": state}

    async def complete_connection(
        self,
        user_id: str,
        provider_name: str,
        *,
        code: str,
        state: str,
        team_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        provider = self._provider(provider_name)
        await self._ensure_not_paused(provider_name, user_id)
        if not code or not state:
            raise SocialValidationError("Missing OAuth code or state")
        state_row = await self.repo.consume_oauth_state(self.db, state)
        if (
            not state_row
            or state_row["user_id"] != user_id
            or state_row["provider"] != provider.name
            or state_row.get("team_id") != team_id
        ):
            raise SocialValidationError(
                "This sign-in link has expired or does not belong to you. Try connecting again."
            )
        try:
            tokens = await self._call_provider(
                provider.exchange_code,
                code=code,
                redirect_uri=state_row["redirect_uri"],
                code_verifier=state_row.get("code_verifier"),
            )
            profile = await self._call_provider(provider.fetch_profile, tokens.access_token)
        except SocialProviderError as exc:
            raise SocialValidationError(str(exc)) from exc

        account = await self.repo.upsert_account(
            self.db,
            user_id=user_id,
            provider=provider.name,
            external_account_id=profile.external_account_id,
            display_name=profile.display_name,
            username=profile.username,
            avatar_url=profile.avatar_url,
            access_token_encrypted=encrypt_setting_value(tokens.access_token),
            refresh_token_encrypted=(
                encrypt_setting_value(tokens.refresh_token) if tokens.refresh_token else None
            ),
            token_expires_at=tokens.expires_at,
            scopes=tokens.scopes,
            metadata=profile.metadata,
            **_team_kw(state_row.get("team_id")),
        )
        logger.info(
            "Connected %s account %s for user %s (team=%s)",
            provider.name,
            account["id"],
            user_id,
            state_row.get("team_id"),
        )
        return account

    async def connect_buffer_api_key(
        self,
        user_id: str,
        api_key: Optional[str] = None,
        *,
        team_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Validate a Buffer personal API key and upsert all active Buffer channels."""
        from ..social.buffer import BufferProvider, normalize_buffer_token

        provider = self._provider("buffer")
        await self._ensure_not_paused("buffer", user_id)
        assert isinstance(provider, BufferProvider)

        token = normalize_buffer_token(api_key or self.config.buffer_api_key or "")
        if not token:
            raise SocialValidationError(
                "Enter your Buffer API key from publish.buffer.com/settings/api."
            )

        try:
            profiles = await self._call_provider(provider.list_channels, token)
        except SocialProviderError as exc:
            raise SocialValidationError(str(exc)) from exc

        if not profiles:
            raise SocialValidationError(
                "Connected to Buffer, but no social channels were found in your Buffer "
                "organization. Connect TikTok, Instagram, or YouTube inside Buffer first, "
                "then try again."
            )

        encrypted_token = encrypt_setting_value(token)
        connected_accounts: List[Dict[str, Any]] = []
        for profile in profiles:
            account = await self.repo.upsert_account(
                self.db,
                user_id=user_id,
                provider="buffer",
                external_account_id=profile.external_account_id,
                display_name=profile.display_name,
                username=profile.username,
                avatar_url=profile.avatar_url,
                access_token_encrypted=encrypted_token,
                refresh_token_encrypted=None,
                token_expires_at=None,
                scopes="graphql",
                metadata=profile.metadata,
                **_team_kw(team_id),
            )
            connected_accounts.append(account)

        logger.info(
            "Connected %d Buffer channel(s) for user %s (team=%s)",
            len(connected_accounts),
            user_id,
            team_id,
        )
        return connected_accounts

    async def disconnect(
        self, user_id: str, account_id: str, *, team_id: Optional[str] = None
    ) -> bool:
        account = await self.repo.get_account_with_tokens(self.db, account_id)
        # Clear local credentials first: disconnecting must work even when the
        # platform is unreachable.
        removed = await self.repo.revoke_account(
            self.db, user_id, account_id, **_team_kw(team_id)
        )
        owner_match = account and (
            account.get("team_id") == team_id
            if team_id
            else account.get("team_id") is None and account.get("user_id") == user_id
        )
        if removed and owner_match:
            await self._revoke_at_provider(
                account["provider"],
                account["id"],
                _decrypt_or_none(account.get("access_token_encrypted")),
                _decrypt_or_none(account.get("refresh_token_encrypted")),
            )
        return removed

    async def disconnect_all(
        self, user_id: str, *, team_id: Optional[str] = None
    ) -> int:
        """Disconnect every account of a user or team."""
        accounts = await self.repo.list_accounts(self.db, user_id, **_team_kw(team_id))
        removed = 0
        for account in accounts:
            removed += int(await self.disconnect(user_id, account["id"], team_id=team_id))
        return removed

    async def _revoke_at_provider(
        self,
        provider_name: str,
        account_id: str,
        access_token: Optional[str],
        refresh_token: Optional[str],
    ) -> None:
        """Best-effort revocation of a grant; failures are only logged."""
        if not access_token and not refresh_token:
            return
        try:
            provider = get_provider(provider_name, self.config)
            if not provider.is_configured:
                return
            await self._call_provider(provider.revoke_tokens, access_token, refresh_token)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Could not revoke %s tokens for social account %s (%s): %s",
                provider_name,
                account_id,
                type(exc).__name__,
                redact(exc),
            )

    async def _get_valid_access_token(self, account: Dict[str, Any]) -> str:
        """Decrypt the stored token, refreshing it first when it is about to expire."""
        provider = get_provider(account["provider"], self.config)
        access_token = (
            decrypt_setting_value(account["access_token_encrypted"])
            if account.get("access_token_encrypted")
            else ""
        )
        refresh_encrypted = account.get("refresh_token_encrypted")
        refresh_token = decrypt_setting_value(refresh_encrypted) if refresh_encrypted else None
        expires_at = _parse_datetime(account.get("token_expires_at"))

        # Instagram long-lived tokens last 60 days and may only be refreshed
        # once they are older than a day, so refresh well ahead of expiry.
        window = timedelta(days=7) if provider.name == "instagram" else timedelta(minutes=5)
        needs_refresh = bool(
            expires_at and refresh_token and expires_at - datetime.now(timezone.utc) < window
        )
        if not access_token and refresh_token:
            needs_refresh = True
        if not needs_refresh:
            if not access_token:
                raise SocialProviderError(
                    "Stored credentials are missing; reconnect the account.", reauth=True
                )
            return access_token

        try:
            tokens = await self._call_provider(provider.refresh_tokens, refresh_token)
        except SocialProviderError as exc:
            if exc.reauth:
                await self.repo.set_account_status(
                    self.db, account["id"], "reauth_required", str(exc)
                )
            raise
        stored = await self.repo.update_account_tokens(
            self.db,
            account["id"],
            access_token_encrypted=encrypt_setting_value(tokens.access_token),
            refresh_token_encrypted=(
                encrypt_setting_value(tokens.refresh_token) if tokens.refresh_token else None
            ),
            token_expires_at=tokens.expires_at,
        )
        if not stored:
            # Disconnected while refreshing: the fresh grant must not outlive it.
            await self._revoke_at_provider(
                provider.name, account["id"], tokens.access_token, tokens.refresh_token
            )
            raise SocialProviderError("This account was disconnected. Reconnect it to publish.")
        return tokens.access_token

    # ------------------------------------------------------------------
    # Posts
    # ------------------------------------------------------------------
    async def _task_credit_channel(self, task_id: str) -> Optional[str]:
        load_fn = getattr(self.task_repo, "load_source_metadata", None)
        if not callable(load_fn):
            return None
        try:
            meta = await load_fn(self.db, task_id)
        except Exception:
            return None
        if not isinstance(meta, dict) or meta.get("source_watermark") is False:
            return None
        raw = meta.get("watermark_text") or meta.get("source_channel")
        return raw.strip() if isinstance(raw, str) and raw.strip() else None

    async def generate_caption(
        self,
        user_id: str,
        *,
        task_id: str,
        clip_id: str,
        provider: str,
        include_hashtags: bool = False,
        team_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        from .social_caption_service import (
            generate_social_caption,
            generate_social_post_metadata,
        )

        task = await self.task_repo.get_task_by_id(self.db, task_id)
        task_allowed = (
            task is not None
            and (
                task.get("team_id") == team_id
                if team_id
                else task.get("team_id") is None and task.get("user_id") == user_id
            )
        )
        if not task_allowed:
            raise SocialNotFound("Task not found")
        clip = await self.clip_repo.get_clip_by_id(self.db, clip_id)
        if not clip or clip.get("task_id") != task_id:
            raise SocialNotFound("Clip not found")
        if provider not in SUPPORTED_PROVIDERS:
            raise SocialValidationError("Unsupported social platform")
        if not (clip.get("text") or "").strip():
            raise SocialValidationError("This clip has no transcript to draft a caption from.")
        can_use_configured_llm = False
        if not self.config.anthropic_api_key:
            from ..ai import _get_missing_llm_key_error

            # Groq/OpenRouter/Ollama can draft captions too; Anthropic is only
            # one possible configured LLM and is no longer a hard requirement.
            can_use_configured_llm = (
                _get_missing_llm_key_error(self.config.llm, self.config) is None
            )
        if not self.config.anthropic_api_key and not can_use_configured_llm:
            raise SocialProviderUnavailable(
                "Caption generation requires a configured LLM API key on the server."
            )
        source_channel = await self._task_credit_channel(task_id)
        channel_kwargs = {"source_channel": source_channel} if source_channel else {}
        try:
            if include_hashtags:
                meta = await generate_social_post_metadata(
                    self.config.anthropic_api_key or "",
                    clip,
                    provider,
                    allow_fallback=False,
                    **channel_kwargs,
                )
                return {
                    "caption": meta["caption"],
                    "hashtags": meta["hashtags"],
                    "title": meta["title"],
                }
            caption = await generate_social_caption(
                self.config.anthropic_api_key or "",
                clip,
                provider,
                **channel_kwargs,
            )
        except Exception as exc:
            logger.warning("Social caption generation failed (%s)", type(exc).__name__)
            raise SocialProviderUnavailable(
                "Couldn't generate a caption. Try again or write your own."
            ) from exc
        return {"caption": caption}

    async def auto_publish_clips(
        self,
        user_id: str,
        *,
        task_id: str,
        clip_ids: Optional[List[str]] = None,
        social_account_ids: Optional[List[str]] = None,
        mode: str = "staggered",
        interval_minutes: int = 60,
        initial_delay_minutes: int = 0,
        publish_times: Optional[List[str]] = None,
        timezone_name: Optional[str] = None,
        team_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Auto-generate caption, hashtags, and title per clip and publish/schedule across active accounts.

        ``publish_times`` (``["19:00", "20:00"]``) schedules the clips at those
        wall-clock times in ``timezone_name`` instead of a fixed interval. The
        times roll into the next day when more clips than times are planned.
        """
        import asyncio
        from .publish_schedule import (
            DEFAULT_PUBLISH_TIMEZONE,
            next_publish_slots,
            normalize_publish_times,
        )
        from .social_caption_service import (
            fallback_social_post_metadata,
            generate_social_post_metadata,
        )

        normalized_mode = (mode or "staggered").strip().lower()
        if normalized_mode not in {"staggered", "now", "scheduled_times"}:
            raise SocialValidationError("Unsupported auto-publish mode.")
        fixed_times = normalize_publish_times(publish_times)
        if fixed_times:
            # Fixed clock times always mean a real schedule, never "post now".
            normalized_mode = "scheduled_times"
        interval_minutes = max(15, min(1440, int(interval_minutes or 60)))
        initial_delay_minutes = max(0, min(1440, int(initial_delay_minutes or 0)))

        task = await self.task_repo.get_task_by_id(self.db, task_id)
        task_allowed = (
            task is not None
            and (
                task.get("team_id") == team_id
                if team_id
                else task.get("team_id") is None and task.get("user_id") == user_id
            )
        )
        if not task_allowed:
            raise SocialNotFound("Task not found")

        all_task_clips = await self.clip_repo.get_clips_by_task(self.db, task_id)
        all_task_clips.sort(
            key=lambda c: (
                c.get("part_number") if c.get("part_number") is not None else 999999,
                c.get("clip_order") if c.get("clip_order") is not None else 999999,
            )
        )
        if clip_ids:
            by_id = {c["id"]: c for c in all_task_clips}
            target_clips = [by_id[cid] for cid in clip_ids if cid in by_id]
            if not target_clips:
                raise SocialNotFound("Clip not found")
        else:
            target_clips = all_task_clips

        if not target_clips:
            raise SocialValidationError("No clips available to publish yet.")

        connections = await self.list_connections(user_id, team_id=team_id)
        requested_accounts = set(social_account_ids) if social_account_ids else None
        active_accounts: List[tuple[Dict[str, Any], Optional[str]]] = []
        for conn in connections:
            if requested_accounts is not None and conn["id"] not in requested_accounts:
                continue
            if conn.get("status") != "active" or conn.get("revoked_at"):
                continue
            prov_name = conn.get("provider") or ""
            try:
                prov = self._provider(prov_name)
                await self._ensure_not_paused(prov_name, user_id)
            except (SocialNotFound, SocialProviderUnavailable):
                continue
            privacy_choice: Optional[str] = prov.default_privacy_level
            if prov.name == "tiktok":
                try:
                    opts = await self.publishing_options(user_id, conn["id"], team_id=team_id)
                    levels = opts.get("privacy_levels") or []
                    if "public" in levels:
                        privacy_choice = "public"
                    elif levels:
                        privacy_choice = levels[0]
                    else:
                        continue
                except SocialValidationError:
                    continue
            active_accounts.append((conn, privacy_choice))

        if not active_accounts:
            raise SocialValidationError(
                "No active connected social accounts found. Connect Buffer or another platform in Social Settings first."
            )

        existing_task_posts = await self.list_posts(
            user_id, task_id=task_id, limit=500, team_id=team_id
        )
        already_handled = {
            (p.get("clip_id"), p.get("social_account_id"))
            for p in existing_task_posts
            if p.get("status") in {"queued", "publishing", "scheduled", "published"}
        }

        clip_plan: List[tuple[Dict[str, Any], List[tuple[Dict[str, Any], Optional[str]]]]] = []
        skipped_clips = 0
        for clip in target_clips:
            pending_accounts = [
                (acc, priv)
                for acc, priv in active_accounts
                if (clip["id"], acc["id"]) not in already_handled
            ]
            if not pending_accounts:
                skipped_clips += 1
                continue
            clip_plan.append((clip, pending_accounts))

        if not clip_plan:
            return {
                "posts": [],
                "total_posts": 0,
                "clips_published_or_scheduled": 0,
                "skipped_clips": skipped_clips,
                "first_scheduled_for": None,
                "last_scheduled_for": None,
            }

        now = datetime.now(timezone.utc)
        latest_future: Optional[datetime] = None
        if normalized_mode == "staggered":
            scheduled_posts = await self.list_posts(
                user_id, status="scheduled", limit=200, team_id=team_id
            )
            for sp in scheduled_posts:
                dt = _parse_datetime(sp.get("scheduled_for"))
                if dt and dt > now and (latest_future is None or dt > latest_future):
                    latest_future = dt

            needs_future_slot = (
                len(clip_plan) > 1
                or latest_future is not None
                or initial_delay_minutes > 0
            )
            if needs_future_slot and not await self.can_schedule(user_id, team_id=team_id):
                raise SocialPlanRequired("Scheduled publishing requires an upgraded plan.")

        can_use_llm = bool(self.config.anthropic_api_key)
        if not can_use_llm:
            from ..ai import _get_missing_llm_key_error

            can_use_llm = _get_missing_llm_key_error(self.config.llm, self.config) is None

        primary_provider = active_accounts[0][0]["provider"]
        source_channel = await self._task_credit_channel(task_id)
        channel_kwargs = {"source_channel": source_channel} if source_channel else {}
        semaphore = asyncio.Semaphore(2)

        async def _draft_for_clip(clip: Dict[str, Any]) -> Dict[str, Any]:
            if not can_use_llm:
                return fallback_social_post_metadata(clip, **channel_kwargs)
            async with semaphore:
                return await generate_social_post_metadata(
                    self.config.anthropic_api_key or "",
                    clip,
                    primary_provider,
                    allow_fallback=True,
                    **channel_kwargs,
                )

        drafts = await asyncio.gather(*(_draft_for_clip(clip) for clip, _ in clip_plan))

        # Fixed clock times are resolved once, in order, before any post is made:
        # clip 1 at 19:00, clip 2 at 20:00, clip 3 the next day at 19:00, …
        fixed_slots: List[datetime] = (
            next_publish_slots(
                fixed_times,
                len(clip_plan),
                timezone_name=timezone_name or DEFAULT_PUBLISH_TIMEZONE,
                now=now + timedelta(seconds=60),
            )
            if normalized_mode == "scheduled_times"
            else []
        )
        if normalized_mode == "scheduled_times" and not fixed_slots:
            raise SocialValidationError(
                "No valid publish times given. Use 24h times such as 19:00, 20:00."
            )
        if fixed_slots and not await self.can_schedule(user_id, team_id=team_id):
            raise SocialPlanRequired("Scheduled publishing requires an upgraded plan.")

        created_posts: List[Dict[str, Any]] = []
        scheduled_times: List[str] = []
        for slot_idx, ((clip, pending_accounts), meta) in enumerate(zip(clip_plan, drafts)):
            scheduled_iso: Optional[str] = None
            if normalized_mode == "scheduled_times":
                scheduled_iso = fixed_slots[slot_idx].isoformat()
            elif normalized_mode == "staggered":
                if latest_future is not None:
                    slot_dt = latest_future + timedelta(minutes=interval_minutes * (slot_idx + 1))
                    scheduled_iso = slot_dt.isoformat()
                elif initial_delay_minutes > 0:
                    slot_dt = now + timedelta(minutes=initial_delay_minutes + interval_minutes * slot_idx)
                    scheduled_iso = slot_dt.isoformat()
                elif slot_idx > 0:
                    slot_dt = now + timedelta(minutes=interval_minutes * slot_idx)
                    scheduled_iso = slot_dt.isoformat()

            if scheduled_iso:
                scheduled_times.append(scheduled_iso)

            for acc, priv in pending_accounts:
                post = await self.create_post(
                    user_id,
                    task_id=task_id,
                    clip_id=clip["id"],
                    social_account_id=acc["id"],
                    title=meta.get("title"),
                    caption=meta.get("caption"),
                    hashtags=meta.get("hashtags"),
                    privacy_level=priv,
                    scheduled_for=scheduled_iso,
                    team_id=team_id,
                )
                created_posts.append(post)

        return {
            "posts": created_posts,
            "total_posts": len(created_posts),
            "clips_published_or_scheduled": len(clip_plan),
            "skipped_clips": skipped_clips,
            "first_scheduled_for": scheduled_times[0] if scheduled_times else None,
            "last_scheduled_for": scheduled_times[-1] if scheduled_times else None,
        }

    async def create_post(
        self,
        user_id: str,
        *,
        task_id: str,
        clip_id: str,
        social_account_id: str,
        title: Optional[str],
        caption: Optional[str],
        hashtags: Optional[List[str]],
        privacy_level: Optional[str],
        scheduled_for: Optional[str],
        team_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        task = await self.task_repo.get_task_by_id(self.db, task_id)
        task_allowed = (
            task is not None
            and (
                task.get("team_id") == team_id
                if team_id
                else task.get("team_id") is None and task.get("user_id") == user_id
            )
        )
        if not task_allowed:
            raise SocialNotFound("Task not found")
        clip = await self.clip_repo.get_clip_by_id(self.db, clip_id)
        if not clip or clip.get("task_id") != task_id:
            raise SocialNotFound("Clip not found")
        clip_file = clip.get("file_path") or ""
        try:
            clip_exists = await self._media_exists(clip_file)
        except STORAGE_ERRORS as exc:
            raise SocialProviderUnavailable(
                "Clip storage is temporarily unavailable. Try again shortly."
            ) from exc
        if not clip_exists:
            raise SocialValidationError("The clip file is missing; regenerate it first.")

        account = await self.repo.get_user_account(
            self.db, user_id, social_account_id, **_team_kw(team_id)
        )
        if not account or account.get("revoked_at"):
            raise SocialNotFound("Connected account not found")
        if account.get("status") == "reauth_required":
            raise SocialValidationError(
                f"Reconnect your {account['provider']} account before publishing."
            )
        provider = self._provider(account["provider"])
        await self._ensure_not_paused(account["provider"], user_id)

        normalized_privacy = (privacy_level or provider.default_privacy_level).strip().lower()
        if normalized_privacy not in PRIVACY_LEVELS:
            raise SocialValidationError(
                f"privacy_level must be one of: {', '.join(PRIVACY_LEVELS)}"
            )
        if normalized_privacy not in provider.supported_privacy_levels:
            raise SocialValidationError(
                f"{provider.display_name} only supports: "
                f"{', '.join(provider.supported_privacy_levels)}"
            )

        if provider.name == "tiktok":
            options = await self.publishing_options(
                user_id, account["id"], team_id=team_id
            )
            if normalized_privacy not in options["privacy_levels"]:
                raise SocialValidationError(
                    "This TikTok account does not currently allow that visibility. "
                    "Refresh its publishing options or check its privacy settings in TikTok."
                )

        clean_title = (title or clip.get("hook_title") or f"Clip {clip.get('clip_order', '')}").strip()
        clean_title = clean_caption_text(clean_title)[:MAX_TITLE_LENGTH] or "Clip"
        clean_caption = (
            caption if caption is not None else (clip.get("text") or "")
        )
        clean_caption = clean_caption_text(clean_caption)[:MAX_CAPTION_LENGTH]
        clean_hashtags = normalize_hashtags(hashtags)

        when = _parse_schedule(scheduled_for)
        now = datetime.now(timezone.utc)
        status = "scheduled" if when and when > now + timedelta(seconds=30) else "queued"
        if status == "scheduled" and not await self.can_schedule(user_id, team_id=team_id):
            raise SocialPlanRequired(
                "Scheduling posts requires an active Team plan. You can still publish right away."
                if team_id
                else "Scheduling posts is available on the Creator plan. You can still publish right away."
            )

        post = await self.repo.create_post(
            self.db,
            user_id=user_id,
            task_id=task_id,
            clip_id=clip_id,
            social_account_id=account["id"],
            provider=provider.name,
            status=status,
            scheduled_for=when if status == "scheduled" else None,
            title=clean_title,
            caption=clean_caption,
            hashtags=clean_hashtags,
            privacy_level=normalized_privacy,
            media_token=secrets.token_urlsafe(32),
            source_file_path=clip_file,
            clip_snapshot=clip,
            **_team_kw(team_id),
        )
        if status == "queued":
            await self._enqueue_or_fail(post["id"], int(post.get("attempts") or 0))
            post = await self.repo.get_post(self.db, post["id"]) or post
        logger.info(
            "Created social post %s (%s, %s) for clip %s", post["id"], provider.name, status, clip_id
        )
        return post

    async def _enqueue_publish(
        self, post_id: str, attempts: int, defer_seconds: int = 0
    ) -> None:
        # One job per (post, attempt): a double enqueue of the same queued
        # state collapses into one job. The claim in ``publish_post`` is what
        # actually guarantees a single upload.
        kwargs: Dict[str, Any] = {"_job_id": f"social:{post_id}:{attempts}"}
        if defer_seconds > 0:
            kwargs["_defer_by"] = timedelta(seconds=defer_seconds)
        try:
            await self.queue_adapter.enqueue_job(PUBLISH_JOB_NAME, post_id, **kwargs)
        except DuplicateJobError:
            # That job is still waiting and will claim the post itself.
            logger.info("Publish job for post %s attempt %s is already queued", post_id, attempts)

    async def _enqueue_or_fail(self, post_id: str, attempts: int) -> None:
        """Enqueue a freshly queued post; never leave it queued without a job."""
        try:
            await self._enqueue_publish(post_id, attempts)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to enqueue social post %s", post_id)
            await self.repo.update_post(
                self.db,
                post_id,
                status="failed",
                error_message="Could not queue the post. Try again.",
            )

    async def list_posts(
        self,
        user_id: str,
        *,
        task_id: Optional[str] = None,
        clip_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 100,
        team_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        posts = await self.repo.list_posts(
            self.db,
            user_id,
            task_id=task_id,
            clip_id=clip_id,
            status=status,
            limit=limit,
            **_team_kw(team_id),
        )
        # When viewing a task/clip in the dashboard, opportunistically resolve
        # Buffer posts that were accepted >=3s ago so live UI polling reflects
        # Buffer's actual delivery/error state within seconds.
        if task_id or clip_id:
            now = datetime.now(timezone.utc)
            refreshed_any = False
            for item in posts:
                handle = str(item.get("pending_handle") or "")
                if (
                    item.get("provider") == "buffer"
                    and item.get("status") == "publishing"
                    and handle.startswith("buffer:")
                ):
                    updated_at = _parse_datetime(item.get("updated_at"))
                    if updated_at is None or (now - updated_at).total_seconds() >= 3.0:
                        try:
                            await self.resolve_pending_post(item)
                            refreshed_any = True
                        except Exception:  # noqa: BLE001
                            pass
            if refreshed_any:
                posts = await self.repo.list_posts(
                    self.db,
                    user_id,
                    task_id=task_id,
                    clip_id=clip_id,
                    status=status,
                    limit=limit,
                    **_team_kw(team_id),
                )
        return posts

    async def get_post(
        self, user_id: str, post_id: str, *, team_id: Optional[str] = None
    ) -> Dict[str, Any]:
        post = await self.repo.get_user_post(self.db, user_id, post_id, **_team_kw(team_id))
        if not post:
            raise SocialNotFound("Post not found")
        post["metrics_history"] = await self.repo.list_metrics_history(self.db, post_id)
        return post

    async def cancel_post(
        self, user_id: str, post_id: str, *, team_id: Optional[str] = None
    ) -> Dict[str, Any]:
        # Conditional update: a worker claim or a second click can't race it.
        if not await self.repo.cancel_post(self.db, user_id, post_id, **_team_kw(team_id)):
            post = await self.repo.get_user_post(self.db, user_id, post_id, **_team_kw(team_id))
            if not post:
                raise SocialNotFound("Post not found")
            raise SocialValidationError(
                f"Only scheduled or queued posts can be cancelled (status is {post['status']})."
            )
        post = await self.repo.get_post(self.db, post_id)
        assert post is not None
        return post

    async def retry_post(
        self, user_id: str, post_id: str, *, team_id: Optional[str] = None
    ) -> Dict[str, Any]:
        post = await self.repo.get_user_post(self.db, user_id, post_id, **_team_kw(team_id))
        if not post:
            raise SocialNotFound("Post not found")
        if post["status"] not in {"failed", "cancelled"}:
            raise SocialValidationError("Only failed or cancelled posts can be retried.")
        if not post.get("social_account_id"):
            raise SocialValidationError("The account for this post was disconnected.")
        self._provider(post["provider"])
        await self._ensure_not_paused(post["provider"], user_id)
        if post["provider"] == "tiktok":
            options = await self.publishing_options(
                user_id, post["social_account_id"], team_id=team_id
            )
            if post.get("privacy_level") not in options["privacy_levels"]:
                raise SocialValidationError(
                    "This TikTok account no longer allows the post’s visibility. "
                    "Open Publish to choose an available visibility, or check the account’s privacy settings in TikTok."
                )
        attempts = await self.repo.requeue_post(
            self.db,
            user_id,
            post_id,
            media_token=secrets.token_urlsafe(32),
            **_team_kw(team_id),
        )
        if attempts is None:
            # A concurrent retry (double click) already queued it.
            raise SocialValidationError("This post is already being retried.")
        await self._enqueue_or_fail(post_id, attempts)
        return await self.repo.get_post(self.db, post_id) or post

    async def delete_post(
        self, user_id: str, post_id: str, *, team_id: Optional[str] = None
    ) -> bool:
        post = await self.repo.get_user_post(self.db, user_id, post_id, **_team_kw(team_id))
        if not post:
            return False
        if post["status"] in {"queued", "publishing"} or not await self.repo.delete_post(
            self.db, user_id, post_id, **_team_kw(team_id)
        ):
            raise SocialValidationError("Wait for the post to finish before deleting it.")
        return True

    async def _media_exists(self, reference: str) -> bool:
        if not reference:
            return False
        if is_s3(reference):
            return await run_in_thread(self.storage.exists, reference)
        return Path(reference).exists()

    async def get_public_media_reference(self, media_token: str) -> Optional[str]:
        """
        Resolve a media token to the file being published while it is valid.

        ``source_file_path`` is the clip render the worker claimed, so the
        platform fetches exactly what the publish attempt resolved. Returns an
        ``s3://`` reference or an existing local path.
        """
        if not media_token:
            return None
        if media_token.lower().endswith(".mp4"):
            media_token = media_token[:-4]
        if not media_token or len(media_token) > 64:
            return None
        post = await self.repo.get_post_by_media_token(self.db, media_token)
        if not post:
            return None
        expires_at = _parse_datetime(post.get("media_token_expires_at"))
        if not expires_at or expires_at < datetime.now(timezone.utc):
            return None
        reference = post.get("source_file_path") or ""
        if is_s3(reference):
            return reference
        if not reference or not Path(reference).exists():
            return None
        return reference

    def public_media_redirect_url(self, reference: str) -> str:
        return self.storage.signed_url(
            reference, Path(reference).name, expires_in=PUBLIC_MEDIA_URL_TTL_SECONDS
        )

    async def _resolve_publish_media(
        self, post: Dict[str, Any], provider: SocialProvider
    ) -> tuple[str, Optional[str]]:
        """
        Return ``(local_file, public_url)`` for the claimed clip render.

        S3 renders are downloaded into a leased local copy (held until the
        surrounding ``media_work`` scope ends) only for platforms that take an
        upload. Instagram pulls a URL instead: a presigned S3 URL, or the
        token-gated media route for local storage. Buffer requires a direct,
        non-expiring public HTTPS `.mp4` URL (never a 307 redirect to a short-lived
        presigned S3 URL).
        """
        from ..social.public_media import select_reachable_public_media_url

        reference = post.get("source_file_path") or ""
        if not post.get("clip_id") or not reference:
            raise SocialProviderError("The clip for this post was deleted.")
        missing = SocialProviderError("The clip file no longer exists; regenerate it first.")
        is_buffer = post.get("provider") == "buffer"
        try:
            if is_s3(reference):
                if provider.needs_local_file:
                    local = await run_in_thread(self.storage.local_path, reference)
                    return str(local), None
                if not await run_in_thread(self.storage.exists, reference):
                    raise missing
                if not is_buffer:
                    url = await run_in_thread(self.public_media_redirect_url, reference)
                    return reference, url
        except SocialProviderError:
            raise
        except STORAGE_ERRORS as exc:
            code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code")
            if code in {"404", "NoSuchKey", "NotFound"}:
                raise missing from exc
            raise SocialProviderError(
                f"Clip storage is temporarily unavailable ({type(exc).__name__}).",
                retryable=True,
            ) from exc
        if not is_s3(reference) and not Path(reference).exists():
            raise missing
        public_url = None
        if post.get("media_token"):
            suffix = ".mp4" if is_buffer else ""
            rel_path = f"/api/social/media/{post['media_token']}{suffix}"
            if is_buffer:
                public_url, probe_attempts = await run_in_thread(
                    select_reachable_public_media_url,
                    rel_path,
                    config=self.config,
                )
                if probe_attempts and not any(item.get("ok") for item in probe_attempts):
                    tried = "; ".join(
                        f"{item.get('url')} -> {item.get('error')}"
                        for item in probe_attempts[:3]
                    )
                    raise SocialProviderError(
                        "Public HTTPS video URL is not reachable externally for Buffer "
                        f"({tried}). Check Caddy/HTTPS port forwarding and SOCIAL_PUBLIC_MEDIA_BASE_URL.",
                        retryable=True,
                    )
            else:
                public_url = f"{self.config.social_public_media_base_url}{rel_path}"
        return reference, public_url

    # ------------------------------------------------------------------
    # Worker entry points
    # ------------------------------------------------------------------
    @media_work
    async def publish_post(self, post_id: str) -> Dict[str, Any]:
        post = await self.repo.get_post(self.db, post_id)
        if not post:
            raise SocialNotFound(f"Post {post_id} not found")
        if post["status"] == "publishing" and post.get("pending_handle"):
            # The platform accepted the upload and processes it asynchronously.
            return await self.resolve_pending_post(post)
        if post["status"] != "queued":
            # ``publishing`` without a handle belongs to another worker, or its
            # outcome is unknown; uploading again could duplicate the post.
            logger.info("Skipping publish for post %s in status %s", post_id, post["status"])
            return post

        ttl_hours = (
            BUFFER_MEDIA_TOKEN_TTL_HOURS
            if post.get("provider") == "buffer"
            else MEDIA_TOKEN_TTL_HOURS
        )
        claimed = await self.repo.claim_post(
            self.db,
            post_id,
            media_token_expires_at=datetime.now(timezone.utc)
            + timedelta(hours=ttl_hours),
        )
        if not claimed:
            logger.info("Post %s was claimed or left the queue; not uploading", post_id)
            return await self.repo.get_post(self.db, post_id) or post
        post = claimed
        attempts = int(post.get("attempts") or 1)

        # An accepted upload must only be polled, including after an explicit
        # retry. Uploading it again can create a duplicate on the platform.
        if post.get("pending_handle"):
            return await self.resolve_pending_post(post)

        account_id = post.get("social_account_id")
        account = (
            await self.repo.get_account_with_tokens(self.db, account_id) if account_id else None
        )
        if not account or account.get("revoked_at"):
            await self.repo.update_post(
                self.db,
                post_id,
                status="failed",
                error_message="The connected account was removed before publishing.",
            )
            return await self.repo.get_post(self.db, post_id) or post

        # Recheck the current rollout after claiming, before refreshing tokens
        # or sending any media. Jobs queued before a platform/user was disabled
        # must not publish through an old connection. Already accepted uploads
        # above can still have their status resolved without uploading again.
        try:
            provider = self._provider(post["provider"])
            await self._ensure_not_paused(post["provider"], post["user_id"], any_platform=True)
            if not await self.has_access(post["user_id"]):
                raise SocialProviderUnavailable(
                    "Social publishing isn't available on your account yet."
                )
        except SocialProviderUnavailable as exc:
            await self.repo.update_post(
                self.db, post_id, status="failed", error_message=str(exc),
                media_token_expires_at=None,
            )
            return await self.repo.get_post(self.db, post_id) or post

        try:
            file_path, public_url = await self._resolve_publish_media(post, provider)
            access_token = await self._get_valid_access_token(account)
            request = PublishRequest(
                file_path=file_path,
                title=clean_caption_text(post.get("title") or ""),
                # Posts stored before the caption sanitiser may still hold a raw
                # JSON model answer; never send that to the platform.
                caption=clean_caption_text(post.get("caption") or ""),
                hashtags=list(post.get("hashtags") or []),
                privacy_level=post.get("privacy_level") or "public",
                public_media_url=public_url,
                account_metadata=dict(account.get("metadata") or {}),
            )
            result = await self._call_provider(provider.publish, access_token, request)
        except SocialProviderError as exc:
            return await self._handle_publish_failure(post, account, attempts, exc)
        except Exception as exc:  # noqa: BLE001 - surface anything to the user
            # No traceback: provider exceptions can carry request URLs.
            logger.error(
                "Unexpected error publishing post %s (%s): %s",
                post_id,
                type(exc).__name__,
                redact(exc),
            )
            return await self._handle_publish_failure(
                post,
                account,
                attempts,
                SocialProviderError(f"Unexpected error ({type(exc).__name__}): {exc}", retryable=True),
            )

        if not result.pending_handle:
            await self._mark_published(post, account, result.external_post_id, result.external_url)
        else:
            pending_fields: Dict[str, Any] = {
                "status": "publishing",
                "pending_handle": result.pending_handle,
            }
            if result.external_post_id:
                pending_fields["external_post_id"] = result.external_post_id
            if result.external_url:
                pending_fields["external_url"] = result.external_url
            await self.repo.update_post(
                self.db,
                post_id,
                **pending_fields,
            )
            logger.info(
                "Post %s accepted by %s, awaiting processing (%s)",
                post_id,
                post["provider"],
                result.pending_handle,
            )
        return await self.repo.get_post(self.db, post_id) or post

    async def _mark_published(
        self,
        post: Dict[str, Any],
        account: Dict[str, Any],
        external_post_id: Optional[str],
        external_url: Optional[str],
    ) -> None:
        url = external_url or (
            _fallback_post_url(post["provider"], account, external_post_id)
            if external_post_id else None
        )
        # Buffer fetches media asynchronously when a queued/scheduled slot fires
        # (sometimes days after createPost), so never shorten Buffer's media token TTL to 1 hour.
        post_publish_ttl = (
            timedelta(hours=BUFFER_MEDIA_TOKEN_TTL_HOURS)
            if post.get("provider") == "buffer"
            else timedelta(hours=1)
        )
        await self.repo.update_post(
            self.db,
            post["id"],
            status="published",
            external_post_id=external_post_id,
            external_url=url,
            pending_handle=None,
            error_message=None,
            published_at=datetime.now(timezone.utc),
            media_token_expires_at=datetime.now(timezone.utc) + post_publish_ttl,
        )
        logger.info("Published post %s to %s: %s", post["id"], post["provider"], url)
        capture_event(
            "social_post_published",
            post.get("user_id"),
            {
                "post_id": post["id"],
                "provider": post["provider"],
                "scheduled": bool(post.get("scheduled_for")),
                "attempts": post.get("attempts"),
            },
        )
        await self._send_publish_notification_if_needed(post["id"])

    async def _send_publish_notification_if_needed(self, post_id: str) -> None:
        try:
            context = await self.repo.get_post_notification_context(self.db, post_id)
        except Exception:  # noqa: BLE001 - notification must never fail publishing
            logger.exception(
                "Failed to load publish notification context for post %s", post_id
            )
            return
        if not context:
            logger.warning("Post %s missing notification context; skipping email", post_id)
            return
        if not context.get("notify_on_publish"):
            return
        if context.get("publish_notification_sent_at"):
            logger.info(
                "Publish notification already sent for post %s; skipping", post_id
            )
            return
        user_email = context.get("user_email")
        if not user_email:
            logger.warning(
                "Post %s has notify_on_publish enabled but user email is missing",
                post_id,
            )
            return
        email_service = SocialPublishEmailService(self.config)
        if not email_service.is_configured:
            logger.warning(
                "Skipping publish notification for post %s because Amazon SES is not configured",
                post_id,
            )
            return
        try:
            await email_service.send_clip_published_email(
                recipient=SocialPublishRecipient(
                    email=user_email,
                    name=context.get("user_name"),
                    first_name=context.get("user_first_name"),
                ),
                provider=context["provider"],
                title=context.get("title") or context.get("hook_title"),
                external_url=context.get("external_url"),
                task_id=context.get("task_id"),
                account_display_name=context.get("account_display_name"),
                account_username=context.get("account_username"),
            )
            stamped = await self.repo.mark_publish_notification_sent(self.db, post_id)
            if not stamped:
                logger.info(
                    "Publish notification stamp already existed for post %s",
                    post_id,
                )
        except Exception:  # noqa: BLE001 - notification must never fail publishing
            logger.exception(
                "Failed to send publish notification for post %s", post_id
            )

    async def _handle_publish_failure(
        self,
        post: Dict[str, Any],
        account: Dict[str, Any],
        attempts: int,
        exc: SocialProviderError,
    ) -> Dict[str, Any]:
        message = str(exc)[:2000]
        if exc.reauth:
            await self.repo.set_account_status(self.db, account["id"], "reauth_required", message)
        # A definitive platform failure kills the pending upload, so an explicit
        # retry uploads again. Otherwise the handle (if any) is kept.
        handle_fields: Dict[str, Any] = {"pending_handle": None} if exc.rejected else {}
        # An unknown outcome may already be live on the platform: only the
        # user, after checking their account, may upload it again.
        can_retry = (
            exc.retryable
            and not exc.reauth
            and not exc.outcome_unknown
            and attempts < max(1, self.config.social_publish_max_attempts)
        )
        if can_retry:
            delay = min(3600, 300 * attempts)
            await self.repo.update_post(
                self.db, post["id"], status="queued", error_message=message, **handle_fields
            )
            await self._enqueue_publish(post["id"], attempts, defer_seconds=delay)
            logger.warning(
                "Publish attempt %s for post %s failed, retrying in %ss: %s",
                attempts,
                post["id"],
                delay,
                message,
            )
        else:
            await self.repo.update_post(
                self.db, post["id"], status="failed", error_message=message, **handle_fields
            )
            logger.error("Publish failed for post %s: %s", post["id"], message)
        return await self.repo.get_post(self.db, post["id"]) or post

    async def resolve_pending_post(self, post: Dict[str, Any]) -> Dict[str, Any]:
        """Poll a platform that publishes asynchronously (TikTok)."""
        account_id = post.get("social_account_id")
        account = (
            await self.repo.get_account_with_tokens(self.db, account_id) if account_id else None
        )
        handle = post.get("pending_handle")
        if not account or account.get("revoked_at") or not handle:
            await self.repo.update_post(
                self.db,
                post["id"],
                status="failed",
                error_message="Lost track of the pending upload.",
            )
            return await self.repo.get_post(self.db, post["id"]) or post
        # Do not reset updated_at on transient polling failures: it bounds the
        # time spent waiting even if every status request fails.
        updated_at = _parse_datetime(post.get("updated_at")) or datetime.now(timezone.utc)
        if datetime.now(timezone.utc) - updated_at > timedelta(
            minutes=PENDING_PUBLISH_TIMEOUT_MINUTES
        ):
            await self.repo.update_post(
                self.db, post["id"], status="failed",
                error_message="Could not confirm the upload within 45 minutes. Retry to check its status again.",
            )
            return await self.repo.get_post(self.db, post["id"]) or post
        try:
            provider = get_provider(post["provider"], self.config)
            access_token = await self._get_valid_access_token(account)
            result = await self._call_provider(provider.resolve_pending, access_token, handle)
        except SocialProviderError as exc:
            if exc.retryable and not exc.reauth and not exc.rejected:
                logger.warning("Will check pending post %s again: %s", post["id"], exc)
                return post
            return await self._handle_publish_failure(
                post, account, int(post.get("attempts") or 1), exc
            )
        if result is not None:
            # Private TikTok posts may complete without a public post ID.
            await self._mark_published(
                post, account, result.external_post_id, result.external_url
            )
            return await self.repo.get_post(self.db, post["id"]) or post
        return await self.repo.get_post(self.db, post["id"]) or post

    async def resolve_pending_posts(self, limit: int = 100) -> int:
        posts = await self.repo.list_pending_publishes(self.db, limit=limit)
        for post in posts:
            try:
                await self.resolve_pending_post(post)
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "Failed to resolve pending post %s (%s): %s",
                    post["id"],
                    type(exc).__name__,
                    redact(exc),
                )
        return len(posts)

    async def sweep_stale_publishing(self) -> List[str]:
        """Fail posts whose worker vanished mid-upload (never re-uploaded)."""
        post_ids = await self.repo.fail_stale_publishing(
            self.db,
            older_than_seconds=STALE_PUBLISHING_SECONDS,
            message=OUTCOME_UNKNOWN_MESSAGE,
        )
        for post_id in post_ids:
            logger.warning("Social post %s lost its worker mid-upload; marked failed", post_id)
        return post_ids

    async def dispatch_scheduled_posts(self, limit: int = 50) -> List[str]:
        post_ids = await self.repo.claim_due_scheduled_posts(self.db, limit=limit)
        for post_id in post_ids:
            try:
                # Scheduled posts have never been claimed (attempt 0).
                await self._enqueue_publish(post_id, 0)
            except Exception:  # noqa: BLE001
                logger.exception("Failed to enqueue scheduled post %s", post_id)
                await self.repo.update_post(
                    self.db,
                    post_id,
                    status="failed",
                    error_message="Could not queue the scheduled post.",
                )
        if post_ids:
            logger.info("Dispatched %s scheduled social posts", len(post_ids))
        return post_ids

    async def refresh_post_metrics(
        self, post: Dict[str, Any], *, user_id: Optional[str] = None
    ) -> Dict[str, Any]:
        if user_id is not None and post.get("user_id") != user_id:
            raise SocialNotFound("Post not found")
        if post["status"] != "published" or not post.get("external_post_id"):
            raise SocialValidationError("Metrics are only available for published posts.")
        account_id = post.get("social_account_id")
        account = (
            await self.repo.get_account_with_tokens(self.db, account_id) if account_id else None
        )
        if not account or account.get("revoked_at"):
            raise SocialValidationError("The account for this post is no longer connected.")
        provider = get_provider(post["provider"], self.config)
        try:
            access_token = await self._get_valid_access_token(account)
            metrics = await self._call_provider(
                provider.fetch_metrics,
                access_token,
                post["external_post_id"],
                dict(account.get("metadata") or {}),
            )
        except SocialProviderError as exc:
            if exc.reauth:
                await self.repo.set_account_status(
                    self.db, account["id"], "reauth_required", str(exc)
                )
            raise SocialValidationError(str(exc)) from exc
        await self.repo.insert_metrics(self.db, post["id"], metrics.as_dict(), metrics.raw)
        raw_info = metrics.raw or {}
        if raw_info.get("buffer_status") == "error":
            err_msg = str(
                raw_info.get("buffer_error")
                or "Buffer reported an error while publishing this video."
            )[:2000]
            await self.repo.update_post(
                self.db,
                post["id"],
                status="failed",
                error_message=f"Buffer failed to publish the video: {err_msg}",
            )
            return await self.repo.get_post(self.db, post["id"]) or post
        share_url = raw_info.get("share_url")
        if (
            (not post.get("external_url") or post.get("external_url") == "https://publish.buffer.com")
            and isinstance(share_url, str)
            and share_url.startswith("https://")
        ):
            # TikTok and Buffer post links resolve to the canonical destination URL once sent.
            await self.repo.update_post(self.db, post["id"], external_url=share_url)
        refreshed = await self.repo.get_post(self.db, post["id"]) or post
        return refreshed

    async def refresh_due_metrics(self, limit: int = 200) -> int:
        cutoff = datetime.now(timezone.utc) - timedelta(
            hours=max(0.25, self.config.social_metrics_refresh_hours)
        )
        posts = await self.repo.list_posts_for_metrics_refresh(
            self.db,
            refreshed_before=cutoff,
            max_age_days=self.config.social_metrics_max_post_age_days,
            limit=limit,
        )
        refreshed = 0
        for post in posts:
            try:
                await self.refresh_post_metrics(post)
                refreshed += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Metrics refresh failed for post %s (%s): %s",
                    post["id"],
                    type(exc).__name__,
                    redact(exc),
                )
        if posts:
            logger.info("Refreshed metrics for %s/%s social posts", refreshed, len(posts))
        return refreshed

    # ------------------------------------------------------------------
    # Performance loop
    # ------------------------------------------------------------------
    async def get_performance_summary(
        self, user_id: str, *, team_id: Optional[str] = None
    ) -> Dict[str, Any]:
        by_hook = await self.repo.get_performance_by_hook_type(
            self.db, user_id, **_team_kw(team_id)
        )
        by_provider = await self.repo.get_performance_by_provider(
            self.db, user_id, **_team_kw(team_id)
        )
        by_duration = await self.repo.get_duration_performance(
            self.db, user_id, **_team_kw(team_id)
        )
        top_posts = await self.repo.get_top_posts(
            self.db, user_id, limit=5, **_team_kw(team_id)
        )
        measured = sum(row["posts"] for row in by_hook)
        total = sum(row["posts"] for row in by_provider)
        min_posts = max(1, self.config.social_performance_min_posts)
        return {
            "total_published": total,
            "measured_posts": measured,
            "by_hook_type": by_hook,
            "by_provider": by_provider,
            "by_duration": by_duration,
            "top_posts": top_posts,
            "min_posts_for_personalization": min_posts,
            "personalization_active": measured >= min_posts,
        }

    async def get_views_timeseries(
        self, user_id: str, days: int = 30, *, team_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Daily new views for the analytics chart, with every day in the window present."""
        days = max(1, min(int(days), 365))
        rows = await self.repo.get_daily_new_views(
            self.db, user_id, days=days, **_team_kw(team_id)
        )
        today = datetime.now(timezone.utc).date()
        window = [today - timedelta(days=offset) for offset in range(days - 1, -1, -1)]
        by_day: Dict[Any, Dict[str, int]] = {day: {} for day in window}
        for row in rows:
            if row["day"] in by_day:
                by_day[row["day"]][row["provider"]] = row["views"]
        return {
            "days": [
                {
                    "date": day.isoformat(),
                    "views": sum(providers.values()),
                    "by_provider": providers,
                }
                for day, providers in by_day.items()
            ],
            "measured_days": len({row["day"] for row in rows if row["day"] in by_day}),
            "min_days": VIEWS_CHART_MIN_DAYS,
        }

    async def build_performance_context(
        self, user_id: str, *, team_id: Optional[str] = None
    ) -> Optional[str]:
        """Compact, prompt-ready summary of what has worked for this workspace."""
        by_hook = await self.repo.get_performance_by_hook_type(
            self.db, user_id, **_team_kw(team_id)
        )
        measured = sum(row["posts"] for row in by_hook)
        if measured < max(1, self.config.social_performance_min_posts):
            return None
        by_duration = await self.repo.get_duration_performance(
            self.db, user_id, **_team_kw(team_id)
        )
        top_posts = await self.repo.get_top_posts(
            self.db, user_id, limit=3, **_team_kw(team_id)
        )
        return format_performance_context(by_hook, by_duration, top_posts, measured)


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def _team_kw(team_id: Optional[str]) -> Dict[str, Any]:
    return {"team_id": team_id} if team_id else {}


def _decrypt_or_none(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    try:
        return decrypt_setting_value(value) or None
    except Exception:  # noqa: BLE001 - e.g. a rotated encryption key
        return None


def normalize_hashtags(raw: Optional[List[str]]) -> List[str]:
    if not raw:
        return []
    if isinstance(raw, str):
        raw = re.split(r"[\s,]+", raw)
    seen = set()
    result: List[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        tag = _HASHTAG_RE.sub("", item.strip().lstrip("#"))
        if not tag:
            continue
        key = tag.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(tag[:100])
        if len(result) >= MAX_HASHTAGS:
            break
    return result


def _parse_schedule(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    parsed = _parse_datetime(value)
    if parsed is None:
        raise SocialValidationError("scheduled_for must be an ISO-8601 timestamp")
    return parsed


def _parse_datetime(value: Any) -> Optional[datetime]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _fallback_post_url(
    provider: str, account: Dict[str, Any], external_post_id: str
) -> Optional[str]:
    if provider == "youtube":
        return f"https://www.youtube.com/shorts/{external_post_id}"
    if provider == "tiktok":
        username = account.get("username")
        if username:
            return f"https://www.tiktok.com/@{username}/video/{external_post_id}"
        return None
    if provider == "instagram":
        return None
    if provider == "buffer":
        return "https://publish.buffer.com"
    return None


def _prompt_safe(value: Any) -> str:
    """User-editable text for the AI prompt: one line, no control characters."""
    text = "".join(
        " " if unicodedata.category(char).startswith("C") else char for char in str(value or "")
    )
    return " ".join(text.split())


def _fmt_count(value: Optional[float]) -> str:
    if value is None:
        return "n/a"
    return f"{int(round(value)):,}"


def format_performance_context(
    by_hook: List[Dict[str, Any]],
    by_duration: List[Dict[str, Any]],
    top_posts: List[Dict[str, Any]],
    measured: int,
) -> str:
    lines = [f"Based on {measured} published clips with audience metrics."]
    if by_hook:
        lines.append("Performance by hook_type (best first):")
        for row in by_hook:
            rate = row.get("avg_engagement_rate")
            rate_text = f", {rate * 100:.1f}% engagement" if rate is not None else ""
            lines.append(
                f"- {row['hook_type']}: {row['posts']} posts, median {_fmt_count(row.get('median_views'))} views"
                f"{rate_text}"
            )
    if by_duration:
        lines.append("Performance by clip length (best first):")
        for row in by_duration:
            label = row["bucket"].replace("_", " ")
            lines.append(
                f"- {label}: {row['posts']} posts, avg {_fmt_count(row.get('avg_views'))} views"
            )
    if top_posts:
        lines.append("Top performing clips:")
        for post in top_posts:
            title = _prompt_safe(post.get("hook_title") or post.get("title")) or "untitled"
            views = (post.get("metrics") or {}).get("views")
            lines.append(
                f"- \"{title[:80]}\" (hook_type={post.get('hook_type') or 'none'}, "
                f"{post.get('provider')}, {_fmt_count(views)} views)"
            )
    context = "\n".join(lines)
    return context[:2000]


__all__ = [
    "SocialService",
    "SocialError",
    "SocialNotFound",
    "SocialValidationError",
    "SocialProviderUnavailable",
    "normalize_hashtags",
    "format_performance_context",
    "TERMINAL_POST_STATUSES",
]
