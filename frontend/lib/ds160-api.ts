export type Ds160ValueKind = "text" | "date" | "boolean" | "json" | "money";

export const DS160_SCHEMA_CENSUS = {
  personal: [
    "personal.given_names",
    "personal.surname",
    "personal.date_of_birth",
    "personal.passport_country",
    "personal.passport_number",
  ],
  travel: [
    "travel.purpose",
    "travel.intended_arrival_date",
    "travel.intended_stay_duration",
    "travel.us_address",
  ],
  student_exchange: [
    "student_exchange.school_name",
    "student_exchange.course_of_study",
    "student_exchange.degree_level",
    "student_exchange.program_start_date",
    "student_exchange.sevis_id",
  ],
  contact: [
    "contact.name",
    "contact.organization",
    "contact.relationship",
  ],
  family: ["family.immediate_relatives_in_us"],
  work_education: [
    "work_education.primary_occupation",
    "work_education.current_employer",
    "work_education.employment_history",
    "work_education.education_history",
  ],
  funding: [
    "funding.payer_name",
    "funding.payer_relationship",
    "funding.payer_annual_income",
    "funding.liquid_funds",
    "funding.education_loan_sanctioned",
    "funding.scholarship",
  ],
  history: ["history.prior_us_travel", "history.prior_visa_refusals"],
  social: ["social.identifiers"],
  confirmation: [
    "confirmation.application_id",
    "confirmation.confirmation_number",
  ],
} as const;

export type Ds160JsonValue =
  | boolean
  | null
  | number
  | string
  | Ds160JsonValue[]
  | { [key: string]: Ds160JsonValue };

export interface Ds160FieldSpec {
  id: string;
  field_key: string;
  section_id: string;
  label: string;
  what: string;
  expected_format: string;
  example: string;
  ds160_item: string;
  document_sources: string[];
  value_kind: Ds160ValueKind;
  reconcile_field_key: string | null;
  required: boolean;
  editable: boolean;
}

export interface Ds160SectionSpec {
  id: string;
  title: string;
  description: string;
  fields: Ds160FieldSpec[];
}

export interface Ds160SchemaResponse {
  schema_version: number;
  disclaimer: string;
  sections: Ds160SectionSpec[];
}

export interface Ds160ClaimSource {
  kind: string;
  document_id: string | null;
  extraction_run_id: string | null;
  context: string | null;
}

export interface Ds160Claim {
  id: string;
  field_key: string;
  entity_key?: string | null;
  operation?: "set" | "clear";
  value: Ds160JsonValue;
  currency?: string | null;
  confidence?: number | null;
  page?: number | null;
  verbatim?: string | null;
  provenance?: string | null;
  source: Ds160ClaimSource;
  resolves_claim_ids?: string[];
}

export interface Ds160ConflictOption {
  value: Ds160JsonValue;
  currency: string | null;
  selected_claim_id: string;
  claims: Ds160Claim[];
}

export interface Ds160Conflict {
  field_key: string;
  entity_key?: string | null;
  claim_ids?: string[];
  conflict_fingerprint?: string;
  status: "unresolved" | "resolved";
  selected_claim_id?: string | null;
  claims: Ds160Claim[];
  options: Ds160ConflictOption[];
}

export interface Ds160FieldValue {
  value: Ds160JsonValue;
  currency: string | null;
  claim: Ds160Claim;
  receipts: Ds160Claim[];
}

export interface Ds160CurrentResponse {
  form: {
    id: string;
    case_file_id: string;
    schema_version: number;
  };
  case_version: number;
  status: "not_started" | "in_progress" | "complete";
  completion: number;
  disclaimer: string;
  values: Record<string, Ds160FieldValue>;
  conflicts: Ds160Conflict[];
}

export interface Ds160FieldUpdate {
  field_id: string;
  operation?: "set" | "clear";
  value?: Ds160JsonValue;
  currency?: string | null;
}

export interface PatchCurrentDs160Request {
  base_version: number;
  updates: Ds160FieldUpdate[];
}

interface Ds160RequestOptions {
  baseUrl?: string;
  fetchImpl?: typeof fetch;
  idToken: string;
  refreshIdToken?: () => Promise<string | null>;
  signal?: AbortSignal;
}

interface PatchCurrentDs160Options extends Ds160RequestOptions {
  payload: PatchCurrentDs160Request;
}

interface PatchWithVersionRebaseOptions extends PatchCurrentDs160Options {
  maxRebases?: number;
}

