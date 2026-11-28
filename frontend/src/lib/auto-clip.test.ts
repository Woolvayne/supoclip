import { describe, expect, it } from "vitest";

import {
  formatCompactViews,
  formatScheduleMinutes,
  isChannelQueryReady,
  looksLikeChannelInput,
  normalizeClockTimeInput,
  workflowTitle,
} from "./auto-clip";

describe("looksLikeChannelInput", () => {
  it("accepts the forms the backend resolver handles directly", () => {
    expect(looksLikeChannelInput("https://www.youtube.com/@mkbhd")).toBe(true);
    expect(looksLikeChannelInput("https://youtube.com/channel/UCBJycsmduvYEL83R_U4JriQ")).toBe(true);
    expect(looksLikeChannelInput("https://m.youtube.com/c/SomeCreator")).toBe(true);
    expect(looksLikeChannelInput("youtube.com/@mkbhd")).toBe(true);
    expect(looksLikeChannelInput("@mkbhd")).toBe(true);
    expect(looksLikeChannelInput("UCBJycsmduvYEL83R_U4JriQ")).toBe(true);
  });

  it("rejects non-YouTube URLs", () => {
    expect(looksLikeChannelInput("")).toBe(false);
    expect(looksLikeChannelInput("   ")).toBe(false);
    expect(looksLikeChannelInput("https://vimeo.com/12345")).toBe(false);
    expect(looksLikeChannelInput("ftp://www.youtube.com/@mkbhd")).toBe(false);
  });
});

describe("isChannelQueryReady", () => {
  it("accepts bare handles without @, channel names, and YouTube URLs", () => {
    expect(isChannelQueryReady("MrBeast")).toBe(true);
    expect(isChannelQueryReady("Linus Tech Tips")).toBe(true);
    expect(isChannelQueryReady("@mkbhd")).toBe(true);
    expect(isChannelQueryReady("https://www.youtube.com/watch?v=dQw4w9WgXcQ")).toBe(true);
  });

  it("rejects empty inputs and non-YouTube URLs", () => {
    expect(isChannelQueryReady("")).toBe(false);
    expect(isChannelQueryReady("a")).toBe(false);
    expect(isChannelQueryReady("https://vimeo.com/12345")).toBe(false);
  });
});

describe("workflowTitle", () => {
  it("prefers the feed title and falls back to handle or URL path", () => {
    expect(
      workflowTitle({
        channel_title: "Marques Brownlee",
        channel_handle: "@mkbhd",
        channel_url: "https://www.youtube.com/@mkbhd",
        channel_id: "UCBJycsmduvYEL83R_U4JriQ",
      }),
    ).toBe("Marques Brownlee");

    expect(
      workflowTitle({
        channel_title: null,
        channel_handle: "@mkbhd",
        channel_url: "https://www.youtube.com/channel/UCBJycsmduvYEL83R_U4JriQ",
        channel_id: "UCBJycsmduvYEL83R_U4JriQ",
      }),
    ).toBe("@mkbhd");

    expect(
      workflowTitle({
        channel_title: null,
        channel_url: "https://www.youtube.com/@mkbhd/",
        channel_id: "UCBJycsmduvYEL83R_U4JriQ",
      }),
    ).toBe("@mkbhd");
  });
});

describe("formatScheduleMinutes & formatCompactViews", () => {
  it("formats intervals, clock times, and compact view counts cleanly", () => {
    expect(formatScheduleMinutes(120)).toBe("2h");
    expect(formatScheduleMinutes(45)).toBe("45m");
    expect(formatCompactViews(1_250_000)).toBe("1.3M");
    expect(formatCompactViews(14_200)).toBe("14.2K");
    expect(formatCompactViews(null)).toBeNull();
    expect(normalizeClockTimeInput("21:00")).toBe("21:00");
    expect(normalizeClockTimeInput("9:05")).toBe("09:05");
    expect(normalizeClockTimeInput("25:00")).toBeNull();
  });
});
