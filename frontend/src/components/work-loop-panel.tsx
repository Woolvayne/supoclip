"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Cpu,
  ExternalLink,
  FastForward,
  ListOrdered,
  Loader2,
  Pause,
  Play,
  Plus,
  RefreshCw,
  ShieldCheck,
  SlidersHorizontal,
  Square,
  Trash2,
  Webhook,
  Zap,
} from "lucide-react";
import { useTranslations } from "next-intl";

import { parseApiError } from "@/lib/api-error";
import { formatScheduleMinutes, type WorkflowPublishMode } from "@/lib/auto-clip";
import {
  connectionLabel,
  PROVIDER_LABELS,
  type SocialConnection,
} from "@/lib/social";

export interface WorkLoopItem {
  id: string;
  position: number;
  url: string;
  source_url?: string;
  title?: string | null;
  task_id?: string | null;
  status: "pending" | "queued" | "starting" | "processing" | "running" | "completed" | "failed" | "skipped" | "cancelled";
  clips_created: number;
  posts_created: number;
  error?: string | null;
  error_message?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  completed_at?: string | null;
}

export interface WorkLoopBatch {
  id: string;
  name: string;
  status:
    | "scheduled"
    | "running"
    | "cooling_down"
    | "paused"
    | "completed"
    | "failed"
    | "cancelled";
  cooldown_enabled: boolean;
  cooldown_seconds: number;
  cooldown_minutes: number;
  scheduled_start_at?: string | null;
  max_parallel: number;
  next_item_not_before?: string | null;
  cooldown_remaining_seconds: number;
  clip_length: string;
  caption_template: string;
  add_subtitles: boolean;
  source_watermark: boolean;
  publish_mode: WorkflowPublishMode;
  schedule_interval_minutes: number;
  initial_delay_minutes: number;
  max_clips_to_publish: number;
  target_account_ids: string[];
  webhook_url?: string | null;
  total_items: number;
  completed_items: number;
  failed_items: number;
  clips_created: number;
  posts_created: number;
  last_error?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  completed_at?: string | null;
  items: WorkLoopItem[];
}

interface PublicMediaStatus {
  configured_base_url: string;
  candidates: string[];
  reachable_base_url?: string | null;
  is_https: boolean;
  ready_for_buffer: boolean;
}

const COOLDOWN_PRESET_MINUTES = [1, 3, 5, 10, 15, 30] as const;
const SCHEDULE_INTERVAL_OPTIONS = [30, 60, 120, 240, 360, 720, 1440] as const;
const INITIAL_DELAY_OPTIONS = [0, 15, 30, 60, 120, 360, 480] as const;
const MAX_CLIPS_OPTIONS = [1, 2, 3, 5, 8, 0] as const;
const PARALLEL_OPTIONS = [1, 2, 3, 4] as const;

const CLIP_LENGTH_OPTIONS: ReadonlyArray<{ id: string; label: string }> = [
  { id: "auto", label: "Auto (Viral)" },
  { id: "<30s", label: "< 30s" },
  { id: "30-60s", label: "30–60s" },
  { id: "60-90s", label: "60–90s" },
  { id: "90-180s", label: "90–180s" },
];

const CAPTION_STYLE_OPTIONS: ReadonlyArray<{ id: string; label: string }> = [
  { id: "default", label: "Classic Default" },
  { id: "hormozi", label: "Hormozi Bold" },
  { id: "mrbeast", label: "MrBeast Impact" },
  { id: "tiktok", label: "TikTok Pop" },
  { id: "caption_card", label: "Card" },
  { id: "one_word", label: "One Word" },
  { id: "lower_third", label: "Lower Third" },
  { id: "minimal", label: "Minimal Clean" },
  { id: "neon", label: "Neon Glow" },
  { id: "podcast", label: "Podcast Studio" },
];

export function extractValidUrls(raw: string): string[] {
  const seen = new Set<string>();
  const urls: string[] = [];
  for (const token of raw.split(/[\r\n\t ,;]+/)) {
    const cleaned = token.trim();
    if (!/^https?:\/\/[^\s]+$/i.test(cleaned)) continue;
    if (seen.has(cleaned)) continue;
    seen.add(cleaned);
    urls.push(cleaned);
  }
  return urls;
}

