import posthog from "posthog-js";

const config = vi.hoisted(() => ({
  isPostHogEnabled: true,
  POSTHOG_KEY: "phc_test",
  posthogUiHost: () => "https://eu.posthog.com",
}));

vi.mock("posthog-js", () => ({
  default: { init: vi.fn(), register: vi.fn(), capture: vi.fn() },
}));
vi.mock("@/lib/posthog-config", () => config);

import { trackEvent } from "./analytics";

// posthog-js is loaded lazily, so events land one microtask later.
async function settled() {
  await vi.waitFor(() => {
    expect(posthog.capture).toHaveBeenCalled();
  });
}

describe("trackEvent", () => {
  beforeEach(() => {
    vi.mocked(posthog.capture).mockReset();
    vi.mocked(posthog.init).mockReset();
    config.isPostHogEnabled = true;
  });

  it("sends the event and its properties to PostHog", async () => {
    trackEvent("generate_clicked", {
      workflow: "highlights",
      source_kind: "youtube",
      has_instructions: false,
      blocked_by_upgrade: true,
    });

    await settled();
    expect(posthog.capture).toHaveBeenCalledWith("generate_clicked", {
      workflow: "highlights",
      source_kind: "youtube",
      has_instructions: false,
      blocked_by_upgrade: true,
    });
  });

  it("does nothing without a PostHog key", async () => {
    config.isPostHogEnabled = false;
    trackEvent("source_entered", { source_kind: "upload" });
    await Promise.resolve();
    expect(posthog.capture).not.toHaveBeenCalled();
  });

  it("never throws when PostHog fails", async () => {
    vi.mocked(posthog.capture).mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(() => trackEvent("editor_opened", { clip_count: 3 })).not.toThrow();
    // The rejection is swallowed inside the lazy loader.
    await Promise.resolve();
    await Promise.resolve();
  });
});
