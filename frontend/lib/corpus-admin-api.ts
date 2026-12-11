export type CorpusConfidenceTier = "high" | "medium" | "low";
export type CorpusDirection = "raises" | "lowers";
export type CorpusOutcomeKind =
  | "approved"
  | "refused_214b"
  | "refused_other"
  | "ap";

export type CorpusIdTokenAccessor = (
  forceRefresh?: boolean,
) => Promise<string | null>;

export type CorpusPipelineRunSummary = Readonly<{
  completed_at?: string | null;
  cost_microusd?: number;
  counters?: Readonly<Record<string, unknown>>;
  id: string;
  run_kind?: string;
  started_at?: string;
  status: string;
}>;

export type CorpusSummary = Readonly<{
  active_heuristic_count: number;
  active_question_count: number;
  extracted_post_count: number;
  heuristic_count: number;
  killed_heuristic_count: number;
  latest_pipeline_run: CorpusPipelineRunSummary | null;
  medium_high_heuristic_count: number;
  outcome_count: number;
  post_count: number;
  question_count: number;
  raw_question_count: number;
  tip_count: number;
  [key: string]: unknown;
}>;

export type CorpusPagedResponse<T> = Readonly<{
  items: readonly T[];
  page: number;
  page_size: number;
  total: number;
}>;

export type CorpusPost = Readonly<{
  comment_count: number;
  extracted_at: string | null;
  extraction_attempts: number;
  extraction_status: string;
  harvest_date: string;
  id: string;
  last_harvested_at: string;
  pii_scrub_version: string;
  post_type: string;
  relevance_score: number | string;
  sanitized_text: string;
  score: number;
  source_id: string;
  source_metadata: Readonly<Record<string, unknown>>;
  source_created_at: string;
  source_platform: string;
  source_url: string;
  subreddit: string | null;
  title: string;
  top_comments: readonly Readonly<Record<string, unknown>>[];
}>;

export type CorpusQuestionEvidence = Readonly<{
  consulate: string | null;
  evidence_quote: string;
  id: string;
  post_date: string;
  source_post_id: string;
  source_url: string;
  typical_position: string;
}>;

export type CorpusQuestion = Readonly<{
  active: boolean;
  canonical_question: string;
  created_at?: string;
  era_distribution: Readonly<Record<string, unknown>>;
  evidence: readonly CorpusQuestionEvidence[];
  evidence_count: number;
  followup_distribution: Readonly<Record<string, unknown>>;
  frequency_count: number;
  id: string;
  phrasing_variants: readonly string[];
  position_distribution: Readonly<Record<string, unknown>>;
  question_bank_entry_id: string | null;
  question_bank_version: number | null;
  source_post_count: number;
  topic: string;
  updated_at?: string;
  version: number;
  visa_type: string;
  weighted_frequency: number | string;
}>;

export type CorpusHeuristicEvidence = Readonly<{
  evidence_quotes: readonly string[];
  id?: string;
  post_date: string;
  post_outcome: string | null;
  profile_conditions: Readonly<Record<string, unknown>>;
  source_kind: string;
  source_url: string;
  trigger_pattern: Readonly<Record<string, unknown>>;
}>;

export type CorpusHeuristic = Readonly<{
  automated_confidence_tier: CorpusConfidenceTier;
  claim: string;
  confidence_tier: CorpusConfidenceTier;
  corroboration_count: number;
  created_at?: string;
  curated_at: string | null;
  direction: CorpusDirection;
  direction_consistency: number | string;
  era_distribution: Readonly<Record<string, unknown>>;
  evidence: readonly CorpusHeuristicEvidence[];
  evidence_count: number;
  id: string;
  kill_reason: string | null;
  killed: boolean;
  manual_tier_override: CorpusConfidenceTier | null;
  profile_conditions: Readonly<Record<string, unknown>>;
  source_kind_counts: Readonly<Record<string, unknown>>;
  source_post_count: number;
  topic: string;
  trigger_pattern: Readonly<Record<string, unknown>>;
  updated_at?: string;
}>;

export type CorpusTip = Readonly<{
  advice: string;
  applies_to_profile: Readonly<Record<string, unknown>>;
  evidence_quotes: readonly string[];
  id: string;
  post_date: string;
  quality_signals: Readonly<Record<string, unknown>>;
  source_post_id?: string;
  source_url: string;
  topic: string;
}>;

export type CorpusOutcome = Readonly<{
  consulate: string | null;
  duration_hint: string | null;
  evidence_quote: string;
  id: string;
  interview_month: string | null;
  outcome: CorpusOutcomeKind;
  post_date: string;
  profile_sketch: Readonly<Record<string, unknown>>;
  refusal_reason_stated: string | null;
  security_questions_present: boolean;
  source_post_id?: string;
  source_url: string;
}>;

export type CorpusPageQuery = Readonly<{
  page?: number;
  pageSize?: number;
  q?: string;
}>;

export type CorpusPostQuery = CorpusPageQuery &
  Readonly<{
    createdFrom?: string;
    createdTo?: string;
    extractionStatus?: string;
    postType?: string;
    sourcePlatform?: string;
    subreddit?: string;
  }>;

