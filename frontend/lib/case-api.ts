export type IdTokenAccessor = (forceRefresh?: boolean) => Promise<string>;

export type DocumentStatus =
  | "queued"
  | "extracting"
  | "done"
  | "needs_review"
  | "failed";

export type ExtractionStatus = "queued" | "running" | "succeeded" | "failed";

export type RealismLevel = "clean" | "standard" | "full_consulate";

export interface ApiErrorPayload {
  code?: string;
  message?: string;
  retryable?: boolean;
}

export class CaseApiError extends Error {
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
    this.name = "CaseApiError";
    this.code = code;
    this.retryable = retryable;
    this.status = status;
  }
}

export interface CaseDocument {
  id: string;
  filename: string;
  media_type: string;
  size_bytes: number;
  sha256?: string;
  page_count?: number | null;
  document_type?: string | null;
  status: DocumentStatus;
  latest_extraction_run_id?: string | null;
  latest_extraction?: {
    id?: string;
    status?: ExtractionStatus;
    error?: ApiErrorPayload | null;
  } | null;
}

export interface CaseClaim {
  currency?: string | null;
  entity_key?: string | null;
  id: string;
  field_key: string;
  operation?: "set" | "clear";
  value: unknown;
  confidence?: number | null;
  page?: number | null;
  provenance?: string | null;
  resolves_claim_ids?: string[];
  source_document_id?: string | null;
  source_excerpt?: string | null;
  verbatim?: string | null;
  display_label?: string | null;
  source?: {
    kind?: string;
    document_id?: string | null;
    extraction_run_id?: string | null;
    context?: string | null;
  } | null;
}

export interface CaseConflict {
  id?: string;
  field_key: string;
  entity_key?: string | null;
  conflict_fingerprint?: string;
  message?: string | null;
  claim_ids?: string[];
  claims?: CaseClaim[];
  options?: CaseConflictOption[];
  selected_claim_id?: string | null;
  status?: "unresolved" | "resolved";
}

export interface CaseConflictOption {
  claims: CaseClaim[];
  currency?: string | null;
  selected_claim_id: string;
  value: unknown;
}

export interface ResolveCaseConflictRequest {
  base_version: number;
  entity_key?: string | null;
  field_key: string;
  selected_claim_id: string;
}

export interface RecordCaseConflictExposureRequest {
  claim_ids: string[];
  entity_key?: string | null;
  field_key: string;
}

export interface CaseConflictExposure {
  id: string;
  case_file_id: string;
  case_file_version: number;
  claim_ids: string[];
  conflict_fingerprint: string;
  entity_key?: string | null;
  exposed_at: string;
  field_key: string;
}

export interface CaseFileSnapshot {
  id: string;
  version: number;
  visa_type: string;
  status: "draft" | "ready";
  completeness: number;
  data: Record<string, unknown>;
  intake_step?: number | null;
}

export interface CaseReviewResponse {
  case_file: CaseFileSnapshot;
  documents: CaseDocument[];
  claims: CaseClaim[];
  conflicts: CaseConflict[];
}

export interface CaseFieldUpdate {
  field_key: string;
  operation?: "set" | "clear";
  value?: string;
  source_context: "review" | "gap_fill";
  currency?: string | null;
  entity_key?: string | null;
  source_document_id?: string | null;
  resolves_claim_ids?: string[];
}

export interface PatchCaseFileRequest {
  base_version: number;
  updates: CaseFieldUpdate[];
  intake_step?: number;
}

export interface RebasedCasePatchResult {
  rebasedReview: CaseReviewResponse | null;
  snapshot: CaseFileSnapshot;
}

export interface UploadDocumentResponse {
  document: CaseDocument;
  extraction_run_id: string;
  case_file_id: string;
}

export interface ReextractDocumentResponse {
  document_id: string;
  extraction_run_id: string;
  status: "queued";
}

export interface DocumentPreviewResponse {
  url: string;
  expires_at: string;
}

export interface Persona {
  id: string;
  display_name: string;
  temperament: string;
  patience_label: string;
  patience_ms: number;
  provider_voices?: Record<string, string>;
}

export interface InterviewPreference {
  persona_id: string;
  realism_level: RealismLevel;
}

