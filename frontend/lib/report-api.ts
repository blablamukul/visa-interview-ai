export type ReportSeverity = "critical" | "warning" | "good" | "audio_issue";
export type ReportDimensionKey =
  | "intent_to_return"
  | "financial_credibility"
  | "academic_purpose_credibility"
  | "consistency"
  | "delivery";
export type ReadinessBand =
  | "not_ready"
  | "borderline"
  | "nearly_ready"
  | "interview_ready";

export interface ReportReference {
  turn_id: string;
  start_ms: number;
  end_ms: number;
  audio_ref_id: string;
}

export interface AudioReference {
  id: string;
  turn_id: string;
  track: "caller" | "officer";
  start_ms: number;
  end_ms: number;
  peaks: number[];
  path: string;
}

export interface ReportFinding {
  id: string;
  severity: ReportSeverity;
  text: string;
  refs: ReportReference[];
  model_answer: string;
  drill_category: string;
  corpus_grounding?: ReportCorpusGrounding[];
}

export interface ReportCorpusGrounding {
  heuristic_id: string;
  corroboration_tier: "high" | "medium";
  direction: "raises" | "lowers";
  language: string;
}

export interface ReportDimension {
  key: ReportDimensionKey;
  score: number;
  weight: number;
  summary: string;
  findings: ReportFinding[];
}

export interface InterviewReport {
  schema_version: "report.v1";
  session_id: string;
  readiness_score: number;
  band: ReadinessBand;
  verdict: {
    outcome: "approved" | "refused_214b";
    framing: string;
    officer_note: string;
    turning_point_ref: ReportReference;
  };
  dimensions: ReportDimension[];
  traps: Array<{
    id: string;
    outcome: "passed" | "contradicted" | "unclear" | "not_observed";
    detail: string;
    applicant_statement: string;
    case_file_statement: string;
    refs: ReportReference[];
  }>;
  key_moments: Array<{
    type:
      | "officer_interruption"
      | "strong_answer"
      | "contradiction"
      | "long_hesitation";
    ref: ReportReference;
    text: string;
  }>;
  delivery_metrics: {
    avg_response_latency_ms: number;
    longest_response_latency_ms: number;
    avg_answer_duration_ms: number;
    filler_count: number;
    interruptions_received: number;
    barge_ins: number;
    longest_monologue_sec: number;
    dead_air_count: number;
    wpm: number;
  };
  drill_recommendations: Array<{
    category: string;
    reason: string;
    priority: number;
  }>;
  transcript: Array<{
    turn_id: string;
    sequence: number;
    role: "officer" | "user";
    transcript: string;
    start_ms: number;
    end_ms: number;
    interrupted: boolean;
    annotations: Array<{
      finding_id: string;
      severity: ReportSeverity;
      label: string;
    }>;
  }>;
  audio_refs: Record<string, AudioReference>;
  disclaimer: string;
  judge_meta: {
    provider: string;
    model: string;
    model_registry_version: number | null;
    prompt_key: string;
    prompt_version: number;
    rubric_key: string;
    rubric_version: number;
    attempts: number;
    input_tokens: number;
    output_tokens: number;
    cost_microusd: number;
    latency_ms: number;
  };
}

export class ReportApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(message: string, { status, code }: { status: number; code: string }) {
    super(message);
    this.name = "ReportApiError";
    this.status = status;
    this.code = code;
  }
}

export async function fetchInterviewReport({
  sessionId,
  idToken,
  fetchImpl = fetch,
}: {
  sessionId: string;
  idToken: string;
  fetchImpl?: typeof fetch;
}): Promise<InterviewReport> {
  const response = await fetchImpl(
    `/api/reports/${encodeURIComponent(sessionId)}`,
    {
      cache: "no-store",
      headers: { Authorization: `Bearer ${idToken}` },
    },
  );
  const body = (await response.json().catch(() => null)) as unknown;
  if (!response.ok) {
    throw reportError(response.status, body);
  }
  if (!isInterviewReport(body)) {
    throw new ReportApiError("The simulation report response was invalid.", {
      code: "invalid_report",
      status: 502,
    });
  }
  return body;
}