export type CorpusQuestionQuery = CorpusPageQuery &
  Readonly<{
    active?: boolean;
    evidenceLimit?: number;
    topic?: string;
  }>;

export type CorpusHeuristicQuery = CorpusPageQuery &
  Readonly<{
    confidenceTier?: CorpusConfidenceTier;
    direction?: CorpusDirection;
    evidenceLimit?: number;
    killed?: boolean;
    topic?: string;
  }>;

export type CorpusTipQuery = CorpusPageQuery &
  Readonly<{
    postFrom?: string;
    postTo?: string;
    topic?: string;
  }>;

export type CorpusOutcomeQuery = CorpusPageQuery &
  Readonly<{
    consulate?: string;
    interviewFrom?: string;
    interviewTo?: string;
    outcome?: CorpusOutcomeKind;
    securityQuestionsPresent?: boolean;
  }>;

export interface CorpusAdminApi {
  getSummary(signal?: AbortSignal): Promise<CorpusSummary>;
  listHeuristics(
    query?: CorpusHeuristicQuery,
    signal?: AbortSignal,
  ): Promise<CorpusPagedResponse<CorpusHeuristic>>;
  listOutcomes(
    query?: CorpusOutcomeQuery,
    signal?: AbortSignal,
  ): Promise<CorpusPagedResponse<CorpusOutcome>>;
  listPosts(
    query?: CorpusPostQuery,
    signal?: AbortSignal,
  ): Promise<CorpusPagedResponse<CorpusPost>>;
  listQuestions(
    query?: CorpusQuestionQuery,
    signal?: AbortSignal,
  ): Promise<CorpusPagedResponse<CorpusQuestion>>;
  listTips(
    query?: CorpusTipQuery,
    signal?: AbortSignal,
  ): Promise<CorpusPagedResponse<CorpusTip>>;
  setHeuristicKilled(
    heuristicId: string,
    killed: boolean,
    reason: string,
  ): Promise<CorpusHeuristic>;
  setHeuristicTier(
    heuristicId: string,
    confidenceTier: CorpusConfidenceTier,
  ): Promise<CorpusHeuristic>;
  setQuestionActive(
    questionId: string,
    active: boolean,
  ): Promise<CorpusQuestion>;
}

export class CorpusAdminApiError extends Error {
  readonly code: string;
  readonly retryable: boolean;
  readonly status: number;

  constructor({
    code,
    message,
    retryable = false,
    status = 0,
  }: Readonly<{
    code: string;
    message: string;
    retryable?: boolean;
    status?: number;
  }>) {
    super(message);
    this.name = "CorpusAdminApiError";
    this.code = code;
    this.retryable = retryable;
    this.status = status;
  }
}

type CorpusAdminApiOptions = Readonly<{
  baseUrl?: string;
  fetchImpl?: typeof fetch;
  getIdToken: CorpusIdTokenAccessor;
}>;

type ApiErrorBody = Readonly<{
  code?: string;
  message?: string;
  retryable?: boolean;
}>;

function normalizedBaseUrl(value: string | undefined): string {
  return (value ?? "").replace(/\/$/, "");
}

function apiErrorBody(value: unknown): ApiErrorBody {
  if (!value || typeof value !== "object") return {};
  const record = value as Record<string, unknown>;
  const detail =
    record.detail && typeof record.detail === "object"
      ? (record.detail as Record<string, unknown>)
      : record;
  return {
    code: typeof detail.code === "string" ? detail.code : undefined,
    message: typeof detail.message === "string" ? detail.message : undefined,
    retryable:
      typeof detail.retryable === "boolean" ? detail.retryable : undefined,
  };
}

async function responseError(response: Response): Promise<CorpusAdminApiError> {
  let body: ApiErrorBody = {};
  try {
    body = apiErrorBody(await response.json());
  } catch {
    // Proxies can replace a structured backend response. Keep the HTTP status.
  }
  const forbidden = response.status === 403;
  const unauthorized = response.status === 401;
  return new CorpusAdminApiError({
    code:
      body.code ??
      (unauthorized
        ? "auth_required"
        : forbidden
          ? "superadmin_required"
          : "corpus_admin_request_failed"),
    message:
      body.message ??
      (unauthorized
        ? "Your administrator session has expired. Sign in again to continue."
        : forbidden
          ? "This account cannot curate the corpus."
          : "The corpus service could not complete this request."),
    retryable: body.retryable ?? response.status >= 500,
    status: response.status,
  });
}

function networkError(): CorpusAdminApiError {
  return new CorpusAdminApiError({
    code: "network_error",
    message: "The corpus service is not reachable. No curation change was made.",
    retryable: true,
  });
}

function queryString(entries: ReadonlyArray<readonly [string, unknown]>): string {
  const params = new URLSearchParams();
  for (const [key, value] of entries) {
    if (value === undefined || value === null || value === "") continue;
    params.set(key, String(value));
  }
  const serialized = params.toString();
  return serialized ? `?${serialized}` : "";
}

