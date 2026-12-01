import { describe, expect, it } from "vitest";

import {
  cadenceLabel,
  formatDuration,
  formatSlotTime,
  formatViews,
  poolHealth,
  safeUrl,
  sourceChipLabel,
} from "./autopilot";

describe("autopilot helpers", () => {
  it("formats view counts compactly", () => {
    expect(formatViews(847)).toBe("847");
    expect(formatViews(1_200_000)).toMatch(/1,2\s*Mio\./);
    expect(formatViews(null)).toBe("–");
  });

  it("formats source durations", () => {
    expect(formatDuration(754)).toBe("12:34");
    expect(formatDuration(3723)).toBe("1:02:03");
    expect(formatDuration(null)).toBe("–");
  });

  it("shows the full hour in the workspace timezone", () => {
    // 14:00 UTC is 15:00 in Berlin (summer), 15:00 in winter.
    expect(formatSlotTime("2026-11-22T14:00:00Z", "Europe/Berlin")).toBe("15:00");
    expect(formatSlotTime("2026-11-22T14:00:00Z", "UTC")).toBe("14:00");
    expect(formatSlotTime(null)).toBe("–");
  });

  it("treats a missing ready clip as an empty pool, never as OK", () => {
    expect(poolHealth({ ready: 0, queued: 3 })).toBe("empty");
    expect(poolHealth({ ready: 1, queued: 0 })).toBe("low");
    expect(poolHealth({ ready: 2, queued: 0 })).toBe("ok");
  });

  it("describes the hourly cadence", () => {
    expect(cadenceLabel(1)).toBe("jede volle Stunde");
    expect(cadenceLabel(2)).toBe("2 pro Stunde");
  });

  it("prefers the human label of a source", () => {
    expect(sourceChipLabel({ type: "language", value: "de", label: "Deutsch" })).toBe("Deutsch");
    expect(sourceChipLabel({ type: "channel", value: "@abc", label: "" })).toBe("@abc");
  });

  it("only lets http(s) links through", () => {
    expect(safeUrl("https://www.youtube.com/watch?v=aaaaaaaaaaa")).toContain("youtube.com");
    expect(safeUrl("javascript:alert(1)")).toBeNull();
    expect(safeUrl(null)).toBeNull();
  });
});