export async function fetchReportAudio({
  path,
  idToken,
  fetchImpl = fetch,
}: {
  path: string;
  idToken: string;
  fetchImpl?: typeof fetch;
}): Promise<Blob> {
  if (!path.startsWith("/api/reports/")) {
    throw new ReportApiError("The audio reference was invalid.", {
      code: "invalid_audio_reference",
      status: 400,
    });
  }
  const response = await fetchImpl(path, {
    cache: "no-store",
    headers: { Authorization: `Bearer ${idToken}` },
  });
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as unknown;
    throw reportError(response.status, body);
  }
  return response.blob();
}

export function reportReferenceForTurn(
  finding: ReportFinding,
  turnId: string,
): ReportReference | null {
  return (
    finding.refs.find((reference) => reference.turn_id === turnId) ??
    finding.refs[0] ??
    null
  );
}

const READINESS_BANDS = new Set<ReadinessBand>([
  "not_ready",
  "borderline",
  "nearly_ready",
  "interview_ready",
]);
const DIMENSION_KEYS = new Set<ReportDimensionKey>([
  "intent_to_return",
  "financial_credibility",
  "academic_purpose_credibility",
  "consistency",
  "delivery",
]);
const REPORT_SEVERITIES = new Set<ReportSeverity>([
  "critical",
  "warning",
  "good",
  "audio_issue",
]);
const VERDICT_OUTCOMES = new Set(["approved", "refused_214b"]);
const TRAP_OUTCOMES = new Set(["passed", "contradicted", "unclear", "not_observed"]);
const MOMENT_TYPES = new Set([
  "officer_interruption",
  "strong_answer",
  "contradiction",
  "long_hesitation",
]);

function isInterviewReport(value: unknown): value is InterviewReport {
  if (!isRecord(value)) return false;
  const audioRefs = audioReferenceMap(value.audio_refs);
  if (!audioRefs) return false;
  if (
    value.schema_version !== "report.v1" ||
    !isNonEmptyString(value.session_id) ||
    !isScore(value.readiness_score) ||
    !isReadinessBand(value.band) ||
    value.band !== readinessBandFor(value.readiness_score) ||
    !isVerdict(value.verdict, audioRefs) ||
    !isNonEmptyString(value.disclaimer) ||
    !isDeliveryMetrics(value.delivery_metrics) ||
    !isJudgeMeta(value.judge_meta)
  ) {
    return false;
  }
  if (
    !Array.isArray(value.dimensions) ||
    value.dimensions.length !== DIMENSION_KEYS.size ||
    !value.dimensions.every((dimension) => isDimension(dimension, audioRefs))
  ) {
    return false;
  }
  const dimensionKeys = new Set(
    value.dimensions.map((dimension) => (dimension as ReportDimension).key),
  );
  if (
    dimensionKeys.size !== DIMENSION_KEYS.size ||
    ![...DIMENSION_KEYS].every((key) => dimensionKeys.has(key))
  ) {
    return false;
  }
  if (
    !Array.isArray(value.traps) ||
    !value.traps.every((trap) => isTrap(trap, audioRefs)) ||
    !Array.isArray(value.key_moments) ||
    value.key_moments.length === 0 ||
    !value.key_moments.every((moment) => isKeyMoment(moment, audioRefs)) ||
    !Array.isArray(value.drill_recommendations) ||
    value.drill_recommendations.length === 0 ||
    !value.drill_recommendations.every(isDrillRecommendation) ||
    !Array.isArray(value.transcript) ||
    value.transcript.length === 0 ||
    !value.transcript.every(isTranscriptTurn)
  ) {
    return false;
  }
  const findingIds = new Set(
    value.dimensions.flatMap((dimension) =>
      (dimension as ReportDimension).findings.map((finding) => finding.id),
    ),
  );
  const annotatedFindingIds = new Set(
    value.transcript.flatMap((turn) =>
      (turn as InterviewReport["transcript"][number]).annotations.map(
        (annotation) => annotation.finding_id,
      ),
    ),
  );
  return (
    value.transcript.every((turn) =>
      (turn as InterviewReport["transcript"][number]).annotations.every((annotation) =>
        findingIds.has(annotation.finding_id),
      ),
    ) && [...findingIds].every((findingId) => annotatedFindingIds.has(findingId))
  );
}

function audioReferenceMap(value: unknown): Record<string, AudioReference> | null {
  if (!isRecord(value)) return null;
  const entries = Object.entries(value);
  if (entries.length === 0) return null;
  if (!entries.every(([id, reference]) => isAudioReference(reference, id))) return null;
  return value as Record<string, AudioReference>;
}

