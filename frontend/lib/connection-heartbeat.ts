import type { ConnectionQuality } from "@/lib/realtime-protocol";

export const CONNECTION_HEARTBEAT_INTERVAL_MS = 10_000;
export const CONNECTION_HEARTBEAT_TIMEOUT_MS = 8_000;

type UnknownRecord = Record<string, unknown>;

function isRecord(value: unknown): value is UnknownRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function connectionQualityForRoundTrip(
  roundTripMs: number,
): ConnectionQuality {
  if (roundTripMs <= 250) {
    return "good";
  }
  if (roundTripMs <= 750) {
    return "degraded";
  }
  return "poor";
}

export function serializeConnectionHeartbeat(
  nonce: string,
  roundTripMs?: number,
): string {
  const event: UnknownRecord = { type: "ping", nonce };
  if (roundTripMs !== undefined && Number.isFinite(roundTripMs)) {
    event.round_trip_ms = Math.max(0, Math.round(roundTripMs));
  }
  return JSON.stringify(event);
}

export function parseConnectionHeartbeatPong(text: string): string | null {
  try {
    const event: unknown = JSON.parse(text);
    if (!isRecord(event) || event.type !== "pong") {
      return null;
    }
    return typeof event.nonce === "string" && event.nonce ? event.nonce : null;
  } catch {
    return null;
  }
}
