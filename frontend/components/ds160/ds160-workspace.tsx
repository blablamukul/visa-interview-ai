"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  AlertTriangle,
  Check,
  ChevronLeft,
  ChevronRight,
  Save,
} from "lucide-react";

import { useAuthToken } from "@/components/auth/auth-provider";
import {
  FileTabs,
  type FileTabItem,
} from "@/components/design/file-tabs";
import { ConflictReview } from "@/components/intake/conflict-review";
import { DocumentPreview } from "@/components/intake/document-preview";
import type { IntakeDocumentDraft } from "@/components/intake/intake-state";
import {
  CaseApiError,
  getConfiguredCaseApi,
  subscribeToCaseApi,
  type CaseApi,
  type CaseDocument,
  type CaseReviewResponse,
} from "@/lib/case-api";
import {
  Ds160ApiError,
  fetchCurrentDs160,
  fetchDs160Schema,
  patchCurrentDs160WithVersionRebase,
  type Ds160CurrentResponse,
  type Ds160SchemaResponse,
} from "@/lib/ds160-api";

import { Ds160Field } from "./ds160-field";
import {
  buildSectionUpdateBatch,
  createDs160Drafts,
  firstIncompleteSectionId,
  mergeReloadedDs160Drafts,
  mergeSavedDs160Drafts,
  sectionProgress,
  type Ds160Drafts,
  type Ds160FieldDraft,
} from "./ds160-form-state";
import {
  Ds160Import,
  ds160ImportStateFromDocuments,
  type Ds160ImportState,
} from "./ds160-import";
import { ds160ConflictForReview } from "./ds160-provenance";

type LoadPhase = "loading" | "ready" | "error";
type SavePhase = "idle" | "saving" | "saved" | "error";

interface PreviewState {
  error: string | null;
  loading: boolean;
  page: number | null;
  url: string | null;
}

const EMPTY_IMPORT: Ds160ImportState = {
  document: null,
  error: null,
  phase: "idle",
  progress: 0,
};

