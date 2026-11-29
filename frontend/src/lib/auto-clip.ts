export type WorkflowPublishMode = "off" | "scheduled" | "immediate";
export type WorkflowClipLength = "auto" | "short" | "medium" | "long";
export type WorkflowCheckMode = "continuous" | "scheduled_times";

export interface ChannelVideoPreview {
  video_id: string;
  title: string;
  published_at: string;
  thumbnail_url: string;
  views: number | null;
  watch_url: string;
}

export interface ChannelSearchCandidate {
  channel_id: string;
  channel_title: string;
  channel_handle: string | null;
  channel_url: string;
  avatar_url: string | null;
  subscriber_text: string | null;
  description: string | null;
}

export interface ChannelPreview extends ChannelSearchCandidate {
  recent_videos: ChannelVideoPreview[];
}

export interface AutoClipWorkflow {
  id: string;
  channel_url: string;
  channel_id: string;
  channel_title: string | null;
  channel_handle?: string | null;
  channel_avatar_url?: string | null;
  subscriber_text?: string | null;
  enabled: boolean;
  check_mode?: WorkflowCheckMode;
  check_times?: string[];
  check_timezone?: string;
  next_scheduled_check_at?: string | null;
  publish_mode: WorkflowPublishMode;
  schedule_interval_minutes: number;
  initial_delay_minutes: number;
  publish_times?: string[];
  max_clips_to_publish: number;
  target_account_ids: string[];
  clip_length: WorkflowClipLength;
  caption_template: string;
  add_subtitles: boolean;
  source_watermark: boolean;
  webhook_url: string | null;
  last_checked_at: string | null;
  last_triggered_at: string | null;
  videos_clipped: number;
  last_error: string | null;
  created_at: string | null;
}

export interface WorkflowCreatePayload {
  channel_url: string;
  check_mode: WorkflowCheckMode;
  check_times: string[];
  check_timezone: string;
  publish_mode: WorkflowPublishMode;
  schedule_interval_minutes: number;
  initial_delay_minutes: number;
  publish_times: string[];
  max_clips_to_publish: number;
  target_account_ids: string[];
  clip_length: WorkflowClipLength;
  caption_template: string;
  add_subtitles: boolean;
  source_watermark: boolean;
  webhook_url: string | null;
  clip_latest_now: boolean;
}

const YOUTUBE_HOSTS = new Set([
  "youtube.com",
  "www.youtube.com",
  "m.youtube.com",
  "youtu.be",
]);

/**
 * Legacy helper checking whether a string looks like a direct YouTube URL,
 * `@handle`, or `UC...` channel ID.
 */
export function looksLikeChannelInput(raw: string): boolean {
  const trimmed = raw.trim();
  if (!trimmed) return false;
  if (/^@[A-Za-z0-9._-]{2,60}$/.test(trimmed)) return true;
  if (/^UC[A-Za-z0-9_-]{16,}$/.test(trimmed)) return true;
  const candidate = /^[A-Za-z][A-Za-z0-9+.-]*:\/\//.test(trimmed)
    ? trimmed
    : /^(www\.|m\.)?(youtube\.com|youtu\.be)\//i.test(trimmed)
      ? `https://${trimmed}`
      : null;
  if (!candidate) return false;
  try {
    const parsed = new URL(candidate);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return false;
    return YOUTUBE_HOSTS.has(parsed.hostname.toLowerCase());
  } catch {
    return false;
  }
}

/**
 * Returns true for ANY channel handle (with or without `@`), channel name
 * search query (>= 2 characters), `UC...` ID, or YouTube video/channel URL.
 */
export function isChannelQueryReady(raw: string): boolean {
  const trimmed = raw.trim();
  if (trimmed.length < 2 || trimmed.length > 500) return false;
  if (/^[A-Za-z][A-Za-z0-9+.-]*:\/\//.test(trimmed)) {
    return looksLikeChannelInput(trimmed);
  }
  return true;
}

/** Pick the friendliest label we have for a workflow card. */
export function workflowTitle(
  workflow: Pick<AutoClipWorkflow, "channel_title" | "channel_handle" | "channel_url" | "channel_id">,
): string {
  const title = workflow.channel_title?.trim();
  if (title) return title;
  const handle = workflow.channel_handle?.trim();
  if (handle) return handle.startsWith("@") ? handle : `@${handle}`;
  try {
    const path = decodeURIComponent(new URL(workflow.channel_url).pathname).replace(/^\/+|\/+$/g, "");
    if (path) return path;
  } catch {
    // channel_url may be an `@handle` or plain name.
  }
  return workflow.channel_url || workflow.channel_id;
}

export function formatScheduleMinutes(minutes: number): string {
  const safe = Math.max(15, Math.round(minutes || 60));
  if (safe % 60 === 0) {
    const hours = safe / 60;
    return hours === 1 ? "1h" : `${hours}h`;
  }
  return `${safe}m`;
}

export function formatCompactViews(views: number | null | undefined): string | null {
  if (views === null || views === undefined || Number.isNaN(views) || views < 0) return null;
  if (views >= 1_000_000) return `${(views / 1_000_000).toFixed(1)}M`;
  if (views >= 1_000) return `${(views / 1_000).toFixed(1)}K`;
  return String(Math.round(views));
}

export function normalizeClockTimeInput(raw: string): string | null {
  const match = raw.trim().match(/^([01]?\d|2[0-3]):([0-5]\d)$/);
  if (!match) return null;
  return `${String(Number(match[1])).padStart(2, "0")}:${match[2]}`;
}
