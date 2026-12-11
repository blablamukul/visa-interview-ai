import { describe, expect, it, vi } from "vitest";

import { fetchInterviewHistory } from "@/lib/history-api";

const PAGE = {
  items: [
    {
      session_id: "session-2",
      session_status: "completed",
      report_status: "ready",
      started_at: "2026-07-21T03:00:00Z",
      ended_at: "2026-07-21T03:04:00Z",
      persona: "Strict officer",
      duration_ms: 240_000,
      score: 84,
      verdict: "approved",
      report_path: "/reports/session-2",
      replay_path: "/reports/session-2#transcript",
    },
  ],
  next_cursor: "next-page",
} as const;

describe("interview history API", () => {
  it("sends authentication and cursor pagination to the owner-scoped endpoint", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(JSON.stringify(PAGE), {
        headers: { "Content-Type": "application/json" },
        status: 200,
      }),
    );

    const page = await fetchInterviewHistory({
      cursor: "page one",
      fetchImpl,
      idToken: "firebase-token",
      limit: 3,
    });

    expect(page).toEqual(PAGE);
    expect(fetchImpl).toHaveBeenCalledWith(
      "/api/interview-sessions?limit=3&cursor=page+one",
      expect.objectContaining({
        cache: "no-store",
        headers: { Authorization: "Bearer firebase-token" },
      }),
    );
  });

  it("rejects unsafe link payloads instead of constructing report URLs", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          ...PAGE,
          items: [{ ...PAGE.items[0], report_path: "https://example.test/report" }],
        }),
        { headers: { "Content-Type": "application/json" }, status: 200 },
      ),
    );

    await expect(
      fetchInterviewHistory({ fetchImpl, idToken: "firebase-token" }),
    ).rejects.toMatchObject({
      code: "invalid_history_response",
      status: 502,
    });
  });

  it("preserves structured API errors", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          detail: {
            code: "auth_required",
            message: "Sign in again.",
            retryable: false,
          },
        }),
        { headers: { "Content-Type": "application/json" }, status: 401 },
      ),
    );

    await expect(
      fetchInterviewHistory({ fetchImpl, idToken: "expired-token" }),
    ).rejects.toEqual(
      expect.objectContaining({
        code: "auth_required",
        message: "Sign in again.",
        retryable: false,
        status: 401,
      }),
    );
  });
});