function formatCountdown(totalSeconds: number): string {
  const clamped = Math.max(0, Math.floor(totalSeconds));
  const hours = Math.floor(clamped / 3600);
  const mins = Math.floor((clamped % 3600) / 60);
  const secs = clamped % 60;
  if (hours > 0) {
    return `${hours}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

export function WorkLoopPanel({
  connections,
  initialUrls = "",
  onActiveCountChange,
}: {
  connections: SocialConnection[];
  initialUrls?: string;
  onActiveCountChange?: (count: number) => void;
}) {
  const t = useTranslations("workflows");

  const [batches, setBatches] = useState<WorkLoopBatch[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [mediaStatus, setMediaStatus] = useState<PublicMediaStatus | null>(null);

  const [name, setName] = useState("");
  const [urlsText, setUrlsText] = useState(initialUrls);
  const [cooldownEnabled, setCooldownEnabled] = useState(true);
  const [cooldownMinutes, setCooldownMinutes] = useState<number>(5);
  const [startTime, setStartTime] = useState("");
  const [maxParallel, setMaxParallel] = useState(1);
  const [publishMode, setPublishMode] = useState<WorkflowPublishMode>("off");
  const [scheduleIntervalMinutes, setScheduleIntervalMinutes] = useState(120);
  const [initialDelayMinutes, setInitialDelayMinutes] = useState(0);
  const [maxClipsToPublish, setMaxClipsToPublish] = useState(3);
  const [targetAccountIds, setTargetAccountIds] = useState<string[]>([]);
  const [clipLength, setClipLength] = useState("auto");
  const [captionTemplate, setCaptionTemplate] = useState("default");
  const [addSubtitles, setAddSubtitles] = useState(true);
  const [sourceWatermark, setSourceWatermark] = useState(true);
  const [webhookUrl, setWebhookUrl] = useState("");
  const [showStyleSection, setShowStyleSection] = useState(false);

  const [creating, setCreating] = useState(false);
  const [busyBatchId, setBusyBatchId] = useState<string | null>(null);
  const [appendOpenBatchId, setAppendOpenBatchId] = useState<string | null>(null);
  const [appendUrlsText, setAppendUrlsText] = useState("");
  const [nowMs, setNowMs] = useState(() => Date.now());

  const initialAppliedRef = useRef(false);
  useEffect(() => {
    if (initialUrls && !initialAppliedRef.current) {
      initialAppliedRef.current = true;
      setUrlsText(initialUrls);
    }
  }, [initialUrls]);

  const parsedUrls = useMemo(() => extractValidUrls(urlsText), [urlsText]);

  const loadBatches = useCallback(
    async (silent = false) => {
      if (!silent) setLoading(true);
      try {
        const res = await fetch("/api/work-loops", { cache: "no-store" });
        if (!res.ok) {
          const info = await parseApiError(res, t("loadError"));
          if (!silent) setError(info.message);
          return;
        }
        const data = (await res.json()) as { batches?: WorkLoopBatch[] };
        const nextBatches = Array.isArray(data.batches) ? data.batches : [];
        setBatches(nextBatches);
        const activeCount = nextBatches.filter(
          (b) =>
            b.status === "scheduled" ||
            b.status === "running" ||
            b.status === "cooling_down",
        ).length;
        onActiveCountChange?.(activeCount);
      } catch {
        if (!silent) setError(t("loadError"));
      } finally {
        if (!silent) setLoading(false);
      }
    },
    [onActiveCountChange, t],
  );

  useEffect(() => {
    void loadBatches(false);
    fetch("/api/social/public-media-status", { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((data: PublicMediaStatus | null) => {
        if (data) setMediaStatus(data);
      })
      .catch(() => {});
  }, [loadBatches]);

  const hasActiveBatch = useMemo(
    () =>
      batches.some(
        (b) =>
          b.status === "scheduled" ||
          b.status === "running" ||
          b.status === "cooling_down",
      ),
    [batches],
  );

  useEffect(() => {
    if (!hasActiveBatch) return;
    const pollId = window.setInterval(() => {
      void loadBatches(true);
    }, 5000);
    const tickId = window.setInterval(() => {
      setNowMs(Date.now());
    }, 1000);
    return () => {
      window.clearInterval(pollId);
      window.clearInterval(tickId);
    };
  }, [hasActiveBatch, loadBatches]);

  function remainingCooldownSeconds(batch: WorkLoopBatch): number {
    if (batch.status !== "cooling_down") return 0;
    if (batch.next_item_not_before) {
      const targetMs = Date.parse(batch.next_item_not_before);
      if (!Number.isNaN(targetMs)) {
        return Math.max(0, Math.ceil((targetMs - nowMs) / 1000));
      }
    }
    return batch.cooldown_remaining_seconds || 0;
  }

  function toggleAccount(accountId: string) {
    setTargetAccountIds((prev) =>
      prev.includes(accountId)
        ? prev.filter((id) => id !== accountId)
        : [...prev, accountId],
    );
  }

  async function handleStartWorkLoop(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (parsedUrls.length === 0) {
      setError(t("loopEmptyUrlsError"));
      return;
    }
    setCreating(true);
    setError(null);
    setNotice(null);
    try {
      const res = await fetch("/api/work-loops", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: name.trim() || undefined,
          urls: parsedUrls,
          cooldown_enabled: cooldownEnabled,
          cooldown_minutes: cooldownMinutes,
          scheduled_start_at: startTime
            ? new Date(startTime).toISOString()
            : null,
          max_parallel: maxParallel,
          publish_mode: publishMode,
          schedule_interval_minutes: scheduleIntervalMinutes,
          initial_delay_minutes: initialDelayMinutes,
          max_clips_to_publish: maxClipsToPublish,
          target_account_ids: targetAccountIds,
          clip_length: clipLength,
          caption_template: captionTemplate,
          add_subtitles: addSubtitles,
          source_watermark: sourceWatermark,
          webhook_url: webhookUrl.trim() || null,
        }),
      });
      if (!res.ok) {
        const info = await parseApiError(res, t("addError"));
        setError(info.message);
        return;
      }
      const data = (await res.json()) as { batch: WorkLoopBatch };
      setBatches((prev) => [data.batch, ...prev]);
      setUrlsText("");
      setName("");
      setNotice(t(startTime ? "loopScheduledNotice" : "loopCreatedNotice"));
      onActiveCountChange?.(
        [data.batch, ...batches].filter(
          (b) =>
            b.status === "scheduled" ||
            b.status === "running" ||
            b.status === "cooling_down",
        ).length,
      );
    } catch {
      setError(t("addError"));
    } finally {
      setCreating(false);
    }
  }

  async function handleBatchAction(
    batchId: string,
    action: "pause" | "resume" | "skip-cooldown" | "cancel",
  ) {
    setBusyBatchId(batchId);
    setError(null);
    try {
      const res = await fetch(`/api/work-loops/${batchId}/${action}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ skip_cooldown: true }),
      });
      if (!res.ok) {
        const info = await parseApiError(res, t("loadError"));
        setError(info.message);
        return;
      }
      const data = (await res.json()) as { batch: WorkLoopBatch };
      setBatches((prev) =>
        prev.map((row) => (row.id === batchId ? data.batch : row)),
      );
    } finally {
      setBusyBatchId(null);
    }
  }

  async function handleAppendLinks(batchId: string) {
    const newUrls = extractValidUrls(appendUrlsText);
    if (newUrls.length === 0) {
      setError(t("loopEmptyUrlsError"));
      return;
    }
    setBusyBatchId(batchId);
    setError(null);
    try {
      const res = await fetch(`/api/work-loops/${batchId}/items`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ urls: newUrls }),
      });
      if (!res.ok) {
        const info = await parseApiError(res, t("addError"));
        setError(info.message);
        return;
      }
      const data = (await res.json()) as { batch: WorkLoopBatch };
      setBatches((prev) =>
        prev.map((row) => (row.id === batchId ? data.batch : row)),
      );
      setAppendUrlsText("");
      setAppendOpenBatchId(null);
    } finally {
      setBusyBatchId(null);
    }
  }

  async function handleDeleteBatch(batchId: string) {
    setBusyBatchId(batchId);
    setError(null);
    try {
      const res = await fetch(`/api/work-loops/${batchId}`, {
        method: "DELETE",
      });
      if (!res.ok) {
        const info = await parseApiError(res, t("loadError"));
        setError(info.message);
        return;
      }
      setBatches((prev) => prev.filter((row) => row.id !== batchId));
    } finally {
      setBusyBatchId(null);
    }
  }

  const activeConnections = connections.filter((c) => c.status !== "revoked");

  return (
    <div className="space-y-6">
      <form
        onSubmit={handleStartWorkLoop}
        className="space-y-5 rounded-2xl border border-gray-200 bg-white p-5 shadow-xs dark:border-neutral-800 dark:bg-neutral-900"
      >
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <div className="mb-2 inline-flex items-center gap-1.5 rounded-full border border-emerald-200 bg-emerald-50 px-2.5 py-0.5 text-xs font-medium text-emerald-700 dark:border-emerald-900/60 dark:bg-emerald-950/40 dark:text-emerald-300">
              <Cpu className="h-3.5 w-3.5" />
              {t("loopBadge")}
            </div>
            <h2 className="text-lg font-semibold text-gray-900 dark:text-neutral-100">
              {t("loopTitle")}
            </h2>
            <p className="mt-1 text-xs text-gray-500 dark:text-neutral-400">
              {t("loopSubtitle")}
            </p>
          </div>
        </div>

        {mediaStatus ? (
          <div
            className={`flex items-center gap-2 rounded-xl border px-3.5 py-2 text-xs ${
              mediaStatus.ready_for_buffer
                ? "border-emerald-200 bg-emerald-50/70 text-emerald-800 dark:border-emerald-900/60 dark:bg-emerald-950/30 dark:text-emerald-200"
                : "border-amber-200 bg-amber-50/70 text-amber-800 dark:border-amber-900/60 dark:bg-amber-950/30 dark:text-amber-200"
            }`}
          >
            <ShieldCheck className="h-4 w-4 shrink-0" />
            <span className="truncate">
              {mediaStatus.ready_for_buffer
                ? t("loopPublicMediaReady", {
                    baseUrl:
                      mediaStatus.reachable_base_url ||
                      mediaStatus.configured_base_url,
                  })
                : t("loopPublicMediaWarn")}
            </span>
          </div>
        ) : null}

        {error ? (
          <div className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700 dark:border-red-900/60 dark:bg-red-950/40 dark:text-red-300">
            {error}
          </div>
        ) : null}

        {notice ? (
          <div className="flex items-center gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-xs font-medium text-emerald-800 dark:border-emerald-900/60 dark:bg-emerald-950/40 dark:text-emerald-200">
            <CheckCircle2 className="h-4 w-4 shrink-0" />
            {notice}
          </div>
        ) : null}

        <div className="space-y-1.5">
          <div className="flex items-center justify-between gap-2">
            <label
              htmlFor="workloop-urls"
              className="text-xs font-semibold text-gray-800 dark:text-neutral-200"
            >
              {t("loopUrlsLabel")}
            </label>
            <span
              className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                parsedUrls.length > 0
                  ? "bg-gray-900 text-white dark:bg-neutral-100 dark:text-neutral-900"
                  : "bg-gray-100 text-gray-500 dark:bg-neutral-800 dark:text-neutral-400"
              }`}
            >
              {t("loopUrlsDetected", { count: parsedUrls.length })}
            </span>
          </div>
          <textarea
            id="workloop-urls"
            rows={5}
            value={urlsText}
            onChange={(e) => setUrlsText(e.target.value)}
            placeholder={t("loopUrlsPlaceholder")}
            className="w-full rounded-xl border border-gray-200 bg-gray-50/70 px-3.5 py-2.5 font-mono text-xs text-gray-900 placeholder:text-gray-400 focus:border-gray-900 focus:bg-white focus:outline-hidden dark:border-neutral-700 dark:bg-neutral-950/60 dark:text-neutral-100 dark:focus:border-neutral-300"
          />
        </div>

        <div className="grid gap-4 md:grid-cols-2">
          <div>
            <label
              htmlFor="workloop-name"
              className="mb-1 block text-xs font-medium text-gray-700 dark:text-neutral-300"
            >
              {t("loopNameLabel")}
            </label>
            <input
              id="workloop-name"
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={t("loopNamePlaceholder")}
              className="w-full rounded-xl border border-gray-200 bg-white px-3 py-2 text-xs text-gray-900 focus:border-gray-900 focus:outline-hidden dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-100"
            />
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="rounded-xl border border-gray-200 bg-gray-50/60 p-3.5 dark:border-neutral-800 dark:bg-neutral-950/40">
              <label
                htmlFor="workloop-start-time"
                className="flex items-center gap-1.5 text-xs font-semibold text-gray-800 dark:text-neutral-200"
              >
                <Clock className="h-3.5 w-3.5" />
                {t("loopScheduleLabel")}
              </label>
              <input
                id="workloop-start-time"
                type="datetime-local"
                value={startTime}
                onChange={(e) => setStartTime(e.target.value)}
                className="mt-2 w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs text-gray-900 dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-100"
              />
              <p className="mt-1.5 text-[11px] text-gray-500 dark:text-neutral-400">
                {t("loopScheduleHint")}
              </p>
            </div>
            <div className="rounded-xl border border-gray-200 bg-gray-50/60 p-3.5 dark:border-neutral-800 dark:bg-neutral-950/40">
              <div className="flex items-center gap-1.5 text-xs font-semibold text-gray-800 dark:text-neutral-200">
                <Zap className="h-3.5 w-3.5" />
                {t("loopParallelLabel")}
              </div>
              <div className="mt-2 flex flex-wrap gap-1.5">
                {PARALLEL_OPTIONS.map((count) => (
                  <button
                    key={count}
                    type="button"
                    onClick={() => setMaxParallel(count)}
                    className={`rounded-lg px-2.5 py-1 text-xs font-medium transition ${
                      maxParallel === count
                        ? "bg-gray-900 text-white dark:bg-neutral-100 dark:text-neutral-900"
                        : "border border-gray-200 bg-white text-gray-700 hover:border-gray-400 dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-200"
                    }`}
                  >
                    {t("loopParallelOption", { count })}
                  </button>
                ))}
              </div>
              <p className="mt-1.5 text-[11px] text-gray-500 dark:text-neutral-400">
                {t("loopParallelHint")}
              </p>
            </div>
          </div>

          <div className="rounded-xl border border-emerald-200/80 bg-emerald-50/40 p-3.5 dark:border-emerald-900/50 dark:bg-emerald-950/20">
            <div className="flex items-center justify-between gap-3">
              <div className="flex items-center gap-2">
                <Cpu className="h-4 w-4 text-emerald-600 dark:text-emerald-400" />
                <span className="text-xs font-semibold text-gray-900 dark:text-neutral-100">
                  {t("loopCooldownTitle")}
                </span>
              </div>
              <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-medium text-gray-700 dark:text-neutral-200">
                <input
                  type="checkbox"
                  checked={cooldownEnabled}
                  onChange={(e) => setCooldownEnabled(e.target.checked)}
                  className="h-4 w-4 rounded border-gray-300 text-emerald-600"
                />
                {t("loopCooldownToggle")}
              </label>
            </div>
            <p className="mt-1 text-[11px] text-gray-600 dark:text-neutral-400">
              {t("loopCooldownDesc")}
            </p>
            {cooldownEnabled ? (
              <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                {COOLDOWN_PRESET_MINUTES.map((mins) => (
                  <button
                    key={mins}
                    type="button"
                    onClick={() => setCooldownMinutes(mins)}
                    className={`rounded-lg px-2.5 py-1 text-xs font-medium transition ${
                      cooldownMinutes === mins
                        ? "bg-emerald-600 text-white shadow-xs"
                        : "border border-gray-200 bg-white text-gray-700 hover:border-gray-400 dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-200"
                    }`}
                  >
                    {t("loopCooldownPresetMin", { minutes: mins })}
                  </button>
                ))}
                <div className="ml-auto flex items-center gap-1.5">
                  <input
                    type="number"
                    min={0.5}
                    max={1440}
                    step={0.5}
                    value={cooldownMinutes}
                    onChange={(e) =>
                      setCooldownMinutes(
                        Math.max(0, Math.min(1440, Number(e.target.value) || 0)),
                      )
                    }
                    className="w-16 rounded-lg border border-gray-200 bg-white px-2 py-1 text-center text-xs font-semibold text-gray-900 dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-100"
                  />
                  <span className="text-[11px] text-gray-500 dark:text-neutral-400">
                    {t("loopCooldownCustomSuffix")}
                  </span>
                </div>
              </div>
            ) : null}
          </div>
        </div>

        {/* Auto-Publish / Buffer Overnight Schedule */}
        <div className="space-y-3 rounded-xl border border-gray-200 bg-gray-50/60 p-4 dark:border-neutral-800 dark:bg-neutral-950/40">
          <div className="flex items-center gap-2 text-xs font-semibold text-gray-800 dark:text-neutral-200">
            <CalendarClockIcon />
            {t("automationHeading")}
          </div>

          <div className="grid gap-2 sm:grid-cols-3">
            {(
              [
                {
                  mode: "off" as const,
                  title: t("modeOffTitle"),
                  desc: t("modeOffDesc"),
                },
                {
                  mode: "scheduled" as const,
                  title: t("modeScheduledTitle"),
                  desc: t("modeScheduledDesc"),
                },
                {
                  mode: "immediate" as const,
                  title: t("modeImmediateTitle"),
                  desc: t("modeImmediateDesc"),
                },
              ] as const
            ).map((card) => {
              const active = publishMode === card.mode;
              return (
                <button
                  key={card.mode}
                  type="button"
                  onClick={() => setPublishMode(card.mode)}
                  className={`rounded-xl border p-3 text-left transition ${
                    active
                      ? "border-gray-900 bg-white ring-1 ring-gray-900 dark:border-neutral-100 dark:bg-neutral-900 dark:ring-neutral-100"
                      : "border-gray-200 bg-white/70 hover:border-gray-300 dark:border-neutral-800 dark:bg-neutral-900/50"
                  }`}
                >
                  <div className="text-xs font-semibold text-gray-900 dark:text-neutral-100">
                    {card.title}
                  </div>
                  <div className="mt-0.5 text-[11px] text-gray-500 dark:text-neutral-400">
                    {card.desc}
                  </div>
                </button>
              );
            })}
          </div>

          {publishMode !== "off" ? (
            <div className="space-y-3 pt-1">
              <div className="grid gap-3 sm:grid-cols-3">
                {publishMode === "scheduled" ? (
                  <>
                    <div>
                      <label className="mb-1 block text-[11px] font-medium text-gray-600 dark:text-neutral-400">
                        {t("intervalLabel")}
                      </label>
                      <select
                        value={scheduleIntervalMinutes}
                        onChange={(e) =>
                          setScheduleIntervalMinutes(Number(e.target.value))
                        }
                        className="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs dark:border-neutral-700 dark:bg-neutral-900"
                      >
                        {SCHEDULE_INTERVAL_OPTIONS.map((mins) => (
                          <option key={mins} value={mins}>
                            {mins < 60
                              ? t("intervalEveryMinutes", { minutes: mins })
                              : t("intervalEveryHours", { hours: mins / 60 })}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label className="mb-1 block text-[11px] font-medium text-gray-600 dark:text-neutral-400">
                        {t("initialDelayLabel")}
                      </label>
                      <select
                        value={initialDelayMinutes}
                        onChange={(e) =>
                          setInitialDelayMinutes(Number(e.target.value))
                        }
                        className="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs dark:border-neutral-700 dark:bg-neutral-900"
                      >
                        {INITIAL_DELAY_OPTIONS.map((mins) => (
                          <option key={mins} value={mins}>
                            {mins === 0
                              ? t("delayImmediate")
                              : t("delayMinutes", { minutes: mins })}
                          </option>
                        ))}
                      </select>
                    </div>
                  </>
                ) : null}

                <div>
                  <label className="mb-1 block text-[11px] font-medium text-gray-600 dark:text-neutral-400">
                    {t("maxClipsLabel")}
                  </label>
                  <select
                    value={maxClipsToPublish}
                    onChange={(e) =>
                      setMaxClipsToPublish(Number(e.target.value))
                    }
                    className="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs dark:border-neutral-700 dark:bg-neutral-900"
                  >
                    {MAX_CLIPS_OPTIONS.map((cnt) => (
                      <option key={cnt} value={cnt}>
                        {cnt === 0
                          ? t("maxClipsAll")
                          : t("maxClipsTop", { count: cnt })}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div>
                <div className="mb-1.5 text-[11px] font-medium text-gray-600 dark:text-neutral-400">
                  {t("targetAccountsLabel")}
                </div>
                {activeConnections.length === 0 ? (
                  <p className="text-xs text-amber-700 dark:text-amber-300">
                    {t("noConnectedAccounts")}{" "}
                    <Link
                      href="/settings/social"
                      className="font-semibold underline"
                    >
                      {t("openPublishing")}
                    </Link>
                  </p>
                ) : (
                  <div className="flex flex-wrap gap-2">
                    {activeConnections.map((conn) => {
                      const selected = targetAccountIds.includes(conn.id);
                      return (
                        <button
                          key={conn.id}
                          type="button"
                          onClick={() => toggleAccount(conn.id)}
                          className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium transition ${
                            selected
                              ? "border-gray-900 bg-gray-900 text-white dark:border-neutral-100 dark:bg-neutral-100 dark:text-neutral-900"
                              : "border-gray-200 bg-white text-gray-700 hover:border-gray-400 dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-200"
                          }`}
                        >
                          <span>
                            {PROVIDER_LABELS[conn.provider] || conn.provider}
                          </span>
                          <span className="opacity-80">
                            · {connectionLabel(conn)}
                          </span>
                        </button>
                      );
                    })}
                    {targetAccountIds.length === 0 ? (
                      <span className="self-center text-[11px] text-gray-500 dark:text-neutral-400">
                        ({t("allActiveAccounts")})
                      </span>
                    ) : null}
                  </div>
                )}
              </div>
            </div>
          ) : null}
        </div>

        {/* Collapsible Clip Style & Webhook */}
        <div>
          <button
            type="button"
            onClick={() => setShowStyleSection((v) => !v)}
            className="inline-flex items-center gap-1.5 text-xs font-medium text-gray-600 hover:text-gray-900 dark:text-neutral-400 dark:hover:text-neutral-100"
          >
            <SlidersHorizontal className="h-3.5 w-3.5" />
            {t("styleAndWebhookToggle")}
            {showStyleSection ? (
              <ChevronUp className="h-3.5 w-3.5" />
            ) : (
              <ChevronDown className="h-3.5 w-3.5" />
            )}
          </button>

          {showStyleSection ? (
            <div className="mt-3 grid gap-3 rounded-xl border border-gray-200 bg-gray-50/50 p-4 sm:grid-cols-2 dark:border-neutral-800 dark:bg-neutral-950/30">
              <div>
                <label className="mb-1 block text-[11px] font-medium text-gray-600 dark:text-neutral-400">
                  {t("clipLengthLabel")}
                </label>
                <select
                  value={clipLength}
                  onChange={(e) => setClipLength(e.target.value)}
                  className="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs dark:border-neutral-700 dark:bg-neutral-900"
                >
                  {CLIP_LENGTH_OPTIONS.map((opt) => (
                    <option key={opt.id} value={opt.id}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <label className="mb-1 block text-[11px] font-medium text-gray-600 dark:text-neutral-400">
                  {t("captionTemplateLabel")}
                </label>
                <select
                  value={captionTemplate}
                  onChange={(e) => setCaptionTemplate(e.target.value)}
                  className="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs dark:border-neutral-700 dark:bg-neutral-900"
                >
                  {CAPTION_STYLE_OPTIONS.map((opt) => (
                    <option key={opt.id} value={opt.id}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>

              <label className="inline-flex items-center gap-2 text-xs text-gray-700 dark:text-neutral-300">
                <input
                  type="checkbox"
                  checked={addSubtitles}
                  onChange={(e) => setAddSubtitles(e.target.checked)}
                  className="h-4 w-4 rounded border-gray-300"
                />
                {t("subtitlesToggle")}
              </label>

              <label className="inline-flex items-center gap-2 text-xs text-gray-700 dark:text-neutral-300">
                <input
                  type="checkbox"
                  checked={sourceWatermark}
                  onChange={(e) => setSourceWatermark(e.target.checked)}
                  className="h-4 w-4 rounded border-gray-300"
                />
                {t("watermarkToggle")}
              </label>

              <div className="sm:col-span-2">
                <label className="mb-1 flex items-center gap-1.5 text-[11px] font-medium text-gray-600 dark:text-neutral-400">
                  <Webhook className="h-3.5 w-3.5" />
                  {t("webhookLabel")}
                </label>
                <input
                  type="url"
                  value={webhookUrl}
                  onChange={(e) => setWebhookUrl(e.target.value)}
                  placeholder={t("webhookPlaceholder")}
                  className="w-full rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-xs dark:border-neutral-700 dark:bg-neutral-900"
                />
              </div>
            </div>
          ) : null}
        </div>

        <div className="flex items-center justify-end pt-1">
          <button
            type="submit"
            disabled={creating || parsedUrls.length === 0}
            className="inline-flex items-center gap-2 rounded-xl bg-gray-900 px-5 py-2.5 text-xs font-semibold text-white shadow-xs transition hover:bg-gray-800 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-neutral-100 dark:text-neutral-900 dark:hover:bg-white"
          >
            {creating ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" />
                {t("loopStarting")}
              </>
            ) : (
              <>
                <Play className="h-4 w-4" />
                {startTime
                  ? t("loopScheduleButton", { count: parsedUrls.length })
                  : t("loopStartButton", { count: parsedUrls.length })}
              </>
            )}
          </button>
        </div>
      </form>

      {/* Active & Recent Work Loops */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h3 className="flex items-center gap-2 text-sm font-semibold text-gray-900 dark:text-neutral-100">
            <ListOrdered className="h-4 w-4" />
            {t("loopActiveHeading")}
          </h3>
          <button
            type="button"
            onClick={() => void loadBatches(false)}
            className="inline-flex items-center gap-1 rounded-lg border border-gray-200 bg-white px-2.5 py-1 text-xs text-gray-600 hover:text-gray-900 dark:border-neutral-800 dark:bg-neutral-900 dark:text-neutral-300"
          >
            <RefreshCw className="h-3.5 w-3.5" />
          </button>
        </div>

        {loading ? (
          <div className="flex items-center justify-center rounded-2xl border border-gray-200 bg-white py-10 dark:border-neutral-800 dark:bg-neutral-900">
            <Loader2 className="h-5 w-5 animate-spin text-gray-400" />
          </div>
        ) : batches.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-gray-200 bg-white/60 px-5 py-8 text-center text-xs text-gray-500 dark:border-neutral-800 dark:bg-neutral-900/40 dark:text-neutral-400">
            {t("loopEmptyList")}
          </div>
        ) : (
          <div className="space-y-4">
            {batches.map((batch) => {
              const remSec = remainingCooldownSeconds(batch);
              const doneCount = batch.completed_items + batch.failed_items;
              const pct =
                batch.total_items > 0
                  ? Math.min(
                      100,
                      Math.round((doneCount / batch.total_items) * 100),
                    )
                  : 0;
              const isBusy = busyBatchId === batch.id;

              return (
                <div
                  key={batch.id}
                  className="space-y-3 rounded-2xl border border-gray-200 bg-white p-4 shadow-xs dark:border-neutral-800 dark:bg-neutral-900"
                >
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-sm font-semibold text-gray-900 dark:text-neutral-100">
                          {batch.name}
                        </span>
                        <BatchStatusBadge
                          status={batch.status}
                          remainingFormatted={formatCountdown(remSec)}
                          t={t}
                        />
                        {batch.cooldown_enabled && batch.cooldown_seconds > 0 ? (
                          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300">
                            <Cpu className="h-3 w-3" />
                            {t("loopCooldownPresetMin", {
                              minutes: batch.cooldown_minutes,
                            })}
                          </span>
                        ) : null}
                        {batch.status === "scheduled" && batch.scheduled_start_at ? (
                          <span className="inline-flex items-center gap-1 rounded-full bg-sky-50 px-2 py-0.5 text-[11px] font-medium text-sky-700 dark:bg-sky-950/40 dark:text-sky-300">
                            <Clock className="h-3 w-3" />
                            {t("loopScheduledBadge", {
                              date: new Date(batch.scheduled_start_at).toLocaleString(),
                            })}
                          </span>
                        ) : null}
                        {batch.max_parallel > 1 ? (
                          <span className="inline-flex items-center gap-1 rounded-full bg-violet-50 px-2 py-0.5 text-[11px] font-medium text-violet-700 dark:bg-violet-950/40 dark:text-violet-300">
                            <Zap className="h-3 w-3" />
                            {t("loopParallelBadge", { count: batch.max_parallel })}
                          </span>
                        ) : null}
                        {batch.publish_mode === "scheduled" ? (
                          <span className="inline-flex items-center gap-1 rounded-full bg-indigo-50 px-2 py-0.5 text-[11px] font-medium text-indigo-700 dark:bg-indigo-950/40 dark:text-indigo-300">
                            <Zap className="h-3 w-3" />
                            {t("badgeScheduled", {
                              interval: formatScheduleMinutes(
                                batch.schedule_interval_minutes,
                              ),
                            })}
                          </span>
                        ) : batch.publish_mode === "immediate" ? (
                          <span className="inline-flex items-center gap-1 rounded-full bg-indigo-50 px-2 py-0.5 text-[11px] font-medium text-indigo-700 dark:bg-indigo-950/40 dark:text-indigo-300">
                            {t("badgeImmediate")}
                          </span>
                        ) : null}
                      </div>
                      <div className="mt-1 text-xs text-gray-500 dark:text-neutral-400">
                        {t("loopProgressSummary", {
                          done: doneCount,
                          total: batch.total_items,
                          clips: batch.clips_created,
                          posts: batch.posts_created,
                        })}
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5">
                      {batch.status === "cooling_down" ? (
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() =>
                            void handleBatchAction(batch.id, "skip-cooldown")
                          }
                          className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-2.5 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
                        >
                          <FastForward className="h-3.5 w-3.5" />
                          {t("loopSkipCooldown")}
                        </button>
                      ) : null}

                      {batch.status === "scheduled" ||
                      batch.status === "running" ||
                      batch.status === "cooling_down" ? (
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() =>
                            void handleBatchAction(batch.id, "pause")
                          }
                          className="inline-flex items-center gap-1 rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs font-medium text-gray-700 hover:bg-gray-50 dark:border-neutral-700 dark:bg-neutral-800 dark:text-neutral-200"
                        >
                          <Pause className="h-3.5 w-3.5" />
                          {t("loopPause")}
                        </button>
                      ) : null}

                      {batch.status === "paused" ||
                      batch.status === "scheduled" ? (
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() =>
                            void handleBatchAction(batch.id, "resume")
                          }
                          className="inline-flex items-center gap-1 rounded-lg bg-gray-900 px-2.5 py-1.5 text-xs font-semibold text-white hover:bg-gray-800 dark:bg-neutral-100 dark:text-neutral-900"
                        >
                          <Play className="h-3.5 w-3.5" />
                          {batch.status === "scheduled"
                            ? t("loopStartNow")
                            : t("loopResume")}
                        </button>
                      ) : null}

                      {batch.status === "scheduled" ||
                      batch.status === "running" ||
                      batch.status === "cooling_down" ||
                      batch.status === "paused" ? (
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() =>
                            void handleBatchAction(batch.id, "cancel")
                          }
                          className="inline-flex items-center gap-1 rounded-lg border border-red-200 bg-white px-2.5 py-1.5 text-xs font-medium text-red-600 hover:bg-red-50 dark:border-red-900/50 dark:bg-neutral-900 dark:text-red-400"
                        >
                          <Square className="h-3 w-3" />
                          {t("loopCancel")}
                        </button>
                      ) : null}

                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() =>
                          setAppendOpenBatchId((curr) =>
                            curr === batch.id ? null : batch.id,
                          )
                        }
                        className="inline-flex items-center gap-1 rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs font-medium text-gray-700 hover:bg-gray-50 dark:border-neutral-700 dark:bg-neutral-800 dark:text-neutral-200"
                      >
                        <Plus className="h-3.5 w-3.5" />
                        {t("loopAppendToggle")}
                      </button>

                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => void handleDeleteBatch(batch.id)}
                        className="inline-flex items-center rounded-lg border border-gray-200 bg-white p-1.5 text-gray-400 hover:text-red-600 dark:border-neutral-800 dark:bg-neutral-900"
                        title={t("delete")}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>

                  {/* Progress bar */}
                  <div className="h-2 w-full overflow-hidden rounded-full bg-gray-100 dark:bg-neutral-800">
                    <div
                      className="h-full rounded-full bg-emerald-500 transition-all duration-500"
                      style={{ width: `${pct}%` }}
                    />
                  </div>

                  {/* Live Cooldown Banner */}
                  {batch.status === "cooling_down" ? (
                    <div className="flex items-center justify-between gap-2 rounded-xl border border-emerald-200 bg-emerald-50/80 px-3.5 py-2 text-xs font-medium text-emerald-800 dark:border-emerald-900/60 dark:bg-emerald-950/40 dark:text-emerald-200">
                      <span className="inline-flex items-center gap-2">
                        <Clock className="h-4 w-4 animate-pulse" />
                        {t("loopCooldownBanner", {
                          remaining: formatCountdown(remSec),
                        })}
                      </span>
                    </div>
                  ) : null}

                  {/* Optional Append Drawer */}
                  {appendOpenBatchId === batch.id ? (
                    <div className="flex flex-col gap-2 rounded-xl border border-gray-200 bg-gray-50 p-3 sm:flex-row dark:border-neutral-800 dark:bg-neutral-950">
                      <textarea
                        rows={2}
                        value={appendUrlsText}
                        onChange={(e) => setAppendUrlsText(e.target.value)}
                        placeholder={t("loopUrlsPlaceholder")}
                        className="flex-1 rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 font-mono text-xs dark:border-neutral-700 dark:bg-neutral-900"
                      />
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => void handleAppendLinks(batch.id)}
                        className="self-end rounded-lg bg-gray-900 px-3.5 py-2 text-xs font-semibold text-white dark:bg-neutral-100 dark:text-neutral-900"
                      >
                        {t("loopAppendButton")}
                      </button>
                    </div>
                  ) : null}

                  {/* Sequential Item Queue */}
                  <div className="divide-y divide-gray-100 rounded-xl border border-gray-100 bg-gray-50/50 dark:divide-neutral-800 dark:border-neutral-800 dark:bg-neutral-950/40">
                    {batch.items.map((item) => (
                      <div
                        key={item.id}
                        className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-xs"
                      >
                        <div className="flex min-w-0 flex-1 items-center gap-2.5">
                          <span className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-gray-200/80 text-[10px] font-bold text-gray-700 dark:bg-neutral-800 dark:text-neutral-300">
                            {item.position + 1}
                          </span>
                          <span className="truncate font-medium text-gray-800 dark:text-neutral-200">
                            {item.title || item.url}
                          </span>
                        </div>

                        <div className="flex items-center gap-2">
                          <ItemStatusPill item={item} t={t} />
                          {item.task_id ? (
                            <Link
                              href={`/tasks/${item.task_id}`}
                              className="inline-flex items-center gap-1 font-semibold text-gray-900 hover:underline dark:text-neutral-100"
                            >
                              {t("loopOpenTask")}
                              <ExternalLink className="h-3 w-3" />
                            </Link>
                          ) : null}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}

function CalendarClockIcon() {
  return <Clock className="h-4 w-4 text-gray-600 dark:text-neutral-400" />;
}

function BatchStatusBadge({
  status,
  remainingFormatted,
  t,
}: {
  status: WorkLoopBatch["status"];
  remainingFormatted: string;
  t: (key: string, values?: Record<string, string | number>) => string;
}) {
  if (status === "running") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-blue-50 px-2.5 py-0.5 text-[11px] font-semibold text-blue-700 dark:bg-blue-950/40 dark:text-blue-300">
        <Loader2 className="h-3 w-3 animate-spin" />
        {t("loopStatusRunning")}
      </span>
    );
  }
  if (status === "cooling_down") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-200">
        <Clock className="h-3 w-3" />
        {t("loopStatusCoolingDown", { remaining: remainingFormatted })}
      </span>
    );
  }
  if (status === "scheduled") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-sky-100 px-2.5 py-0.5 text-[11px] font-semibold text-sky-800 dark:bg-sky-950/50 dark:text-sky-300">
        <Clock className="h-3 w-3" />
        {t("loopStatusScheduled")}
      </span>
    );
  }
  if (status === "paused") {
    return (
      <span className="rounded-full bg-amber-100 px-2.5 py-0.5 text-[11px] font-semibold text-amber-800 dark:bg-amber-950/50 dark:text-amber-300">
        {t("loopStatusPaused")}
      </span>
    );
  }
  if (status === "completed") {
    return (
      <span className="rounded-full bg-gray-100 px-2.5 py-0.5 text-[11px] font-semibold text-gray-700 dark:bg-neutral-800 dark:text-neutral-300">
        {t("loopStatusCompleted")}
      </span>
    );
  }
  if (status === "cancelled") {
    return (
      <span className="rounded-full bg-gray-100 px-2.5 py-0.5 text-[11px] font-medium text-gray-500 dark:bg-neutral-800 dark:text-neutral-400">
        {t("loopStatusCancelled")}
      </span>
    );
  }
  return (
    <span className="rounded-full bg-red-100 px-2.5 py-0.5 text-[11px] font-semibold text-red-700 dark:bg-red-950/40 dark:text-red-300">
      {t("loopStatusFailed")}
    </span>
  );
}

