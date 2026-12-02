import { describe, expect, it } from "vitest";

import { parseTranscriptionInfo, transcriptionSecondsLabel } from "./task-transcription";

describe("parseTranscriptionInfo", () => {
  it("reads the transcription block the backend writes", () => {
    const raw = JSON.stringify({
      pipeline_seconds: 91.2,
      render_seconds: 240,
      transcription: {
        provider: "groq",
        label: "Groq (cloud)",
        model: "whisper-large-v3-turbo",
        seconds: 12.44,
        cached: false,
        key_source: "admin",
        chars: 18231,
      },
    });

    expect(parseTranscriptionInfo(raw)).toEqual({
      provider: "groq",
      label: "Groq (cloud)",
      model: "whisper-large-v3-turbo",
      seconds: 12.44,
      cached: false,
      key_source: "admin",
      chars: 18231,
    });
  });

  it("keeps a cached run recognisable", () => {
    const info = parseTranscriptionInfo(
      JSON.stringify({ transcription: { provider: "whisper", seconds: 0, cached: true } }),
    );

    expect(info?.cached).toBe(true);
    expect(info?.seconds).toBe(0);
    expect(info?.label).toBeNull();
  });

  it("returns null instead of throwing for anything unusable", () => {
    expect(parseTranscriptionInfo(null)).toBeNull();
    expect(parseTranscriptionInfo("")).toBeNull();
    expect(parseTranscriptionInfo("not json")).toBeNull();
    expect(parseTranscriptionInfo("[1,2,3]")).toBeNull();
    expect(parseTranscriptionInfo(JSON.stringify({ pipeline_seconds: 12 }))).toBeNull();
    expect(parseTranscriptionInfo(JSON.stringify({ transcription: { labelOnly: true } }))).toBeNull();
  });

  it("ignores junk inside the block", () => {
    const info = parseTranscriptionInfo(
      JSON.stringify({ transcription: { provider: "groq", seconds: "12", chars: null } }),
    );

    expect(info?.provider).toBe("groq");
    expect(info?.seconds).toBeNull();
    expect(info?.chars).toBeNull();
  });
});

describe("transcriptionSecondsLabel", () => {
  it("rounds the way the badge shows it", () => {
    expect(transcriptionSecondsLabel(12.44)).toBe("12s");
    expect(transcriptionSecondsLabel(4.24)).toBe("4.2s");
    expect(transcriptionSecondsLabel(9.96)).toBe("10s");
  });

  it("stays empty when there is no duration", () => {
    expect(transcriptionSecondsLabel(null)).toBe("");
    expect(transcriptionSecondsLabel(undefined)).toBe("");
    expect(transcriptionSecondsLabel(0)).toBe("");
    expect(transcriptionSecondsLabel(Number.NaN)).toBe("");
  });
});
