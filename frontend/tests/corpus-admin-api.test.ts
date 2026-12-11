import { describe, expect, it, vi } from "vitest";

import {
  CorpusAdminApiError,
  createCorpusAdminApi,
  type CorpusSummary,
} from "@/lib/corpus-admin-api";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    headers: { "Content-Type": "application/json" },
    status,
  });
}

const summary: CorpusSummary = {
  active_heuristic_count: 14,
  active_question_count: 81,
  extracted_post_count: 1_104,
  heuristic_count: 28,
  killed_heuristic_count: 2,
  latest_pipeline_run: null,
  medium_high_heuristic_count: 20,
  outcome_count: 790,
  post_count: 1_240,
  question_count: 96,
  raw_question_count: 4_810,
  tip_count: 330,
};

describe("corpus superadmin API", () => {
  it("refreshes the Firebase token once for a safe read", async () => {
    const getIdToken = vi
      .fn<(forceRefresh?: boolean) => Promise<string>>()
      .mockResolvedValueOnce("stale-token")
      .mockResolvedValueOnce("fresh-token");
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ detail: { code: "auth_required" } }, 401))
      .mockResolvedValueOnce(jsonResponse(summary));
    const api = createCorpusAdminApi({ fetchImpl, getIdToken });

    await expect(api.getSummary()).resolves.toEqual(summary);

    expect(getIdToken.mock.calls).toEqual([[false], [true]]);
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(
      new Headers(fetchImpl.mock.calls[0][1]?.headers).get("authorization"),
    ).toBe("Bearer stale-token");
    expect(
      new Headers(fetchImpl.mock.calls[1][1]?.headers).get("authorization"),
    ).toBe("Bearer fresh-token");
  });

  it("encodes paged filters and requests bounded question receipts", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(
      jsonResponse({ items: [], page: 2, page_size: 50, total: 0 }),
    );
    const api = createCorpusAdminApi({
      baseUrl: "https://example.test/",
      fetchImpl,
      getIdToken: async () => "firebase-token",
    });

    await api.listQuestions({
      active: false,
      evidenceLimit: 7,
      page: 2,
      pageSize: 50,
      q: "security questions",
      topic: "security and harm",
    });

    const [url, init] = fetchImpl.mock.calls[0];
    const parsed = new URL(String(url));
    expect(parsed.pathname).toBe("/api/admin/corpus/questions");
    expect(Object.fromEntries(parsed.searchParams)).toEqual({
      active: "false",
      evidence_limit: "7",
      page: "2",
      page_size: "50",
      q: "security questions",
      topic: "security and harm",
    });
    expect(init?.method).toBe("GET");
    expect(new Headers(init?.headers).get("authorization")).toBe(
      "Bearer firebase-token",
    );
  });

  it("never refreshes or replays a tier write after a 401", async () => {
    const getIdToken = vi.fn(async () => "expired-token");
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValue(jsonResponse({ detail: { code: "auth_required" } }, 401));
    const api = createCorpusAdminApi({ fetchImpl, getIdToken });

    await expect(api.setHeuristicTier("heuristic/1", "high")).rejects.toMatchObject({
      code: "auth_required",
      status: 401,
    });

    expect(getIdToken).toHaveBeenCalledOnce();
    expect(getIdToken).toHaveBeenCalledWith(false);
    expect(fetchImpl).toHaveBeenCalledOnce();
    const [url, init] = fetchImpl.mock.calls[0];
    expect(String(url)).toBe("/api/admin/corpus/heuristics/heuristic%2F1");
    expect(init?.method).toBe("PATCH");
    expect(JSON.parse(String(init?.body))).toEqual({ confidence_tier: "high" });
  });

  it("sends an explicit reason for both kill and revive actions", async () => {
    const heuristic = {
      id: "heuristic-1",
      claim: "A claim",
      confidence_tier: "medium",
    };
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValue(jsonResponse(heuristic));
    const api = createCorpusAdminApi({
      fetchImpl,
      getIdToken: async () => "firebase-token",
    });

    await api.setHeuristicKilled(
      "heuristic-1",
      false,
      "  Evidence was re-verified.  ",
    );

    const [url, init] = fetchImpl.mock.calls[0];
    expect(String(url)).toBe(
      "/api/admin/corpus/heuristics/heuristic-1/kill",
    );
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({
      killed: false,
      reason: "Evidence was re-verified.",
    });
  });

  it("preserves structured forbidden errors", async () => {
    const api = createCorpusAdminApi({
      fetchImpl: vi.fn<typeof fetch>().mockResolvedValue(
        jsonResponse(
          {
            detail: {
              code: "superadmin_required",
              message: "Verified superadmin access is required.",
            },
          },
          403,
        ),
      ),
      getIdToken: async () => "firebase-token",
    });

    await expect(api.getSummary()).rejects.toEqual(
      expect.objectContaining<Partial<CorpusAdminApiError>>({
        code: "superadmin_required",
        message: "Verified superadmin access is required.",
        status: 403,
      }),
    );
  });
});
