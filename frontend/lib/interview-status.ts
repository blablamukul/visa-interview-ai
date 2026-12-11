export interface InterviewSessionStatus {
  session_id: string;
  status: string;
  end_reason: string | null;
  answer_count: number;
  partial: boolean;
  terminal: boolean;
  started_at: string;
  ended_at: string | null;
  report_status: string | null;
  report_path: string | null;
  report_ready: boolean;
  processing_stage: string;
  report_error_code: string | null;
}

export class InterviewStatusError extends Error {
  readonly code: string;
  readonly retryable: boolean;
  readonly status: number;

  constructor({
    code,
    message,
    retryable = false,
    status = 0,
  }: {
    code: string;
    message: string;
    retryable?: boolean;
    status?: number;
  }) {
    super(message);
    this.name = "InterviewStatusError";
    this.code = code;
    this.retryable = retryable;
    this.status = status;
  }
}

interface FetchInterviewSessionStatusOptions {
  sessionId: string;
  idToken: string;
  fetchImpl?: typeof fetch;
}

export interface RetryInterviewReportResult {
  status: "queued" | "ready";
  path: string;
}

interface ErrorPayload {
  code?: string;
  message?: string;
  retryable?: boolean;
}

function errorPayload(body: unknown): ErrorPayload {
  if (!body || typeof body !== "object") return {};
  const record = body as Record<string, unknown>;
  const nested =
    record.detail && typeof record.detail === "object"
      ? (record.detail as Record<string, unknown>)
      : record;
  return {
    code: typeof nested.code === "string" ? nested.code : undefined,
    message: typeof nested.message === "string" ? nested.message : undefined,
    retryable:
      typeof nested.retryable === "boolean" ? nested.retryable : undefined,
  };
}

export async function fetchInterviewSessionStatus({
  sessionId,
  idToken,
  fetchImpl = fetch,
}: FetchInterviewSessionStatusOptions): Promise<InterviewSessionStatus> {
  const response = await fetchImpl(
    `/api/interview-sessions/${encodeURIComponent(sessionId)}`,
    {
      cache: "no-store",
      headers: { Authorization: `Bearer ${idToken}` },
    },
  );
  const body = (await response.json().catch(() => null)) as unknown;
  if (!response.ok) {
    const payload = errorPayload(body);
    throw new InterviewStatusError({
      code: payload.code ?? "session_status_failed",
      message: payload.message ?? "We could not check this interview yet.",
      retryable: payload.retryable ?? response.status >= 500,
      status: response.status,
    });
  }
  return body as InterviewSessionStatus;
}

export async function retryInterviewReport({
  sessionId,
  idToken,
  fetchImpl = fetch,
}: FetchInterviewSessionStatusOptions): Promise<RetryInterviewReportResult> {
  const response = await fetchImpl(
    `/api/reports/${encodeURIComponent(sessionId)}/retry`,
    {
      method: "POST",
      headers: { Authorization: `Bearer ${idToken}` },
    },
  );
  const body = (await response.json().catch(() => null)) as unknown;
  if (!response.ok) {
    const payload = errorPayload(body);
    throw new InterviewStatusError({
      code: payload.code ?? "report_retry_failed",
      message: payload.message ?? "We could not retry this report yet.",
      retryable: payload.retryable ?? response.status >= 500,
      status: response.status,
    });
  }
  return body as RetryInterviewReportResult;
}

export type ProcessingPhase =
  | "loading"
  | "sealing"
  | "queued"
  | "reviewing"
  | "checking_case"
  | "preparing_decision"
  | "delayed"
  | "ready"
  | "failed";

export interface ProcessingView {
  phase: ProcessingPhase;
  transcriptSealed: boolean;
  answersReviewed: boolean;
  caseChecked: boolean;
  decisionPrepared: boolean;
}

export function processingViewFor(
  session: InterviewSessionStatus | null,
  slow: boolean,
): ProcessingView {
  if (!session) {
    return {
      phase: slow ? "delayed" : "loading",
      transcriptSealed: false,
      answersReviewed: false,
      caseChecked: false,
      decisionPrepared: false,
    };
  }
  if (session.report_ready) {
    return {
      phase: "ready",
      transcriptSealed: true,
      answersReviewed: true,
      caseChecked: true,
      decisionPrepared: true,
    };
  }
  if (session.report_status === "failed") {
    return {
      phase: "failed",
      transcriptSealed: session.terminal,
      answersReviewed: false,
      caseChecked: false,
      decisionPrepared: false,
    };
  }
  const stage = session.processing_stage;
  const stageCompletion = {
    transcriptSealed: session.terminal,
    answersReviewed: ["checking_case", "preparing_decision"].includes(stage),
    caseChecked: stage === "preparing_decision",
    decisionPrepared: false,
  };
  if (session.report_status === "delayed" || slow) {
    return {
      phase: "delayed",
      ...stageCompletion,
    };
  }
  return {
    phase:
      stage === "reviewing" ||
      stage === "checking_case" ||
      stage === "preparing_decision"
        ? stage
        : stage === "queued"
          ? "queued"
          : "sealing",
    ...stageCompletion,
  };
}