function isAudioReference(value: unknown, id: string): value is AudioReference {
  if (!isRecord(value)) return false;
  return (
    value.id === id &&
    isNonEmptyString(value.turn_id) &&
    (value.track === "caller" || value.track === "officer") &&
    isNonNegativeNumber(value.start_ms) &&
    isPositiveNumber(value.end_ms) &&
    value.end_ms > value.start_ms &&
    Array.isArray(value.peaks) &&
    value.peaks.length >= 8 &&
    value.peaks.length <= 96 &&
    value.peaks.every((peak) => Number.isInteger(peak) && peak >= 0 && peak <= 100) &&
    isNonEmptyString(value.path) &&
    value.path.startsWith("/api/reports/")
  );
}

function isReference(
  value: unknown,
  audioRefs: Record<string, AudioReference>,
): value is ReportReference {
  if (!isRecord(value)) return false;
  if (
    !isNonEmptyString(value.turn_id) ||
    !isNonNegativeNumber(value.start_ms) ||
    !isPositiveNumber(value.end_ms) ||
    value.end_ms <= value.start_ms ||
    !isNonEmptyString(value.audio_ref_id)
  ) {
    return false;
  }
  const audio = audioRefs[value.audio_ref_id];
  return (
    !!audio &&
    audio.turn_id === value.turn_id &&
    audio.start_ms === value.start_ms &&
    audio.end_ms === value.end_ms
  );
}

function isVerdict(
  value: unknown,
  audioRefs: Record<string, AudioReference>,
): value is InterviewReport["verdict"] {
  if (!isRecord(value)) return false;
  return (
    typeof value.outcome === "string" &&
    VERDICT_OUTCOMES.has(value.outcome) &&
    isNonEmptyString(value.framing) &&
    isNonEmptyString(value.officer_note) &&
    isReference(value.turning_point_ref, audioRefs)
  );
}

function isDimension(
  value: unknown,
  audioRefs: Record<string, AudioReference>,
): value is ReportDimension {
  if (!isRecord(value)) return false;
  return (
    typeof value.key === "string" &&
    DIMENSION_KEYS.has(value.key as ReportDimensionKey) &&
    isScore(value.score) &&
    isPositiveNumber(value.weight) &&
    value.weight <= 1 &&
    isNonEmptyString(value.summary) &&
    Array.isArray(value.findings) &&
    value.findings.length > 0 &&
    value.findings.every((finding) => isFinding(finding, audioRefs))
  );
}

function isFinding(
  value: unknown,
  audioRefs: Record<string, AudioReference>,
): value is ReportFinding {
  if (!isRecord(value)) return false;
  return (
    isNonEmptyString(value.id) &&
    isSeverity(value.severity) &&
    isNonEmptyString(value.text) &&
    Array.isArray(value.refs) &&
    value.refs.length > 0 &&
    value.refs.every((reference) => isReference(reference, audioRefs)) &&
    isNonEmptyString(value.model_answer) &&
    isNonEmptyString(value.drill_category) &&
    (value.corpus_grounding === undefined ||
      (Array.isArray(value.corpus_grounding) &&
        value.corpus_grounding.length <= 3 &&
        value.corpus_grounding.every(isCorpusGrounding)))
  );
}

function isCorpusGrounding(value: unknown): value is ReportCorpusGrounding {
  if (!isRecord(value)) return false;
  return (
    isNonEmptyString(value.heuristic_id) &&
    (value.corroboration_tier === "high" || value.corroboration_tier === "medium") &&
    (value.direction === "raises" || value.direction === "lowers") &&
    isNonEmptyString(value.language)
  );
}

function isTrap(
  value: unknown,
  audioRefs: Record<string, AudioReference>,
): value is InterviewReport["traps"][number] {
  if (!isRecord(value)) return false;
  const isKnownOutcome =
    typeof value.outcome === "string" && TRAP_OUTCOMES.has(value.outcome);
  return (
    isNonEmptyString(value.id) &&
    isKnownOutcome &&
    isNonEmptyString(value.detail) &&
    isNonEmptyString(value.applicant_statement) &&
    isNonEmptyString(value.case_file_statement) &&
    Array.isArray(value.refs) &&
    (value.outcome === "not_observed" || value.refs.length > 0) &&
    value.refs.every((reference) => isReference(reference, audioRefs))
  );
}