function ItemStatusPill({
  item,
  t,
}: {
  item: WorkLoopItem;
  t: (key: string, values?: Record<string, string | number>) => string;
}) {
  if (
    item.status === "starting" ||
    item.status === "running" ||
    item.status === "processing"
  ) {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-blue-50 px-2 py-0.5 text-[11px] font-semibold text-blue-700 dark:bg-blue-950/40 dark:text-blue-300">
        <Loader2 className="h-3 w-3 animate-spin" />
        {t("loopItemRunning")}
      </span>
    );
  }
  if (item.status === "completed") {
    return (
      <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300">
        {t("loopItemCompleted", { clips: item.clips_created })}
      </span>
    );
  }
  if (item.status === "failed") {
    return (
      <span
        className="rounded-full bg-red-50 px-2 py-0.5 text-[11px] font-medium text-red-700 dark:bg-red-950/40 dark:text-red-300"
        title={item.error || undefined}
      >
        {t("loopItemFailed")}
      </span>
    );
  }
  if (item.status === "skipped" || item.status === "cancelled") {
    return (
      <span className="rounded-full bg-gray-100 px-2 py-0.5 text-[11px] text-gray-500 dark:bg-neutral-800 dark:text-neutral-400">
        {t("loopItemSkipped")}
      </span>
    );
  }
  return (
    <span className="rounded-full bg-gray-100 px-2 py-0.5 text-[11px] text-gray-600 dark:bg-neutral-800 dark:text-neutral-400">
      {t("loopItemQueued")}
    </span>
  );
}
