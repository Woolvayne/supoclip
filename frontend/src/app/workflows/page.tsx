"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  Bookmark,
  CalendarClock,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  ExternalLink,
  ListOrdered,
  Loader2,
  Play,
  RefreshCw,
  Search,
  ShieldCheck,
  SlidersHorizontal,
  Trash2,
  Webhook,
  Youtube,
  Zap,
} from "lucide-react";
import { useLocale, useTranslations } from "next-intl";

import { WorkLoopPanel } from "@/components/work-loop-panel";
import { parseApiError } from "@/lib/api-error";
import { useSession } from "@/lib/auth-client";
import {
  type AutoClipWorkflow,
  type ChannelPreview,
  type ChannelSearchCandidate,
  type ChannelVideoPreview,
  type WorkflowCheckMode,
  type WorkflowClipLength,
  type WorkflowPublishMode,
  formatCompactViews,
  formatScheduleMinutes,
  isChannelQueryReady,
  normalizeClockTimeInput,
  workflowTitle,
} from "@/lib/auto-clip";
import {
  connectionLabel,
  PROVIDER_LABELS,
  type SocialConnection,
} from "@/lib/social";

const SCHEDULE_INTERVAL_OPTIONS = [30, 60, 120, 240, 360, 720, 1440] as const;
const INITIAL_DELAY_OPTIONS = [0, 15, 30, 60, 120] as const;
const MAX_CLIPS_OPTIONS = [1, 2, 3, 5, 8, 0] as const;
const QUICK_CLOCK_TIMES = ["08:00", "12:00", "18:00", "21:00", "23:00"] as const;
// One-click posting times: the evening slots most channels actually post in.
const PUBLISH_TIME_PRESETS = ["17:00", "18:00", "19:00", "20:00", "21:00", "22:00"] as const;
const COMMON_TIMEZONES = [
  "Europe/Berlin",
  "Europe/Vienna",
  "Europe/Zurich",
  "UTC",
  "America/New_York",
  "America/Los_Angeles",
  "Asia/Jakarta",
  "Asia/Shanghai",
] as const;

const CAPTION_STYLE_OPTIONS: ReadonlyArray<{ id: string; label: string }> = [
  { id: "default", label: "Classic Default" },
  { id: "hormozi", label: "Hormozi Bold" },
  { id: "mrbeast", label: "MrBeast Impact" },
  { id: "tiktok", label: "TikTok Pop" },
  { id: "caption_card", label: "Card (Karte)" },
  { id: "one_word", label: "One Word (Einzelwort)" },
  { id: "lower_third", label: "Lower Third (Bauchbinde)" },
  { id: "minimal", label: "Minimal Clean" },
  { id: "neon", label: "Neon Glow" },
  { id: "podcast", label: "Podcast Studio" },
];

async function readResponseError(
  response: Response,
  fallback: string,
): Promise<string> {
  const info = await parseApiError(response, fallback);
  return info.message;
}

interface WorkflowDraftOptions {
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
  webhook_url: string;
}

const DEFAULT_DRAFT_OPTIONS: WorkflowDraftOptions = {
  check_mode: "continuous",
  check_times: ["21:00"],
  check_timezone: "Europe/Berlin",
  publish_mode: "off",
  schedule_interval_minutes: 120,
  initial_delay_minutes: 0,
  publish_times: [],
  max_clips_to_publish: 3,
  target_account_ids: [],
  clip_length: "auto",
  caption_template: "default",
  add_subtitles: true,
  source_watermark: true,
  webhook_url: "",
};

function ChannelAvatar({
  url,
  title,
  size = "md",
}: {
  url?: string | null;
  title: string;
  size?: "sm" | "md" | "lg";
}) {
  const [broken, setBroken] = useState(false);
  const dims =
    size === "lg"
      ? "h-14 w-14 text-lg"
      : size === "sm"
        ? "h-7 w-7 text-xs"
        : "h-11 w-11 text-sm";

  if (url && !broken) {
    return (
      // eslint-disable-next-line @next/next/no-img-element
      <img
        src={url}
        alt={title}
        referrerPolicy="no-referrer"
        onError={() => setBroken(true)}
        className={`${dims} shrink-0 rounded-full border border-zinc-200 object-cover dark:border-zinc-700`}
      />
    );
  }
  const initial = (title.replace(/^@/, "").trim()[0] || "Y").toUpperCase();
  return (
    <div
      className={`${dims} flex shrink-0 items-center justify-center rounded-full bg-red-500/10 font-semibold text-red-600 dark:bg-red-500/20 dark:text-red-400`}
    >
      {initial}
    </div>
  );
}