export interface PersonasResponse {
  personas: Persona[];
  preference?: InterviewPreference | null;
}

export interface InterviewPlanResponse {
  plan_id: string;
  session_id: string;
  status: "ready" | "pending";
}

export interface UploadOptions {
  declaredDocumentType?: string;
  idempotencyKey?: string;
  onProgress?: (progress: number) => void;
}

export interface CaseApi {
  getCurrentReview(): Promise<CaseReviewResponse>;
  recordConflictExposure(
    payload: RecordCaseConflictExposureRequest,
  ): Promise<CaseConflictExposure>;
  resolveConflict(payload: ResolveCaseConflictRequest): Promise<CaseReviewResponse>;
  patchCurrentCase(payload: PatchCaseFileRequest): Promise<CaseFileSnapshot>;
  finalizeCurrentCase(baseVersion: number): Promise<CaseFileSnapshot>;
  uploadDocument(file: File, options?: UploadOptions): Promise<UploadDocumentResponse>;
  getDocument(documentId: string): Promise<CaseDocument>;
  getDocumentPreview(documentId: string): Promise<DocumentPreviewResponse>;
  removeDocument(documentId: string, baseExtractionRunId: string): Promise<void>;
  reextractDocument(
    documentId: string,
    baseExtractionRunId: string,
  ): Promise<ReextractDocumentResponse>;
  updateDocumentType(
    documentId: string,
    documentType: string,
    baseExtractionRunId: string,
  ): Promise<ReextractDocumentResponse>;
  getPersonas(): Promise<PersonasResponse>;
  saveInterviewPreference(preference: InterviewPreference): Promise<InterviewPreference>;
  createInterviewPlan(preference: InterviewPreference): Promise<InterviewPlanResponse>;
  getInterviewPlan(planId: string): Promise<InterviewPlanResponse>;
}

export async function patchCurrentCaseWithVersionRebase(
  api: CaseApi,
  payload: PatchCaseFileRequest,
  maxRebases = 3,
): Promise<RebasedCasePatchResult> {
  let nextPayload = payload;
  let rebasedReview: CaseReviewResponse | null = null;

  for (let attempt = 0; ; attempt += 1) {
    try {
      return {
        rebasedReview,
        snapshot: await api.patchCurrentCase(nextPayload),
      };
    } catch (error) {
      if (
        !(error instanceof CaseApiError) ||
        error.code !== "case_version_conflict" ||
        attempt >= maxRebases
      ) {
        throw error;
      }
      rebasedReview = await api.getCurrentReview();
      nextPayload = {
        ...payload,
        base_version: rebasedReview.case_file.version,
      };
    }
  }
}

interface CaseApiOptions {
  baseUrl?: string;
  fetchImpl?: typeof fetch;
  getIdToken: IdTokenAccessor;
  xhrFactory?: () => XMLHttpRequest;
}

interface RequestOptions extends RequestInit {
  retryAuthentication?: boolean;
}

function normalizeBaseUrl(value: string | undefined): string {
  return (value ?? "").replace(/\/$/, "");
}

