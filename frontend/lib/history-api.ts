export type InterviewHistoryVerdict = "approved" | "refused_214b";

export interface InterviewHistoryItem {
  session_id: string;
  session_status: string;
  report_status: string | null;
  started_at: string;
  ended_at: string;
  persona: string;
  duration_ms: number;
  score: number | null;
  verdict: InterviewHistoryVerdict | null;
  report_path: string | null;
  replay_path: string | null;
}

export interface InterviewHistoryPage {
  items: InterviewHistoryItem[];
  next_cursor: string | null;
}

export class InterviewHistoryError extends Error {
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
    this.name = "InterviewHistoryError";
    this.code = code;
    this.retryable = retryable;
    this.status = status;
  }
}

interface FetchInterviewHistoryOptions {
  cursor?: string | null;
  fetchImpl?: typeof fetch;
  idToken: string;
  limit?: number;
  signal?: AbortSignal;
}

interface ErrorPayload {
  code?: string;
  message?: string;
  retryable?: boolean;
}

export async function fetchInterviewHistory({
  cursor,
  fetchImpl = fetch,
  idToken,
  limit = 20,
  signal,
}: FetchInterviewHistoryOptions): Promise<InterviewHistoryPage> {
  if (!Number.isInteger(limit) || limit < 1 || limit > 100) {
    throw new InterviewHistoryError({
      code: "invalid_history_limit",
      message: "Interview history page size must be between 1 and 100.",
      status: 400,
    });
  }
  const query = new URLSearchParams({ limit: String(limit) });
  if (cursor) query.set("cursor", cursor);
  const response = await fetchImpl(`/api/interview-sessions?${query}`, {
    cache: "no-store",
    headers: { Authorization: `Bearer ${idToken}` },
    signal,
  });
  const body = (await response.json().catch(() => null)) as unknown;
  if (!response.ok) {
    const payload = errorPayload(body);
    throw new InterviewHistoryError({
      code: payload.code ?? "history_load_failed",
      message: payload.message ?? "We could not load your interview history.",
      retryable: payload.retryable ?? response.status >= 500,
      status: response.status,
    });
  }
  if (!isInterviewHistoryPage(body)) {
    throw new InterviewHistoryError({
      code: "invalid_history_response",
      message: "The interview history response was invalid.",
      retryable: true,
      status: 502,
    });
  }
  return body;
}

function errorPayload(body: unknown): ErrorPayload {
  if (!isRecord(body)) return {};
  const nested = isRecord(body.detail) ? body.detail : body;
  return {
    code: typeof nested.code === "string" ? nested.code : undefined,
    message: typeof nested.message === "string" ? nested.message : undefined,
    retryable:
      typeof nested.retryable === "boolean" ? nested.retryable : undefined,
  };
}

function isInterviewHistoryPage(value: unknown): value is InterviewHistoryPage {
  return (
    isRecord(value) &&
    Array.isArray(value.items) &&
    value.items.every(isInterviewHistoryItem) &&
    (value.next_cursor === null || typeof value.next_cursor === "string")
  );
}

function isInterviewHistoryItem(value: unknown): value is InterviewHistoryItem {
  if (!isRecord(value)) return false;
  return (
    isNonEmptyString(value.session_id) &&
    isNonEmptyString(value.session_status) &&
    (value.report_status === null || isNonEmptyString(value.report_status)) &&
    isTimestamp(value.started_at) &&
    isTimestamp(value.ended_at) &&
    isNonEmptyString(value.persona) &&
    Number.isInteger(value.duration_ms) &&
    Number(value.duration_ms) >= 0 &&
    (value.score === null ||
      (Number.isInteger(value.score) && Number(value.score) >= 0 && Number(value.score) <= 100)) &&
    (value.verdict === null ||
      value.verdict === "approved" ||
      value.verdict === "refused_214b") &&
    isOptionalAppPath(value.report_path) &&
    isOptionalAppPath(value.replay_path)
  );
}

function isTimestamp(value: unknown): value is string {
  return isNonEmptyString(value) && Number.isFinite(Date.parse(value));
}

function isOptionalAppPath(value: unknown): value is string | null {
  return value === null || (isNonEmptyString(value) && value.startsWith("/") && !value.startsWith("//"));
}

function isNonEmptyString(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