interface ErrorPayload {
  code?: string;
  message?: string;
  retryable?: boolean;
}

export class Ds160ApiError extends Error {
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
    this.name = "Ds160ApiError";
    this.code = code;
    this.retryable = retryable;
    this.status = status;
  }
}

function normalizeBaseUrl(value: string | undefined): string {
  return (value ?? "").replace(/\/$/, "");
}

function errorPayload(value: unknown): ErrorPayload {
  if (!isRecord(value)) return {};
  if (typeof value.detail === "string") {
    return { message: value.detail };
  }
  if (Array.isArray(value.detail)) {
    const first = value.detail.find(isRecord);
    return {
      message:
        first && typeof first.msg === "string" ? first.msg : undefined,
    };
  }
  const nested = isRecord(value.detail) ? value.detail : value;
  return {
    code: typeof nested.code === "string" ? nested.code : undefined,
    message: typeof nested.message === "string" ? nested.message : undefined,
    retryable:
      typeof nested.retryable === "boolean" ? nested.retryable : undefined,
  };
}

async function requestJson({
  baseUrl,
  fetchImpl = fetch,
  idToken,
  init,
  path,
  refreshIdToken,
  retryAuthentication = false,
}: Ds160RequestOptions & {
  init?: RequestInit;
  path: string;
  retryAuthentication?: boolean;
}): Promise<unknown> {
  let activeToken = idToken;
  const execute = () => {
    const headers = new Headers(init?.headers);
    headers.set("Authorization", `Bearer ${activeToken}`);
    return fetchImpl(`${normalizeBaseUrl(baseUrl)}${path}`, {
      ...init,
      headers,
    });
  };

  let response: Response;
  try {
    response = await execute();
  } catch {
    throw new Ds160ApiError({
      code: "network_error",
      message:
        "The DS-160 practice form is not reachable. Your saved case file is unchanged.",
      retryable: true,
    });
  }

  if (response.status === 401 && retryAuthentication && refreshIdToken) {
    let refreshed: string | null;
    try {
      refreshed = await refreshIdToken();
    } catch {
      throw new Ds160ApiError({
        code: "auth_required",
        message: "Your sign-in has expired. Sign in again to continue.",
        status: 401,
      });
    }
    if (refreshed?.trim()) {
      activeToken = refreshed.trim();
      try {
        response = await execute();
      } catch {
        throw new Ds160ApiError({
          code: "network_error",
          message:
            "The DS-160 practice form is not reachable. Your saved case file is unchanged.",
          retryable: true,
        });
      }
    }
  }

  const body = (await response.json().catch(() => null)) as unknown;
  if (!response.ok) {
    const payload = errorPayload(body);
    throw new Ds160ApiError({
      code:
        payload.code ??
        (response.status === 401
          ? "auth_required"
          : response.status === 403
            ? "forbidden"
            : "ds160_request_failed"),
      message:
        payload.message ??
        (response.status === 401
          ? "Your sign-in has expired. Sign in again to continue."
          : "The DS-160 practice form could not complete this request."),
      retryable: payload.retryable ?? response.status >= 500,
      status: response.status,
    });
  }
  return body;
}

export async function fetchDs160Schema({
  baseUrl,
  fetchImpl,
  idToken,
  refreshIdToken,
  signal,
}: Ds160RequestOptions): Promise<Ds160SchemaResponse> {
  const body = await requestJson({
    baseUrl,
    fetchImpl,
    idToken,
    init: { cache: "no-store", signal },
    path: "/api/ds160/schema",
    refreshIdToken,
    retryAuthentication: true,
  });
  if (!isDs160SchemaResponse(body)) {
    throw invalidResponseError();
  }
  return body;
}

export async function fetchCurrentDs160({
  baseUrl,
  fetchImpl,
  idToken,
  refreshIdToken,
  signal,
}: Ds160RequestOptions): Promise<Ds160CurrentResponse> {
  const body = await requestJson({
    baseUrl,
    fetchImpl,
    idToken,
    init: { cache: "no-store", signal },
    path: "/api/ds160/current",
    refreshIdToken,
    retryAuthentication: true,
  });
  if (!isDs160CurrentResponse(body)) {
    throw invalidResponseError();
  }
  return body;
}