export function Ds160Workspace() {
  const {
    idToken,
    refreshIdToken,
    status: authStatus,
  } = useAuthToken();
  const [caseApi, setCaseApi] = useState<CaseApi | null>(() =>
    getConfiguredCaseApi(),
  );
  const [schema, setSchema] = useState<Ds160SchemaResponse | null>(null);
  const [current, setCurrent] = useState<Ds160CurrentResponse | null>(null);
  const [review, setReview] = useState<CaseReviewResponse | null>(null);
  const [drafts, setDrafts] = useState<Ds160Drafts>({});
  const [activeSectionId, setActiveSectionId] = useState("");
  const [loadPhase, setLoadPhase] = useState<LoadPhase>("loading");
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);
  const [savePhase, setSavePhase] = useState<SavePhase>("idle");
  const [saveMessage, setSaveMessage] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [importState, setImportState] = useState<Ds160ImportState>(EMPTY_IMPORT);
  const [preview, setPreview] = useState<PreviewState | null>(null);
  const loadedFormIdRef = useRef<string | null>(null);

  useEffect(() => subscribeToCaseApi(setCaseApi), []);

  useEffect(() => {
    if (authStatus === "loading" || !idToken || !caseApi) return;
    const controller = new AbortController();
    let cancelled = false;
    setLoadPhase("loading");
    setLoadError(null);

    void Promise.all([
      fetchDs160Schema({
        idToken,
        refreshIdToken,
        signal: controller.signal,
      }),
      fetchCurrentDs160({
        idToken,
        refreshIdToken,
        signal: controller.signal,
      }),
      caseApi.getCurrentReview(),
    ])
      .then(([nextSchema, nextCurrent, nextReview]) => {
        if (cancelled) return;
        const previousFormId = loadedFormIdRef.current;
        const serverDrafts = createDs160Drafts(nextSchema, nextCurrent);
        setSchema(nextSchema);
        setCurrent(nextCurrent);
        setReview(nextReview);
        setDrafts((previous) =>
          mergeReloadedDs160Drafts({
            current: nextCurrent,
            previous,
            previousFormId,
            schema: nextSchema,
          }),
        );
        const restoredImport = ds160ImportStateFromDocuments(nextReview.documents);
        setImportState((existing) =>
          previousFormId !== nextCurrent.form.id || existing.phase === "idle"
            ? (restoredImport ?? EMPTY_IMPORT)
            : existing,
        );
        loadedFormIdRef.current = nextCurrent.form.id;
        setActiveSectionId((existing) =>
          nextSchema.sections.some((section) => section.id === existing)
            ? existing
            : firstIncompleteSectionId(nextSchema, serverDrafts),
        );
        setLoadPhase("ready");
      })
      .catch((error: unknown) => {
        if (cancelled || controller.signal.aborted) return;
        setLoadError(
          errorMessage(error, "The DS-160 practice form could not be loaded."),
        );
        setLoadPhase("error");
      });

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [authStatus, caseApi, idToken, refreshIdToken, reloadNonce]);

  const refreshAfterExternalChange = useCallback(async () => {
    if (!idToken || !caseApi || !schema) return;
    const [nextCurrent, nextReview] = await Promise.all([
      fetchCurrentDs160({ idToken, refreshIdToken }),
      caseApi.getCurrentReview(),
    ]);
    setCurrent(nextCurrent);
    setReview(nextReview);
    setDrafts((previous) =>
      mergeSavedDs160Drafts({
        current: nextCurrent,
        previous,
        savedFieldIds: new Set(),
        schema,
      }),
    );
  }, [caseApi, idToken, refreshIdToken, schema]);

  useEffect(() => {
    const documentId = importState.document?.id;
    if (
      !caseApi ||
      !documentId ||
      importState.phase !== "extracting"
    ) {
      return;
    }

    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;

    const poll = async (): Promise<void> => {
      try {
        const document = await caseApi.getDocument(documentId);
        if (cancelled) return;
        failures = 0;
        if (document.status === "done" || document.status === "needs_review") {
          await refreshAfterExternalChange();
          if (cancelled) return;
          setImportState({
            document,
            error: null,
            phase: "ready",
            progress: 100,
          });
          return;
        }
        if (document.status === "failed") {
          setImportState({
            document,
            error:
              "We could not read this artifact. Continue manually or try a clearer copy.",
            phase: "error",
            progress: 100,
          });
          return;
        }
        setImportState((state) => ({ ...state, document }));
      } catch (error) {
        failures += 1;
        if (failures >= 3) {
          setImportState((state) => ({
            ...state,
            error: errorMessage(
              error,
              "The import status could not be checked. Manual entry remains available.",
            ),
            phase: "error",
          }));
          return;
        }
      }
      if (!cancelled) timer = setTimeout(() => void poll(), 1_250);
    };

    timer = setTimeout(() => void poll(), 800);
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [caseApi, importState.document?.id, importState.phase, refreshAfterExternalChange]);

  const documents = useMemo(
    () => review?.documents.map(toIntakeDocument) ?? [],
    [review?.documents],
  );
  const documentsById = useMemo(
    () => new Map(documents.map((document) => [document.id, document])),
    [documents],
  );
  const activeSection = useMemo(
    () => schema?.sections.find((section) => section.id === activeSectionId) ?? null,
    [activeSectionId, schema?.sections],
  );
  const reviewConflicts = useMemo(
    () => current?.conflicts.map(ds160ConflictForReview) ?? [],
    [current?.conflicts],
  );
  const tabs = useMemo<readonly FileTabItem<string>[]>(
    () =>
      schema?.sections.map((section) => {
        const progress = sectionProgress(section, drafts);
        return {
          label: section.title,
          meta:
            progress.total > 0
              ? `${progress.completed}/${progress.total}`
              : "optional",
          value: section.id,
        };
      }) ?? [],
    [drafts, schema?.sections],
  );

  const changeDraft = useCallback(
    (fieldId: string, draft: Ds160FieldDraft) => {
      setDrafts((existing) => ({ ...existing, [fieldId]: draft }));
      setFieldErrors((existing) => {
        if (!existing[fieldId]) return existing;
        const next = { ...existing };
        delete next[fieldId];
        return next;
      });
      setSavePhase("idle");
      setSaveMessage(null);
    },
    [],
  );

  const selectSection = useCallback((sectionId: string) => {
    setActiveSectionId(sectionId);
    setFieldErrors({});
    setSavePhase("idle");
    setSaveMessage(null);
  }, []);

  const saveActiveSection = useCallback(async () => {
    if (!activeSection || !current || !idToken || !schema) return;
    const batch = buildSectionUpdateBatch(activeSection, drafts);
    setFieldErrors(batch.errors);
    if (Object.keys(batch.errors).length > 0) {
      setSavePhase("error");
      setSaveMessage("Check the marked fields before saving this section.");
      return;
    }
    if (batch.updates.length === 0) {
      setSavePhase("saved");
      setSaveMessage("This section is already confirmed.");
      return;
    }

    setSavePhase("saving");
    setSaveMessage("Saving this section to your case file…");
    const savedFieldIds = new Set(batch.updates.map((update) => update.field_id));
    try {
      const nextCurrent = await patchCurrentDs160WithVersionRebase({
        idToken,
        payload: {
          base_version: current.case_version,
          updates: batch.updates,
        },
        refreshIdToken,
      });
      setCurrent(nextCurrent);
      setDrafts((previous) =>
        mergeSavedDs160Drafts({
          current: nextCurrent,
          previous,
          savedFieldIds,
          schema,
        }),
      );
      setSavePhase("saved");
      setSaveMessage(
        "Section confirmed and saved. These answers now belong to your case file.",
      );
    } catch (error) {
      setSavePhase("error");
      setSaveMessage(
        errorMessage(error, "This section could not be saved. Try again."),
      );
    }
  }, [activeSection, current, drafts, idToken, refreshIdToken, schema]);

  const importDocument = useCallback(
    async (file: File) => {
      if (!caseApi) return;
      let document: CaseDocument | null = null;
      setImportState({
        document: null,
        error: null,
        phase: "uploading",
        progress: 0,
      });
      try {
        const uploaded = await caseApi.uploadDocument(file, {
          declaredDocumentType: "ds160_confirmation",
          onProgress: (progress) =>
            setImportState((state) => ({ ...state, progress })),
        });
        document = uploaded.document;
        const ready =
          document.status === "done" || document.status === "needs_review";
        if (ready) {
          await refreshAfterExternalChange();
          setImportState({
            document,
            error: null,
            phase: "ready",
            progress: 100,
          });
        } else {
          setImportState({
            document,
            error: null,
            phase: "extracting",
            progress: 100,
          });
        }
      } catch (error) {
        setImportState({
          document,
          error: errorMessage(
            error,
            "This document could not be imported. Manual entry remains available.",
          ),
          phase: "error",
          progress: 0,
        });
      }
    },
    [caseApi, refreshAfterExternalChange],
  );

  const openDocument = useCallback(
    async (documentId: string, page: number | null) => {
      if (!caseApi) return;
      setPreview({ error: null, loading: true, page, url: null });
      try {
        const result = await caseApi.getDocumentPreview(documentId);
        setPreview({ error: null, loading: false, page, url: result.url });
      } catch (error) {
        setPreview({
          error: errorMessage(error, "The source document could not be opened."),
          loading: false,
          page,
          url: null,
        });
      }
    },
    [caseApi],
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
      if (!caseApi || !current || !idToken || !schema) return;
      let baseVersion = current.case_version;
      let resolvedReview: CaseReviewResponse;
      try {
        resolvedReview = await caseApi.resolveConflict({
          base_version: baseVersion,
          entity_key: entityKey,
          field_key: fieldKey,
          selected_claim_id: selectedClaimId,
        });
      } catch (error) {
        if (
          !(error instanceof CaseApiError) ||
          error.code !== "case_version_conflict"
        ) {
          throw error;
        }
        const fresh = await fetchCurrentDs160({ idToken, refreshIdToken });
        baseVersion = fresh.case_version;
        resolvedReview = await caseApi.resolveConflict({
          base_version: baseVersion,
          entity_key: entityKey,
          field_key: fieldKey,
          selected_claim_id: selectedClaimId,
        });
      }

      const nextCurrent = await fetchCurrentDs160({ idToken, refreshIdToken });
      setReview(resolvedReview);
      setCurrent(nextCurrent);
      setDrafts((previous) =>
        mergeSavedDs160Drafts({
          current: nextCurrent,
          previous,
          savedFieldIds: new Set(),
          schema,
        }),
      );
    },
    [caseApi, current, idToken, refreshIdToken, schema],
  );

  const exposeConflict = useCallback(
    async (exposure: {
      claimIds: string[];
      entityKey: string | null;
      fieldKey: string;
    }) => {
      if (!caseApi) return;
      await caseApi.recordConflictExposure({
        claim_ids: exposure.claimIds,
        entity_key: exposure.entityKey,
        field_key: exposure.fieldKey,
      });
    },
    [caseApi],
  );

  if (loadPhase === "loading") {
    return <Ds160Loading />;
  }

  if (loadPhase === "error" || !schema || !current || !activeSection) {
    return (
      <Ds160LoadError
        message={loadError ?? "The DS-160 practice form is unavailable."}
        onRetry={() => setReloadNonce((value) => value + 1)}
      />
    );
  }

  const activeIndex = schema.sections.findIndex(
    (section) => section.id === activeSection.id,
  );
  const previousSection = schema.sections[activeIndex - 1];
  const nextSection = schema.sections[activeIndex + 1];
  const statusLabel =
    current.status === "complete"
      ? "Complete"
      : current.status === "in_progress"
        ? "In progress"
        : "Not started";

  return (
    <main
      className="page-enter mx-auto w-full max-w-[1120px] px-4 py-12 sm:px-6 sm:py-16"
      id="main-content"
    >
      <header className="grid gap-8 lg:grid-cols-[minmax(0,1fr)_18rem] lg:items-end">
        <div className="max-w-[720px]">
          <p className="micro-label mb-4">Interview case file</p>
          <h1 className="font-display text-[2.25rem]/[1.02] tracking-[-0.02em] sm:text-[3rem]">
            Your DS-160 record
          </h1>
          <p className="mt-4 max-w-[64ch] text-[15px]/[24px] text-ink-2">
            Record the answers the officer can see, then compare them with your
            documents and stated profile before the interview simulation.
          </p>
        </div>

        <div className="border-y border-line py-4">
          <div className="flex items-end justify-between gap-4">
            <div>
              <p className="micro-label">Form readiness</p>
              <p className="mt-1 text-[13px]/[20px] text-ink-2">{statusLabel}</p>
            </div>
            <span className="font-mono text-[1.375rem]/[1] tabular text-ink">
              {current.completion}%
            </span>
          </div>
          <div
            aria-label={`${current.completion}% of the DS-160 practice form complete`}
            aria-valuemax={100}
            aria-valuemin={0}
            aria-valuenow={current.completion}
            className="mt-4 h-px overflow-hidden bg-line"
            role="progressbar"
          >
            <span
              className="block h-full origin-left bg-ink transition-transform duration-[var(--motion-entrance)] ease-[var(--ease-interface)] motion-reduce:transition-none"
              style={{ transform: `scaleX(${current.completion / 100})` }}
            />
          </div>
        </div>
      </header>

      <aside className="mt-8 border-l-2 border-line-strong pl-4" role="note">
        <p className="text-[13px]/[21px] font-medium text-ink">
          Interview realism only. This is not a filing tool.
        </p>
        <p className="mt-1 max-w-[78ch] text-[12px]/[19px] text-ink-2">
          {current.disclaimer} Use the answers from the application you actually
          submitted. VisaVoice does not file, amend, or provide legal advice.
        </p>
      </aside>

      <div className="mt-10">
        <Ds160Import
          disabled={savePhase === "saving"}
          importState={importState}
          onFile={(file) => void importDocument(file)}
        />
      </div>

      <section aria-labelledby="ds160-sections-title" className="mt-12">
        <div className="mb-5 max-w-[680px]">
          <p className="micro-label">Structured record</p>
          <h2
            className="mt-2 font-display text-[1.75rem]/[1.05] tracking-[-0.02em] text-ink"
            id="ds160-sections-title"
          >
            Confirm each filed section
          </h2>
          <p className="mt-3 text-[14px]/[22px] text-ink-2">
            Required progress is shown on each file tab. You can move between
            sections without losing unsaved entries on this page.
          </p>
        </div>

        <FileTabs
          ariaLabel="DS-160 sections"
          items={tabs}
          onValueChange={selectSection}
          panelClassName="p-5 sm:p-7"
          value={activeSection.id}
        >
          <div className="max-w-[720px]">
            <p className="micro-label">
              Section {String(activeIndex + 1).padStart(2, "0")} of{" "}
              {String(schema.sections.length).padStart(2, "0")}
            </p>
            <h3 className="mt-2 font-display text-[1.375rem]/[1.1] tracking-[-0.02em] text-ink">
              {activeSection.title}
            </h3>
            <p className="mt-2 text-[13px]/[21px] text-ink-2">
              {activeSection.description}
            </p>
          </div>

          <div className="mt-7 divide-y divide-line">
            {activeSection.fields.map((field) => {
              const saved = current.values[field.id];
              return (
                <Ds160Field
                  documentsById={documentsById}
                  draft={
                    drafts[field.id] ?? {
                      currency: "",
                      dirty: false,
                      value: undefined,
                    }
                  }
                  error={fieldErrors[field.id]}
                  field={field}
                  key={field.id}
                  onChange={(draft) => changeDraft(field.id, draft)}
                  onOpenDocument={openDocument}
                  saved={saved}
                  saving={savePhase === "saving"}
                />
              );
            })}
          </div>

          <div className="mt-8 flex flex-wrap items-center gap-3 border-t border-line pt-5">
            <button
              className="inline-flex min-h-11 items-center gap-2 rounded-md bg-accent px-4 text-[14px]/[20px] font-medium text-accent-ink transition-[opacity,transform] duration-150 ease-[var(--ease-interface)] hover:opacity-90 active:scale-[0.98] motion-reduce:transform-none motion-reduce:transition-none disabled:pointer-events-none disabled:opacity-45 sm:min-h-10"
              disabled={savePhase === "saving"}
              onClick={() => void saveActiveSection()}
              type="button"
            >
              {savePhase === "saved" ? (
                <Check aria-hidden="true" size={15} strokeWidth={1.5} />
              ) : (
                <Save aria-hidden="true" size={15} strokeWidth={1.5} />
              )}
              {savePhase === "saving"
                ? "Saving section…"
                : "Confirm & save section"}
            </button>
            <p
              aria-live="polite"
              className={`text-[12px]/[18px] ${
                savePhase === "error" ? "text-bad" : "text-ink-2"
              }`}
              role="status"
            >
              {saveMessage}
            </p>
          </div>

          <nav
            aria-label="DS-160 section navigation"
            className="mt-8 flex items-center justify-between gap-4 border-t border-line pt-4"
          >
            <button
              className="inline-flex min-h-11 items-center gap-1.5 rounded-md px-2 text-[13px]/[19px] font-medium text-ink-2 transition-[background-color,transform] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk hover:text-ink active:scale-[0.98] motion-reduce:transform-none motion-reduce:transition-none disabled:pointer-events-none disabled:opacity-35 sm:min-h-10"
              disabled={!previousSection}
              onClick={() => previousSection && selectSection(previousSection.id)}
              type="button"
            >
              <ChevronLeft aria-hidden="true" size={15} strokeWidth={1.5} />
              Previous section
            </button>
            <button
              className="inline-flex min-h-11 items-center gap-1.5 rounded-md px-2 text-[13px]/[19px] font-medium text-accent transition-[background-color,transform] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk active:scale-[0.98] motion-reduce:transform-none motion-reduce:transition-none disabled:pointer-events-none disabled:opacity-35 sm:min-h-10"
              disabled={!nextSection}
              onClick={() => nextSection && selectSection(nextSection.id)}
              type="button"
            >
              Next section
              <ChevronRight aria-hidden="true" size={15} strokeWidth={1.5} />
            </button>
          </nav>
        </FileTabs>
      </section>

      <ConflictReview
        conflicts={reviewConflicts}
        documents={documents}
        onConfirm={resolveConflict}
        onExpose={exposeConflict}
        onOpenDocument={openDocument}
      />

      <footer className="mt-12 border-t border-line pt-5 text-[12px]/[19px] text-ink-2">
        <p>{schema.disclaimer}</p>
      </footer>

      {preview ? (
        <DocumentPreview
          error={preview.error}
          loading={preview.loading}
          onClose={() => setPreview(null)}
          page={preview.page}
          url={preview.url}
        />
      ) : null}
    </main>
  );
}

