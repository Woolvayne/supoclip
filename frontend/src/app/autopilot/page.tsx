"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  ExternalLink,
  Languages,
  Loader2,
  Play,
  Plus,
  RadioTower,
  RefreshCw,
  Trash2,
  Youtube,
} from "lucide-react";
import { useLocale, useTranslations } from "next-intl";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import {
  type AutopilotPick,
  type AutopilotPreviewVideo,
  type AutopilotSource,
  type AutopilotStatus,
  cadenceLabel,
  formatDuration,
  formatSlotDateTime,
  formatSlotTime,
  formatViews,
  poolHealth,
  safeUrl,
} from "@/lib/autopilot";
import { connectionLabel, type SocialConnection } from "@/lib/social";
import { cn } from "@/lib/utils";

const CLIP_LENGTHS = ["auto", "short", "medium", "long"] as const;
const SELECT_CLASS =
  "h-9 rounded-lg border border-border bg-background px-2.5 text-sm text-foreground";

async function readError(response: Response, fallback: string): Promise<string> {
  try {
    const data = (await response.json()) as { detail?: string; error?: string };
    return data.detail || data.error || fallback;
  } catch {
    return fallback;
  }
}

function StatusBadge({ status }: { status: AutopilotPick["status"] }) {
  const t = useTranslations("autopilot");
  const map: Record<AutopilotPick["status"], { label: string; className: string }> = {
    queued: { label: t("statusQueued"), className: "bg-blue-500/10 text-blue-600 dark:text-blue-400" },
    ready: { label: t("statusReady"), className: "bg-amber-500/10 text-amber-600 dark:text-amber-400" },
    published: { label: t("statusPublished"), className: "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400" },
    failed: { label: t("statusFailed"), className: "bg-red-500/10 text-red-600 dark:text-red-400" },
    skipped: { label: t("statusSkipped"), className: "bg-muted text-muted-foreground" },
  };
  const entry = map[status] ?? map.skipped;
  return (
    <span className={cn("inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium", entry.className)}>
      {entry.label}
    </span>
  );
}