export function createCorpusAdminApi({
  baseUrl,
  fetchImpl = fetch,
  getIdToken,
}: CorpusAdminApiOptions): CorpusAdminApi {
  const apiBase = normalizedBaseUrl(baseUrl);
  const corpusBase = `${apiBase}/api/admin/corpus`;

  async function requiredToken(forceRefresh: boolean): Promise<string> {
    try {
      const value = (await getIdToken(forceRefresh))?.trim();
      if (value) return value;
    } catch {
      // Normalize provider failures into the same API-facing auth error.
    }
    throw new CorpusAdminApiError({
      code: "auth_required",
      message: "Your administrator session could not be verified.",
      status: 401,
    });
  }

  async function request<T>(
    path: string,
    init: RequestInit,
    retryReadAuthentication: boolean,
  ): Promise<T> {
    let idToken = await requiredToken(false);
    const execute = async (): Promise<Response> => {
      const headers = new Headers(init.headers);
      headers.set("Accept", "application/json");
      headers.set("Authorization", `Bearer ${idToken}`);
      try {
        return await fetchImpl(`${corpusBase}${path}`, {
          cache: "no-store",
          ...init,
          headers,
        });
      } catch {
        throw networkError();
      }
    };

    let response = await execute();
    if (response.status === 401 && retryReadAuthentication) {
      idToken = await requiredToken(true);
      response = await execute();
    }
    if (!response.ok) throw await responseError(response);
    return (await response.json()) as T;
  }

  function read<T>(path: string, signal?: AbortSignal): Promise<T> {
    return request<T>(path, { method: "GET", signal }, true);
  }

  function write<T>(
    path: string,
    method: "PATCH" | "POST",
    body: unknown,
  ): Promise<T> {
    return request<T>(
      path,
      {
        body: JSON.stringify(body),
        headers: { "Content-Type": "application/json" },
        method,
      },
      false,
    );
  }

  return {
    getSummary: (signal) => read<CorpusSummary>("/summary", signal),
    listPosts: (query = {}, signal) =>
      read<CorpusPagedResponse<CorpusPost>>(
        `/posts${queryString([
          ["page", query.page],
          ["page_size", query.pageSize],
          ["q", query.q?.trim()],
          ["post_type", query.postType],
          ["subreddit", query.subreddit?.trim()],
          ["extraction_status", query.extractionStatus],
          ["source_platform", query.sourcePlatform],
          ["created_from", query.createdFrom],
          ["created_to", query.createdTo],
        ])}`,
        signal,
      ),
    listQuestions: (query = {}, signal) =>
      read<CorpusPagedResponse<CorpusQuestion>>(
        `/questions${queryString([
          ["page", query.page],
          ["page_size", query.pageSize],
          ["q", query.q?.trim()],
          ["topic", query.topic?.trim()],
          ["active", query.active],
          ["evidence_limit", query.evidenceLimit],
        ])}`,
        signal,
      ),
    listHeuristics: (query = {}, signal) =>
      read<CorpusPagedResponse<CorpusHeuristic>>(
        `/heuristics${queryString([
          ["page", query.page],
          ["page_size", query.pageSize],
          ["q", query.q?.trim()],
          ["topic", query.topic?.trim()],
          ["confidence_tier", query.confidenceTier],
          ["direction", query.direction],
          ["killed", query.killed],
          ["evidence_limit", query.evidenceLimit],
        ])}`,
        signal,
      ),
    listTips: (query = {}, signal) =>
      read<CorpusPagedResponse<CorpusTip>>(
        `/tips${queryString([
          ["page", query.page],
          ["page_size", query.pageSize],
          ["q", query.q?.trim()],
          ["topic", query.topic?.trim()],
          ["post_from", query.postFrom],
          ["post_to", query.postTo],
        ])}`,
        signal,
      ),
    listOutcomes: (query = {}, signal) =>
      read<CorpusPagedResponse<CorpusOutcome>>(
        `/outcomes${queryString([
          ["page", query.page],
          ["page_size", query.pageSize],
          ["outcome", query.outcome],
          ["consulate", query.consulate?.trim()],
          ["security_questions_present", query.securityQuestionsPresent],
          ["interview_from", query.interviewFrom],
          ["interview_to", query.interviewTo],
        ])}`,
        signal,
      ),
    setHeuristicTier: (heuristicId, confidenceTier) =>
      write<CorpusHeuristic>(
        `/heuristics/${encodeURIComponent(heuristicId)}`,
        "PATCH",
        { confidence_tier: confidenceTier },
      ),
    setHeuristicKilled: (heuristicId, killed, reason) =>
      write<CorpusHeuristic>(
        `/heuristics/${encodeURIComponent(heuristicId)}/kill`,
        "POST",
        { killed, reason: reason.trim() },
      ),
    setQuestionActive: (questionId, active) =>
      write<CorpusQuestion>(
        `/questions/${encodeURIComponent(questionId)}`,
        "PATCH",
        { active },
      ),
  };
}
