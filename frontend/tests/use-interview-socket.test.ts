import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("react", () => ({
  useCallback<T>(callback: T): T {
    return callback;
  },
  useEffect(): undefined {
    return undefined;
  },
  useRef<T>(initialValue: T): { current: T } {
    return { current: initialValue };
  },
  useState<T>(initialValue: T | (() => T)): readonly [T, () => void] {
    const value =
      typeof initialValue === "function"
        ? (initialValue as () => T)()
        : initialValue;
    return [value, () => undefined] as const;
  },
}));

import {
  type UseInterviewSocketOptions,
  useInterviewSocket,
} from "@/hooks/useInterviewSocket";

class FakeWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  readonly sent: string[] = [];
  readonly url: string;
  binaryType = "blob";
  onopen: (() => void) | null = null;
  readyState = FakeWebSocket.CONNECTING;

  constructor(url: string | URL) {
    this.url = url.toString();
    FakeWebSocket.instances.push(this);
  }

  send(data: string): void {
    this.sent.push(data);
  }

  close(): void {
    this.readyState = FakeWebSocket.CLOSED;
  }

  open(): void {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.();
  }
}

function options(token?: string): UseInterviewSocketOptions {
  return {
    planId: "plan-case-7",
    sessionId: "session-7",
    token,
    realism: "standard",
    onAudio: () => undefined,
    onBargeIn: () => undefined,
  };
}

describe("useInterviewSocket authentication", () => {
  beforeEach(() => {
    FakeWebSocket.instances = [];
    vi.stubGlobal("WebSocket", FakeWebSocket as unknown as typeof WebSocket);
    vi.stubGlobal("window", {
      location: { host: "localhost:3000", protocol: "http:" },
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("sends authentication before client readiness without putting the token in the URL", () => {
    const client = useInterviewSocket(options("secret-token"));

    client.connect();

    expect(FakeWebSocket.instances).toHaveLength(1);
    const socket = FakeWebSocket.instances[0];
    const url = new URL(socket.url);
    expect(url.searchParams.has("token")).toBe(false);
    expect(url.searchParams.get("plan")).toBe("plan-case-7");
    expect(socket.url).not.toContain("secret-token");

    socket.open();

    expect(socket.sent).toHaveLength(2);
    expect(JSON.parse(socket.sent[0])).toEqual({
      type: "authenticate",
      id_token: "secret-token",
    });
    expect(JSON.parse(socket.sent[1])).toMatchObject({
      type: "client_ready",
      session_id: "session-7",
    });
  });

  it.each([undefined, "", "   "])(
    "rejects a missing or blank token before opening a socket",
    (token) => {
      const client = useInterviewSocket(options(token));

      client.connect();

      expect(FakeWebSocket.instances).toHaveLength(0);
    },
  );
});
