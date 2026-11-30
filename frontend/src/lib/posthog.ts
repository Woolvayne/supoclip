import { POSTHOG_KEY, isPostHogEnabled, posthogUiHost } from "@/lib/posthog-config";

export { isPostHogEnabled };

type PostHogClient = typeof import("posthog-js").default;

let clientPromise: Promise<PostHogClient | null> | null = null;
let client: PostHogClient | null = null;

/**
 * Loads and initialises posthog-js on first use only.
 *
 * The SDK is ~60 KB gzipped. Self-hosted installs ship without a project key, so
 * they download none of it; hosted builds fetch it after the page is idle
 * (see `instrumentation-client.ts`) instead of blocking the first paint.
 */
export function getPostHog(): Promise<PostHogClient | null> {
  if (!isPostHogEnabled) return Promise.resolve(null);
  clientPromise ??= import("posthog-js")
    .then(({ default: posthog }) => {
      posthog.init(POSTHOG_KEY, {
        api_host: "/ingest",
        ui_host: posthogUiHost(),
        defaults: "2026-08-30",
        person_profiles: "identified_only",
        capture_exceptions: true,
        // Autocaptured clicks and web vitals were most of our event volume. Pageviews,
        // custom events, exceptions and session replay's network timing stay on.
        autocapture: false,
        capture_performance: { web_vitals: false },
        session_recording: {
          maskAllInputs: true,
        },
      });
      posthog.register({ platform: "web" });
      client = posthog;
      return posthog;
    })
    .catch(() => null);
  return clientPromise;
}

/** Clears attribution without loading the SDK just to log out. */
export function resetAnalytics() {
  client?.reset();
}

export function captureException(error: unknown, properties?: Record<string, unknown>) {
  void getPostHog().then((posthog) => posthog?.captureException(error, properties));
}

export function captureApiFailure(details: { method: string; path: string; status: number; traceId: string }) {
  if (!isPostHogEnabled) return;
  void getPostHog().then((posthog) => {
    posthog?.captureException(new Error(`${details.method} ${details.path} failed with ${details.status}`), {
      trace_id: details.traceId,
      status: details.status,
      path: details.path,
      method: details.method,
    });
  });
}
