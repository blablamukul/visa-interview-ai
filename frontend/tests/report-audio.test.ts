import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("@/components/auth/auth-provider", () => ({
  useAuthToken: () => ({
    idToken: "firebase-token",
    refreshIdToken: vi.fn(),
  }),
}));

import {
  fadeAudio,
  ReportAudioPlayer,
  ReportPlaybackProvider,
} from "@/components/results/report-audio";
import type { AudioReference } from "@/lib/report-api";

const reference: AudioReference = {
  end_ms: 8_000,
  id: "audio-reference-01",
  path: "/api/reports/session/audio/audio-reference-01",
  peaks: [12, 24, 36, 48, 56, 44, 28, 16],
  start_ms: 5_000,
  track: "caller",
  turn_id: "turn-user-1",
};

describe("report audio handoff", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("fades the active player to silence across the 100ms handoff", async () => {
    let now = 0;
    let frames = 0;
    vi.stubGlobal("performance", { now: () => now });
    vi.stubGlobal(
      "requestAnimationFrame",
      (callback: FrameRequestCallback): number => {
        frames += 1;
        now += 50;
        callback(now);
        return frames;
      },
    );
    const audio = { paused: false, volume: 1 } as HTMLAudioElement;

    await fadeAudio(audio, 100);

    expect(frames).toBe(2);
    expect(audio.volume).toBe(0);
  });

  it("does not alter a player that is already paused", async () => {
    const audio = { paused: true, volume: 0.7 } as HTMLAudioElement;

    await fadeAudio(audio, 100);

    expect(audio.volume).toBe(0.7);
  });

  it("renders one keyboard-operable player for the exact cited slice", () => {
    const markup = renderToStaticMarkup(
      createElement(
        ReportPlaybackProvider,
        null,
        createElement(ReportAudioPlayer, { reference }),
      ),
    );

    expect(markup.match(/<button/g)).toHaveLength(1);
    expect(markup).toContain('aria-label="Play this moment"');
    expect(markup).toContain("0:05–0:08");
  });
});