export async function patchCurrentDs160({
  baseUrl,
  fetchImpl,
  idToken,
  payload,
  signal,
}: PatchCurrentDs160Options): Promise<Ds160CurrentResponse> {
  const body = await requestJson({
    baseUrl,
    fetchImpl,
    idToken,
    init: {
      body: JSON.stringify(payload),
      headers: { "Content-Type": "application/json" },
      method: "PATCH",
      signal,
    },
    path: "/api/ds160/current",
  });
  if (!isDs160CurrentResponse(body)) {
    throw invalidResponseError();
  }
  return body;
}

export async function patchCurrentDs160WithVersionRebase({
  baseUrl,
  fetchImpl,
  idToken,
  maxRebases = 2,
  payload,
  refreshIdToken,
  signal,
}: PatchWithVersionRebaseOptions): Promise<Ds160CurrentResponse> {
  let nextPayload = payload;

  for (let attempt = 0; ; attempt += 1) {
    try {
      return await patchCurrentDs160({
        baseUrl,
        fetchImpl,
        idToken,
        payload: nextPayload,
        signal,
      });
    } catch (error) {
      if (
        !(error instanceof Ds160ApiError) ||
        error.code !== "case_version_conflict" ||
        attempt >= maxRebases
      ) {
        throw error;
      }
      const current = await fetchCurrentDs160({
        baseUrl,
        fetchImpl,
        idToken,
        refreshIdToken,
        signal,
      });
      nextPayload = { ...payload, base_version: current.case_version };
    }
  }
}

function invalidResponseError(): Ds160ApiError {
  return new Ds160ApiError({
    code: "invalid_ds160_response",
    message: "The DS-160 practice form returned an invalid response.",
    retryable: true,
    status: 502,
  });
}

function isDs160SchemaResponse(value: unknown): value is Ds160SchemaResponse {
  if (
    !isRecord(value) ||
    !isPositiveInteger(value.schema_version) ||
    !isNonEmptyString(value.disclaimer) ||
    !Array.isArray(value.sections) ||
    !value.sections.every(isDs160SectionSpec)
  ) {
    return false;
  }
  return hasCompleteDs160SchemaCensus(value.sections);
}

function isDs160SectionSpec(value: unknown): value is Ds160SectionSpec {
  return (
    isRecord(value) &&
    isNonEmptyString(value.id) &&
    isNonEmptyString(value.title) &&
    isNonEmptyString(value.description) &&
    Array.isArray(value.fields) &&
    value.fields.every(isDs160FieldSpec) &&
    value.fields.every((field) => field.section_id === value.id)
  );
}

function hasCompleteDs160SchemaCensus(
  sections: readonly Ds160SectionSpec[],
): boolean {
  const expectedSections = Object.entries(DS160_SCHEMA_CENSUS);
  if (sections.length !== expectedSections.length) return false;
  const sectionsById = new Map(sections.map((section) => [section.id, section]));
  if (sectionsById.size !== sections.length) return false;

  return expectedSections.every(([sectionId, expectedFieldIds]) => {
    const section = sectionsById.get(sectionId);
    if (!section || section.fields.length !== expectedFieldIds.length) return false;
    const actualFieldIds = new Set(section.fields.map((field) => field.id));
    return (
      actualFieldIds.size === section.fields.length &&
      expectedFieldIds.every((fieldId) => actualFieldIds.has(fieldId))
    );
  });
}

function isDs160FieldSpec(value: unknown): value is Ds160FieldSpec {
  return (
    isRecord(value) &&
    isNonEmptyString(value.id) &&
    value.field_key === `ds160.${value.id}` &&
    isNonEmptyString(value.section_id) &&
    isNonEmptyString(value.label) &&
    isNonEmptyString(value.what) &&
    isNonEmptyString(value.expected_format) &&
    isNonEmptyString(value.example) &&
    isNonEmptyString(value.ds160_item) &&
    Array.isArray(value.document_sources) &&
    value.document_sources.every(isNonEmptyString) &&
    isDs160ValueKind(value.value_kind) &&
    (value.reconcile_field_key === null ||
      isNonEmptyString(value.reconcile_field_key)) &&
    typeof value.required === "boolean" &&
    typeof value.editable === "boolean"
  );
}

