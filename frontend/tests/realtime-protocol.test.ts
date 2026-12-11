import { describe, expect, it } from "vitest";

import {
  buildRealtimeWebSocketUrl,
  createClientReadyEvent,
  parseRealtimeServerEvent,
  parseRealtimeServerText,
} from "@/lib/realtime-protocol";

describe("realtime browser protocol", () => {
  it("builds the same-origin browser socket URL without credentials", () => {
    const url = new URL(
      buildRealtimeWebSocketUrl({
        planId: "plan_case_specific_1",
        sessionId: "session with spaces",
        realism: "standard",
        location: { host: "localhost:3000", protocol: "http:" },
      }),
    );

    expect(url.protocol).toBe("ws:");
    expect(url.host).toBe("localhost:3000");
    expect(url.pathname).toBe("/ws/browser/session%20with%20spaces");
    expect(url.searchParams.has("token")).toBe(false);
    expect(url.searchParams.get("plan")).toBe("plan_case_specific_1");
    expect(url.searchParams.get("realism")).toBe("standard");
    expect(url.searchParams.get("client")).toBe("browser");
  });

  it("normalizes configured HTTPS endpoints to secure WebSockets", () => {
    const url = new URL(
      buildRealtimeWebSocketUrl({
        sessionId: "s-1",
        websocketBaseUrl: "https://voice.example.test",
        websocketPath:
          "/ws/browser/s-1?source=planner&token=legacy-token&id_token=legacy-id-token",
      }),
    );

    expect(url.protocol).toBe("wss:");
    expect(url.searchParams.get("source")).toBe("planner");
    expect(url.searchParams.has("token")).toBe(false);
    expect(url.searchParams.has("id_token")).toBe(false);
    expect(url.toString()).not.toContain("legacy-token");
    expect(url.searchParams.get("client")).toBe("browser");
  });

  it("emits the canonical client-ready audio declaration", () => {
    expect(createClientReadyEvent("s-2", false)).toEqual({
      type: "client_ready",
      session_id: "s-2",
      muted: false,
      input_audio: {
        encoding: "pcm_s16le",
        sample_rate_hz: 16_000,
        channels: 1,
      },
    });
  });

  it("accepts canonical VisaVoice events", () => {
    expect(
      parseRealtimeServerEvent({
        type: "connection_quality",
        quality: "degraded",
        round_trip_ms: 840,
      }),
    ).toEqual({
      type: "connection_quality",
      quality: "degraded",
      roundTripMs: 840,
    });

    expect(
      parseRealtimeServerEvent({
        type: "officer_interruption",
        reason: "missing_plan_want",
        user_speech_duration_ms: 11_840,
      }),
    ).toEqual({
      type: "officer_interruption",
      reason: "missing_plan_want",
      userSpeechDurationMs: 11_840,
    });
  });

  it("normalizes Talenoa-compatible aliases", () => {
    expect(
      parseRealtimeServerEvent({ type: "call_session", call_id: "legacy-call" }),
    ).toEqual({ type: "session_ready", sessionId: "legacy-call" });
    expect(parseRealtimeServerEvent({ type: "user_speech_started" })).toEqual({
      type: "vad_state",
      active: true,
    });
    expect(parseRealtimeServerEvent({ type: "assistant_speech_ended" })).toEqual({
      type: "assistant_audio_end",
    });
    expect(parseRealtimeServerEvent({ type: "assistant_audio_clear" })).toEqual({
      type: "barge_in",
      reason: "server_audio_clear",
    });
    expect(parseRealtimeServerEvent({ type: "end_call_pending" })).toEqual({
      type: "session_ending",
      reason: undefined,
    });
  });

  it("ignores malformed and unknown text frames", () => {
    expect(parseRealtimeServerText("not-json")).toBeNull();
    expect(parseRealtimeServerText('{"type":"future_event"}')).toBeNull();
    expect(
      parseRealtimeServerEvent({ type: "assistant_transcript_delta", delta: "" }),
    ).toBeNull();
  });
});