function isKeyMoment(
  value: unknown,
  audioRefs: Record<string, AudioReference>,
): value is InterviewReport["key_moments"][number] {
  if (!isRecord(value)) return false;
  return (
    typeof value.type === "string" &&
    MOMENT_TYPES.has(value.type) &&
    isReference(value.ref, audioRefs) &&
    isNonEmptyString(value.text)
  );
}

function isDeliveryMetrics(value: unknown): value is InterviewReport["delivery_metrics"] {
  if (!isRecord(value)) return false;
  return [
    "avg_response_latency_ms",
    "longest_response_latency_ms",
    "avg_answer_duration_ms",
    "filler_count",
    "interruptions_received",
    "barge_ins",
    "longest_monologue_sec",
    "dead_air_count",
    "wpm",
  ].every((key) => isNonNegativeNumber(value[key]));
}

function isDrillRecommendation(
  value: unknown,
): value is InterviewReport["drill_recommendations"][number] {
  if (!isRecord(value)) return false;
  return (
    isNonEmptyString(value.category) &&
    isNonEmptyString(value.reason) &&
    Number.isInteger(value.priority) &&
    (value.priority as number) >= 1
  );
}

function isTranscriptTurn(value: unknown): value is InterviewReport["transcript"][number] {
  if (!isRecord(value)) return false;
  return (
    isNonEmptyString(value.turn_id) &&
    isNonNegativeNumber(value.sequence) &&
    (value.role === "officer" || value.role === "user") &&
    typeof value.transcript === "string" &&
    isNonNegativeNumber(value.start_ms) &&
    isNonNegativeNumber(value.end_ms) &&
    value.end_ms >= value.start_ms &&
    typeof value.interrupted === "boolean" &&
    Array.isArray(value.annotations) &&
    value.annotations.every(isTranscriptAnnotation)
  );
}

function isTranscriptAnnotation(
  value: unknown,
): value is InterviewReport["transcript"][number]["annotations"][number] {
  if (!isRecord(value)) return false;
  return (
    isNonEmptyString(value.finding_id) &&
    isSeverity(value.severity) &&
    isNonEmptyString(value.label)
  );
}

function isJudgeMeta(value: unknown): value is InterviewReport["judge_meta"] {
  if (!isRecord(value)) return false;
  return (
    isNonEmptyString(value.provider) &&
    isNonEmptyString(value.model) &&
    (value.model_registry_version === null || isNonNegativeNumber(value.model_registry_version)) &&
    isNonEmptyString(value.prompt_key) &&
    isNonNegativeNumber(value.prompt_version) &&
    isNonEmptyString(value.rubric_key) &&
    isNonNegativeNumber(value.rubric_version) &&
    isPositiveNumber(value.attempts) &&
    isNonNegativeNumber(value.input_tokens) &&
    isNonNegativeNumber(value.output_tokens) &&
    isNonNegativeNumber(value.cost_microusd) &&
    isNonNegativeNumber(value.latency_ms)
  );
}

function readinessBandFor(score: number): ReadinessBand {
  if (score <= 39) return "not_ready";
  if (score <= 64) return "borderline";
  if (score <= 84) return "nearly_ready";
  return "interview_ready";
}

function isReadinessBand(value: unknown): value is ReadinessBand {
  return typeof value === "string" && READINESS_BANDS.has(value as ReadinessBand);
}

function isSeverity(value: unknown): value is ReportSeverity {
  return typeof value === "string" && REPORT_SEVERITIES.has(value as ReportSeverity);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function isNonEmptyString(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function isNonNegativeNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0;
}

function isPositiveNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value > 0;
}

function isScore(value: unknown): value is number {
  return Number.isInteger(value) && (value as number) >= 0 && (value as number) <= 100;
}

function reportError(status: number, body: unknown): ReportApiError {
  const record = body && typeof body === "object" ? (body as Record<string, unknown>) : {};
  const detail =
    record.detail && typeof record.detail === "object"
      ? (record.detail as Record<string, unknown>)
      : record;
  return new ReportApiError(
    typeof detail.message === "string"
      ? detail.message
      : "We could not load this simulation report.",
    {
      code: typeof detail.code === "string" ? detail.code : "report_request_failed",
      status,
    },
  );
}

export function formatReportTimestamp(milliseconds: number): string {
  const totalSeconds = Math.max(0, Math.round(milliseconds / 1_000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes}:${String(seconds).padStart(2, "0")}`;
}
