import { describe, expect, it, vi } from "vitest";

import {
  createInitialIntakeDraft,
  navigateIntakeDraft,
} from "@/components/intake/intake-state";
import {
  clearCaseApiAuth,
  configureCaseApiAuth,
  createCaseApi,
  getConfiguredCaseApi,
  patchCurrentCaseWithVersionRebase,
  subscribeToCaseApi,
  CaseApiError,
  type CaseApi,
  type CaseReviewResponse,
} from "@/lib/case-api";

const review: CaseReviewResponse = {
  case_file: {
    completeness: 0.42,
    data: {},
    id: "case-1",
    status: "draft",
    version: 3,
    visa_type: "F1",
  },
  claims: [],
  conflicts: [],
  documents: [],
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    headers: { "Content-Type": "application/json" },
    status,
  });
}

describe("case API authentication", () => {
  it("rebases a version-conflicted case write on the latest review", async () => {
    const conflict = new CaseApiError({
      code: "case_version_conflict",
      message: "The case file changed while extraction completed.",
      status: 409,
    });
    const api = {
      getCurrentReview: vi.fn().mockResolvedValue({
        ...review,
        case_file: { ...review.case_file, version: 4 },
      }),
      patchCurrentCase: vi
        .fn()
        .mockRejectedValueOnce(conflict)
        .mockResolvedValueOnce({ ...review.case_file, version: 5 }),
    } as unknown as CaseApi;

    const result = await patchCurrentCaseWithVersionRebase(api, {
      base_version: 3,
      intake_step: 3,
      updates: [],
    });

    expect(api.patchCurrentCase).toHaveBeenNthCalledWith(1, {
      base_version: 3,
      intake_step: 3,
      updates: [],
    });
    expect(api.patchCurrentCase).toHaveBeenNthCalledWith(2, {
      base_version: 4,
      intake_step: 3,
      updates: [],
    });
    expect(result.rebasedReview?.case_file.version).toBe(4);
    expect(result.snapshot.version).toBe(5);
  });

  it("refreshes a Firebase ID token once for a safe read", async () => {
    const getIdToken = vi
      .fn<(forceRefresh?: boolean) => Promise<string>>()
      .mockResolvedValueOnce("stale-token")
      .mockResolvedValueOnce("fresh-token");
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ code: "auth_required" }, 401))
      .mockResolvedValueOnce(jsonResponse(review));
    const api = createCaseApi({ fetchImpl, getIdToken });

    await expect(api.getCurrentReview()).resolves.toEqual(review);

    expect(getIdToken).toHaveBeenNthCalledWith(1, false);
    expect(getIdToken).toHaveBeenNthCalledWith(2, true);
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    const firstHeaders = new Headers(fetchImpl.mock.calls[0][1]?.headers);
    const secondHeaders = new Headers(fetchImpl.mock.calls[1][1]?.headers);
    expect(firstHeaders.get("authorization")).toBe("Bearer stale-token");
    expect(secondHeaders.get("authorization")).toBe("Bearer fresh-token");
  });

  it("does not replay a versioned write after a 401", async () => {
    const getIdToken = vi.fn(async () => "expired-token");
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(
      jsonResponse(
        { code: "auth_required", message: "Token expired", retryable: false },
        401,
      ),
    );
    const api = createCaseApi({ fetchImpl, getIdToken });

    await expect(
      api.patchCurrentCase({ base_version: 2, updates: [], intake_step: 4 }),
    ).rejects.toMatchObject({
      code: "auth_required",
      status: 401,
    });
    expect(getIdToken).toHaveBeenCalledTimes(1);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("sends an explicit clear operation without a placeholder value", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(
      jsonResponse({ ...review.case_file, version: 4 }),
    );
    const api = createCaseApi({
      fetchImpl,
      getIdToken: async () => "firebase-id-token",
    });

    await api.patchCurrentCase({
      base_version: 3,
      updates: [
        {
          field_key: "ties.property",
          operation: "clear",
          source_context: "gap_fill",
        },
      ],
    });

    const payload = JSON.parse(String(fetchImpl.mock.calls[0][1]?.body));
    expect(payload.updates[0]).toEqual({
      field_key: "ties.property",
      operation: "clear",
      source_context: "gap_fill",
    });
    expect(payload.updates[0]).not.toHaveProperty("value");
  });

  it("finalizes the authenticated current case with an explicit base version", async () => {
    const readyCase = { ...review.case_file, status: "ready" as const };
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(readyCase));
    const api = createCaseApi({
      baseUrl: "https://example.test/",
      fetchImpl,
      getIdToken: async () => "firebase-id-token",
    });

    await expect(api.finalizeCurrentCase(3)).resolves.toEqual(readyCase);

    const [url, init] = fetchImpl.mock.calls[0];
    expect(String(url)).toBe(
      "https://example.test/api/case-files/current/finalize",
    );
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ base_version: 3 });
    expect(new Headers(init?.headers).get("authorization")).toBe(
      "Bearer firebase-id-token",
    );
  });

  it("resolves an actionable conflict through the server-owned action", async () => {
    const resolvedReview = {
      ...review,
      case_file: { ...review.case_file, version: 4 },
    };
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValue(jsonResponse(resolvedReview));
    const api = createCaseApi({
      baseUrl: "https://example.test/",
      fetchImpl,
      getIdToken: async () => "firebase-id-token",
    });

    await expect(
      api.resolveConflict({
        base_version: 3,
        entity_key: "education-loan",
        field_key: "finances.education_loan",
        selected_claim_id: "claim-sanction-letter",
      }),
    ).resolves.toEqual(resolvedReview);

    const [url, init] = fetchImpl.mock.calls[0];
    expect(String(url)).toBe(
      "https://example.test/api/case-files/current/conflict-resolutions",
    );
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({
      base_version: 3,
      entity_key: "education-loan",
      field_key: "finances.education_loan",
      selected_claim_id: "claim-sanction-letter",
    });
  });

  it("records an idempotent exact conflict exposure through the case API", async () => {
    const exposure = {
      case_file_id: "case-1",
      case_file_version: 3,
      claim_ids: ["claim-document", "claim-manual"],
      conflict_fingerprint: "a".repeat(64),
      entity_key: "education-loan",
      exposed_at: "2026-07-22T12:00:00+00:00",
      field_key: "finances.education_loan",
      id: "exposure-1",
    };
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValue(jsonResponse({ exposure }));
    const api = createCaseApi({
      baseUrl: "https://example.test/",
      fetchImpl,
      getIdToken: async () => "firebase-id-token",
    });

    await expect(
      api.recordConflictExposure({
        claim_ids: ["claim-manual", "claim-document"],
        entity_key: "education-loan",
        field_key: "finances.education_loan",
      }),
    ).resolves.toEqual(exposure);

    const [url, init] = fetchImpl.mock.calls[0];
    expect(String(url)).toBe(
      "https://example.test/api/case-files/current/conflict-exposures",
    );
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({
      claim_ids: ["claim-manual", "claim-document"],
      entity_key: "education-loan",
      field_key: "finances.education_loan",
    });
  });

  it("does not downgrade a ready case for navigation before an actual edit", async () => {
    const editedCase = {
      ...review.case_file,
      intake_step: 5,
      status: "draft" as const,
      version: 9,
    };
    const finalizedCase = { ...editedCase, status: "ready" as const };
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse(editedCase))
      .mockResolvedValueOnce(jsonResponse(finalizedCase));
    const api = createCaseApi({
      fetchImpl,
      getIdToken: async () => "firebase-id-token",
    });
    const readyDraft = createInitialIntakeDraft();
    readyDraft.caseStatus = "ready";
    readyDraft.caseVersion = 8;
    readyDraft.currentStep = 5;
    readyDraft.furthestStep = 5;

    const editNavigation = navigateIntakeDraft(readyDraft, 4);
    expect(editNavigation.stepToPersist).toBeNull();
    expect(fetchImpl).not.toHaveBeenCalled();

    await api.patchCurrentCase({
      base_version: readyDraft.caseVersion,
      intake_step: editNavigation.draft.furthestStep,
      updates: [
        {
          field_key: "ties.post_study_plan",
          operation: "set",
          source_context: "gap_fill",
          value: "Return to India for a product role",
        },
      ],
    });
    const summaryNavigation = navigateIntakeDraft(
      { ...editNavigation.draft, caseStatus: "draft", caseVersion: 9 },
      5,
    );
    expect(summaryNavigation.stepToPersist).toBeNull();
    await expect(api.finalizeCurrentCase(9)).resolves.toMatchObject({
      status: "ready",
    });

    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(JSON.parse(String(fetchImpl.mock.calls[0][1]?.body))).toMatchObject({
      base_version: 8,
      intake_step: 5,
    });
    expect(JSON.parse(String(fetchImpl.mock.calls[1][1]?.body))).toEqual({
      base_version: 9,
    });
  });

  it("guards extraction reruns and case removal with the latest run", async () => {
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse(
          {
            document_id: "document/1",
            extraction_run_id: "run-2",
            status: "queued",
          },
          202,
        ),
      )
      .mockResolvedValueOnce(new Response(null, { status: 204 }));
    const api = createCaseApi({
      baseUrl: "https://example.test/",
      fetchImpl,
      getIdToken: async () => "firebase-id-token",
    });

    await expect(
      api.reextractDocument("document/1", "run-1"),
    ).resolves.toMatchObject({ extraction_run_id: "run-2", status: "queued" });
    await expect(api.removeDocument("document/1", "run-2")).resolves.toBeUndefined();

    const [rerunUrl, rerunInit] = fetchImpl.mock.calls[0];
    expect(String(rerunUrl)).toBe(
      "https://example.test/api/case-documents/document%2F1/re-extractions",
    );
    expect(rerunInit?.method).toBe("POST");
    expect(JSON.parse(String(rerunInit?.body))).toEqual({
      base_extraction_run_id: "run-1",
    });
    expect(new Headers(rerunInit?.headers).get("content-type")).toBe(
      "application/json",
    );

    const [deleteUrl, deleteInit] = fetchImpl.mock.calls[1];
    expect(String(deleteUrl)).toBe(
      "https://example.test/api/case-documents/document%2F1",
    );
    expect(deleteInit?.method).toBe("DELETE");
    expect(JSON.parse(String(deleteInit?.body))).toEqual({
      base_extraction_run_id: "run-2",
    });
  });

  it("publishes and clears the authenticated API client lifecycle", () => {
    const observed: Array<ReturnType<typeof getConfiguredCaseApi>> = [];
    const unsubscribe = subscribeToCaseApi((api) => observed.push(api));

    const configured = configureCaseApiAuth(async () => "fresh-firebase-token");
    clearCaseApiAuth();
    unsubscribe();

    expect(observed).toEqual([configured, null]);
    expect(getConfiguredCaseApi()).toBeNull();
  });

  it("sends plan choices without placing the token in the URL", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(
      jsonResponse({ plan_id: "plan-8", session_id: "session-8", status: "ready" }),
    );
    const api = createCaseApi({
      baseUrl: "https://example.test/",
      fetchImpl,
      getIdToken: async () => "firebase-id-token",
    });

    await api.createInterviewPlan({
      persona_id: "strict",
      realism_level: "full_consulate",
    });

    const [url, init] = fetchImpl.mock.calls[0];
    expect(String(url)).toBe("https://example.test/api/interview-plans");
    expect(String(url)).not.toContain("firebase-id-token");
    expect(new Headers(init?.headers).get("authorization")).toBe(
      "Bearer firebase-id-token",
    );
    expect(JSON.parse(String(init?.body))).toEqual({
      persona_id: "strict",
      realism_level: "full_consulate",
      session_kind: "interview",
    });
  });
});