function errorPayload(value: unknown): ApiErrorPayload {
  if (!value || typeof value !== "object") {
    return {};
  }
  const record = value as Record<string, unknown>;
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

async function responseError(response: Response): Promise<CaseApiError> {
  let payload: ApiErrorPayload = {};
  try {
    payload = errorPayload(await response.json());
  } catch {
    // A proxy can replace the backend JSON body. Preserve the HTTP status.
  }
  return new CaseApiError({
    code:
      payload.code ??
      (response.status === 401
        ? "auth_required"
        : response.status === 403
          ? "forbidden"
          : "request_failed"),
    message:
      payload.message ??
      (response.status === 401
        ? "Your sign-in has expired. Sign in again to continue."
        : response.status === 403
          ? "This account cannot access that case file."
          : "The case service could not complete this request."),
    retryable: payload.retryable ?? response.status >= 500,
    status: response.status,
  });
}

function authError(error: unknown): CaseApiError {
  if (error instanceof CaseApiError) {
    return error;
  }
  return new CaseApiError({
    code: "auth_required",
    message: "Sign in to sync this case file.",
    status: 401,
  });
}

export function createCaseApi({
  baseUrl,
  fetchImpl = fetch,
  getIdToken,
  xhrFactory,
}: CaseApiOptions): CaseApi {
  const apiBase = normalizeBaseUrl(baseUrl);

  async function token(forceRefresh: boolean): Promise<string> {
    try {
      const value = (await getIdToken(forceRefresh)).trim();
      if (!value) {
        throw new Error("empty token");
      }
      return value;
    } catch (error) {
      throw authError(error);
    }
  }

  async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
    const { retryAuthentication = false, ...init } = options;
    let idToken = await token(false);
    const execute = () => {
      const headers = new Headers(init.headers);
      headers.set("Authorization", `Bearer ${idToken}`);
      return fetchImpl(`${apiBase}${path}`, { ...init, headers });
    };

    let response: Response;
    try {
      response = await execute();
      if (response.status === 401 && retryAuthentication) {
        idToken = await token(true);
        response = await execute();
      }
    } catch (error) {
      if (error instanceof CaseApiError) {
        throw error;
      }
      throw new CaseApiError({
        code: "network_error",
        message: "The case service is not reachable. Your draft is still on this device.",
        retryable: true,
      });
    }

    if (!response.ok) {
      throw await responseError(response);
    }
    if (response.status === 204) {
      return undefined as T;
    }
    return (await response.json()) as T;
  }

  async function uploadWithXhr(
    file: File,
    options: UploadOptions,
  ): Promise<UploadDocumentResponse> {
    const idToken = await token(false);
    const makeXhr =
      xhrFactory ??
      (() => {
        if (typeof XMLHttpRequest === "undefined") {
          throw new CaseApiError({
            code: "upload_unavailable",
            message: "This browser cannot upload documents.",
          });
        }
        return new XMLHttpRequest();
      });

    return new Promise((resolve, reject) => {
      let xhr: XMLHttpRequest;
      try {
        xhr = makeXhr();
      } catch (error) {
        reject(error);
        return;
      }
      xhr.open("POST", `${apiBase}/api/case-documents`);
      xhr.responseType = "json";
      xhr.setRequestHeader("Authorization", `Bearer ${idToken}`);
      xhr.setRequestHeader("X-Filename", file.name);
      xhr.setRequestHeader("Content-Type", file.type || "application/octet-stream");
      if (options.declaredDocumentType) {
        xhr.setRequestHeader("X-Declared-Document-Type", options.declaredDocumentType);
      }
      if (options.idempotencyKey) {
        xhr.setRequestHeader("Idempotency-Key", options.idempotencyKey);
      }
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) {
          options.onProgress?.(Math.min(99, Math.round((event.loaded / event.total) * 100)));
        }
      };
      xhr.onerror = () => {
        reject(
          new CaseApiError({
            code: "network_error",
            message: "The upload was interrupted. The file remains on this device.",
            retryable: true,
          }),
        );
      };
      xhr.onload = () => {
        const payload = xhr.response ?? errorPayload(xhr.responseText);
        if (xhr.status < 200 || xhr.status >= 300) {
          const parsed = errorPayload(payload);
          reject(
            new CaseApiError({
              code: parsed.code ?? (xhr.status === 401 ? "auth_required" : "upload_failed"),
              message: parsed.message ?? "The document could not be uploaded.",
              retryable: parsed.retryable ?? xhr.status >= 500,
              status: xhr.status,
            }),
          );
          return;
        }
        options.onProgress?.(100);
        resolve(payload as UploadDocumentResponse);
      };
      xhr.send(file);
    });
  }

  return {
    getCurrentReview: () =>
      request<CaseReviewResponse>("/api/case-files/current/review", {
        cache: "no-store",
        retryAuthentication: true,
      }),
    recordConflictExposure: async (payload) => {
      const response = await request<{ exposure: CaseConflictExposure }>(
        "/api/case-files/current/conflict-exposures",
        {
          body: JSON.stringify(payload),
          headers: { "Content-Type": "application/json" },
          method: "POST",
          retryAuthentication: true,
        },
      );
      return response.exposure;
    },
    resolveConflict: (payload) =>
      request<CaseReviewResponse>(
        "/api/case-files/current/conflict-resolutions",
        {
          body: JSON.stringify(payload),
          headers: { "Content-Type": "application/json" },
          method: "POST",
        },
      ),
    patchCurrentCase: (payload) =>
      request<CaseFileSnapshot>("/api/case-files/current", {
        body: JSON.stringify(payload),
        headers: { "Content-Type": "application/json" },
        method: "PATCH",
      }),
    finalizeCurrentCase: (baseVersion) =>
      request<CaseFileSnapshot>("/api/case-files/current/finalize", {
        body: JSON.stringify({ base_version: baseVersion }),
        headers: { "Content-Type": "application/json" },
        method: "POST",
      }),
    uploadDocument: (file, options = {}) => uploadWithXhr(file, options),
    getDocument: async (documentId) => {
      const response = await request<{ document: CaseDocument }>(
        `/api/case-documents/${encodeURIComponent(documentId)}`,
        {
          cache: "no-store",
          retryAuthentication: true,
        },
      );
      return response.document;
    },
    getDocumentPreview: (documentId) =>
      request<DocumentPreviewResponse>(
        `/api/case-documents/${encodeURIComponent(documentId)}/preview-url`,
        { cache: "no-store", retryAuthentication: true },
      ),
    removeDocument: (documentId, baseExtractionRunId) =>
      request<void>(`/api/case-documents/${encodeURIComponent(documentId)}`, {
        body: JSON.stringify({
          base_extraction_run_id: baseExtractionRunId,
        }),
        headers: { "Content-Type": "application/json" },
        method: "DELETE",
      }),
    reextractDocument: (documentId, baseExtractionRunId) =>
      request<ReextractDocumentResponse>(
        `/api/case-documents/${encodeURIComponent(documentId)}/re-extractions`,
        {
          body: JSON.stringify({
            base_extraction_run_id: baseExtractionRunId,
          }),
          headers: { "Content-Type": "application/json" },
          method: "POST",
        },
      ),
    updateDocumentType: (documentId, documentType, baseExtractionRunId) =>
      request<ReextractDocumentResponse>(
        `/api/case-documents/${encodeURIComponent(documentId)}/document-type`,
        {
          body: JSON.stringify({
            document_type: documentType,
            base_extraction_run_id: baseExtractionRunId,
          }),
          headers: { "Content-Type": "application/json" },
          method: "PATCH",
        },
      ),
    getPersonas: () =>
      request<PersonasResponse>("/api/personas", {
        cache: "no-store",
        retryAuthentication: true,
      }),
    saveInterviewPreference: (preference) =>
      request<InterviewPreference>("/api/users/me/interview-preferences", {
        body: JSON.stringify(preference),
        headers: { "Content-Type": "application/json" },
        method: "PATCH",
      }),
    createInterviewPlan: (preference) =>
      request<InterviewPlanResponse>("/api/interview-plans", {
        body: JSON.stringify({ ...preference, session_kind: "interview" }),
        headers: { "Content-Type": "application/json" },
        method: "POST",
      }),
    getInterviewPlan: (planId) =>
      request<InterviewPlanResponse>(
        `/api/interview-plans/${encodeURIComponent(planId)}`,
        { cache: "no-store", retryAuthentication: true },
      ),
  };
}

let configuredCaseApi: CaseApi | null = null;
const configurationListeners = new Set<(api: CaseApi | null) => void>();

export function configureCaseApiAuth(
  getIdToken: IdTokenAccessor,
  options: Omit<CaseApiOptions, "getIdToken"> = {},
): CaseApi {
  configuredCaseApi = createCaseApi({ ...options, getIdToken });
  for (const listener of configurationListeners) {
    listener(configuredCaseApi);
  }
  return configuredCaseApi;
}

export function clearCaseApiAuth(): void {
  configuredCaseApi = null;
  for (const listener of configurationListeners) {
    listener(null);
  }
}

export function getConfiguredCaseApi(): CaseApi | null {
  return configuredCaseApi;
}

export function subscribeToCaseApi(
  listener: (api: CaseApi | null) => void,
): () => void {
  configurationListeners.add(listener);
  return () => configurationListeners.delete(listener);
}
