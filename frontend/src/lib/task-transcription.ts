/**
 * Reading "how was this video transcribed" out of `tasks.stage_timings_json`.
 *
 * The backend adds a `transcription` block while a task runs
 * (`{provider, label, model, seconds, cached, key_source, chars}`), so the task
 * page can name the transcriber that actually ran — Groq in the cloud, local
 * Whisper, AssemblyAI or YouTube captions — instead of the user guessing from
 * the elapsed time.
 */

export type TaskTranscriptionInfo = {
  provider: string;
  label?: string | null;
  model?: string | null;
  seconds: number | null;
  cached: boolean;
  key_source?: string | null;
  chars?: number | null;
};

function asString(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value : null;
}

/** Tolerant parse: a broken or missing blob means "no badge", never a crash. */
export function parseTranscriptionInfo(raw?: string | null): TaskTranscriptionInfo | null {
  if (!raw) return null;

  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return null;
  }

  if (!parsed || typeof parsed !== "object") return null;
  const info = (parsed as { transcription?: unknown }).transcription;
  if (!info || typeof info !== "object") return null;

  const provider = asString((info as { provider?: unknown }).provider);
  if (!provider) return null;

  const secondsRaw = (info as { seconds?: unknown }).seconds;
  const seconds =
    typeof secondsRaw === "number" && Number.isFinite(secondsRaw) ? secondsRaw : null;
  const charsRaw = (info as { chars?: unknown }).chars;

  return {
    provider,
    label: asString((info as { label?: unknown }).label),
    model: asString((info as { model?: unknown }).model),
    seconds,
    cached: (info as { cached?: unknown }).cached === true,
    key_source: asString((info as { key_source?: unknown }).key_source),
    chars: typeof charsRaw === "number" && Number.isFinite(charsRaw) ? charsRaw : null,
  };
}

/** "12s" for anything from ten seconds up, "4.2s" below that, "" when unknown. */
export function transcriptionSecondsLabel(seconds?: number | null): string {
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds <= 0) return "";
  if (seconds >= 10) return `${Math.round(seconds)}s`;
  return `${Math.round(seconds * 10) / 10}s`;
}
