"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import type { User } from "firebase/auth";

import { useAuth } from "@/components/auth/auth-provider";
import {
  CaseApiError,
  getConfiguredCaseApi,
  patchCurrentCaseWithVersionRebase,
  subscribeToCaseApi,
  type CaseApi,
  type CaseFieldUpdate,
  type CaseReviewResponse,
} from "@/lib/case-api";

import { DocumentPreview } from "./document-preview";
import type { ConflictReviewExposure } from "./conflict-review";
import { GapFillStep } from "./gap-fill-step";
import {
  calculateLocalCompleteness,
  createGapFieldUpdates,
  createReviewSaveBatch,
  createInitialIntakeDraft,
  detectDocumentType,
  GAP_CHUNKS,
  intakeStorageKey,
  isValidCaseVersion,
  mergeConflictResolutionIntoDraft,
  mergeReviewIntoDraft,
  navigateIntakeDraft,
  parseStoredIntakeDraft,
  reconcileSavedReviewFields,
  reviewFieldForGapField,
  valueForField,
  type IntakeDocumentAction,
  type IntakeDocumentDraft,
  type IntakeDraft,
  type IntakeStep,
} from "./intake-state";
import { ProgressRail } from "./progress-rail";
import { ReviewStep } from "./review-step";
import { SummaryStep } from "./summary-step";
import { UploadStep } from "./upload-step";
import { WelcomeStep } from "./welcome-step";

type SyncState = "loading" | "local" | "synced" | "error";
type SaveState = "idle" | "saving" | "saved" | "error";

