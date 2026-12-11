import { describe, expect, it } from "vitest";

import {
  connectionQualityForRoundTrip,
  parseConnectionHeartbeatPong,
  serializeConnectionHeartbeat,
} from "@/lib/connection-heartbeat";

describe("connection heartbeat", () => {
  it("uses the server quality thresholds at their boundaries", () => {
    expect(connectionQualityForRoundTrip(0)).toBe("good");
    expect(connectionQualityForRoundTrip(250)).toBe("good");
    expect(connectionQualityForRoundTrip(251)).toBe("degraded");
    expect(connectionQualityForRoundTrip(750)).toBe("degraded");
    expect(connectionQualityForRoundTrip(751)).toBe("poor");
  });

  it("serializes the previous measured RTT without leaking invalid values", () => {
    expect(JSON.parse(serializeConnectionHeartbeat("ping-1"))).toEqual({
      type: "ping",
      nonce: "ping-1",
    });
    expect(JSON.parse(serializeConnectionHeartbeat("ping-2", 184.6))).toEqual({
      type: "ping",
      nonce: "ping-2",
      round_trip_ms: 185,
    });
    expect(JSON.parse(serializeConnectionHeartbeat("ping-3", Number.NaN))).toEqual({
      type: "ping",
      nonce: "ping-3",
    });
  });

  it("recognizes only a matching pong protocol shape", () => {
    expect(parseConnectionHeartbeatPong('{"type":"pong","nonce":"ping-4"}')).toBe(
      "ping-4",
    );
    expect(parseConnectionHeartbeatPong('{"type":"connection_quality"}')).toBeNull();
    expect(parseConnectionHeartbeatPong('{"type":"pong","nonce":4}')).toBeNull();
    expect(parseConnectionHeartbeatPong("not-json")).toBeNull();
  });
});