export default function AutopilotPage() {
  const t = useTranslations("autopilot");
  const locale = useLocale();
  const [status, setStatus] = useState<AutopilotStatus | null>(null);
  const [connections, setConnections] = useState<SocialConnection[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [channelInput, setChannelInput] = useState("");
  const [languageChoice, setLanguageChoice] = useState("de");
  const [languagePicked, setLanguagePicked] = useState(false);
  const [preview, setPreview] = useState<AutopilotPreviewVideo[] | null>(null);
  const [previewLabel, setPreviewLabel] = useState<string>("");

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [statusResp, connResp] = await Promise.all([
        fetch("/api/autopilot", { cache: "no-store" }),
        fetch("/api/social/connections", { cache: "no-store" }).catch(() => null),
      ]);
      if (!statusResp.ok) {
        throw new Error(await readError(statusResp, t("errorGeneric")));
      }
      const data = (await statusResp.json()) as AutopilotStatus;
      setStatus(data);
      if (connResp?.ok) {
        const payload = (await connResp.json()) as { connections?: SocialConnection[] };
        setConnections((payload.connections ?? []).filter((entry) => entry.status === "active"));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t("errorGeneric"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void load();
  }, [load]);

  // Preselect the language the app is used in, so "preferred language" means
  // something without the user having to hunt for it in a list.
  useEffect(() => {
    if (languagePicked || !status) return;
    if (status.languages.some((entry) => entry.value === locale)) {
      setLanguageChoice(locale);
    }
  }, [languagePicked, locale, status]);

  const patch = useCallback(
    async (payload: Record<string, unknown>, successMessage?: string) => {
      setBusy("save");
      setError(null);
      setNotice(null);
      try {
        const response = await fetch("/api/autopilot", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        if (!response.ok) throw new Error(await readError(response, t("errorGeneric")));
        setStatus((await response.json()) as AutopilotStatus);
        setNotice(successMessage ?? t("saved"));
      } catch (err) {
        setError(err instanceof Error ? err.message : t("errorGeneric"));
      } finally {
        setBusy(null);
      }
    },
    [t],
  );

  const runAction = useCallback(
    async (action: "refill" | "publish-now") => {
      setBusy(action);
      setError(null);
      setNotice(null);
      try {
        const response = await fetch(`/api/autopilot/${action}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        });
        if (!response.ok) throw new Error(await readError(response, t("errorGeneric")));
        const payload = (await response.json()) as { status: AutopilotStatus; result: { reason?: string } };
        setStatus(payload.status);
        setNotice(t("saved"));
      } catch (err) {
        setError(err instanceof Error ? err.message : t("errorGeneric"));
      } finally {
        setBusy(null);
      }
    },
    [t],
  );

  const addSource = useCallback(
    async (source: AutopilotSource) => {
      if (!status) return;
      const exists = status.sources.some(
        (entry) => entry.type === source.type && entry.value.toLowerCase() === source.value.toLowerCase(),
      );
      if (exists) return;
      await patch({ sources: [...status.sources, source] });
    },
    [patch, status],
  );

  const removeSource = useCallback(
    async (source: AutopilotSource) => {
      if (!status) return;
      await patch({
        sources: status.sources.filter(
          (entry) => !(entry.type === source.type && entry.value === source.value),
        ),
      });
    },
    [patch, status],
  );

  const showPreview = useCallback(
    async (source: AutopilotSource) => {
      setBusy("preview");
      setError(null);
      setPreview(null);
      setPreviewLabel(source.label || source.value);
      try {
        const response = await fetch("/api/autopilot/preview", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(source),
        });
        if (!response.ok) throw new Error(await readError(response, t("errorGeneric")));
        const payload = (await response.json()) as { videos: AutopilotPreviewVideo[] };
        setPreview(payload.videos ?? []);
      } catch (err) {
        setError(err instanceof Error ? err.message : t("errorGeneric"));
      } finally {
        setBusy(null);
      }
    },
    [t],
  );

  const toggleAccount = useCallback(
    async (accountId: string) => {
      if (!status) return;
      const current = new Set(status.target_account_ids);
      if (current.has(accountId)) current.delete(accountId);
      else current.add(accountId);
      await patch({ target_account_ids: [...current] });
    },
    [patch, status],
  );

  const health = useMemo(() => (status ? poolHealth(status.pool) : "empty"), [status]);
  const nextSlotIso = status?.current_slot?.already_posted
    ? status?.current_slot?.next_slot_at
    : status?.current_slot?.slot_at;

  return (
    <main className="mx-auto w-full max-w-5xl px-4 py-8 sm:px-6 lg:py-12">
      <header className="mb-8 flex flex-wrap items-start justify-between gap-4">
        <div className="max-w-2xl">
          <div className="mb-2 flex items-center gap-2">
            <RadioTower className="h-6 w-6 text-primary" aria-hidden />
            <h1 className="font-display text-3xl font-bold tracking-tight">{t("title")}</h1>
          </div>
          <p className="text-sm text-muted-foreground">{t("subtitle")}</p>
        </div>
        <div className="flex items-center gap-3 rounded-full border px-4 py-2">
          <span className="text-sm font-medium">
            {status?.enabled ? t("switchOn") : t("switchOff")}
          </span>
          <Switch
            checked={Boolean(status?.enabled)}
            disabled={!status || busy === "save" || (status?.sources?.length ?? 0) === 0}
            onCheckedChange={(checked) => void patch({ enabled: checked })}
            aria-label={status?.enabled ? t("switchOn") : t("switchOff")}
          />
        </div>
      </header>

      {error ? (
        <div className="mb-6 flex items-start gap-2 rounded-lg border border-red-500/30 bg-red-500/5 p-3 text-sm text-red-600 dark:text-red-400">
          <AlertTriangle className="mt-0.5 h-4 w-4" aria-hidden />
          <span>{error}</span>
        </div>
      ) : null}
      {notice && !error ? (
        <div className="mb-6 flex items-center gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/5 p-3 text-sm text-emerald-600 dark:text-emerald-400">
          <CheckCircle2 className="h-4 w-4" aria-hidden />
          <span>{notice}</span>
        </div>
      ) : null}
      {status?.last_error ? (
        <div className="mb-6 flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/5 p-3 text-sm text-amber-700 dark:text-amber-400">
          <AlertTriangle className="mt-0.5 h-4 w-4" aria-hidden />
          <span>{status.last_error}</span>
        </div>
      ) : null}

      {loading && !status ? (
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
          {t("refreshButton")}
        </div>
      ) : null}

      {status ? (
        <div className="space-y-6">
          {/* Status strip */}
          <div className="grid gap-4 sm:grid-cols-3">
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="flex items-center gap-2 text-sm font-medium text-muted-foreground">
                  <Clock className="h-4 w-4" aria-hidden />
                  {t("nextUpload")}
                </CardTitle>
              </CardHeader>
              <CardContent>
                <p className="font-display text-2xl font-bold">
                  {formatSlotDateTime(nextSlotIso, status.timezone)}
                </p>
                <p className="mt-3 flex items-center gap-2 text-xs text-muted-foreground">
                  <span className="rounded bg-muted px-1.5 py-0.5 font-medium">
                    {cadenceLabel(status.posts_per_hour)}
                  </span>
                </p>
                <p className="mt-1 text-xs text-muted-foreground">
                  {t("nextUploadHint")} · {status.timezone}
                </p>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-sm font-medium text-muted-foreground">{t("bufferLabel")}</CardTitle>
              </CardHeader>
              <CardContent>
                <p
                  className={cn(
                    "font-display text-2xl font-bold",
                    health === "empty" && "text-red-600 dark:text-red-400",
                    health === "low" && "text-amber-600 dark:text-amber-400",
                    health === "ok" && "text-emerald-600 dark:text-emerald-400",
                  )}
                >
                  {status.pool.ready}
                </p>
                <p className="mt-3 text-xs text-muted-foreground">
                  {health === "empty" ? t("bufferEmpty") : health === "low" ? t("bufferLow") : t("bufferOk")}
                </p>
                {status.pool.queued > 0 ? (
                  <p className="mt-1 text-xs text-muted-foreground">{t("statusQueued")}: {status.pool.queued}</p>
                ) : null}
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-sm font-medium text-muted-foreground">{t("publishedLabel")}</CardTitle>
              </CardHeader>
              <CardContent>
                <p className="font-display text-2xl font-bold">{status.published_count}</p>
                <p className="mt-3 text-xs text-muted-foreground">
                  {status.last_published_at
                    ? formatSlotTime(status.last_published_at, status.timezone)
                    : t("recentEmpty")}
                </p>
              </CardContent>
            </Card>
          </div>

          {/* Sources */}
          <Card>
            <CardHeader>
              <CardTitle className="text-base">{t("sourcesTitle")}</CardTitle>
              <p className="text-sm text-muted-foreground">{t("sourcesHint")}</p>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="flex flex-wrap gap-2">
                {status.sources.length === 0 ? (
                  <p className="text-sm text-muted-foreground">{t("noSources")}</p>
                ) : (
                  status.sources.map((source, index) => (
                    <span
                      key={`${source.type}-${source.value}`}
                      className={cn(
                        "inline-flex items-center gap-2 rounded-full border px-3 py-1 text-sm",
                        status.next_source?.value === source.value &&
                          status.next_source?.type === source.type &&
                          "border-primary/50 bg-primary/5",
                      )}
                    >
                      <span className="text-xs text-muted-foreground">{index + 1}</span>
                      {source.type === "language" ? (
                        <Languages className="h-3.5 w-3.5" aria-hidden />
                      ) : (
                        <Youtube className="h-3.5 w-3.5" aria-hidden />
                      )}
                      <span className="font-medium">{source.label || source.value}</span>
                      <button
                        type="button"
                        className="ml-1 flex items-center text-muted-foreground hover:text-foreground"
                        aria-label={`${t("remove")}: ${source.label || source.value}`}
                        onClick={() => void showPreview(source)}
                      >
                        <Play className="h-3 w-3" aria-hidden />
                      </button>
                      <button
                        type="button"
                        className="flex items-center text-muted-foreground hover:text-red-600"
                        aria-label={`${t("remove")}: ${source.label || source.value}`}
                        onClick={() => void removeSource(source)}
                      >
                        <Trash2 className="h-3 w-3" aria-hidden />
                      </button>
                    </span>
                  ))
                )}
              </div>

              <div className="grid gap-3 sm:grid-cols-[1fr_auto]">
                <Input
                  value={channelInput}
                  placeholder={t("addChannelPlaceholder")}
                  onChange={(event) => setChannelInput(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" && channelInput.trim()) {
                      void addSource({ type: "channel", value: channelInput.trim(), label: channelInput.trim() });
                      setChannelInput("");
                    }
                  }}
                />
                <Button
                  type="button"
                  variant="outline"
                  disabled={!channelInput.trim() || busy === "save"}
                  onClick={() => {
                    const value = channelInput.trim();
                    void addSource({ type: "channel", value, label: value });
                    setChannelInput("");
                  }}
                >
                  <Plus className="h-4 w-4" aria-hidden />
                  {t("addChannel")}
                </Button>
              </div>

              <div className="grid gap-3 sm:grid-cols-[1fr_auto]">
                <select
                  className={cn(SELECT_CLASS, "w-full")}
                  value={languageChoice}
                  onChange={(event) => {
                    setLanguagePicked(true);
                    setLanguageChoice(event.target.value);
                  }}
                  aria-label={t("addLanguage")}
                >
                  {status.languages.map((language) => (
                    <option key={language.value} value={language.value}>
                      {language.label}
                    </option>
                  ))}
                </select>
                <Button
                  type="button"
                  variant="outline"
                  disabled={busy === "save"}
                  onClick={() => {
                    const label =
                      status.languages.find((entry) => entry.value === languageChoice)?.label ?? languageChoice;
                    void addSource({ type: "language", value: languageChoice, label });
                  }}
                >
                  <Languages className="h-4 w-4" aria-hidden />
                  {t("addLanguage")}
                </Button>
              </div>

              {busy === "preview" ? (
                <p className="flex items-center gap-2 text-sm text-muted-foreground">
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                  {t("previewButton")}
                </p>
              ) : null}

              {preview ? (
                <div className="rounded-lg border">
                  <p className="border-b px-3 py-2 text-sm font-medium">
                    {t("previewTitle")} · {previewLabel}
                  </p>
                  {preview.length === 0 ? (
                    <p className="px-3 py-3 text-sm text-muted-foreground">{t("noSources")}</p>
                  ) : (
                    <ul className="divide-y">
                      {preview.map((video) => (
                        <li key={video.video_id} className="flex items-center justify-between gap-3 px-3 py-2">
                          <div className="min-w-0">
                            <p className="truncate text-sm font-medium">{video.title}</p>
                            <p className="text-xs text-muted-foreground">
                              {video.channel ? `${video.channel} · ` : ""}
                              {formatViews(video.views, locale)} {t("viewsLabel")}
                              {video.duration_seconds ? ` · ${formatDuration(video.duration_seconds)}` : ""}
                            </p>
                          </div>
                          {safeUrl(video.watch_url) ? (
                            <Link
                              href={safeUrl(video.watch_url) as string}
                              target="_blank"
                              rel="noreferrer"
                              className="text-muted-foreground hover:text-foreground"
                              aria-label={video.title}
                            >
                              <ExternalLink className="h-4 w-4" aria-hidden />
                            </Link>
                          ) : null}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              ) : null}
            </CardContent>
          </Card>

          {/* Cadence + publishing */}
          <div className="grid gap-6 lg:grid-cols-2">
            <Card>
              <CardHeader>
                <CardTitle className="text-base">{t("cadenceTitle")}</CardTitle>
                <p className="text-sm text-muted-foreground">{t("cadenceHourly")}</p>
              </CardHeader>
              <CardContent className="space-y-4">
                <p className="text-xs text-muted-foreground">{t("cadenceHint")}</p>
                <label className="flex items-center justify-between gap-3 text-sm">
                  {t("postsPerHourLabel")}
                  <select
                    className={SELECT_CLASS}
                    value={String(status.posts_per_hour)}
                    onChange={(event) => void patch({ posts_per_hour: Number(event.target.value) })}
                  >
                    <option value="1">1</option>
                    <option value="2">2</option>
                    <option value="3">3</option>
                  </select>
                </label>
                <label className="flex items-center justify-between gap-3 text-sm">
                  {t("timezoneLabel")}
                  <span className="text-muted-foreground">{status.timezone}</span>
                </label>
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle className="text-base">{t("publishTitle")}</CardTitle>
                <p className="text-sm text-muted-foreground">{t("accountsHint")}</p>
              </CardHeader>
              <CardContent className="space-y-3">
                {connections.length === 0 ? (
                  <p className="text-sm text-muted-foreground">{t("noAccounts")}</p>
                ) : (
                  <div className="space-y-2">
                    <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
                      {t("targetsLabel")}
                    </p>
                    {connections.map((connection) => {
                      const selected =
                        status.target_account_ids.length === 0 ||
                        status.target_account_ids.includes(connection.id);
                      return (
                        <label key={connection.id} className="flex items-center justify-between gap-3 text-sm">
                          <span className="truncate">{connectionLabel(connection)}</span>
                          <Switch
                            checked={selected}
                            onCheckedChange={() => void toggleAccount(connection.id)}
                            aria-label={connectionLabel(connection)}
                          />
                        </label>
                      );
                    })}
                    <p className="text-xs text-muted-foreground">{t("allAccounts")}</p>
                  </div>
                )}

                <label className="flex items-center justify-between gap-3 text-sm">
                  {t("subtitlesLabel")}
                  <Switch
                    checked={status.add_subtitles}
                    onCheckedChange={(checked) => void patch({ add_subtitles: checked })}
                  />
                </label>
                <label className="flex items-center justify-between gap-3 text-sm">
                  {t("watermarkLabel")}
                  <Switch
                    checked={status.source_watermark}
                    onCheckedChange={(checked) => void patch({ source_watermark: checked })}
                  />
                </label>
                <label className="flex items-center justify-between gap-3 text-sm">
                  {t("clipsPerVideoLabel")}
                  <select
                    className={SELECT_CLASS}
                    value={String(status.clips_per_video)}
                    onChange={(event) => void patch({ clips_per_video: Number(event.target.value) })}
                  >
                    {[1, 2, 3].map((value) => (
                      <option key={value} value={String(value)}>
                        {value}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="flex items-center justify-between gap-3 text-sm">
                  {t("clipLengthLabel")}
                  <select
                    className={SELECT_CLASS}
                    value={status.clip_length}
                    onChange={(event) => void patch({ clip_length: event.target.value })}
                  >
                    {CLIP_LENGTHS.map((value) => (
                      <option key={value} value={value}>
                        {value}
                      </option>
                    ))}
                  </select>
                </label>
              </CardContent>
            </Card>
          </div>

          {/* Actions */}
          <div className="flex flex-wrap items-center gap-3">
            <Button
              type="button"
              variant="outline"
              disabled={busy !== null}
              onClick={() => void runAction("refill")}
            >
              {busy === "refill" ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <RefreshCw className="h-4 w-4" aria-hidden />}
              {t("refillButton")}
            </Button>
            <Button
              type="button"
              variant="outline"
              disabled={busy !== null || status.pool.ready === 0}
              onClick={() => void runAction("publish-now")}
            >
              {busy === "publish-now" ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <Play className="h-4 w-4" aria-hidden />}
              {t("publishNowButton")}
            </Button>
            <Button type="button" variant="ghost" disabled={loading} onClick={() => void load()}>
              <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} aria-hidden />
              {t("refreshButton")}
            </Button>
            {busy === "save" ? <span className="text-sm text-muted-foreground">{t("saving")}</span> : null}
          </div>

          {/* Recent decisions */}
          <Card>
            <CardHeader>
              <CardTitle className="text-base">{t("recentTitle")}</CardTitle>
            </CardHeader>
            <CardContent>
              {status.recent.length === 0 ? (
                <p className="text-sm text-muted-foreground">{t("recentEmpty")}</p>
              ) : (
                <ul className="divide-y">
                  {status.recent.map((pick) => (
                    <li key={pick.id} className="flex flex-wrap items-center justify-between gap-3 py-3">
                      <div className="min-w-0">
                        <p className="truncate text-sm font-medium">{pick.title ?? pick.video_id}</p>
                        <p className="text-xs text-muted-foreground">
                          {pick.source_label ?? pick.source_value}
                          {pick.view_count !== null ? ` · ${formatViews(pick.view_count, locale)} ${t("viewsLabel")}` : ""}
                          {pick.published_slot ? ` · ${pick.published_slot.slice(-5)}` : ""}
                          {pick.error ? ` · ${pick.error}` : ""}
                        </p>
                      </div>
                      <div className="flex items-center gap-2">
                        <StatusBadge status={pick.status} />
                        {pick.task_id ? (
                          <Link href={`/tasks/${pick.task_id}`} className="text-xs text-muted-foreground hover:text-foreground">
                            {t("openTask")}
                          </Link>
                        ) : null}
                        {safeUrl(pick.watch_url) ? (
                          <Link
                            href={safeUrl(pick.watch_url) as string}
                            target="_blank"
                            rel="noreferrer"
                            className="text-muted-foreground hover:text-foreground"
                            aria-label={pick.title ?? pick.video_id}
                          >
                            <ExternalLink className="h-3.5 w-3.5" aria-hidden />
                          </Link>
                        ) : null}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>

          <p className="flex items-center gap-2 text-xs text-muted-foreground">
            <Badge variant="secondary">{cadenceLabel(status.posts_per_hour)}</Badge>
            {status.last_tick_at ? `· ${formatSlotTime(status.last_tick_at, status.timezone)}` : null}
          </p>
        </div>
      ) : null}
    </main>
  );
}