function localDocumentId(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return `local-${crypto.randomUUID()}`;
  }
  return `local-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

const PREVIEW_URL_EXPIRY_SAFETY_MS = 30_000;

export function createDocumentPreviewUrlResolver(
  now: () => number = Date.now,
): (
  activeApi: Pick<CaseApi, "getDocumentPreview">,
  documentId: string,
) => Promise<string> {
  const cachedByDocument = new Map<
    string,
    Readonly<{ expiresAtMs: number; url: string }>
  >();
  const pendingByDocument = new Map<string, Promise<string>>();

  return (activeApi, documentId) => {
    const cached = cachedByDocument.get(documentId);
    if (
      cached &&
      cached.expiresAtMs - PREVIEW_URL_EXPIRY_SAFETY_MS > now()
    ) {
      return Promise.resolve(cached.url);
    }

    const pending = pendingByDocument.get(documentId);
    if (pending) return pending;

    const request = activeApi
      .getDocumentPreview(documentId)
      .then((result) => {
        const expiresAtMs = Date.parse(result.expires_at);
        if (Number.isFinite(expiresAtMs)) {
          cachedByDocument.set(documentId, { expiresAtMs, url: result.url });
        }
        return result.url;
      })
      .finally(() => {
        if (pendingByDocument.get(documentId) === request) {
          pendingByDocument.delete(documentId);
        }
      });
    pendingByDocument.set(documentId, request);
    return request;
  };
}

async function fileSha256(file: File): Promise<string | null> {
  try {
    const digest = await window.crypto.subtle.digest(
      "SHA-256",
      await file.arrayBuffer(),
    );
    return Array.from(new Uint8Array(digest), (byte) =>
      byte.toString(16).padStart(2, "0"),
    ).join("");
  } catch {
    return null;
  }
}

function errorMessage(error: unknown): string {
  return error instanceof Error
    ? error.message
    : "The case service could not complete this request.";
}

function documentError(error: unknown): string {
  if (error instanceof CaseApiError && error.code === "auth_required") {
    return "Sign-in sync is not ready. The file remains on this device.";
  }
  return errorMessage(error);
}

function documentActionError(
  error: unknown,
  action: "delete" | "reextract",
): string {
  if (error instanceof CaseApiError) {
    if (error.code === "document_processing") {
      return action === "delete"
        ? "Wait for the current extraction to finish, then remove this file."
        : "An extraction is already running for this file. Check its status before trying again.";
    }
    if (error.code === "extraction_run_conflict") {
      return action === "delete"
        ? "This file changed before it could be removed. Check its latest status and try again."
        : "A newer extraction already exists. Check its latest status before running it again.";
    }
  }
  return errorMessage(error);
}

function IntakeLoading() {
  return (
    <div
      aria-label="Loading case intake…"
      className="page-enter max-w-[760px]"
      role="status"
    >
      <div className="h-4 w-24 rounded bg-line" />
      <div className="mt-5 h-10 w-full max-w-[560px] rounded bg-line" />
      <div className="mt-3 h-10 w-3/4 max-w-[420px] rounded bg-line" />
      <div className="mt-8 h-48 rounded-xl border border-line bg-surface" />
    </div>
  );
}

export function IntakeWizard() {
  const { user } = useAuth();

  return user ? (
    <AuthenticatedIntakeWizard key={user.uid} user={user} />
  ) : (
    <IntakeLoading />
  );
}

function AuthenticatedIntakeWizard({ user }: { user: User }) {
  const router = useRouter();
  const [draft, setDraft] = useState<IntakeDraft>(createInitialIntakeDraft);
  const [hydrated, setHydrated] = useState(false);
  const [api, setApi] = useState<CaseApi | null>(() => getConfiguredCaseApi());
  const [syncState, setSyncState] = useState<SyncState>("loading");
  const [reviewSaveState, setReviewSaveState] = useState<SaveState>("idle");
  const [gapSaveState, setGapSaveState] = useState<SaveState>("idle");
  const [finalizeState, setFinalizeState] = useState<SaveState>("idle");
  const [finalizeError, setFinalizeError] = useState<string | null>(null);
  const [documentActions, setDocumentActions] = useState<
    Record<string, IntakeDocumentAction | undefined>
  >({});
  const [preview, setPreview] = useState<{
    error: string | null;
    loading: boolean;
    open: boolean;
    page: number | null;
    url: string | null;
  }>({ error: null, loading: false, open: false, page: null, url: null });
  const [resolveDocumentPreviewUrl] = useState(
    createDocumentPreviewUrlResolver,
  );
  const draftRef = useRef(draft);
  const apiRef = useRef(api);
  const caseVersionRef = useRef(draft.caseVersion);
  const filesRef = useRef(new Map<string, File>());
  const patchQueueRef = useRef<Promise<void>>(Promise.resolve());
  const previewRequestIdRef = useRef(0);

  useEffect(() => {
    draftRef.current = draft;
  }, [draft]);

  useEffect(() => {
    apiRef.current = api;
  }, [api]);

  useEffect(() => {
    const restored = parseStoredIntakeDraft(
      window.localStorage.getItem(intakeStorageKey(user.uid)),
    );
    draftRef.current = restored;
    caseVersionRef.current = restored.caseVersion;
    setDraft(restored);
    setHydrated(true);
    return subscribeToCaseApi(setApi);
  }, [user.uid]);

  useEffect(() => {
    if (!hydrated) return;
    window.localStorage.setItem(
      intakeStorageKey(user.uid),
      JSON.stringify({ ...draft, updatedAt: new Date().toISOString() }),
    );
  }, [draft, hydrated, user.uid]);

  const refreshReview = useCallback(async (
    activeApi: CaseApi,
  ): Promise<CaseReviewResponse | null> => {
    setSyncState("loading");
    const versionBeforeRequest = caseVersionRef.current;
    try {
      const review = await activeApi.getCurrentReview();
      if (
        caseVersionRef.current !== versionBeforeRequest &&
        review.case_file.version < caseVersionRef.current
      ) {
        return null;
      }
      caseVersionRef.current = review.case_file.version;
      setDraft((current) => mergeReviewIntoDraft(current, review));
      setSyncState("synced");
      return review;
    } catch (error) {
      setSyncState(error instanceof CaseApiError && error.code === "auth_required" ? "local" : "error");
      return null;
    }
  }, []);

  useEffect(() => {
    if (!hydrated) return;
    if (!api) {
      setSyncState("local");
      return;
    }
    void refreshReview(api);
  }, [api, hydrated, refreshReview]);

  const enqueuePatch = useCallback(
    (updates: CaseFieldUpdate[], intakeStep?: IntakeStep): Promise<void> => {
      const task = patchQueueRef.current
        .catch(() => undefined)
        .then(async () => {
          const activeApi = apiRef.current;
          const baseVersion = caseVersionRef.current;
          const persistedIntakeStep = intakeStep
            ? (Math.max(intakeStep, draftRef.current.furthestStep) as IntakeStep)
            : undefined;
          if (!activeApi || !isValidCaseVersion(baseVersion)) {
            throw new CaseApiError({
              code: "auth_required",
              message: "Sign in to sync this case file.",
              status: 401,
            });
          }
          const { rebasedReview, snapshot } =
            await patchCurrentCaseWithVersionRebase(activeApi, {
              base_version: baseVersion,
              updates,
              ...(persistedIntakeStep ? { intake_step: persistedIntakeStep } : {}),
            });
          if (rebasedReview) {
            caseVersionRef.current = rebasedReview.case_file.version;
            setDraft((current) => mergeReviewIntoDraft(current, rebasedReview));
          }
          caseVersionRef.current = snapshot.version;
          setDraft((current) => ({
            ...current,
            caseFileId: snapshot.id,
            caseStatus: snapshot.status,
            caseVersion: snapshot.version,
            completeness:
              snapshot.completeness <= 1
                ? Math.round(snapshot.completeness * 100)
                : Math.round(snapshot.completeness),
          }));
          setSyncState("synced");
        });
      patchQueueRef.current = task.catch(() => undefined);
      return task;
    },
    [],
  );

  const goToStep = useCallback(
    (step: IntakeStep) => {
      const transition = navigateIntakeDraft(draftRef.current, step);
      draftRef.current = transition.draft;
      setDraft(transition.draft);
      if (
        transition.stepToPersist &&
        apiRef.current &&
        isValidCaseVersion(caseVersionRef.current)
      ) {
        void enqueuePatch([], transition.stepToPersist).catch(() =>
          setSyncState("error"),
        );
      }
      const reducedMotion = window.matchMedia(
        "(prefers-reduced-motion: reduce)",
      ).matches;
      window.scrollTo({ top: 0, behavior: reducedMotion ? "auto" : "smooth" });
    },
    [enqueuePatch],
  );

  const uploadOne = useCallback(async (documentId: string, file: File) => {
    const activeApi = apiRef.current;
    if (!activeApi) {
      setDraft((current) => ({
        ...current,
        documents: current.documents.map((document) =>
          document.id === documentId
            ? {
                ...document,
                status: "local",
                progress: 0,
                error: "Sign-in sync is not ready. The file remains on this device.",
              }
            : document,
        ),
      }));
      return;
    }
    const sha256 = await fileSha256(file);
    if (sha256) {
      setDraft((current) => ({
        ...current,
        documents: current.documents.map((document) =>
          document.id === documentId ? { ...document, sha256 } : document,
        ),
      }));
    }
    try {
      const result = await activeApi.uploadDocument(file, {
        declaredDocumentType: detectDocumentType(file.name),
        onProgress: (progress) => {
          setDraft((current) => ({
            ...current,
            documents: current.documents.map((document) =>
              document.id === documentId ? { ...document, progress } : document,
            ),
          }));
        },
      });
      filesRef.current.delete(documentId);
      setDraft((current) => ({
        ...current,
        caseFileId: result.case_file_id,
        caseStatus: "draft",
        documents: current.documents.map((document) =>
          document.id === documentId
            ? {
                ...document,
                id: result.document.id,
                documentType:
                  result.document.document_type || detectDocumentType(result.document.filename),
                error: undefined,
                filename: result.document.filename,
                latestExtractionRunId:
                  result.document.latest_extraction_run_id ??
                  result.document.latest_extraction?.id ??
                  result.extraction_run_id,
                mediaType: result.document.media_type,
                progress: 100,
                sha256: result.document.sha256 ?? sha256 ?? document.sha256,
                sizeBytes: result.document.size_bytes,
                status: result.document.status,
              }
            : document,
        ),
      }));
      setSyncState("synced");
    } catch (error) {
      const reconcileCommittedUpload =
        error instanceof CaseApiError &&
        error.code === "network_error" &&
        error.retryable &&
        sha256 !== null;
      setDraft((current) => ({
        ...current,
        documents: current.documents.map((document) =>
          document.id === documentId
            ? {
                ...document,
                error: documentError(error),
                status:
                  error instanceof CaseApiError && error.code === "auth_required"
                    ? "local"
                    : "failed",
              }
            : document,
          ),
      }));
      if (reconcileCommittedUpload) {
        for (let attempt = 0; attempt < 3; attempt += 1) {
          const review = await refreshReview(activeApi);
          const recovered = review?.documents.some(
            (document) => document.sha256 === sha256,
          );
          if (recovered) {
            filesRef.current.delete(documentId);
            return;
          }
          if (attempt < 2) {
            await new Promise<void>((resolve) => {
              window.setTimeout(resolve, 400 * (attempt + 1));
            });
          }
        }
      }
      setSyncState("error");
    }
  }, [refreshReview]);

  const handleFiles = useCallback(
    (files: File[]) => {
      const incoming: IntakeDocumentDraft[] = files.map((file) => {
        const id = localDocumentId();
        filesRef.current.set(id, file);
        return {
          id,
          documentType: detectDocumentType(file.name),
          filename: file.name,
          mediaType: file.type,
          progress: 0,
          sizeBytes: file.size,
          status: "uploading",
        };
      });
      setDraft((current) => ({
        ...current,
        documents: [...current.documents, ...incoming],
      }));
      for (const document of incoming) {
        const file = filesRef.current.get(document.id);
        if (file) void uploadOne(document.id, file);
      }
    },
    [uploadOne],
  );

  const retryUpload = useCallback(
    (documentId: string) => {
      const file = filesRef.current.get(documentId);
      if (!file) {
        setDraft((current) => ({
          ...current,
          documents: current.documents.map((document) =>
            document.id === documentId
              ? {
                  ...document,
                  error: "Select this file again to retry after refreshing the page.",
                }
              : document,
          ),
        }));
        return;
      }
      setDraft((current) => ({
        ...current,
        documents: current.documents.map((document) =>
          document.id === documentId
            ? { ...document, error: undefined, progress: 0, status: "uploading" }
            : document,
        ),
      }));
      void uploadOne(documentId, file);
    },
    [uploadOne],
  );

  const pollingKey = useMemo(
    () =>
      draft.documents
        .filter((document) => document.status === "queued" || document.status === "extracting")
        .map((document) => document.id)
        .sort()
        .join(","),
    [draft.documents],
  );

  useEffect(() => {
    if (!api || !pollingKey) return;
    let cancelled = false;
    const poll = async () => {
      const documentIds = pollingKey.split(",").filter(Boolean);
      const results = await Promise.allSettled(
        documentIds.map((documentId) => api.getDocument(documentId)),
      );
      if (cancelled) return;
      const extractionFinished = results.some(
        (result) =>
          result.status === "fulfilled" &&
          (result.value.status === "done" ||
            result.value.status === "needs_review"),
      );
      setDraft((current) => ({
        ...current,
        documents: current.documents.map((document) => {
          const index = documentIds.indexOf(document.id);
          if (index < 0) return document;
          const result = results[index];
          if (result.status === "rejected") return document;
          return {
            ...document,
            documentType: result.value.document_type || document.documentType,
            error: result.value.latest_extraction?.error?.message,
            latestExtractionRunId:
              result.value.latest_extraction_run_id ??
              result.value.latest_extraction?.id ??
              document.latestExtractionRunId,
            status: result.value.status,
          };
        }),
      }));
      if (extractionFinished) void refreshReview(api);
    };
    void poll();
    const timer = window.setInterval(() => void poll(), 2_000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [api, pollingKey, refreshReview]);

  const saveReview = useCallback(async (): Promise<boolean> => {
    const batch = createReviewSaveBatch(draftRef.current.reviewFields);
    if (batch.updates.length === 0) return true;
    setReviewSaveState("saving");
    try {
      await enqueuePatch(batch.updates, 3);
      setDraft((current) => ({
        ...current,
        reviewFields: reconcileSavedReviewFields(
          current.reviewFields,
          batch.submittedValues,
        ),
      }));
      setReviewSaveState("saved");
      return true;
    } catch {
      setReviewSaveState("error");
      return false;
    }
  }, [enqueuePatch]);

  const saveGapField = useCallback(
    (fieldKey: string, fieldValue: string) => {
      const currentValues = Object.fromEntries(
        GAP_CHUNKS.flatMap((chunk) =>
          chunk.fields.map((field) => [
            field.fieldKey,
            valueForField(draftRef.current, field.fieldKey),
          ]),
        ),
      );
      const updates = createGapFieldUpdates(
        fieldKey,
        fieldValue,
        currentValues,
        draftRef.current.reviewFields,
      );
      setGapSaveState("saving");
      void enqueuePatch(updates, 4)
        .then(async () => {
          if (
            apiRef.current &&
            (fieldKey === "admission.university" ||
              updates.some((update) =>
                Boolean(update.resolves_claim_ids?.length),
              ))
          ) {
            await refreshReview(apiRef.current);
          }
          setGapSaveState("saved");
        })
        .catch(() => setGapSaveState("error"));
    },
    [enqueuePatch, refreshReview],
  );

  const resolveConflict = useCallback(
    async ({
      entityKey,
      fieldKey,
      selectedClaimId,
    }: {
      entityKey: string | null;
      fieldKey: string;
      selectedClaimId: string;
    }) => {
      try {
        await patchQueueRef.current;
        const activeApi = apiRef.current;
        if (!activeApi) {
          throw new CaseApiError({
            code: "auth_required",
            message: "Sign in to resolve this difference.",
            status: 401,
          });
        }
        const review = await activeApi.resolveConflict({
          base_version: caseVersionRef.current,
          entity_key: entityKey,
          field_key: fieldKey,
          selected_claim_id: selectedClaimId,
        });
        caseVersionRef.current = review.case_file.version;
        setDraft((current) =>
          mergeConflictResolutionIntoDraft(current, review, fieldKey),
        );
        setSyncState("synced");
      } catch (error) {
        if (
          error instanceof CaseApiError &&
          (error.code === "case_version_conflict" ||
            error.code === "conflict_resolution_conflict") &&
          apiRef.current
        ) {
          await refreshReview(apiRef.current);
        }
        throw new Error(
          error instanceof CaseApiError &&
            (error.code === "case_version_conflict" ||
              error.code === "conflict_resolution_conflict")
            ? "This difference changed before your choice was saved. Review the latest values and choose again."
            : errorMessage(error),
        );
      }
    },
    [refreshReview],
  );

  const exposeConflict = useCallback(
    async ({ claimIds, entityKey, fieldKey }: ConflictReviewExposure) => {
      const activeApi = api ?? apiRef.current;
      if (!activeApi) {
        throw new CaseApiError({
          code: "auth_required",
          message: "Sign in to record this review state.",
          status: 401,
        });
      }
      try {
        await activeApi.recordConflictExposure({
          claim_ids: claimIds,
          entity_key: entityKey,
          field_key: fieldKey,
        });
      } catch (error) {
        if (
          error instanceof CaseApiError &&
          error.code === "conflict_exposure_conflict" &&
          apiRef.current
        ) {
          await refreshReview(apiRef.current);
          return;
        }
        throw error;
      }
    },
    [api, refreshReview],
  );

  const finalizeCase = useCallback(async () => {
    setFinalizeState("saving");
    setFinalizeError(null);
    try {
      await patchQueueRef.current;
      const activeApi = apiRef.current;
      if (!activeApi) {
        throw new CaseApiError({
          code: "auth_required",
          message: "Sign in to finish this case file.",
          status: 401,
        });
      }
      const review = await activeApi.getCurrentReview();
      const snapshot = await activeApi.finalizeCurrentCase(review.case_file.version);
      setDraft((current) => ({
        ...current,
        caseFileId: snapshot.id,
        caseStatus: snapshot.status,
        caseVersion: snapshot.version,
        completeness:
          snapshot.completeness <= 1
            ? Math.round(snapshot.completeness * 100)
            : Math.round(snapshot.completeness),
      }));
      setSyncState("synced");
      setFinalizeState("saved");
      router.push("/app/pre-interview");
    } catch (error) {
      setFinalizeState("error");
      setFinalizeError(errorMessage(error));
    }
  }, [router]);

  const openPreview = useCallback(async (
    documentId: string,
    page: number | null = null,
  ) => {
    const requestId = previewRequestIdRef.current + 1;
    previewRequestIdRef.current = requestId;
    setPreview({ error: null, loading: true, open: true, page, url: null });
    const activeApi = apiRef.current;
    if (!activeApi) {
      setPreview({
        error: "Sign-in sync is not ready. The local file cannot be reopened after upload.",
        loading: false,
        open: true,
        page,
        url: null,
      });
      return;
    }
    try {
      const url = await resolveDocumentPreviewUrl(activeApi, documentId);
      if (previewRequestIdRef.current !== requestId) return;
      setPreview({ error: null, loading: false, open: true, page, url });
    } catch (error) {
      if (previewRequestIdRef.current !== requestId) return;
      setPreview({
        error: errorMessage(error),
        loading: false,
        open: true,
        page,
        url: null,
      });
    }
  }, [resolveDocumentPreviewUrl]);

  const loadPreviewUrl = useCallback(async (documentId: string) => {
    const activeApi = apiRef.current;
    if (!activeApi) return null;
    try {
      return await resolveDocumentPreviewUrl(activeApi, documentId);
    } catch {
      return null;
    }
  }, [resolveDocumentPreviewUrl]);

  const closePreview = useCallback(() => {
    previewRequestIdRef.current += 1;
    setPreview({ error: null, loading: false, open: false, page: null, url: null });
  }, []);

  const clearDocumentAction = useCallback((documentId: string) => {
    setDocumentActions((current) => {
      const next = { ...current };
      delete next[documentId];
      return next;
    });
  }, []);

  const removeDocumentFromCase = useCallback(async (documentId: string) => {
    const document = draftRef.current.documents.find((item) => item.id === documentId);
    if (!document) return;
    if (document.id.startsWith("local-")) {
      filesRef.current.delete(documentId);
      setDraft((current) => ({
        ...current,
        documents: current.documents.filter((item) => item.id !== documentId),
      }));
      return;
    }

    const activeApi = apiRef.current;
    if (!activeApi || !document.latestExtractionRunId) {
      setDraft((current) => ({
        ...current,
        documents: current.documents.map((item) =>
          item.id === documentId
            ? {
                ...item,
                error: "Refresh the case file before removing this document.",
              }
            : item,
        ),
      }));
      if (activeApi) void refreshReview(activeApi);
      return;
    }

    setDocumentActions((current) => ({ ...current, [documentId]: "deleting" }));
    try {
      await activeApi.removeDocument(documentId, document.latestExtractionRunId);
      setDraft((current) => ({
        ...current,
        documents: current.documents.filter((item) => item.id !== documentId),
      }));
      await refreshReview(activeApi);
    } catch (error) {
      if (
        error instanceof CaseApiError &&
        (error.code === "extraction_run_conflict" || error.code === "document_processing")
      ) {
        await refreshReview(activeApi);
      }
      const message = documentActionError(error, "delete");
      setDraft((current) => ({
        ...current,
        documents: current.documents.map((item) =>
          item.id === documentId ? { ...item, error: message } : item,
        ),
      }));
    } finally {
      clearDocumentAction(documentId);
    }
  }, [clearDocumentAction, refreshReview]);

  const reextract = useCallback(async (documentId: string) => {
    const activeApi = apiRef.current;
    const document = draftRef.current.documents.find((item) => item.id === documentId);
    if (!activeApi || !document?.latestExtractionRunId) {
      if (activeApi) void refreshReview(activeApi);
      return;
    }

    setDocumentActions((current) => ({ ...current, [documentId]: "reextracting" }));
    try {
      const result = await activeApi.reextractDocument(
        documentId,
        document.latestExtractionRunId,
      );
      setDraft((current) => ({
        ...current,
        caseStatus: "draft",
        documents: current.documents.map((item) =>
          item.id === documentId
            ? {
                ...item,
                error: undefined,
                latestExtractionRunId: result.extraction_run_id,
                status: "queued",
              }
            : item,
        ),
      }));
    } catch (error) {
      if (
        error instanceof CaseApiError &&
        (error.code === "extraction_run_conflict" || error.code === "document_processing")
      ) {
        await refreshReview(activeApi);
      }
      const message = documentActionError(error, "reextract");
      setDraft((current) => ({
        ...current,
        documents: current.documents.map((item) =>
          item.id === documentId ? { ...item, error: message } : item,
        ),
      }));
    } finally {
      clearDocumentAction(documentId);
    }
  }, [clearDocumentAction, refreshReview]);

  const saveLabel = !hydrated
    ? "Loading draft…"
    : syncState === "loading"
      ? "Checking case file…"
      : syncState === "synced"
        ? "Synced with case file"
        : syncState === "error"
          ? "Draft saved on this device"
          : "Saved on this device";
  const completeness = Math.max(draft.completeness, calculateLocalCompleteness(draft));
  const visibleGapFields = useMemo(
    () =>
      Object.fromEntries(
        GAP_CHUNKS.flatMap((chunk) =>
          chunk.fields.map((field) => [field.fieldKey, valueForField(draft, field.fieldKey)]),
        ),
      ),
    [draft],
  );
  const gapProvenance = useMemo(
    () =>
      Object.fromEntries(
        GAP_CHUNKS.flatMap((chunk) =>
          chunk.fields.map((field) => [
            field.fieldKey,
            reviewFieldForGapField(draft, field.fieldKey),
          ]),
        ),
      ),
    [draft],
  );
  return (
    <div className="bg-paper">
      <main
        className="mx-auto flex w-full max-w-[1120px] flex-col gap-7 px-4 py-7 sm:px-6 sm:py-10 lg:flex-row lg:items-start lg:gap-12 lg:py-16"
        id="main-content"
      >
        <ProgressRail
          availableThrough={draft.furthestStep}
          currentStep={draft.currentStep}
          onStepSelect={goToStep}
          saveLabel={saveLabel}
        />
        <div className="min-w-0 flex-1">
          {!hydrated ? <IntakeLoading /> : null}
          {hydrated && draft.currentStep === 1 ? (
            <WelcomeStep
              existingDocumentCount={draft.documents.length}
              onContinue={() => goToStep(2)}
              onResume={() =>
                goToStep(
                  draft.documents.length === 0
                    ? 4
                    : draft.documents.some(
                          (document) =>
                            document.status === "uploading" ||
                            document.status === "queued" ||
                            document.status === "extracting" ||
                            document.status === "failed",
                        )
                      ? 2
                      : 3,
                )
              }
              onSelectionChange={(documentType) =>
                setDraft((current) => ({
                  ...current,
                  selectedDocumentTypes: current.selectedDocumentTypes.includes(documentType)
                    ? current.selectedDocumentTypes.filter((item) => item !== documentType)
                    : [...current.selectedDocumentTypes, documentType],
                }))
              }
              selectedDocumentTypes={draft.selectedDocumentTypes}
            />
          ) : null}
          {hydrated && draft.currentStep === 2 ? (
            <UploadStep
              actionByDocumentId={documentActions}
              documents={draft.documents}
              onBack={() => goToStep(1)}
              onContinueToReview={() => goToStep(3)}
              onRemove={(documentId) => void removeDocumentFromCase(documentId)}
              onFiles={handleFiles}
              onReextract={(documentId) => void reextract(documentId)}
              onRetry={retryUpload}
              onSkipToGapFill={() => goToStep(4)}
              selectedDocumentTypes={draft.selectedDocumentTypes}
            />
          ) : null}
          {hydrated && draft.currentStep === 3 ? (
            <ReviewStep
              actionByDocumentId={documentActions}
              conflicts={draft.conflicts}
              documentReviewFields={draft.documentReviewFields}
              documents={draft.documents}
              onBack={() => goToStep(2)}
              onContinue={() => {
                void saveReview().then((saved) => {
                  if (saved) goToStep(4);
                });
              }}
              onRemove={(documentId) => void removeDocumentFromCase(documentId)}
              onFieldChange={(field, value) => {
                setReviewSaveState("idle");
                setDraft((current) => {
                  const currentWinner = current.reviewFields[field.fieldKey] ?? field;
                  const editedField = {
                    ...field,
                    confidence: null,
                    dirty: true,
                    provenance: "user_entered",
                    sourceContext: "review",
                    sourceKind: "user_entered",
                    value,
                  };
                  const sourceDocumentId = field.sourceDocumentId;
                  const sourceRows = sourceDocumentId
                    ? (current.documentReviewFields[sourceDocumentId] ?? []).map((row) =>
                        row.fieldKey === field.fieldKey &&
                        row.entityKey === field.entityKey
                          ? editedField
                          : row,
                      )
                    : [];
                  return {
                    ...current,
                    documentReviewFields: sourceDocumentId
                      ? {
                          ...current.documentReviewFields,
                          [sourceDocumentId]: sourceRows,
                        }
                      : current.documentReviewFields,
                    reviewFields: {
                      ...current.reviewFields,
                      [field.fieldKey]: {
                        ...currentWinner,
                        claimIds: Array.from(
                          new Set([...currentWinner.claimIds, ...field.claimIds]),
                        ),
                        confidence: null,
                        dirty: true,
                        provenance: "user_entered",
                        sourceContext: "review",
                        sourceKind: "user_entered",
                        sourceDocumentId,
                        value,
                      },
                    },
                  };
                });
              }}
              onLoadPreview={loadPreviewUrl}
              onOpenPreview={(documentId, page) =>
                void openPreview(documentId, page)
              }
              onExposeConflict={exposeConflict}
              onReextract={(documentId) => void reextract(documentId)}
              onSave={() => void saveReview()}
              onResolveConflict={resolveConflict}
              reviewFields={draft.reviewFields}
              saveState={reviewSaveState}
            />
          ) : null}
          {hydrated && draft.currentStep === 4 ? (
            <GapFillStep
              chunkIndex={draft.gapChunkIndex}
              documents={draft.documents}
              gapFields={visibleGapFields}
              manualFieldKeys={Object.keys(draft.gapFields)}
              onBack={() => goToStep(3)}
              onChunkChange={(gapChunkIndex) =>
                setDraft((current) => ({ ...current, gapChunkIndex }))
              }
              onContinue={() => goToStep(5)}
              onFieldBlur={saveGapField}
              onFieldChange={(fieldKey, value) => {
                setGapSaveState("idle");
                setDraft((current) => ({
                  ...current,
                  gapFields: { ...current.gapFields, [fieldKey]: value },
                }));
              }}
              onOpenSource={(documentId, page) =>
                void openPreview(documentId, page)
              }
              provenanceByField={gapProvenance}
              saveState={gapSaveState}
            />
          ) : null}
          {hydrated && draft.currentStep === 5 ? (
            <SummaryStep
              completeness={completeness}
              draft={draft}
              finalizeError={finalizeError}
              isFinalized={draft.caseStatus === "ready"}
              isFinalizing={finalizeState === "saving"}
              onBack={() => goToStep(4)}
              onEditStep={goToStep}
              onFinalize={() => void finalizeCase()}
              onReturnDashboard={() => router.push("/app")}
              onStartInterview={() => router.push("/app/pre-interview")}
            />
          ) : null}
        </div>
      </main>

      {preview.open ? (
        <DocumentPreview
          error={preview.error}
          loading={preview.loading}
          onClose={closePreview}
          page={preview.page}
          url={preview.url}
        />
      ) : null}
    </div>
  );
}
