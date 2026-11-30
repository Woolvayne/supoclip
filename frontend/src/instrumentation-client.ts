import { installDomTranslationGuard, reportSkippedDomOperations } from "@/lib/dom-translation-guard";
import { captureException, getPostHog, isPostHogEnabled } from "@/lib/posthog";
import { installTraceFetch } from "@/lib/trace-fetch";

installDomTranslationGuard(
  isPostHogEnabled ? reportSkippedDomOperations((error, properties) => captureException(error, properties)) : undefined,
);
installTraceFetch();

/**
 * Analytics is never on the critical path: posthog-js is fetched once the page is
 * idle, so it neither blocks hydration nor counts against first load.
 */
if (isPostHogEnabled && typeof window !== "undefined") {
  const start = () => {
    void getPostHog();
  };
  if (typeof window.requestIdleCallback === "function") {
    window.requestIdleCallback(start, { timeout: 3000 });
  } else {
    window.setTimeout(start, 1500);
  }
}