function Ds160Loading() {
  return (
    <main
      className="mx-auto w-full max-w-[1120px] px-4 py-12 sm:px-6 sm:py-16"
      id="main-content"
    >
      <p className="micro-label">Interview case file</p>
      <h1 className="mt-4 font-display text-[2.25rem]/[1.02] tracking-[-0.02em] sm:text-[3rem]">
        Your DS-160 record
      </h1>
      <p
        aria-live="polite"
        className="mt-8 border-y border-line py-6 text-[14px]/[22px] text-ink-2"
        role="status"
      >
        Opening the answers attached to your case file…
      </p>
    </main>
  );
}

function Ds160LoadError({
  message,
  onRetry,
}: {
  message: string;
  onRetry: () => void;
}) {
  return (
    <main
      className="mx-auto w-full max-w-[1120px] px-4 py-12 sm:px-6 sm:py-16"
      id="main-content"
    >
      <div className="max-w-[680px] border-y border-line py-8">
        <AlertTriangle
          aria-hidden="true"
          className="text-bad"
          size={20}
          strokeWidth={1.5}
        />
        <h1 className="mt-4 font-display text-[1.75rem]/[1.05] tracking-[-0.02em] text-ink">
          The DS-160 practice form is unavailable
        </h1>
        <p className="mt-3 text-[14px]/[22px] text-ink-2">{message}</p>
        <button
          className="mt-5 inline-flex min-h-11 items-center rounded-md bg-accent px-4 text-[14px]/[20px] font-medium text-accent-ink transition-[opacity,transform] duration-150 ease-[var(--ease-interface)] hover:opacity-90 active:scale-[0.98] motion-reduce:transform-none motion-reduce:transition-none sm:min-h-10"
          onClick={onRetry}
          type="button"
        >
          Load form again
        </button>
      </div>
    </main>
  );
}

function toIntakeDocument(document: CaseDocument): IntakeDocumentDraft {
  return {
    id: document.id,
    filename: document.filename,
    mediaType: document.media_type,
    pageCount: document.page_count,
    sizeBytes: document.size_bytes,
    sha256: document.sha256,
    latestExtractionRunId: document.latest_extraction_run_id ?? undefined,
    documentType: document.document_type ?? "other",
    status: document.status,
    progress: 100,
    error: document.latest_extraction?.error?.message,
  };
}

function errorMessage(error: unknown, fallback: string): string {
  if (error instanceof Ds160ApiError || error instanceof CaseApiError) {
    return error.message;
  }
  return error instanceof Error && error.message.trim()
    ? error.message
    : fallback;
}