export default function WorkflowsPage() {
  const t = useTranslations("workflows");
  const locale = useLocale();
  const { data: session, isPending } = useSession();

  const [workflows, setWorkflows] = useState<AutoClipWorkflow[]>([]);
  const [connections, setConnections] = useState<SocialConnection[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Channel query + live zero-API-key preview state
  const [channelInput, setChannelInput] = useState("");
  const [preview, setPreview] = useState<ChannelPreview | null>(null);
  const [candidates, setCandidates] = useState<ChannelSearchCandidate[]>([]);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const previewAbortRef = useRef<AbortController | null>(null);

  // Global check schedule across all channels (e.g. daily at 21:00 -> sequential)
  const [globalCheckMode, setGlobalCheckMode] =
    useState<WorkflowCheckMode>("continuous");
  const [globalCheckTimes, setGlobalCheckTimes] = useState<string[]>(["21:00"]);
  const [globalTimezone, setGlobalTimezone] = useState<string>("Europe/Berlin");
  const [customTimeInput, setCustomTimeInput] = useState<string>("21:00");
  const [savingGlobalSchedule, setSavingGlobalSchedule] = useState(false);
  const [checkingAll, setCheckingAll] = useState(false);

  // New workflow form options
  const [draft, setDraft] = useState<WorkflowDraftOptions>(DEFAULT_DRAFT_OPTIONS);
  const [clipLatestNow, setClipLatestNow] = useState(false);
  const [showAdvancedNew, setShowAdvancedNew] = useState(false);
  const [adding, setAdding] = useState(false);

  // Per-workflow action states
  const [busyId, setBusyId] = useState<string | null>(null);
  const [checkingId, setCheckingId] = useState<string | null>(null);
  const [clippingVideoKey, setClippingVideoKey] = useState<string | null>(null);
  const [expandedVideosByWorkflow, setExpandedVideosByWorkflow] = useState<
    Record<string, ChannelVideoPreview[]>
  >({});
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editDraft, setEditDraft] = useState<WorkflowDraftOptions>(DEFAULT_DRAFT_OPTIONS);
  const [savingEditId, setSavingEditId] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<"channels" | "loop">("channels");
  const [initialLoopUrls, setInitialLoopUrls] = useState<string>("");
  const [activeLoopsCount, setActiveLoopsCount] = useState<number>(0);

  useEffect(() => {
    try {
      const params = new URLSearchParams(window.location.search);
      const urlsParam = params.get("urls") || "";
      if (urlsParam) {
        setInitialLoopUrls(urlsParam);
        setActiveTab("loop");
      } else if (params.get("tab") === "loop") {
        setActiveTab("loop");
      }
    } catch {
      // Ignore SSR/URL parse edge cases
    }
  }, []);

  useEffect(() => {
    try {
      const detected = Intl.DateTimeFormat().resolvedOptions().timeZone;
      if (detected) {
        setGlobalTimezone(detected);
        setDraft((prev) => ({ ...prev, check_timezone: detected }));
      }
    } catch {
      // Fallback stays Europe/Berlin
    }
  }, []);

  const loadInitialData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [wfResp, connResp] = await Promise.all([
        fetch("/api/auto-clip", { cache: "no-store" }),
        fetch("/api/social/connections", { cache: "no-store" }).catch(() => null),
      ]);
      if (!wfResp.ok) {
        throw new Error(await readResponseError(wfResp, t("loadError")));
      }
      const wfData = (await wfResp.json()) as { workflows?: AutoClipWorkflow[] };
      const loaded = wfData.workflows ?? [];
      setWorkflows(loaded);

      if (loaded.length > 0) {
        const first = loaded[0];
        const mode = first.check_mode || "continuous";
        const times =
          first.check_times && first.check_times.length > 0
            ? first.check_times
            : ["21:00"];
        const tz = first.check_timezone || "Europe/Berlin";
        setGlobalCheckMode(mode);
        setGlobalCheckTimes(times);
        setGlobalTimezone(tz);
        setDraft((prev) => ({
          ...prev,
          check_mode: mode,
          check_times: times,
          check_timezone: tz,
        }));
      }

      if (connResp && connResp.ok) {
        const connData = (await connResp.json()) as {
          connections?: SocialConnection[];
        };
        setConnections(
          (connData.connections ?? []).filter((c) => c.status === "active"),
        );
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadError"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    if (!session?.user) return;
    void loadInitialData();
  }, [session?.user, loadInitialData]);

  const fetchPreview = useCallback(async (rawQuery: string) => {
    const trimmed = rawQuery.trim();
    if (!isChannelQueryReady(trimmed)) {
      setPreview(null);
      setCandidates([]);
      setPreviewError(null);
      return;
    }

    previewAbortRef.current?.abort();
    const controller = new AbortController();
    previewAbortRef.current = controller;

    setPreviewLoading(true);
    setPreviewError(null);
    try {
      const response = await fetch(
        `/api/auto-clip/preview?q=${encodeURIComponent(trimmed)}`,
        {
          cache: "no-store",
          signal: controller.signal,
        },
      );
      if (!response.ok) {
        throw new Error(await readResponseError(response, t("addError")));
      }
      const data = (await response.json()) as {
        channel: ChannelPreview;
        candidates?: ChannelSearchCandidate[];
      };
      if (!controller.signal.aborted) {
        setPreview(data.channel);
        setCandidates(data.candidates ?? []);
      }
    } catch (err) {
      if ((err as Error)?.name === "AbortError") return;
      setPreview(null);
      setCandidates([]);
      setPreviewError(err instanceof Error ? err.message : t("addError"));
    } finally {
      if (!controller.signal.aborted) {
        setPreviewLoading(false);
      }
    }
  }, [t]);

  // Debounced live preview as the user types a @handle, name, or URL
  useEffect(() => {
    const trimmed = channelInput.trim();
    if (!isChannelQueryReady(trimmed)) {
      previewAbortRef.current?.abort();
      setPreview(null);
      setCandidates([]);
      setPreviewError(null);
      setPreviewLoading(false);
      return;
    }
    const timer = window.setTimeout(() => {
      void fetchPreview(trimmed);
    }, 500);
    return () => window.clearTimeout(timer);
  }, [channelInput, fetchPreview]);

  function selectCandidate(cand: ChannelSearchCandidate) {
    const target = cand.channel_handle || cand.channel_url || cand.channel_id;
    setChannelInput(target);
    void fetchPreview(target);
  }

  function addGlobalTime(rawTime: string) {
    const normalized = normalizeClockTimeInput(rawTime);
    if (!normalized) return;
    setGlobalCheckTimes((prev) =>
      Array.from(new Set([...prev, normalized])).sort(),
    );
  }

  function removeGlobalTime(target: string) {
    setGlobalCheckTimes((prev) => {
      const next = prev.filter((item) => item !== target);
      return next.length > 0 ? next : ["21:00"];
    });
  }

  async function handleSaveGlobalSchedule() {
    setSavingGlobalSchedule(true);
    setError(null);
    setNotice(null);
    try {
      const safeTimes =
        globalCheckTimes.length > 0 ? globalCheckTimes : ["21:00"];
      const response = await fetch("/api/auto-clip/schedule-all", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          check_mode: globalCheckMode,
          check_times: safeTimes,
          check_timezone: globalTimezone,
        }),
      });
      if (!response.ok) {
        throw new Error(await readResponseError(response, t("loadError")));
      }
      const data = (await response.json()) as {
        workflows?: AutoClipWorkflow[];
      };
      if (data.workflows) {
        setWorkflows(data.workflows);
      }
      setDraft((prev) => ({
        ...prev,
        check_mode: globalCheckMode,
        check_times: safeTimes,
        check_timezone: globalTimezone,
      }));
      setNotice(t("scheduleSavedNotice"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadError"));
    } finally {
      setSavingGlobalSchedule(false);
    }
  }

  async function handleCheckAllNow() {
    setCheckingAll(true);
    setError(null);
    setNotice(null);
    try {
      const response = await fetch("/api/auto-clip/check-all", {
        method: "POST",
      });
      if (!response.ok) {
        throw new Error(await readResponseError(response, t("loadError")));
      }
      const data = (await response.json()) as {
        workflows?: AutoClipWorkflow[];
        summary?: { checked?: number; clipped?: number };
      };
      if (data.workflows) {
        setWorkflows(data.workflows);
      }
      setNotice(
        t("checkAllDoneNotice", {
          checked: data.summary?.checked ?? 0,
          clipped: data.summary?.clipped ?? 0,
        }),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadError"));
    } finally {
      setCheckingAll(false);
    }
  }

  async function addWorkflow(event: React.FormEvent) {
    event.preventDefault();
    const resolvedTarget =
      preview?.channel_url || preview?.channel_id || channelInput.trim();
    if (!isChannelQueryReady(resolvedTarget) || adding) return;

    setAdding(true);
    setError(null);
    setNotice(null);
    try {
      const response = await fetch("/api/auto-clip", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          channel_url: resolvedTarget,
          check_mode: globalCheckMode,
          check_times:
            globalCheckTimes.length > 0 ? globalCheckTimes : ["21:00"],
          check_timezone: globalTimezone,
          publish_mode: draft.publish_mode,
          schedule_interval_minutes: draft.schedule_interval_minutes,
          initial_delay_minutes: draft.initial_delay_minutes,
          publish_times: draft.publish_times,
          max_clips_to_publish: draft.max_clips_to_publish,
          target_account_ids: draft.target_account_ids,
          clip_length: draft.clip_length,
          caption_template: draft.caption_template,
          add_subtitles: draft.add_subtitles,
          source_watermark: draft.source_watermark,
          webhook_url: draft.webhook_url.trim() || null,
          clip_latest_now: clipLatestNow,
        }),
      });
      if (!response.ok) {
        throw new Error(await readResponseError(response, t("addError")));
      }
      const rawCreated = (await response.json()) as
        | { workflow?: AutoClipWorkflow }
        | AutoClipWorkflow;
      const created =
        "workflow" in rawCreated && rawCreated.workflow
          ? rawCreated.workflow
          : (rawCreated as AutoClipWorkflow);
      setWorkflows((current) => [created, ...current]);
      if (preview?.recent_videos?.length) {
        setExpandedVideosByWorkflow((prev) => ({
          ...prev,
          [created.id]: preview.recent_videos,
        }));
      }
      setChannelInput("");
      setPreview(null);
      setCandidates([]);
      setClipLatestNow(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("addError"));
    } finally {
      setAdding(false);
    }
  }

  async function toggleWorkflow(workflow: AutoClipWorkflow) {
    setBusyId(workflow.id);
    setError(null);
    try {
      const response = await fetch(`/api/auto-clip/${workflow.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: !workflow.enabled }),
      });
      if (!response.ok) {
        throw new Error(await readResponseError(response, t("loadError")));
      }
      const rawUpdated = (await response.json()) as
        | { workflow?: AutoClipWorkflow }
        | AutoClipWorkflow;
      const updated =
        "workflow" in rawUpdated && rawUpdated.workflow
          ? rawUpdated.workflow
          : (rawUpdated as AutoClipWorkflow);
      setWorkflows((current) =>
        current.map((item) => (item.id === updated.id ? updated : item)),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadError"));
    } finally {
      setBusyId(null);
    }
  }

  async function handleCheckNow(workflow: AutoClipWorkflow) {
    setCheckingId(workflow.id);
    setError(null);
    setNotice(null);
    try {
      const response = await fetch(`/api/auto-clip/${workflow.id}/check`, {
        method: "POST",
      });
      if (!response.ok) {
        throw new Error(await readResponseError(response, t("loadError")));
      }
      const data = (await response.json()) as {
        workflow: AutoClipWorkflow;
        outcome: { clipped?: number };
        recent_videos?: ChannelVideoPreview[];
      };
      setWorkflows((current) =>
        current.map((item) =>
          item.id === data.workflow.id ? data.workflow : item,
        ),
      );
      if (data.recent_videos) {
        setExpandedVideosByWorkflow((prev) => ({
          ...prev,
          [workflow.id]: data.recent_videos ?? [],
        }));
      }
      const clippedCount = data.outcome?.clipped ?? 0;
      setNotice(
        clippedCount > 0
          ? t("checkDoneNew", { count: clippedCount })
          : t("checkDoneNone"),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadError"));
    } finally {
      setCheckingId(null);
    }
  }

  async function handleClipSpecificVideo(
    workflowId: string,
    videoId?: string,
  ) {
    const key = `${workflowId}:${videoId || "latest"}`;
    setClippingVideoKey(key);
    setError(null);
    setNotice(null);
    try {
      const response = await fetch(`/api/auto-clip/${workflowId}/clip-video`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ video_id: videoId ?? null }),
      });
      if (!response.ok) {
        throw new Error(await readResponseError(response, t("addError")));
      }
      const data = (await response.json()) as {
        workflow: AutoClipWorkflow;
        status: string;
      };
      setWorkflows((current) =>
        current.map((item) =>
          item.id === data.workflow.id ? data.workflow : item,
        ),
      );
      setNotice(t("queuedVideoNotice"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("addError"));
    } finally {
      setClippingVideoKey(null);
    }
  }

  function openEditDrawer(workflow: AutoClipWorkflow) {
    if (editingId === workflow.id) {
      setEditingId(null);
      return;
    }
    setEditingId(workflow.id);
    setEditDraft({
      check_mode: workflow.check_mode || "continuous",
      check_times:
        workflow.check_times && workflow.check_times.length > 0
          ? workflow.check_times
          : ["21:00"],
      check_timezone:
        workflow.check_timezone || globalTimezone || "Europe/Berlin",
      publish_mode: workflow.publish_mode || "off",
      schedule_interval_minutes: workflow.schedule_interval_minutes || 120,
      initial_delay_minutes: workflow.initial_delay_minutes || 0,
      publish_times: workflow.publish_times ?? [],
      max_clips_to_publish:
        workflow.max_clips_to_publish !== undefined
          ? workflow.max_clips_to_publish
          : 3,
      target_account_ids: workflow.target_account_ids ?? [],
      clip_length: workflow.clip_length || "auto",
      caption_template: workflow.caption_template || "default",
      add_subtitles: workflow.add_subtitles ?? true,
      source_watermark: workflow.source_watermark ?? true,
      webhook_url: workflow.webhook_url || "",
    });
  }

  async function saveWorkflowSettings(workflowId: string) {
    setSavingEditId(workflowId);
    setError(null);
    setNotice(null);
    try {
      const response = await fetch(`/api/auto-clip/${workflowId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          check_mode: editDraft.check_mode,
          check_times:
            editDraft.check_times.length > 0
              ? editDraft.check_times
              : ["21:00"],
          check_timezone: editDraft.check_timezone || "Europe/Berlin",
          publish_mode: editDraft.publish_mode,
          schedule_interval_minutes: editDraft.schedule_interval_minutes,
          initial_delay_minutes: editDraft.initial_delay_minutes,
          publish_times: editDraft.publish_times,
          max_clips_to_publish: editDraft.max_clips_to_publish,
          target_account_ids: editDraft.target_account_ids,
          clip_length: editDraft.clip_length,
          caption_template: editDraft.caption_template,
          add_subtitles: editDraft.add_subtitles,
          source_watermark: editDraft.source_watermark,
          webhook_url: editDraft.webhook_url.trim() || null,
        }),
      });
      if (!response.ok) {
        throw new Error(await readResponseError(response, t("loadError")));
      }
      const rawUpdated = (await response.json()) as
        | { workflow?: AutoClipWorkflow }
        | AutoClipWorkflow;
      const updated =
        "workflow" in rawUpdated && rawUpdated.workflow
          ? rawUpdated.workflow
          : (rawUpdated as AutoClipWorkflow);
      setWorkflows((current) =>
        current.map((item) => (item.id === updated.id ? updated : item)),
      );
      setEditingId(null);
      setNotice(t("savedNotice"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadError"));
    } finally {
      setSavingEditId(null);
    }
  }

  async function removeWorkflow(workflow: AutoClipWorkflow) {
    if (!window.confirm(t("deleteConfirm"))) return;
    setBusyId(workflow.id);
    setError(null);
    try {
      const response = await fetch(`/api/auto-clip/${workflow.id}`, {
        method: "DELETE",
      });
      if (!response.ok) {
        throw new Error(await readResponseError(response, t("loadError")));
      }
      setWorkflows((current) =>
        current.filter((item) => item.id !== workflow.id),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadError"));
    } finally {
      setBusyId(null);
    }
  }

  function formatWhen(value: string | null): string {
    if (!value) return t("never");
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return t("never");
    return new Intl.DateTimeFormat(locale, {
      dateStyle: "medium",
      timeStyle: "short",
    }).format(date);
  }

  function formatDateOnly(value: string): string {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "";
    return new Intl.DateTimeFormat(locale, { dateStyle: "medium" }).format(
      date,
    );
  }

  function renderIntervalOptionLabel(mins: number): string {
    if (mins % 60 === 0) {
      return t("intervalEveryHours", { hours: mins / 60 });
    }
    return t("intervalEveryMinutes", { minutes: mins });
  }

  function renderOptionsEditor(
    value: WorkflowDraftOptions,
    onChange: (next: WorkflowDraftOptions) => void,
    showAdvanced: boolean,
    onToggleAdvanced?: () => void,
  ) {
    const toggleAccount = (accId: string) => {
      const exists = value.target_account_ids.includes(accId);
      const nextIds = exists
        ? value.target_account_ids.filter((id) => id !== accId)
        : [...value.target_account_ids, accId];
      onChange({ ...value, target_account_ids: nextIds });
    };

    return (
      <div className="space-y-4">
        <div>
          <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-zinc-500 dark:text-zinc-400">
            {t("automationHeading")}
          </p>
          <div className="grid gap-2.5 sm:grid-cols-3">
            {(
              [
                {
                  id: "off" as const,
                  icon: Bookmark,
                  title: t("modeOffTitle"),
                  desc: t("modeOffDesc"),
                },
                {
                  id: "scheduled" as const,
                  icon: CalendarClock,
                  title: t("modeScheduledTitle"),
                  desc: t("modeScheduledDesc"),
                },
                {
                  id: "immediate" as const,
                  icon: Zap,
                  title: t("modeImmediateTitle"),
                  desc: t("modeImmediateDesc"),
                },
              ] as const
            ).map((opt) => {
              const Icon = opt.icon;
              const active = value.publish_mode === opt.id;
              return (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => onChange({ ...value, publish_mode: opt.id })}
                  className={`flex flex-col items-start rounded-xl border p-3 text-left transition ${
                    active
                      ? "border-zinc-950 bg-zinc-950/5 ring-1 ring-zinc-950 dark:border-white dark:bg-white/10 dark:ring-white"
                      : "border-zinc-200 bg-white hover:border-zinc-300 dark:border-zinc-800 dark:bg-zinc-950 dark:hover:border-zinc-700"
                  }`}
                >
                  <div className="flex items-center gap-2 text-sm font-semibold text-zinc-950 dark:text-white">
                    <Icon className="h-4 w-4 shrink-0" />
                    <span>{opt.title}</span>
                  </div>
                  <p className="mt-1 text-xs leading-relaxed text-zinc-500 dark:text-zinc-400">
                    {opt.desc}
                  </p>
                </button>
              );
            })}
          </div>
        </div>

        {value.publish_mode !== "off" ? (
          <div className="rounded-xl border border-zinc-200 bg-zinc-50/80 p-3.5 dark:border-zinc-800 dark:bg-zinc-900/60">
            <div className="grid gap-3 sm:grid-cols-3">
              {value.publish_mode === "scheduled" ? (
                <>
                  <div className="sm:col-span-3">
                    <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                      {t("publishScheduleLabel")}
                    </label>
                    <div className="mt-1.5 inline-flex flex-wrap gap-1 rounded-xl border border-zinc-200 bg-zinc-100/80 p-1 dark:border-zinc-800 dark:bg-zinc-900">
                      <button
                        type="button"
                        onClick={() => onChange({ ...value, publish_times: [] })}
                        className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
                          value.publish_times.length === 0
                            ? "bg-white text-zinc-950 shadow-xs dark:bg-zinc-800 dark:text-white"
                            : "text-zinc-600 hover:text-zinc-950 dark:text-zinc-400 dark:hover:text-white"
                        }`}
                      >
                        <Clock className="h-3.5 w-3.5" />
                        {t("publishScheduleInterval")}
                      </button>
                      <button
                        type="button"
                        onClick={() =>
                          onChange({
                            ...value,
                            publish_times:
                              value.publish_times.length > 0
                                ? value.publish_times
                                : ["19:00", "20:00"],
                          })
                        }
                        className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
                          value.publish_times.length > 0
                            ? "bg-white text-zinc-950 shadow-xs dark:bg-zinc-800 dark:text-white"
                            : "text-zinc-600 hover:text-zinc-950 dark:text-zinc-400 dark:hover:text-white"
                        }`}
                      >
                        <CalendarClock className="h-3.5 w-3.5" />
                        {t("publishScheduleTimes")}
                      </button>
                    </div>
                  </div>

                  {value.publish_times.length > 0 ? (
                    <div className="sm:col-span-3">
                      <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                        {t("publishTimesLabel")}
                      </label>
                      <div className="mt-1.5 flex flex-wrap items-center gap-2">
                        {value.publish_times.map((hhmm) => (
                          <span
                            key={hhmm}
                            className="inline-flex items-center gap-1.5 rounded-full bg-zinc-950 px-3 py-1 text-xs font-semibold text-white dark:bg-white dark:text-zinc-950"
                          >
                            <Clock className="h-3 w-3" />
                            <span>{hhmm}</span>
                            {value.publish_times.length > 1 ? (
                              <button
                                type="button"
                                onClick={() =>
                                  onChange({
                                    ...value,
                                    publish_times: value.publish_times.filter(
                                      (item) => item !== hhmm,
                                    ),
                                  })
                                }
                                className="ml-0.5 opacity-75 hover:opacity-100"
                                aria-label={`Remove ${hhmm}`}
                              >
                                ×
                              </button>
                            ) : null}
                          </span>
                        ))}

                        <input
                          type="time"
                          defaultValue=""
                          onChange={(event) => {
                            const normalized = normalizeClockTimeInput(
                              event.target.value,
                            );
                            if (!normalized) return;
                            if (!value.publish_times.includes(normalized)) {
                              onChange({
                                ...value,
                                publish_times: [
                                  ...value.publish_times,
                                  normalized,
                                ].sort(),
                              });
                            }
                            event.target.value = "";
                          }}
                          className="h-8 rounded-lg border border-zinc-300 bg-white px-2 text-xs text-zinc-950 dark:border-zinc-700 dark:bg-zinc-900 dark:text-white"
                          aria-label={t("publishTimesAddLabel")}
                        />
                      </div>

                      <div className="mt-2 flex flex-wrap items-center gap-1.5">
                        <span className="text-[11px] text-zinc-500 dark:text-zinc-400">
                          {t("quickTimesLabel")}
                        </span>
                        {PUBLISH_TIME_PRESETS.map((preset) => {
                          const active = value.publish_times.includes(preset);
                          return (
                            <button
                              key={preset}
                              type="button"
                              onClick={() =>
                                onChange({
                                  ...value,
                                  publish_times: active
                                    ? value.publish_times.length > 1
                                      ? value.publish_times.filter(
                                          (item) => item !== preset,
                                        )
                                      : value.publish_times
                                    : [...value.publish_times, preset].sort(),
                                })
                              }
                              className={`rounded-md border px-2 py-0.5 text-[11px] font-medium transition ${
                                active
                                  ? "border-emerald-600 bg-emerald-600 text-white"
                                  : "border-zinc-200 bg-white text-zinc-600 hover:border-zinc-300 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-300"
                              }`}
                            >
                              {preset}
                            </button>
                          );
                        })}
                      </div>

                      <p className="mt-2 text-[11px] leading-relaxed text-zinc-500 dark:text-zinc-400">
                        {t("publishTimesHint", {
                          times: value.publish_times.join(", "),
                          timezone:
                            value.check_timezone || globalTimezone,
                        })}
                      </p>
                    </div>
                  ) : null}

                  {value.publish_times.length === 0 ? (
                    <>
                  <div>
                    <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                      {t("intervalLabel")}
                    </label>
                    <select
                      value={value.schedule_interval_minutes}
                      onChange={(e) =>
                        onChange({
                          ...value,
                          schedule_interval_minutes: Number(e.target.value),
                        })
                      }
                      className="mt-1 h-9 w-full rounded-lg border border-zinc-300 bg-white px-2.5 text-sm text-zinc-950 dark:border-zinc-700 dark:bg-zinc-950 dark:text-white"
                    >
                      {SCHEDULE_INTERVAL_OPTIONS.map((mins) => (
                        <option key={mins} value={mins}>
                          {renderIntervalOptionLabel(mins)}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                      {t("initialDelayLabel")}
                    </label>
                    <select
                      value={value.initial_delay_minutes}
                      onChange={(e) =>
                        onChange({
                          ...value,
                          initial_delay_minutes: Number(e.target.value),
                        })
                      }
                      className="mt-1 h-9 w-full rounded-lg border border-zinc-300 bg-white px-2.5 text-sm text-zinc-950 dark:border-zinc-700 dark:bg-zinc-950 dark:text-white"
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
                </>
              ) : null}

              <div>
                <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                  {t("maxClipsLabel")}
                </label>
                <select
                  value={value.max_clips_to_publish}
                  onChange={(e) =>
                    onChange({
                      ...value,
                      max_clips_to_publish: Number(e.target.value),
                    })
                  }
                  className="mt-1 h-9 w-full rounded-lg border border-zinc-300 bg-white px-2.5 text-sm text-zinc-950 dark:border-zinc-700 dark:bg-zinc-950 dark:text-white"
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

            <div className="mt-3 border-t border-zinc-200/80 pt-3 dark:border-zinc-800">
              <p className="text-xs font-medium text-zinc-700 dark:text-zinc-300">
                {t("targetAccountsLabel")}
              </p>
              {connections.length === 0 ? (
                <p className="mt-1.5 text-xs text-zinc-500 dark:text-zinc-400">
                  {t("noConnectedAccounts")}{" "}
                  <Link
                    href="/publishing"
                    className="font-semibold text-zinc-900 underline dark:text-white"
                  >
                    {t("openPublishing")}
                  </Link>
                </p>
              ) : (
                <div className="mt-2 flex flex-wrap gap-2">
                  <button
                    type="button"
                    onClick={() =>
                      onChange({ ...value, target_account_ids: [] })
                    }
                    className={`rounded-full border px-3 py-1 text-xs font-medium transition ${
                      value.target_account_ids.length === 0
                        ? "border-zinc-950 bg-zinc-950 text-white dark:border-white dark:bg-white dark:text-zinc-950"
                        : "border-zinc-300 bg-white text-zinc-700 hover:border-zinc-400 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-300"
                    }`}
                  >
                    {t("allActiveAccounts")} ({connections.length})
                  </button>
                  {connections.map((conn) => {
                    const selected = value.target_account_ids.includes(conn.id);
                    return (
                      <button
                        key={conn.id}
                        type="button"
                        onClick={() => toggleAccount(conn.id)}
                        className={`rounded-full border px-3 py-1 text-xs font-medium transition ${
                          selected
                            ? "border-emerald-600 bg-emerald-600 text-white"
                            : "border-zinc-300 bg-white text-zinc-700 hover:border-zinc-400 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-300"
                        }`}
                      >
                        {PROVIDER_LABELS[conn.provider]}:{" "}
                        {connectionLabel(conn)}
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
        ) : null}

        {onToggleAdvanced ? (
          <button
            type="button"
            onClick={onToggleAdvanced}
            className="inline-flex items-center gap-1.5 text-xs font-semibold text-zinc-600 hover:text-zinc-950 dark:text-zinc-400 dark:hover:text-white"
          >
            <SlidersHorizontal className="h-3.5 w-3.5" />
            <span>{t("styleAndWebhookToggle")}</span>
            {showAdvanced ? (
              <ChevronUp className="h-3.5 w-3.5" />
            ) : (
              <ChevronDown className="h-3.5 w-3.5" />
            )}
          </button>
        ) : null}

        {showAdvanced ? (
          <div className="space-y-3 rounded-xl border border-zinc-200 bg-zinc-50/60 p-3.5 dark:border-zinc-800 dark:bg-zinc-900/40">
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                  {t("clipLengthLabel")}
                </label>
                <select
                  value={value.clip_length}
                  onChange={(e) =>
                    onChange({
                      ...value,
                      clip_length: e.target.value as WorkflowClipLength,
                    })
                  }
                  className="mt-1 h-9 w-full rounded-lg border border-zinc-300 bg-white px-2.5 text-sm text-zinc-950 dark:border-zinc-700 dark:bg-zinc-950 dark:text-white"
                >
                  <option value="auto">{t("lengthAuto")}</option>
                  <option value="short">{t("lengthShort")}</option>
                  <option value="medium">{t("lengthMedium")}</option>
                  <option value="long">{t("lengthLong")}</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                  {t("captionTemplateLabel")}
                </label>
                <select
                  value={value.caption_template}
                  onChange={(e) =>
                    onChange({ ...value, caption_template: e.target.value })
                  }
                  className="mt-1 h-9 w-full rounded-lg border border-zinc-300 bg-white px-2.5 text-sm text-zinc-950 dark:border-zinc-700 dark:bg-zinc-950 dark:text-white"
                >
                  {CAPTION_STYLE_OPTIONS.map((tpl) => (
                    <option key={tpl.id} value={tpl.id}>
                      {tpl.label}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="flex flex-col gap-2 sm:flex-row sm:gap-6">
              <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-medium text-zinc-800 dark:text-zinc-200">
                <input
                  type="checkbox"
                  checked={value.add_subtitles}
                  onChange={(e) =>
                    onChange({ ...value, add_subtitles: e.target.checked })
                  }
                  className="h-4 w-4 rounded border-zinc-300 text-zinc-950 focus:ring-zinc-950"
                />
                <span>{t("subtitlesToggle")}</span>
              </label>
              <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-medium text-zinc-800 dark:text-zinc-200">
                <input
                  type="checkbox"
                  checked={value.source_watermark}
                  onChange={(e) =>
                    onChange({ ...value, source_watermark: e.target.checked })
                  }
                  className="h-4 w-4 rounded border-zinc-300 text-zinc-950 focus:ring-zinc-950"
                />
                <span>{t("watermarkToggle")}</span>
              </label>
            </div>

            <div>
              <label className="flex items-center gap-1.5 text-xs font-medium text-zinc-700 dark:text-zinc-300">
                <Webhook className="h-3.5 w-3.5" />
                <span>{t("webhookLabel")}</span>
              </label>
              <input
                type="url"
                value={value.webhook_url}
                onChange={(e) =>
                  onChange({ ...value, webhook_url: e.target.value })
                }
                placeholder={t("webhookPlaceholder")}
                className="mt-1 h-9 w-full rounded-lg border border-zinc-300 bg-white px-3 text-xs text-zinc-950 placeholder:text-zinc-400 dark:border-zinc-700 dark:bg-zinc-950 dark:text-white"
              />
              <p className="mt-1 text-[11px] text-zinc-500 dark:text-zinc-400">
                {t("webhookHint")}
              </p>
            </div>

            {!onToggleAdvanced ? (
              <div className="border-t border-zinc-200 pt-3 dark:border-zinc-800">
                <label className="flex items-center gap-1.5 text-xs font-medium text-zinc-700 dark:text-zinc-300">
                  <Clock className="h-3.5 w-3.5" />
                  <span>{t("channelCheckOverrideLabel")}</span>
                </label>
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <select
                    value={value.check_mode}
                    onChange={(e) =>
                      onChange({
                        ...value,
                        check_mode: e.target.value as WorkflowCheckMode,
                      })
                    }
                    className="h-8 rounded-lg border border-zinc-300 bg-white px-2.5 text-xs text-zinc-950 dark:border-zinc-700 dark:bg-zinc-950 dark:text-white"
                  >
                    <option value="scheduled_times">
                      {t("checkModeScheduledTitle")}
                    </option>
                    <option value="continuous">
                      {t("checkModeContinuousTitle")}
                    </option>
                  </select>
                  {value.check_mode === "scheduled_times" ? (
                    <input
                      type="text"
                      value={value.check_times.join(", ")}
                      onChange={(e) => {
                        const parsed = e.target.value
                          .split(",")
                          .map((part) => normalizeClockTimeInput(part))
                          .filter((x): x is string => Boolean(x));
                        if (parsed.length > 0) {
                          onChange({ ...value, check_times: parsed });
                        }
                      }}
                      placeholder="21:00"
                      className="h-8 w-36 rounded-lg border border-zinc-300 bg-white px-2.5 text-xs text-zinc-950 dark:border-zinc-700 dark:bg-zinc-950 dark:text-white"
                    />
                  ) : null}
                </div>
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
    );
  }

  const timezoneOptions = Array.from(
    new Set([globalTimezone, ...COMMON_TIMEZONES]),
  );
  const nextScheduledIso =
    workflows.find(
      (wf) =>
        wf.enabled &&
        wf.check_mode === "scheduled_times" &&
        wf.next_scheduled_check_at,
    )?.next_scheduled_check_at ?? null;

  const canSubmit =
    !adding &&
    (Boolean(preview?.channel_id) || isChannelQueryReady(channelInput));

  if (isPending || !session?.user) {
    return (
      <div className="mx-auto max-w-4xl px-4 py-10 sm:px-6">
        <div className="h-7 w-40 animate-pulse rounded bg-zinc-200 dark:bg-zinc-800" />
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-4xl px-4 py-8 sm:px-6 sm:py-10">
      <header className="mb-6">
        <div className="mb-2 inline-flex items-center gap-1.5 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-3 py-1 text-xs font-medium text-emerald-700 dark:text-emerald-300">
          <ShieldCheck className="h-3.5 w-3.5" />
          <span>{t("zeroGoogleBadge")}</span>
        </div>
        <h1 className="text-2xl font-semibold tracking-tight text-zinc-950 dark:text-white">
          {t("title")}
        </h1>
        <p className="mt-1 text-sm leading-relaxed text-zinc-600 dark:text-zinc-400">
          {t("subtitle")}
        </p>

        <div className="mt-4 inline-flex flex-wrap gap-1.5 rounded-xl border border-zinc-200 bg-zinc-100/80 p-1 dark:border-zinc-800 dark:bg-zinc-900">
          <button
            type="button"
            onClick={() => setActiveTab("loop")}
            className={`inline-flex items-center gap-2 rounded-lg px-3.5 py-2 text-xs font-semibold transition ${
              activeTab === "loop"
                ? "bg-white text-zinc-950 shadow-xs dark:bg-zinc-800 dark:text-white"
                : "text-zinc-600 hover:text-zinc-950 dark:text-zinc-400 dark:hover:text-white"
            }`}
          >
            <ListOrdered className="h-3.5 w-3.5" />
            <span>{t("tabWorkLoop")}</span>
            {activeLoopsCount > 0 ? (
              <span className="rounded-full bg-emerald-600 px-1.5 py-0.5 text-[10px] font-bold text-white">
                {activeLoopsCount}
              </span>
            ) : null}
          </button>
          <button
            type="button"
            onClick={() => setActiveTab("channels")}
            className={`inline-flex items-center gap-2 rounded-lg px-3.5 py-2 text-xs font-semibold transition ${
              activeTab === "channels"
                ? "bg-white text-zinc-950 shadow-xs dark:bg-zinc-800 dark:text-white"
                : "text-zinc-600 hover:text-zinc-950 dark:text-zinc-400 dark:hover:text-white"
            }`}
          >
            <Youtube className="h-3.5 w-3.5" />
            <span>{t("tabChannels")}</span>
            {workflows.length > 0 ? (
              <span className="rounded-full bg-zinc-200 px-1.5 py-0.5 text-[10px] font-bold text-zinc-700 dark:bg-zinc-700 dark:text-zinc-200">
                {workflows.length}
              </span>
            ) : null}
          </button>
        </div>
      </header>

      <div className={activeTab === "loop" ? "block" : "hidden"}>
        <WorkLoopPanel
          connections={connections}
          initialUrls={initialLoopUrls}
          onActiveCountChange={setActiveLoopsCount}
        />
      </div>

      <div className={activeTab === "channels" ? "block" : "hidden"}>
      {/* Global Daily Clock-Time Check Schedule & Sequential Queue Card */}
      <section className="mb-6 rounded-2xl border border-zinc-200 bg-white p-5 shadow-sm dark:border-zinc-800 dark:bg-zinc-900">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div>
            <div className="flex items-center gap-2">
              <Clock className="h-4 w-4 text-emerald-600 dark:text-emerald-400" />
              <h2 className="text-sm font-semibold text-zinc-950 dark:text-white">
                {t("globalScheduleTitle")}
              </h2>
            </div>
            <p className="mt-1 text-xs leading-relaxed text-zinc-600 dark:text-zinc-400">
              {t("globalScheduleDesc")}
            </p>
          </div>

          {workflows.length > 0 ? (
            <button
              type="button"
              disabled={checkingAll}
              onClick={() => void handleCheckAllNow()}
              className="inline-flex h-9 shrink-0 items-center justify-center gap-1.5 rounded-xl border border-zinc-300 bg-zinc-50 px-3.5 text-xs font-semibold text-zinc-900 transition hover:bg-zinc-100 disabled:opacity-50 dark:border-zinc-700 dark:bg-zinc-800 dark:text-white dark:hover:bg-zinc-700"
            >
              {checkingAll ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <ListOrdered className="h-3.5 w-3.5" />
              )}
              <span>
                {checkingAll ? t("checkingAllNow") : t("checkAllNow")}
              </span>
            </button>
          ) : null}
        </div>

        <div className="mt-4 grid gap-2.5 sm:grid-cols-2">
          {(
            [
              {
                id: "scheduled_times" as const,
                icon: Clock,
                title: t("checkModeScheduledTitle"),
                desc: t("checkModeScheduledDesc"),
              },
              {
                id: "continuous" as const,
                icon: RefreshCw,
                title: t("checkModeContinuousTitle"),
                desc: t("checkModeContinuousDesc"),
              },
            ] as const
          ).map((opt) => {
            const Icon = opt.icon;
            const active = globalCheckMode === opt.id;
            return (
              <button
                key={opt.id}
                type="button"
                onClick={() => setGlobalCheckMode(opt.id)}
                className={`flex flex-col items-start rounded-xl border p-3 text-left transition ${
                  active
                    ? "border-zinc-950 bg-zinc-950/5 ring-1 ring-zinc-950 dark:border-white dark:bg-white/10 dark:ring-white"
                    : "border-zinc-200 bg-white hover:border-zinc-300 dark:border-zinc-800 dark:bg-zinc-950 dark:hover:border-zinc-700"
                }`}
              >
                <div className="flex items-center gap-2 text-xs font-semibold text-zinc-950 dark:text-white">
                  <Icon className="h-3.5 w-3.5 shrink-0" />
                  <span>{opt.title}</span>
                </div>
                <p className="mt-1 text-[11px] leading-relaxed text-zinc-500 dark:text-zinc-400">
                  {opt.desc}
                </p>
              </button>
            );
          })}
        </div>

        {globalCheckMode === "scheduled_times" ? (
          <div className="mt-4 space-y-3 rounded-xl border border-zinc-200 bg-zinc-50/80 p-3.5 dark:border-zinc-800 dark:bg-zinc-950/60">
            <div className="grid gap-3 sm:grid-cols-3">
              <div className="sm:col-span-2">
                <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                  {t("checkTimesLabel")}
                </label>
                <div className="mt-1.5 flex flex-wrap items-center gap-2">
                  {globalCheckTimes.map((hhmm) => (
                    <span
                      key={hhmm}
                      className="inline-flex items-center gap-1.5 rounded-full bg-zinc-950 px-3 py-1 text-xs font-semibold text-white dark:bg-white dark:text-zinc-950"
                    >
                      <Clock className="h-3 w-3" />
                      <span>{hhmm}</span>
                      {globalCheckTimes.length > 1 ? (
                        <button
                          type="button"
                          onClick={() => removeGlobalTime(hhmm)}
                          className="ml-0.5 opacity-75 hover:opacity-100"
                          aria-label={`Remove ${hhmm}`}
                        >
                          ×
                        </button>
                      ) : null}
                    </span>
                  ))}

                  <div className="inline-flex items-center gap-1.5">
                    <input
                      type="time"
                      value={customTimeInput}
                      onChange={(e) => setCustomTimeInput(e.target.value)}
                      className="h-8 rounded-lg border border-zinc-300 bg-white px-2 text-xs text-zinc-950 dark:border-zinc-700 dark:bg-zinc-900 dark:text-white"
                    />
                    <button
                      type="button"
                      onClick={() => addGlobalTime(customTimeInput)}
                      className="h-8 rounded-lg border border-zinc-300 bg-white px-2.5 text-xs font-semibold text-zinc-800 hover:bg-zinc-100 dark:border-zinc-700 dark:bg-zinc-800 dark:text-zinc-100 dark:hover:bg-zinc-700"
                    >
                      {t("addTimeButton")}
                    </button>
                  </div>
                </div>

                <div className="mt-2 flex flex-wrap items-center gap-1.5">
                  <span className="text-[11px] text-zinc-500 dark:text-zinc-400">
                    {t("quickTimesLabel")}
                  </span>
                  {QUICK_CLOCK_TIMES.map((preset) => {
                    const active = globalCheckTimes.includes(preset);
                    return (
                      <button
                        key={preset}
                        type="button"
                        onClick={() => {
                          if (active && globalCheckTimes.length > 1) {
                            removeGlobalTime(preset);
                          } else if (!active) {
                            addGlobalTime(preset);
                          }
                        }}
                        className={`rounded-md border px-2 py-0.5 text-[11px] font-medium transition ${
                          active
                            ? "border-emerald-600 bg-emerald-600 text-white"
                            : "border-zinc-200 bg-white text-zinc-600 hover:border-zinc-300 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-300"
                        }`}
                      >
                        {preset}
                      </button>
                    );
                  })}
                </div>
              </div>

              <div>
                <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                  {t("timezoneLabel")}
                </label>
                <select
                  value={globalTimezone}
                  onChange={(e) => setGlobalTimezone(e.target.value)}
                  className="mt-1.5 h-9 w-full rounded-lg border border-zinc-300 bg-white px-2.5 text-xs text-zinc-950 dark:border-zinc-700 dark:bg-zinc-900 dark:text-white"
                >
                  {timezoneOptions.map((tz) => (
                    <option key={tz} value={tz}>
                      {tz}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {nextScheduledIso ? (
              <p className="text-xs font-medium text-emerald-700 dark:text-emerald-400">
                {t("nextBatchRun", { when: formatWhen(nextScheduledIso) })}
              </p>
            ) : null}
          </div>
        ) : null}

        <div className="mt-3.5 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <p className="flex items-center gap-1.5 text-[11px] text-zinc-500 dark:text-zinc-400">
            <ListOrdered className="h-3.5 w-3.5 shrink-0 text-emerald-600 dark:text-emerald-400" />
            <span>{t("sequentialHint")}</span>
          </p>
          <button
            type="button"
            disabled={savingGlobalSchedule}
            onClick={() => void handleSaveGlobalSchedule()}
            className="inline-flex h-9 shrink-0 items-center justify-center gap-1.5 rounded-xl bg-zinc-950 px-4 text-xs font-semibold text-white transition hover:bg-zinc-800 disabled:opacity-50 dark:bg-white dark:text-zinc-950 dark:hover:bg-zinc-200"
          >
            {savingGlobalSchedule ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : null}
            <span>
              {savingGlobalSchedule
                ? t("applyingScheduleAll")
                : t("applyScheduleAll")}
            </span>
          </button>
        </div>
      </section>

      {/* Add Workflow + Live Channel Finder Card */}
      <form
        onSubmit={addWorkflow}
        className="mb-8 space-y-5 rounded-2xl border border-zinc-200 bg-white p-5 shadow-sm dark:border-zinc-800 dark:bg-zinc-900"
      >
        <div>
          <label
            htmlFor="workflow-channel-url"
            className="block text-sm font-medium text-zinc-900 dark:text-zinc-100"
          >
            {t("channelLabel")}
          </label>
          <div className="mt-2 flex flex-col gap-2.5 sm:flex-row">
            <div className="relative min-w-0 flex-1">
              <Search className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-zinc-400" />
              <input
                id="workflow-channel-url"
                type="text"
                value={channelInput}
                onChange={(event) => setChannelInput(event.target.value)}
                placeholder={t("channelPlaceholder")}
                autoComplete="off"
                spellCheck={false}
                className="h-11 w-full rounded-xl border border-zinc-300 bg-white pl-10 pr-3.5 text-sm text-zinc-950 placeholder:text-zinc-400 focus:border-zinc-950 focus:outline-none dark:border-zinc-700 dark:bg-zinc-950 dark:text-white dark:focus:border-white"
              />
            </div>
            <button
              type="button"
              disabled={!isChannelQueryReady(channelInput) || previewLoading}
              onClick={() => void fetchPreview(channelInput)}
              className="inline-flex h-11 shrink-0 items-center justify-center gap-2 rounded-xl border border-zinc-300 bg-zinc-50 px-4 text-sm font-medium text-zinc-900 transition hover:bg-zinc-100 disabled:opacity-50 dark:border-zinc-700 dark:bg-zinc-800 dark:text-white dark:hover:bg-zinc-700"
            >
              {previewLoading ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Youtube className="h-4 w-4 text-red-600" />
              )}
              <span>{t("previewButton")}</span>
            </button>
          </div>
          <p className="mt-1.5 text-xs text-zinc-500 dark:text-zinc-400">
            {t("channelHint")}
          </p>
        </div>

        {/* Loading state for live preview */}
        {previewLoading && !preview ? (
          <div className="flex items-center gap-2.5 rounded-xl border border-zinc-200 bg-zinc-50 px-4 py-3 text-xs text-zinc-600 dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-400">
            <Loader2 className="h-4 w-4 animate-spin text-zinc-500" />
            <span>{t("previewLoading")}</span>
          </div>
        ) : null}

        {previewError && !previewLoading ? (
          <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-2.5 text-xs text-amber-900 dark:border-amber-900/50 dark:bg-amber-950/30 dark:text-amber-200">
            {previewError}
          </div>
        ) : null}

        {/* Alternate search candidate chips */}
        {candidates.length > 1 ? (
          <div>
            <p className="mb-1.5 text-xs font-medium text-zinc-500 dark:text-zinc-400">
              {t("otherMatches")}
            </p>
            <div className="flex flex-wrap gap-2">
              {candidates.map((cand) => {
                const selected = preview?.channel_id === cand.channel_id;
                return (
                  <button
                    key={cand.channel_id}
                    type="button"
                    onClick={() => selectCandidate(cand)}
                    className={`inline-flex items-center gap-2 rounded-full border px-2.5 py-1 text-xs transition ${
                      selected
                        ? "border-zinc-950 bg-zinc-950 text-white dark:border-white dark:bg-white dark:text-zinc-950"
                        : "border-zinc-200 bg-zinc-50 text-zinc-800 hover:border-zinc-300 dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-200"
                    }`}
                  >
                    <ChannelAvatar
                      url={cand.avatar_url}
                      title={cand.channel_title}
                      size="sm"
                    />
                    <span className="max-w-[160px] truncate font-medium">
                      {cand.channel_title}
                    </span>
                    {cand.channel_handle ? (
                      <span className="opacity-70">{cand.channel_handle}</span>
                    ) : null}
                  </button>
                );
              })}
            </div>
          </div>
        ) : null}

        {/* Rich Live Channel Preview Card */}
        {preview ? (
          <div className="rounded-xl border border-zinc-200 bg-zinc-50/70 p-4 dark:border-zinc-800 dark:bg-zinc-950/70">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <div className="flex min-w-0 items-center gap-3.5">
                <ChannelAvatar
                  url={preview.avatar_url}
                  title={preview.channel_title}
                  size="lg"
                />
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="truncate text-base font-semibold text-zinc-950 dark:text-white">
                      {preview.channel_title}
                    </h3>
                    {preview.channel_handle ? (
                      <span className="rounded-md bg-zinc-200/80 px-2 py-0.5 text-xs font-medium text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300">
                        {preview.channel_handle}
                      </span>
                    ) : null}
                    {preview.subscriber_text ? (
                      <span className="text-xs font-medium text-zinc-500 dark:text-zinc-400">
                        · {preview.subscriber_text}
                      </span>
                    ) : null}
                  </div>
                  {preview.description ? (
                    <p className="mt-1 line-clamp-2 text-xs text-zinc-600 dark:text-zinc-400">
                      {preview.description}
                    </p>
                  ) : null}
                </div>
              </div>
              <a
                href={preview.channel_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex shrink-0 items-center gap-1 text-xs font-medium text-zinc-600 hover:text-zinc-950 dark:text-zinc-400 dark:hover:text-white"
              >
                <span>YouTube</span>
                <ExternalLink className="h-3.5 w-3.5" />
              </a>
            </div>

            {/* Recent uploads preview grid */}
            <div className="mt-4">
              <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-zinc-500 dark:text-zinc-400">
                {t("recentUploads")}
              </p>
              {preview.recent_videos.length === 0 ? (
                <p className="text-xs text-zinc-500">{t("noUploadsYet")}</p>
              ) : (
                <div className="grid gap-2.5 sm:grid-cols-3">
                  {preview.recent_videos.slice(0, 3).map((vid) => {
                    const compactViews = formatCompactViews(vid.views);
                    return (
                      <a
                        key={vid.video_id}
                        href={vid.watch_url}
                        target="_blank"
                        rel="noreferrer"
                        className="group overflow-hidden rounded-lg border border-zinc-200 bg-white transition hover:border-zinc-300 dark:border-zinc-800 dark:bg-zinc-900 dark:hover:border-zinc-700"
                      >
                        <div className="aspect-video w-full overflow-hidden bg-zinc-200 dark:bg-zinc-800">
                          {/* eslint-disable-next-line @next/next/no-img-element */}
                          <img
                            src={vid.thumbnail_url}
                            alt={vid.title}
                            referrerPolicy="no-referrer"
                            className="h-full w-full object-cover transition group-hover:scale-[1.03]"
                          />
                        </div>
                        <div className="p-2">
                          <p className="line-clamp-2 text-xs font-medium text-zinc-900 dark:text-zinc-100">
                            {vid.title}
                          </p>
                          <p className="mt-1 text-[11px] text-zinc-500 dark:text-zinc-400">
                            {formatDateOnly(vid.published_at)}
                            {compactViews
                              ? ` · ${t("viewsCount", { views: compactViews })}`
                              : ""}
                          </p>
                        </div>
                      </a>
                    );
                  })}
                </div>
              )}
            </div>

            {preview.recent_videos.length > 0 ? (
              <label className="mt-3.5 flex cursor-pointer items-start gap-2.5 rounded-lg border border-zinc-200 bg-white p-2.5 dark:border-zinc-800 dark:bg-zinc-900">
                <input
                  type="checkbox"
                  checked={clipLatestNow}
                  onChange={(e) => setClipLatestNow(e.target.checked)}
                  className="mt-0.5 h-4 w-4 rounded border-zinc-300 text-zinc-950 focus:ring-zinc-950"
                />
                <div>
                  <span className="block text-xs font-semibold text-zinc-900 dark:text-white">
                    {t("clipLatestNow")}
                  </span>
                  <span className="block text-[11px] text-zinc-500 dark:text-zinc-400">
                    {t("clipLatestNowHint")}
                  </span>
                </div>
              </label>
            ) : null}
          </div>
        ) : null}

        {/* Configurable Publishing, Scheduling, Style & Webhook Options */}
        {renderOptionsEditor(draft, setDraft, showAdvancedNew, () =>
          setShowAdvancedNew((prev) => !prev),
        )}

        <div className="flex justify-end pt-1">
          <button
            type="submit"
            disabled={!canSubmit}
            className="inline-flex h-11 w-full items-center justify-center gap-2 rounded-xl bg-zinc-950 px-6 text-sm font-semibold text-white transition hover:bg-zinc-800 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-white dark:text-zinc-950 dark:hover:bg-zinc-200 sm:w-auto"
          >
            {adding ? <Loader2 className="h-4 w-4 animate-spin" /> : null}
            <span>{adding ? t("adding") : t("add")}</span>
          </button>
        </div>
      </form>

      {notice ? (
        <div className="mb-6 flex items-center gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-900 dark:border-emerald-900/50 dark:bg-emerald-950/30 dark:text-emerald-200">
          <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
          <span>{notice}</span>
        </div>
      ) : null}

      {error ? (
        <div
          role="alert"
          className="mb-6 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800 dark:border-red-900/60 dark:bg-red-950/40 dark:text-red-200"
        >
          {error}
        </div>
      ) : null}

      {/* Watched Channels List */}
      <section aria-labelledby="workflows-list-heading">
        <h2
          id="workflows-list-heading"
          className="mb-3 text-xs font-semibold uppercase tracking-wider text-zinc-500 dark:text-zinc-400"
        >
          {t("listHeading")} ({workflows.length})
        </h2>

        {loading ? (
          <div className="space-y-3">
            {[0, 1].map((key) => (
              <div
                key={key}
                className="h-24 animate-pulse rounded-2xl border border-zinc-200 bg-white dark:border-zinc-800 dark:bg-zinc-900"
              />
            ))}
          </div>
        ) : workflows.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-zinc-300 px-6 py-12 text-center dark:border-zinc-800">
            <Youtube className="mx-auto h-8 w-8 text-zinc-400" />
            <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">
              {t("empty")}
            </p>
          </div>
        ) : (
          <ul className="space-y-3.5">
            {workflows.map((workflow) => {
              const busy = busyId === workflow.id;
              const checking = checkingId === workflow.id;
              const isEditing = editingId === workflow.id;
              const title = workflowTitle(workflow);
              const recentVideos =
                expandedVideosByWorkflow[workflow.id] ?? [];

              return (
                <li
                  key={workflow.id}
                  className="rounded-2xl border border-zinc-200 bg-white p-4 shadow-sm dark:border-zinc-800 dark:bg-zinc-900 sm:p-5"
                >
                  <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
                    <div className="flex min-w-0 items-start gap-3.5">
                      <ChannelAvatar
                        url={workflow.channel_avatar_url}
                        title={title}
                        size="md"
                      />
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <a
                            href={`https://www.youtube.com/channel/${workflow.channel_id}`}
                            target="_blank"
                            rel="noreferrer"
                            className="truncate text-base font-semibold text-zinc-950 hover:underline dark:text-white"
                          >
                            {title}
                          </a>
                          {workflow.channel_handle ? (
                            <span className="text-xs text-zinc-500 dark:text-zinc-400">
                              {workflow.channel_handle}
                            </span>
                          ) : null}
                          {workflow.subscriber_text ? (
                            <span className="text-xs text-zinc-400 dark:text-zinc-500">
                              · {workflow.subscriber_text}
                            </span>
                          ) : null}
                        </div>

                        {/* Status & Schedule Badges */}
                        <div className="mt-2 flex flex-wrap items-center gap-1.5">
                          <span
                            className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                              workflow.check_mode === "scheduled_times"
                                ? "bg-emerald-500/10 text-emerald-700 dark:bg-emerald-500/20 dark:text-emerald-300"
                                : "bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300"
                            }`}
                          >
                            <Clock className="h-3 w-3" />
                            <span>
                              {workflow.check_mode === "scheduled_times"
                                ? t("badgeCheckScheduled", {
                                    times: (
                                      workflow.check_times?.length
                                        ? workflow.check_times
                                        : ["21:00"]
                                    ).join(", "),
                                  })
                                : t("badgeCheckContinuous")}
                            </span>
                          </span>

                          <span
                            className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                              workflow.publish_mode === "scheduled"
                                ? "bg-blue-500/10 text-blue-700 dark:bg-blue-500/20 dark:text-blue-300"
                                : workflow.publish_mode === "immediate"
                                  ? "bg-amber-500/10 text-amber-700 dark:bg-amber-500/20 dark:text-amber-300"
                                  : "bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300"
                            }`}
                          >
                            {workflow.publish_mode === "scheduled"
                              ? workflow.publish_times &&
                                workflow.publish_times.length > 0
                                ? t("badgeScheduledTimes", {
                                    times: workflow.publish_times.join(" · "),
                                  })
                                : t("badgeScheduled", {
                                    interval: formatScheduleMinutes(
                                      workflow.schedule_interval_minutes,
                                    ),
                                  })
                              : workflow.publish_mode === "immediate"
                                ? t("badgeImmediate")
                                : t("badgeDraftOnly")}
                          </span>

                          <span className="inline-flex items-center rounded-full bg-zinc-100 px-2.5 py-0.5 text-[11px] font-medium text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">
                            {workflow.caption_template}
                          </span>

                          {workflow.webhook_url ? (
                            <span className="inline-flex items-center gap-1 rounded-full bg-purple-500/10 px-2.5 py-0.5 text-[11px] font-medium text-purple-700 dark:bg-purple-500/20 dark:text-purple-300">
                              <Webhook className="h-3 w-3" />
                              {t("badgeWebhook")}
                            </span>
                          ) : null}
                        </div>

                        <p className="mt-2 text-xs text-zinc-500 dark:text-zinc-400">
                          {t("clipped", { count: workflow.videos_clipped })} ·{" "}
                          {t("lastChecked", {
                            when: formatWhen(workflow.last_checked_at),
                          })}
                        </p>

                        {workflow.last_error ? (
                          <p className="mt-1.5 text-xs text-amber-700 dark:text-amber-400">
                            {t("errorLabel")}: {workflow.last_error}
                          </p>
                        ) : null}
                      </div>
                    </div>

                    {/* Action Buttons */}
                    <div className="flex shrink-0 flex-wrap items-center gap-2">
                      <button
                        type="button"
                        disabled={checking || busy}
                        onClick={() => void handleCheckNow(workflow)}
                        className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-zinc-200 px-2.5 text-xs font-medium text-zinc-700 transition hover:bg-zinc-50 disabled:opacity-50 dark:border-zinc-700 dark:text-zinc-200 dark:hover:bg-zinc-800"
                      >
                        <RefreshCw
                          className={`h-3.5 w-3.5 ${checking ? "animate-spin" : ""}`}
                        />
                        <span>
                          {checking ? t("checkingNow") : t("checkNow")}
                        </span>
                      </button>

                      <button
                        type="button"
                        onClick={() => openEditDrawer(workflow)}
                        className={`inline-flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition ${
                          isEditing
                            ? "border-zinc-950 bg-zinc-950 text-white dark:border-white dark:bg-white dark:text-zinc-950"
                            : "border-zinc-200 text-zinc-700 hover:bg-zinc-50 dark:border-zinc-700 dark:text-zinc-200 dark:hover:bg-zinc-800"
                        }`}
                      >
                        <SlidersHorizontal className="h-3.5 w-3.5" />
                        <span>{t("settingsButton")}</span>
                      </button>

                      <button
                        type="button"
                        role="switch"
                        aria-checked={workflow.enabled}
                        aria-label={`${t("enabledLabel")}: ${title}`}
                        disabled={busy}
                        onClick={() => void toggleWorkflow(workflow)}
                        className={`h-8 rounded-full px-3 text-xs font-semibold transition disabled:opacity-50 ${
                          workflow.enabled
                            ? "bg-emerald-600 text-white hover:bg-emerald-500"
                            : "bg-zinc-200 text-zinc-700 hover:bg-zinc-300 dark:bg-zinc-800 dark:text-zinc-300"
                        }`}
                      >
                        {workflow.enabled ? t("on") : t("off")}
                      </button>

                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void removeWorkflow(workflow)}
                        title={t("delete")}
                        aria-label={t("delete")}
                        className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-zinc-400 transition hover:bg-red-50 hover:text-red-600 disabled:opacity-50 dark:hover:bg-red-950/30 dark:hover:text-red-400"
                      >
                        <Trash2 className="h-4 w-4" />
                      </button>
                    </div>
                  </div>

                  {/* Inline Settings Editor Drawer */}
                  {isEditing ? (
                    <div className="mt-4 border-t border-zinc-200 pt-4 dark:border-zinc-800">
                      {renderOptionsEditor(
                        editDraft,
                        setEditDraft,
                        true,
                        undefined,
                      )}
                      <div className="mt-4 flex justify-end gap-2">
                        <button
                          type="button"
                          onClick={() => setEditingId(null)}
                          className="h-9 rounded-lg border border-zinc-300 px-3.5 text-xs font-medium text-zinc-700 dark:border-zinc-700 dark:text-zinc-300"
                        >
                          ✕
                        </button>
                        <button
                          type="button"
                          disabled={savingEditId === workflow.id}
                          onClick={() =>
                            void saveWorkflowSettings(workflow.id)
                          }
                          className="inline-flex h-9 items-center gap-1.5 rounded-lg bg-zinc-950 px-4 text-xs font-semibold text-white hover:bg-zinc-800 disabled:opacity-50 dark:bg-white dark:text-zinc-950"
                        >
                          {savingEditId === workflow.id ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : null}
                          <span>
                            {savingEditId === workflow.id
                              ? t("savingSettings")
                              : t("saveSettings")}
                          </span>
                        </button>
                      </div>
                    </div>
                  ) : null}

                  {/* Expanded Recent Uploads with 1-Click Manual Clip */}
                  {recentVideos.length > 0 ? (
                    <div className="mt-4 border-t border-zinc-200 pt-3.5 dark:border-zinc-800">
                      <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-zinc-500 dark:text-zinc-400">
                        {t("recentUploads")}
                      </p>
                      <div className="grid gap-2.5 sm:grid-cols-3">
                        {recentVideos.slice(0, 3).map((vid) => {
                          const clipKey = `${workflow.id}:${vid.video_id}`;
                          const isClipping = clippingVideoKey === clipKey;
                          return (
                            <div
                              key={vid.video_id}
                              className="flex flex-col justify-between overflow-hidden rounded-lg border border-zinc-200 bg-zinc-50 dark:border-zinc-800 dark:bg-zinc-950"
                            >
                              <div>
                                <div className="aspect-video w-full overflow-hidden bg-zinc-200 dark:bg-zinc-800">
                                  {/* eslint-disable-next-line @next/next/no-img-element */}
                                  <img
                                    src={vid.thumbnail_url}
                                    alt={vid.title}
                                    referrerPolicy="no-referrer"
                                    className="h-full w-full object-cover"
                                  />
                                </div>
                                <div className="p-2">
                                  <a
                                    href={vid.watch_url}
                                    target="_blank"
                                    rel="noreferrer"
                                    className="line-clamp-2 text-xs font-medium text-zinc-900 hover:underline dark:text-zinc-100"
                                  >
                                    {vid.title}
                                  </a>
                                  <p className="mt-0.5 text-[11px] text-zinc-500">
                                    {formatDateOnly(vid.published_at)}
                                  </p>
                                </div>
                              </div>
                              <div className="px-2 pb-2">
                                <button
                                  type="button"
                                  disabled={isClipping}
                                  onClick={() =>
                                    void handleClipSpecificVideo(
                                      workflow.id,
                                      vid.video_id,
                                    )
                                  }
                                  className="inline-flex h-7 w-full items-center justify-center gap-1 rounded-md bg-zinc-950 px-2.5 text-[11px] font-semibold text-white hover:bg-zinc-800 disabled:opacity-50 dark:bg-white dark:text-zinc-950 dark:hover:bg-zinc-200"
                                >
                                  {isClipping ? (
                                    <Loader2 className="h-3 w-3 animate-spin" />
                                  ) : (
                                    <Play className="h-3 w-3" />
                                  )}
                                  <span>
                                    {isClipping
                                      ? t("clippingVideo")
                                      : t("clipThisVideo")}
                                  </span>
                                </button>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  ) : null}
                </li>
              );
            })}
          </ul>
        )}
      </section>
      </div>
    </div>
  );
}
