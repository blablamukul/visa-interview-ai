import { describe, expect, it, vi } from "vitest";

import {
  consumeInterviewEntry,
  markInterviewEntry,
} from "@/lib/interview-entry";

function memoryStorage(): Storage {
  const values = new Map<string, string>();
  return {
    clear: () => values.clear(),
    getItem: (key) => values.get(key) ?? null,
    key: (index) => [...values.keys()][index] ?? null,
    get length() {
      return values.size;
    },
    removeItem: (key) => values.delete(key),
    setItem: (key, value) => values.set(key, value),
  };
}

describe("interview entry handoff", () => {
  it("allows exactly one automatic start for the reserved session", () => {
    const storage = memoryStorage();

    expect(markInterviewEntry(storage, "session-23")).toBe(true);
    expect(consumeInterviewEntry(storage, "session-23")).toBe(true);
    expect(consumeInterviewEntry(storage, "session-23")).toBe(false);
  });

  it("does not transfer entry authority between sessions", () => {
    const storage = memoryStorage();

    markInterviewEntry(storage, "session-23");
    expect(consumeInterviewEntry(storage, "session-24")).toBe(false);
    expect(consumeInterviewEntry(storage, "session-23")).toBe(true);
  });

  it("fails closed when session storage is unavailable", () => {
    const storage = {
      getItem: vi.fn(() => {
        throw new Error("blocked");
      }),
      removeItem: vi.fn(),
      setItem: vi.fn(() => {
        throw new Error("blocked");
      }),
    };

    expect(markInterviewEntry(storage, "session-23")).toBe(false);
    expect(consumeInterviewEntry(storage, "session-23")).toBe(false);
  });
});
