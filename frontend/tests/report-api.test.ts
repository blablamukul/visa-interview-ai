import { describe, expect, it, vi } from "vitest";

import {
  fetchInterviewReport,
  fetchReportAudio,
  formatReportTimestamp,
  type InterviewReport,
  reportReferenceForTurn,
} from "@/lib/report-api";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    headers: { "Content-Type": "application/json" },
    status,
  });
}

function reportFixture(): InterviewReport {
  const dimensions = [
    ["intent_to_return", 70, 0.3],
    ["financial_credibility", 60, 0.2],
    ["academic_purpose_credibility", 70, 0.2],
    ["consistency", 60, 0.15],
    ["delivery", 70, 0.15],
  ] as const;
  const reference = {
    audio_ref_id: "audio_reference_01",
    end_ms: 4_000,
    start_ms: 1_000,
    turn_id: "turn-user-1",
  };
  return {
    schema_version: "report.v1",
    session_id: "session/arjun",
    readiness_score: 66,
    band: "nearly_ready",
    verdict: {
      outcome: "refused_214b",
      framing: "In this simulation, this officer would have refused under 214(b).",
      officer_note: "The funding answer changed when it was re-checked.",
      turning_point_ref: reference,
    },
    dimensions: dimensions.map(([key, score, weight], index) => ({
      key,
      score,
      weight,
      summary: `${key} summary`,
      findings: [
        {
          id: `finding-${index}`,
          severity: index === 0 ? "critical" : "warning",
          text: "State the number first, then explain the source.",
          refs: [reference],
          model_answer: "My sanctioned loan is INR 38 lakh. My father is the co-signer.",
          drill_category: "finances",
        },
      ],
    })),
    traps: [
      {
        id: "trap-1",
        outcome: "contradicted",
        detail: "The loan amount changed.",
        applicant_statement: "INR 40 lakh",
        case_file_statement: "INR 38 lakh",
        refs: [reference],
      },
    ],
    key_moments: [
      {
        type: "contradiction",
        ref: reference,
        text: "The loan amount changed.",
      },
    ],
    delivery_metrics: {
      avg_response_latency_ms: 1_400,
      longest_response_latency_ms: 3_200,
      avg_answer_duration_ms: 8_400,
      filler_count: 2,
      interruptions_received: 1,
      barge_ins: 0,
      longest_monologue_sec: 18.4,
      dead_air_count: 1,
      wpm: 132,
    },
    drill_recommendations: [
      { category: "finances", reason: "Keep the funding story exact.", priority: 1 },
    ],
    transcript: [
      {
        turn_id: "turn-user-1",
        sequence: 1,
        role: "user",
        transcript: "The loan is INR 40 lakh.",
        start_ms: 1_000,
        end_ms: 4_000,
        interrupted: false,
        annotations: dimensions.map((_, index) => ({
          finding_id: `finding-${index}`,
          severity: index === 0 ? "critical" : "warning",
          label: index === 0 ? "Loan contradiction" : `Finding ${index + 1}`,
        })),
      },
    ],
    audio_refs: {
      audio_reference_01: {
        id: "audio_reference_01",
        turn_id: "turn-user-1",
        track: "caller",
        start_ms: 1_000,
        end_ms: 4_000,
        peaks: [12, 24, 36, 48, 56, 44, 28, 16],
        path: "/api/reports/session%2Farjun/audio/audio_reference_01",
      },
    },
    disclaimer:
      "VisaVoice is a practice tool with no government affiliation. Simulation outcomes do not predict real outcomes.",
    judge_meta: {
      provider: "azure",
      model: "gpt-5.6-sol",
      model_registry_version: 2,
      prompt_key: "judge",
      prompt_version: 2,
      rubric_key: "f1.v1",
      rubric_version: 1,
      attempts: 1,
      input_tokens: 1_500,
      output_tokens: 700,
      cost_microusd: 12_345,
      latency_ms: 38_000,
    },
  };
}

