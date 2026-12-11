export const BROWSER_AUDIO_SAMPLE_RATE_HZ = 16_000;
export const OFFICER_AUDIO_SAMPLE_RATE_HZ = 24_000;
export const AUDIO_CHANNEL_COUNT = 1;
export const AUDIO_ENCODING = "pcm_s16le";

export type RealismLevel = "clean" | "standard" | "full_consulate";
export type ConnectionQuality = "good" | "degraded" | "poor";

export type RealtimeClientEvent =
  | {
      type: "client_ready";
      session_id: string;
      muted: boolean;
      input_audio: {
        encoding: typeof AUDIO_ENCODING;
        sample_rate_hz: typeof BROWSER_AUDIO_SAMPLE_RATE_HZ;
        channels: typeof AUDIO_CHANNEL_COUNT;
      };
    }
  | {
      type: "end_interview";
      reason: "user_requested" | "officer_completed" | "client_shutdown";
    }
  | {
      type: "set_muted";
      muted: boolean;
    };

export type RealtimeServerEvent =
  | {
      type: "session_ready";
      sessionId: string;
    }
  | {
      type: "vad_state";
      active: boolean;
    }
  | {
      type: "assistant_audio_start";
    }
  | {
      type: "assistant_audio_end";
    }
  | {
      type: "assistant_transcript_delta";
      delta: string;
      turnId?: string;
    }
  | {
      type: "assistant_transcript_done";
      text?: string;
      turnId?: string;
      interrupted: boolean;
    }
  | {
      type: "user_transcript";
      text: string;
      turnId?: string;
      final: boolean;
    }
  | {
      type: "officer_interruption";
      reason: string;
      userSpeechDurationMs?: number;
    }
  | {
      type: "barge_in";
      reason?: string;
    }
  | {
      type: "connection_quality";
      quality: ConnectionQuality;
      roundTripMs?: number;
    }
  | {
      type: "session_ending";
      reason?: string;
    }
  | {
      type: "session_ended";
      sessionId?: string;
      partial: boolean;
      reason?: string;
      reportPath?: string;
    }
  | {
      type: "error";
      code?: string;
      message: string;
      fatal: boolean;
    };

export interface RealtimeWebSocketUrlOptions {
  sessionId: string;
  planId?: string;
  realism?: RealismLevel;
  websocketBaseUrl?: string;
  websocketPath?: string;
  location?: Pick<Location, "host" | "protocol">;
}

type UnknownRecord = Record<string, unknown>;

const START_VAD_STATES = new Set(["active", "speech", "speaking", "started", "start"]);
const END_VAD_STATES = new Set(["idle", "silence", "silent", "ended", "end"]);

function isRecord(value: unknown): value is UnknownRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function stringValue(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value : undefined;
}

