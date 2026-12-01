export type AutopilotSourceType = "channel" | "language";

export interface AutopilotSource {
  type: AutopilotSourceType;
  value: string;
  label: string;
}

export type AutopilotPickStatus = "queued" | "ready" | "published" | "failed" | "skipped";

export interface AutopilotPick {
  id: string;
  source_type: AutopilotSourceType;
  source_value: string;
  source_label: string | null;
  video_id: string;
  title: string | null;
  channel_title: string | null;
  view_count: number | null;
  duration_seconds: number | null;
  thumbnail_url: string | null;
  watch_url: string;
  task_id: string | null;
  status: AutopilotPickStatus;
  clip_ids: string[];
  published_clip_id: string | null;
  published_slot: string | null;
  published_at: string | null;
  error: string | null;
  created_at: string | null;
}

export interface AutopilotSlot {
  slot_key: string;
  slot_at: string;
  next_slot_key: string;
  next_slot_at: string;
  already_posted: boolean;
}

export interface AutopilotStatus {
  enabled: boolean;
  sources: AutopilotSource[];
  next_source: AutopilotSource | null;
  posts_per_hour: number;
  buffer_target: number;
  clips_per_video: number;
  min_source_seconds: number;
  max_source_seconds: number;
  clip_length: string;
  caption_template: string;
  add_subtitles: boolean;
  source_watermark: boolean;
  target_account_ids: string[];
  timezone: string;
  published_count: number;
  skipped_count: number;
  last_error: string | null;
  last_published_at: string | null;
  last_published_slot: string | null;
  last_refill_at: string | null;
  last_tick_at: string | null;
  current_slot: AutopilotSlot;
  pool: { ready: number; queued: number; failed: number; hours_covered: number };
  recent: AutopilotPick[];
  languages: { value: string; label: string }[];
}

export interface AutopilotPreviewVideo {
  video_id: string;
  title: string;
  channel: string | null;
  views: number | null;
  duration_seconds: number | null;
  published_text: string | null;
  thumbnail_url: string | null;
  watch_url: string;
}

/** "1,2 Mio." style for view counts; the locale decides the separators. */
export function formatViews(views: number | null | undefined, locale = "de"): string {
  if (views === null || views === undefined || !Number.isFinite(views)) return "–";
  if (views < 1000) return String(views);
  return new Intl.NumberFormat(locale, {
    notation: "compact",
    maximumFractionDigits: 1,
  }).format(views);
}

/** "1:02:03" / "12:34" for a source length in seconds. */
export function formatDuration(seconds: number | null | undefined): string {
  if (!seconds || seconds <= 0) return "–";
  const total = Math.round(seconds);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = total % 60;
  if (hours > 0) {
    return `${hours}:${String(minutes).padStart(2, "0")}:${String(rest).padStart(2, "0")}`;
  }
  return `${minutes}:${String(rest).padStart(2, "0")}`;
}

/** "15:00" in the workspace timezone, so the user sees their own clock. */
export function formatSlotTime(iso: string | null | undefined, timezone?: string): string {
  if (!iso) return "–";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "–";
  try {
    return new Intl.DateTimeFormat("de-DE", {
      hour: "2-digit",
      minute: "2-digit",
      ...(timezone ? { timeZone: timezone } : {}),
    }).format(date);
  } catch {
    return new Intl.DateTimeFormat("de-DE", { hour: "2-digit", minute: "2-digit" }).format(date);
  }
}

/** "Mo 15:00" for the datetime the next upload is planned for. */
export function formatSlotDateTime(iso: string | null | undefined, timezone?: string): string {
  if (!iso) return "–";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "–";
  try {
    return new Intl.DateTimeFormat("de-DE", {
      weekday: "short",
      hour: "2-digit",
      minute: "2-digit",
      ...(timezone ? { timeZone: timezone } : {}),
    }).format(date);
  } catch {
    return formatSlotTime(iso);
  }
}

export type PoolHealth = "ok" | "low" | "empty";

/**
 * Is there enough rendered material for the next hours?
 *
 * `ready` clips already wait for their full hour; `queued` ones are still
 * rendering. Without a ready clip the next hour has nothing to post, which is
 * the state the card must show instead of a green checkmark.
 */
export function poolHealth(pool: { ready: number; queued: number }): PoolHealth {
  if (pool.ready <= 0) return "empty";
  if (pool.ready < 2) return "low";
  return "ok";
}

/** 24/7 hourly cadence, worded for the strip under the switch. */
export function cadenceLabel(postsPerHour: number): string {
  const perHour = Math.max(1, Math.min(3, Math.round(postsPerHour || 1)));
  if (perHour === 1) return "jede volle Stunde";
  return `${perHour} pro Stunde`;
}

/** The source chip text: "Kanal @name" / "Sprache Deutsch". */
export function sourceChipLabel(source: AutopilotSource): string {
  return source.label?.trim() || source.value;
}

/** Only http(s) links from the API are rendered as links. */
export function safeUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.toString() : null;
  } catch {
    return null;
  }
}