function isDs160CurrentResponse(value: unknown): value is Ds160CurrentResponse {
  if (!isRecord(value) || !isRecord(value.form) || !isRecord(value.values)) {
    return false;
  }
  return (
    isNonEmptyString(value.form.id) &&
    isNonEmptyString(value.form.case_file_id) &&
    isPositiveInteger(value.form.schema_version) &&
    Number.isInteger(value.case_version) &&
    Number(value.case_version) >= 0 &&
    (value.status === "not_started" ||
      value.status === "in_progress" ||
      value.status === "complete") &&
    Number.isInteger(value.completion) &&
    Number(value.completion) >= 0 &&
    Number(value.completion) <= 100 &&
    isNonEmptyString(value.disclaimer) &&
    Object.values(value.values).every(isDs160FieldValue) &&
    Array.isArray(value.conflicts) &&
    value.conflicts.every(isDs160Conflict)
  );
}

function isDs160FieldValue(value: unknown): value is Ds160FieldValue {
  return (
    isRecord(value) &&
    isJsonValue(value.value) &&
    (value.currency === null || typeof value.currency === "string") &&
    isDs160Claim(value.claim) &&
    Array.isArray(value.receipts) &&
    value.receipts.every(isDs160Claim)
  );
}

function isDs160Conflict(value: unknown): value is Ds160Conflict {
  return (
    isRecord(value) &&
    isNonEmptyString(value.field_key) &&
    (value.entity_key === undefined ||
      value.entity_key === null ||
      typeof value.entity_key === "string") &&
    (value.claim_ids === undefined ||
      (Array.isArray(value.claim_ids) && value.claim_ids.every(isNonEmptyString))) &&
    (value.status === "unresolved" || value.status === "resolved") &&
    (value.selected_claim_id === undefined ||
      value.selected_claim_id === null ||
      isNonEmptyString(value.selected_claim_id)) &&
    Array.isArray(value.claims) &&
    value.claims.every(isDs160Claim) &&
    Array.isArray(value.options) &&
    value.options.every(isDs160ConflictOption)
  );
}

function isDs160ConflictOption(value: unknown): value is Ds160ConflictOption {
  return (
    isRecord(value) &&
    isJsonValue(value.value) &&
    (value.currency === null || typeof value.currency === "string") &&
    isNonEmptyString(value.selected_claim_id) &&
    Array.isArray(value.claims) &&
    value.claims.every(isDs160Claim)
  );
}

function isDs160Claim(value: unknown): value is Ds160Claim {
  if (!isRecord(value) || !isRecord(value.source)) return false;
  const validClaim =
    isNonEmptyString(value.id) &&
    isNonEmptyString(value.field_key) &&
    (value.entity_key === undefined ||
      value.entity_key === null ||
      typeof value.entity_key === "string") &&
    isJsonValue(value.value) &&
    (value.currency === undefined ||
      value.currency === null ||
      typeof value.currency === "string") &&
    (value.confidence === undefined ||
      value.confidence === null ||
      typeof value.confidence === "number") &&
    (value.page === undefined ||
      value.page === null ||
      Number.isInteger(value.page)) &&
    (value.verbatim === undefined ||
      value.verbatim === null ||
      typeof value.verbatim === "string") &&
    (value.provenance === undefined ||
      value.provenance === null ||
      typeof value.provenance === "string") &&
    isNonEmptyString(value.source.kind) &&
    (value.source.document_id === null ||
      typeof value.source.document_id === "string") &&
    (value.source.extraction_run_id === null ||
      typeof value.source.extraction_run_id === "string") &&
    (value.source.context === null ||
      typeof value.source.context === "string");
  if (!validClaim) return false;
  if (value.source.kind !== "ds160_extracted") return true;
  return (
    isNonEmptyString(value.source.document_id) &&
    isNonEmptyString(value.source.extraction_run_id) &&
    Number.isInteger(value.page) &&
    Number(value.page) > 0 &&
    isNonEmptyString(value.verbatim)
  );
}

function isDs160ValueKind(value: unknown): value is Ds160ValueKind {
  return (
    value === "text" ||
    value === "date" ||
    value === "boolean" ||
    value === "json" ||
    value === "money"
  );
}

function isJsonValue(value: unknown): value is Ds160JsonValue {
  if (
    value === null ||
    typeof value === "boolean" ||
    typeof value === "string"
  ) {
    return true;
  }
  if (typeof value === "number") return Number.isFinite(value);
  if (Array.isArray(value)) return value.every(isJsonValue);
  if (!isRecord(value)) return false;
  return Object.values(value).every(isJsonValue);
}

function isPositiveInteger(value: unknown): value is number {
  return Number.isInteger(value) && Number(value) > 0;
}

function isNonEmptyString(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
