import { describe, expect, it } from "vitest";

import {
  hasNonSilentCapture,
  isAudibleMicrophoneFrame,
  microphoneFrameRms,
  REQUIRED_AUDIBLE_FRAMES,
} from "@/components/pre-interview/mic-check-state";

describe("microphone readiness", () => {
  it("treats centered PCM input as silence and voiced samples as audible", () => {
    expect(microphoneFrameRms(new Uint8Array(32).fill(128))).toBe(0);
    expect(isAudibleMicrophoneFrame(new Uint8Array(32).fill(128))).toBe(false);
    expect(
      isAudibleMicrophoneFrame(
        Uint8Array.from({ length: 32 }, (_, index) =>
          index % 2 === 0 ? 100 : 156,
        ),
      ),
    ).toBe(true);
  });

  it("requires recorded bytes and sustained audible frames", () => {
    expect(hasNonSilentCapture(0, REQUIRED_AUDIBLE_FRAMES)).toBe(false);
    expect(hasNonSilentCapture(1_024, REQUIRED_AUDIBLE_FRAMES - 1)).toBe(false);
    expect(hasNonSilentCapture(1_024, REQUIRED_AUDIBLE_FRAMES)).toBe(true);
  });
});