function numberValue(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function booleanValue(value: unknown, fallback: boolean): boolean {
  return typeof value === "boolean" ? value : fallback;
}

function normalizeConnectionQuality(value: unknown): ConnectionQuality | null {
  const quality = stringValue(value)?.toLowerCase();
  if (!quality) {
    return null;
  }
  if (["excellent", "good", "stable", "connected"].includes(quality)) {
    return "good";
  }
  if (["fair", "degraded", "unstable"].includes(quality)) {
    return "degraded";
  }
  if (["poor", "bad", "offline", "disconnected"].includes(quality)) {
    return "poor";
  }
  return null;
}

function normalizeVadState(payload: UnknownRecord, rawType: string): boolean | null {
  if (typeof payload.active === "boolean") {
    return payload.active;
  }
  if (rawType === "user_speech_started") {
    return true;
  }
  if (rawType === "user_speech_ended") {
    return false;
  }
  const state = stringValue(payload.state)?.toLowerCase();
  if (!state) {
    return null;
  }
  if (START_VAD_STATES.has(state)) {
    return true;
  }
  if (END_VAD_STATES.has(state)) {
    return false;
  }
  return null;
}

/**
 * Convert the server's tolerant JSON surface into one canonical browser
 * protocol. Aliases cover the Talenoa frames while the VisaVoice bridge is
 * converging on its final event names.
 */
export function parseRealtimeServerEvent(value: unknown): RealtimeServerEvent | null {
  if (!isRecord(value)) {
    return null;
  }

  const rawType = stringValue(value.type);
  if (!rawType) {
    return null;
  }

  switch (rawType) {
    case "session_ready":
    case "call_session": {
      const sessionId = stringValue(value.session_id) ?? stringValue(value.call_id);
      return sessionId ? { type: "session_ready", sessionId } : null;
    }
    case "vad_state":
    case "user_speech_started":
    case "user_speech_ended": {
      const active = normalizeVadState(value, rawType);
      return active === null ? null : { type: "vad_state", active };
    }
    case "assistant_audio_start":
    case "assistant_speech_started":
      return { type: "assistant_audio_start" };
    case "assistant_audio_end":
    case "assistant_speech_ended":
      return { type: "assistant_audio_end" };
    case "assistant_transcript_delta": {
      const delta = stringValue(value.delta) ?? stringValue(value.text);
      if (!delta) {
        return null;
      }
      return {
        type: "assistant_transcript_delta",
        delta,
        turnId: stringValue(value.turn_id),
      };
    }
    case "assistant_transcript_done":
      return {
        type: "assistant_transcript_done",
        text: stringValue(value.text),
        turnId: stringValue(value.turn_id),
        interrupted: booleanValue(value.interrupted, false),
      };
    case "user_transcript": {
      const text = stringValue(value.text);
      if (!text) {
        return null;
      }
      return {
        type: "user_transcript",
        text,
        turnId: stringValue(value.turn_id),
        final: booleanValue(value.final, true),
      };
    }
    case "officer_interruption":
      return {
        type: "officer_interruption",
        reason: stringValue(value.reason) ?? "patience_budget",
        userSpeechDurationMs: numberValue(value.user_speech_duration_ms),
      };
    case "barge_in":
      return {
        type: "barge_in",
        reason: stringValue(value.reason),
      };
    case "assistant_audio_clear":
      return {
        type: "barge_in",
        reason: stringValue(value.reason) ?? "server_audio_clear",
      };
    case "connection_quality": {
      const quality = normalizeConnectionQuality(value.quality ?? value.status);
      if (!quality) {
        return null;
      }
      return {
        type: "connection_quality",
        quality,
        roundTripMs: numberValue(value.round_trip_ms ?? value.rtt_ms),
      };
    }
    case "session_ending":
    case "end_call_pending":
      return {
        type: "session_ending",
        reason: stringValue(value.reason),
      };
    case "session_ended":
    case "call_ended":
      return {
        type: "session_ended",
        sessionId: stringValue(value.session_id) ?? stringValue(value.call_id),
        partial: booleanValue(value.partial, false),
        reason: stringValue(value.reason),
        reportPath: stringValue(value.report_path),
      };
    case "error":
      return {
        type: "error",
        code: stringValue(value.code),
        message:
          stringValue(value.message) ??
          stringValue(value.detail) ??
          "The interview connection reported an error.",
        fatal: booleanValue(value.fatal, true),
      };
    default:
      return null;
  }
}

export function parseRealtimeServerText(text: string): RealtimeServerEvent | null {
  try {
    return parseRealtimeServerEvent(JSON.parse(text));
  } catch {
    return null;
  }
}

export function createClientReadyEvent(
  sessionId: string,
  muted: boolean,
): Extract<RealtimeClientEvent, { type: "client_ready" }> {
  return {
    type: "client_ready",
    session_id: sessionId,
    muted,
    input_audio: {
      encoding: AUDIO_ENCODING,
      sample_rate_hz: BROWSER_AUDIO_SAMPLE_RATE_HZ,
      channels: AUDIO_CHANNEL_COUNT,
    },
  };
}

export function serializeRealtimeClientEvent(event: RealtimeClientEvent): string {
  return JSON.stringify(event);
}

function normalizedWebSocketBase(
  configuredBase: string | undefined,
  location: Pick<Location, "host" | "protocol"> | undefined,
): string {
  if (configuredBase?.trim()) {
    return configuredBase.trim().replace(/^http:/, "ws:").replace(/^https:/, "wss:");
  }
  if (!location) {
    throw new Error("A browser location or WebSocket base URL is required.");
  }
  const protocol = location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${location.host}`;
}

export function buildRealtimeWebSocketUrl(options: RealtimeWebSocketUrlOptions): string {
  const base = normalizedWebSocketBase(options.websocketBaseUrl, options.location);
  const defaultPath = `/ws/browser/${encodeURIComponent(options.sessionId)}`;
  const suppliedPath = options.websocketPath?.trim();
  const path = suppliedPath || defaultPath;
  const url = new URL(path, base.endsWith("/") ? base : `${base}/`);

  url.searchParams.delete("token");
  url.searchParams.delete("id_token");
  if (options.planId?.trim()) {
    url.searchParams.set("plan", options.planId.trim());
  }
  if (options.realism) {
    url.searchParams.set("realism", options.realism);
  }
  url.searchParams.set("client", "browser");
  return url.toString();
}
