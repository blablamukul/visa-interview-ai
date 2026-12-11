import { describe, expect, it } from "vitest";

import {
  AUDIO_WORKLET_MODULE_URL,
  float32ToPcm16,
} from "@/hooks/useAudioCapture";
import {
  BARGE_IN_FADE_SECONDS,
  pcm16RootMeanSquare,
  pcm16ToFloat32,
} from "@/hooks/useAudioPlayback";

describe("browser PCM16 audio path", () => {
  it("loads the capture processor from a versioned same-origin asset", () => {
    expect(AUDIO_WORKLET_MODULE_URL).toMatch(
      /^\/worklets\/visavoice-pcm16-processor\.js\?v=\d+$/,
    );
  });

  it("clips and converts microphone Float32 samples", () => {
    const pcm = float32ToPcm16(
      new Float32Array([-1.5, -1, -0.5, 0, 0.5, 1, 1.5]),
    );

    expect(Array.from(pcm)).toEqual([
      -32_768, -32_768, -16_384, 0, 16_383, 32_767, 32_767,
    ]);
  });

  it("converts officer PCM16 samples without changing their order", () => {
    const samples = pcm16ToFloat32(
      new Int16Array([-32_768, -16_384, 0, 16_384, 32_767]),
    );

    expect(Array.from(samples)).toEqual([
      -1, -0.5, 0, 0.5, 32_767 / 32_768,
    ]);
  });

  it("derives a stable level for the officer presence indicator", () => {
    expect(pcm16RootMeanSquare(new Int16Array([16_384, -16_384]))).toBeCloseTo(
      0.5,
      6,
    );
    expect(pcm16RootMeanSquare(new Int16Array())).toBe(0);
  });

  it("keeps the mandatory barge-in playback fade at 35 milliseconds", () => {
    expect(BARGE_IN_FADE_SECONDS).toBe(0.035);
  });
});
