import { readFileSync } from "node:fs";
import { describe, expect, it, vi } from "vitest";

import {
  fetchInterviewSessionStatus,
  processingViewFor,
  retryInterviewReport,
  type InterviewSessionStatus,
} from "@/lib/interview-status";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    headers: { "Content-Type": "application/json" },
    status,
  });
}

const completed: InterviewSessionStatus = {
  answer_count: 7,
  ended_at: "2026-07-20T03:04:00Z",
  end_reason: "client_end",
  partial: false,
  session_id: "session-arjun",
  started_at: "2026-07-20T03:00:00Z",
  status: "completed",
  terminal: true,
  report_status: "queued",
  report_path: null,
  report_ready: false,
  processing_stage: "queued",
  report_error_code: null,
};

describe("interview processing status", () => {
  it("polls persisted report stages instead of animating fictional judge stages", () => {
    const source = readFileSync(
      new URL("../components/interview/processing-state.tsx", import.meta.url),
      "utf8",
    );

    expect(source).toContain("fetchInterviewSessionStatus");
    expect(source).toContain("SLOW_THRESHOLD_MS = 75_000");
    expect(source).not.toContain("setVisibleSteps");
    expect(source).toContain('label: "TRANSCRIPTION"');
    expect(source).toContain('label: "ASSESSMENT"');
    expect(source).toContain('label: "REPORT"');
    expect(source).toContain("view.answersReviewed && view.caseChecked");
    expect(source).toContain("The officer is completing your file.");
  });

  it("loads the authenticated owner-scoped session status", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(completed));

    await expect(
      fetchInterviewSessionStatus({
        fetchImpl,
        idToken: "firebase-token",
        sessionId: "session-arjun",
      }),
    ).resolves.toEqual(completed);

    const [url, init] = fetchImpl.mock.calls[0];
    expect(String(url)).toBe("/api/interview-sessions/session-arjun");
    expect(new Headers(init?.headers).get("authorization")).toBe(
      "Bearer firebase-token",
    );
  });

  it("shows only server-backed report states", () => {
    expect(processingViewFor(null, false)).toMatchObject({
      phase: "loading",
      transcriptSealed: false,
    });
    expect(
      processingViewFor(
        {
          ...completed,
          ended_at: null,
          status: "active",
          terminal: false,
          report_status: null,
          processing_stage: "sealing",
        },
        false,
      ),
    ).toMatchObject({ phase: "sealing", transcriptSealed: false });
    expect(processingViewFor(completed, false)).toMatchObject({
      phase: "queued",
      transcriptSealed: true,
    });
    expect(
      processingViewFor(
        {
          ...completed,
          report_status: "judging",
          processing_stage: "checking_case",
        },
        false,
      ),
    ).toMatchObject({
      phase: "checking_case",
      transcriptSealed: true,
      answersReviewed: true,
    });
    expect(
      processingViewFor(
        { ...completed, report_status: "failed" },
        false,
      ),
    ).toMatchObject({ phase: "failed", transcriptSealed: true });
    expect(
      processingViewFor(
        {
          ...completed,
          report_status: "ready",
          report_path: "/reports/session-arjun",
          report_ready: true,
          processing_stage: "ready",
        },
        false,
      ),
    ).toMatchObject({ phase: "ready", decisionPrepared: true });
  });

  it("requeues a delayed report through the authenticated idempotent endpoint", async () => {
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValue(jsonResponse({ status: "queued", path: "/interview/processing" }));

    await expect(
      retryInterviewReport({
        fetchImpl,
        idToken: "firebase-token",
        sessionId: "session-arjun",
      }),
    ).resolves.toEqual({ status: "queued", path: "/interview/processing" });

    const [url, init] = fetchImpl.mock.calls[0];
    expect(String(url)).toBe("/api/reports/session-arjun/retry");
    expect(init?.method).toBe("POST");
    expect(new Headers(init?.headers).get("authorization")).toBe(
      "Bearer firebase-token",
    );
  });

  it("surfaces the longer-than-usual state without inventing judge progress", () => {
    expect(processingViewFor(null, true)).toMatchObject({
      phase: "delayed",
      transcriptSealed: false,
    });
    expect(processingViewFor(completed, true)).toMatchObject({
      phase: "delayed",
      transcriptSealed: true,
      answersReviewed: false,
      caseChecked: false,
    });
    expect(
      processingViewFor(
        {
          ...completed,
          report_status: "delayed",
          processing_stage: "checking_case",
        },
        false,
      ),
    ).toMatchObject({
      phase: "delayed",
      transcriptSealed: true,
      answersReviewed: true,
      caseChecked: false,
    });
  });
});