describe("simulation report API", () => {
  it("keeps corpus grounding optional for historical report.v1 payloads", async () => {
    const report = reportFixture();
    expect(report.dimensions[0].findings[0].corpus_grounding).toBeUndefined();
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(report));

    await expect(
      fetchInterviewReport({
        fetchImpl,
        idToken: "firebase-token",
        sessionId: report.session_id,
      }),
    ).resolves.toEqual(report);
  });

  it("accepts bounded corroboration-tiered corpus grounding", async () => {
    const report = reportFixture();
    report.dimensions[0].findings[0].corpus_grounding = [
      {
        corroboration_tier: "high",
        direction: "lowers",
        heuristic_id: "heuristic-finance-clarity",
        language: "A widely reported refusal trigger when funding answers change.",
      },
    ];
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(report));

    await expect(
      fetchInterviewReport({
        fetchImpl,
        idToken: "firebase-token",
        sessionId: report.session_id,
      }),
    ).resolves.toEqual(report);
  });

  it("rejects unsupported corpus corroboration tiers", async () => {
    const report = reportFixture();
    (report.dimensions[0].findings[0] as { corpus_grounding: unknown }).corpus_grounding = [
      {
        corroboration_tier: "low",
        direction: "lowers",
        heuristic_id: "heuristic-finance-clarity",
        language: "Weakly corroborated material must remain inert.",
      },
    ];
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(report));

    await expect(
      fetchInterviewReport({
        fetchImpl,
        idToken: "firebase-token",
        sessionId: report.session_id,
      }),
    ).rejects.toMatchObject({ code: "invalid_report" });
  });

  it("accepts non-scoring audio issue findings", async () => {
    const report = reportFixture();
    (report.dimensions[0].findings[0] as { severity: string }).severity =
      "audio_issue";
    report.transcript[0].annotations[0] = {
      ...report.transcript[0].annotations[0],
      severity: "audio_issue" as never,
    };
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(report));

    await expect(
      fetchInterviewReport({
        fetchImpl,
        idToken: "firebase-token",
        sessionId: report.session_id,
      }),
    ).resolves.toEqual(report);
  });

  it("loads an authenticated report and encodes the session id", async () => {
    const report = reportFixture();
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(report));

    await expect(
      fetchInterviewReport({
        fetchImpl,
        idToken: "firebase-token",
        sessionId: report.session_id,
      }),
    ).resolves.toEqual(report);

    const [url, init] = fetchImpl.mock.calls[0];
    expect(String(url)).toBe("/api/reports/session%2Farjun");
    expect(new Headers(init?.headers).get("authorization")).toBe("Bearer firebase-token");
  });

  it("rejects a report when a cited moment has no matching playable audio", async () => {
    const report = reportFixture();
    report.audio_refs = {};
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(report));

    await expect(
      fetchInterviewReport({
        fetchImpl,
        idToken: "firebase-token",
        sessionId: report.session_id,
      }),
    ).rejects.toMatchObject({
      code: "invalid_report",
      status: 502,
    });
  });

  it("rejects report bands outside the readiness contract", async () => {
    const report = reportFixture();
    (report as { band: string }).band = "excellent";
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(report));

    await expect(
      fetchInterviewReport({
        fetchImpl,
        idToken: "firebase-token",
        sessionId: report.session_id,
      }),
    ).rejects.toMatchObject({ code: "invalid_report" });
  });

  it("accepts an unobserved trap without a playable reference", async () => {
    const report = reportFixture();
    report.traps[0] = {
      ...report.traps[0],
      outcome: "not_observed",
      refs: [],
    };
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(report));

    await expect(
      fetchInterviewReport({
        fetchImpl,
        idToken: "firebase-token",
        sessionId: report.session_id,
      }),
    ).resolves.toEqual(report);
  });

  it("rejects an observed trap without a playable reference", async () => {
    const report = reportFixture();
    report.traps[0].refs = [];
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(report));

    await expect(
      fetchInterviewReport({
        fetchImpl,
        idToken: "firebase-token",
        sessionId: report.session_id,
      }),
    ).rejects.toMatchObject({ code: "invalid_report" });
  });

  it("still validates references supplied for an unobserved trap", async () => {
    const report = reportFixture();
    report.traps[0] = {
      ...report.traps[0],
      outcome: "not_observed",
      refs: [
        {
          ...report.traps[0].refs[0],
          audio_ref_id: "missing-audio-reference",
        },
      ],
    };
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(report));

    await expect(
      fetchInterviewReport({
        fetchImpl,
        idToken: "firebase-token",
        sessionId: report.session_id,
      }),
    ).rejects.toMatchObject({ code: "invalid_report" });
  });

  it("only fetches authenticated report-owned audio paths", async () => {
    await expect(
      fetchReportAudio({ path: "https://example.test/moment.wav", idToken: "token" }),
    ).rejects.toMatchObject({
      code: "invalid_audio_reference",
      status: 400,
    });

    const wav = new Blob([new Uint8Array([82, 73, 70, 70])], { type: "audio/wav" });
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(new Response(wav));
    await expect(
      fetchReportAudio({
        fetchImpl,
        idToken: "firebase-token",
        path: "/api/reports/session/audio/audio_reference_01",
      }),
    ).resolves.toBeInstanceOf(Blob);
    expect(new Headers(fetchImpl.mock.calls[0][1]?.headers).get("authorization")).toBe(
      "Bearer firebase-token",
    );
  });

  it("formats report moments as stable minute timestamps", () => {
    expect(formatReportTimestamp(-200)).toBe("0:00");
    expect(formatReportTimestamp(61_400)).toBe("1:01");
  });

  it("plays the cited slice for the transcript turn before falling back", () => {
    const finding = reportFixture().dimensions[0].findings[0];
    const secondReference = {
      ...finding.refs[0],
      audio_ref_id: "audio_reference_02",
      end_ms: 8_000,
      start_ms: 5_000,
      turn_id: "turn-user-2",
    };
    finding.refs.push(secondReference);

    expect(reportReferenceForTurn(finding, "turn-user-2")).toBe(secondReference);
    expect(reportReferenceForTurn(finding, "turn-not-cited")).toBe(finding.refs[0]);
  });
});
