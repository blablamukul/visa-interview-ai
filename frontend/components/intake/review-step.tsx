"use client";

import { useEffect, useMemo, useState } from "react";
import {
  Check,
  ExternalLink,
  FileSearch,
  FileText,
  RefreshCw,
  Trash2,
} from "lucide-react";

import { FileTabs, type FileTabItem } from "@/components/design/file-tabs";
import {
  RuledList,
  RuledListData,
  RuledListItem,
} from "@/components/design/ruled-list";
import { Stamp } from "@/components/design/stamp";
import type { CaseClaim, CaseConflict } from "@/lib/case-api";

import {
  ConflictReview,
  type ConflictReviewExposure,
  type ConflictReviewSelection,
} from "./conflict-review";
import {
  documentTypeLabel,
  type IntakeDocumentAction,
  type IntakeDocumentDraft,
  type ReviewFieldDraft,
} from "./intake-state";
import { ProvenanceChip } from "./provenance-chip";

interface ReviewStepProps {
  actionByDocumentId: Record<string, IntakeDocumentAction | undefined>;
  conflicts: CaseConflict[];
  documentReviewFields: Record<string, ReviewFieldDraft[]>;
  documents: IntakeDocumentDraft[];
  onBack: () => void;
  onContinue: () => void;
  onFieldChange: (field: ReviewFieldDraft, value: string) => void;
  onLoadPreview: (documentId: string) => Promise<string | null>;
  onOpenPreview: (documentId: string, page?: number | null) => void;
  onReextract: (documentId: string) => void;
  onRemove: (documentId: string) => void;
  onSave: () => void;
  onExposeConflict?: (exposure: ConflictReviewExposure) => Promise<void>;
  onResolveConflict: (selection: ConflictReviewSelection) => Promise<void>;
  reviewFields: Record<string, ReviewFieldDraft>;
  saveState: "idle" | "saving" | "saved" | "error";
}

const LOW_CONFIDENCE_THRESHOLD = 0.78;

function receiptForReviewField(field: ReviewFieldDraft): CaseClaim {
  return {
    confidence: field.confidence,
    currency: field.currency,
    entity_key: field.entityKey,
    field_key: field.fieldKey,
    id: field.claimIds.at(-1) ?? `review:${field.fieldKey}`,
    page: field.page,
    provenance: field.provenance,
    source: {
      context: field.sourceContext ?? undefined,
      document_id: field.sourceDocumentId ?? undefined,
      kind: field.sourceKind ?? undefined,
    },
    source_document_id: field.sourceDocumentId,
    value: field.value,
    verbatim: field.verbatim,
  };
}

export function ReviewStep({
  actionByDocumentId,
  conflicts,
  documentReviewFields,
  documents,
  onBack,
  onContinue,
  onFieldChange,
  onLoadPreview,
  onOpenPreview,
  onReextract,
  onRemove,
  onSave,
  onExposeConflict,
  onResolveConflict,
  reviewFields,
  saveState,
}: ReviewStepProps) {
  const reviewableDocuments = useMemo(
    () => documents.filter((document) => document.status !== "uploading"),
    [documents],
  );
  const documentTabs = useMemo<readonly FileTabItem<string>[]>(
    () =>
      reviewableDocuments.map((document) => ({
        label: document.filename,
        meta: documentTypeLabel(document.documentType),
        value: document.id,
      })),
    [reviewableDocuments],
  );
  const [selectedDocumentId, setSelectedDocumentId] = useState(
    reviewableDocuments[0]?.id ?? "",
  );
  const [pendingDeleteId, setPendingDeleteId] = useState<string | null>(null);
  const [thumbnail, setThumbnail] = useState<{
    documentId: string;
    error: boolean;
    loading: boolean;
    url: string | null;
  }>({ documentId: "", error: false, loading: false, url: null });

  useEffect(() => {
    if (
      reviewableDocuments.length > 0 &&
      !reviewableDocuments.some((document) => document.id === selectedDocumentId)
    ) {
      setSelectedDocumentId(reviewableDocuments[0].id);
    }
  }, [reviewableDocuments, selectedDocumentId]);

  const selectedDocument = reviewableDocuments.find(
    (document) => document.id === selectedDocumentId,
  );
  const selectedDocumentAction = selectedDocument
    ? actionByDocumentId[selectedDocument.id]
    : undefined;
  const selectedDocumentProcessing =
    selectedDocument?.status === "queued" ||
    selectedDocument?.status === "extracting" ||
    selectedDocument?.status === "uploading";
  const canMutateSelectedDocument = Boolean(
    selectedDocument?.latestExtractionRunId && !selectedDocumentProcessing,
  );

  useEffect(() => {
    if (!selectedDocumentId) {
      setThumbnail({ documentId: "", error: false, loading: false, url: null });
      return;
    }

    let cancelled = false;
    setThumbnail({
      documentId: selectedDocumentId,
      error: false,
      loading: true,
      url: null,
    });
    void onLoadPreview(selectedDocumentId)
      .then((url) => {
        if (cancelled) return;
        setThumbnail({
          documentId: selectedDocumentId,
          error: url === null,
          loading: false,
          url,
        });
      })
      .catch(() => {
        if (cancelled) return;
        setThumbnail({
          documentId: selectedDocumentId,
          error: true,
          loading: false,
          url: null,
        });
      });
    return () => {
      cancelled = true;
    };
  }, [onLoadPreview, selectedDocumentId]);

  const selectedFields = selectedDocument
    ? (documentReviewFields[selectedDocument.id] ?? [])
    : [];
  const dirtyCount = Object.values(reviewFields).filter((field) => field.dirty).length;

  return (
    <section aria-labelledby="intake-review-title" className="page-enter max-w-[900px]">
      <p className="micro-label mb-3">Confirm extracted details</p>
      <h1
        className="font-display text-[36px]/[38px] font-semibold tracking-[-0.02em]"
        id="intake-review-title"
      >
        Confirm what we read from each page.
      </h1>
      <p className="mt-4 max-w-[64ch] text-[15px]/[24px] text-ink-2">
        Every value remains editable. Uncertain extraction is stamped so you know where to look first.
      </p>

      {conflicts.length > 0 ? (
        <ConflictReview
          conflicts={conflicts}
          documents={documents}
          onConfirm={onResolveConflict}
          onExpose={onExposeConflict}
          onOpenDocument={(documentId, page) =>
            onOpenPreview(documentId, page)
          }
        />
      ) : null}

      {reviewableDocuments.length === 0 ? (
        <div className="mt-8 border-y border-line py-10">
          <FileText aria-hidden="true" className="text-ink-2" size={22} strokeWidth={1.5} />
          <h2 className="mt-4 font-display text-[22px]/[26px] font-semibold tracking-[-0.02em]">
            No extracted details yet
          </h2>
          <p className="mt-2 max-w-[54ch] text-[14px]/[21px] text-ink-2">
            Return to upload a document, or continue to add the details that documents cannot provide.
          </p>
        </div>
      ) : (
        <FileTabs
          ariaLabel="Uploaded documents"
          className="mt-8"
          items={documentTabs}
          onValueChange={setSelectedDocumentId}
          panelClassName="p-4 sm:p-6"
          panelId="document-review-panel"
          value={selectedDocumentId}
        >
          <div className="grid gap-8 lg:grid-cols-[240px_minmax(0,1fr)] lg:gap-10">
            <aside aria-label="Selected source document" className="min-w-0">
              {selectedDocument ? (
                <>
                  <figure
                    aria-labelledby={`thumbnail-${selectedDocument.id}`}
                    className="aspect-[4/5] overflow-hidden rounded-md border border-line bg-surface-sunk"
                  >
                    <figcaption className="sr-only" id={`thumbnail-${selectedDocument.id}`}>
                      {selectedDocument.filename} page thumbnail
                    </figcaption>
                    {thumbnail.documentId === selectedDocument.id && thumbnail.loading ? (
                      <div
                        aria-live="polite"
                        className="grid h-full place-items-center px-4 text-center font-mono text-[11px]/[17px] text-ink-2"
                        role="status"
                      >
                        loading source page
                      </div>
                    ) : null}
                    {thumbnail.documentId === selectedDocument.id && thumbnail.url ? (
                      <iframe
                        aria-hidden="true"
                        className="pointer-events-none h-full w-full bg-surface"
                        loading="lazy"
                        src={`${thumbnail.url}#toolbar=0&navpanes=0&scrollbar=0&view=FitH`}
                        tabIndex={-1}
                        title={`${selectedDocument.filename} thumbnail`}
                      />
                    ) : null}
                    {thumbnail.documentId === selectedDocument.id && thumbnail.error ? (
                      <div className="grid h-full place-items-center px-5 text-center">
                        <div>
                          <FileSearch
                            aria-hidden="true"
                            className="mx-auto text-ink-2"
                            size={22}
                            strokeWidth={1.5}
                          />
                          <p className="mt-3 text-[13px]/[19px] text-ink-2">
                            The source thumbnail is unavailable. Open the page to try again.
                          </p>
                        </div>
                      </div>
                    ) : null}
                  </figure>

                  <div className="mt-3 grid gap-1 border-y border-line py-2">
                    <button
                      className="inline-flex min-h-11 items-center gap-2 rounded-md px-2 text-[13px]/[18px] font-medium text-accent transition-[background-color,transform] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk active:scale-[0.98] sm:min-h-10"
                      onClick={() => onOpenPreview(selectedDocument.id)}
                      type="button"
                    >
                      <ExternalLink aria-hidden="true" size={14} strokeWidth={1.5} />
                      View source
                    </button>
                    <button
                      className="inline-flex min-h-11 items-center gap-2 rounded-md px-2 text-[13px]/[18px] font-medium text-ink-2 transition-[background-color,color] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk hover:text-ink disabled:pointer-events-none disabled:opacity-45 sm:min-h-10"
                      disabled={!canMutateSelectedDocument || Boolean(selectedDocumentAction)}
                      onClick={() => onReextract(selectedDocument.id)}
                      type="button"
                    >
                      <RefreshCw aria-hidden="true" size={14} strokeWidth={1.5} />
                      {selectedDocumentAction === "reextracting" ? "Starting…" : "Extract again"}
                    </button>
                  </div>

                  {pendingDeleteId === selectedDocument.id ? (
                    <div
                      aria-label={`Confirm removal of ${selectedDocument.filename}`}
                      className="mt-3 border-l-2 border-bad pl-3"
                    >
                      <p className="text-[12px]/[18px] text-bad">
                        Remove this file and its extracted details? The original remains retained.
                      </p>
                      <div className="mt-2 flex flex-wrap gap-2">
                        <button
                          className="min-h-9 rounded-md px-2.5 text-[12px]/[18px] font-medium text-ink-2 hover:bg-surface-sunk"
                          onClick={() => setPendingDeleteId(null)}
                          type="button"
                        >
                          Cancel
                        </button>
                        <button
                          className="min-h-9 rounded-md border border-bad px-2.5 text-[12px]/[18px] font-medium text-bad disabled:opacity-50"
                          disabled={selectedDocumentAction === "deleting"}
                          onClick={() => {
                            onRemove(selectedDocument.id);
                            setPendingDeleteId(null);
                          }}
                          type="button"
                        >
                          {selectedDocumentAction === "deleting" ? "Removing…" : "Remove from case"}
                        </button>
                      </div>
                    </div>
                  ) : (
                    <button
                      className="mt-2 inline-flex min-h-11 w-full items-center gap-2 rounded-md px-2 text-[13px]/[18px] font-medium text-ink-2 transition-[background-color,color] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk hover:text-bad disabled:pointer-events-none disabled:opacity-45 sm:min-h-10"
                      disabled={!canMutateSelectedDocument || Boolean(selectedDocumentAction)}
                      onClick={() => setPendingDeleteId(selectedDocument.id)}
                      title={
                        selectedDocumentProcessing
                          ? "Wait for extraction to finish before removing this file from the case."
                          : undefined
                      }
                      type="button"
                    >
                      <Trash2 aria-hidden="true" size={14} strokeWidth={1.5} />
                      {selectedDocumentAction === "deleting"
                        ? "Removing…"
                        : selectedDocumentProcessing
                          ? "Remove when extraction finishes"
                          : "Remove from case"}
                    </button>
                  )}

                  {selectedDocument.error ? (
                    <p className="mt-2 border-l-2 border-bad pl-3 text-[12px]/[18px] text-bad" role="alert">
                      {selectedDocument.error}
                    </p>
                  ) : null}
                </>
              ) : null}
            </aside>

            <section className="min-w-0" aria-labelledby="detected-fields-title">
              <div className="flex items-end justify-between gap-4 pb-3">
                <div>
                  <p className="micro-label">Detected fields</p>
                  <h2
                    className="mt-1 font-display text-[22px]/[26px] font-semibold tracking-[-0.02em] text-ink"
                    id="detected-fields-title"
                  >
                    {selectedDocument
                      ? documentTypeLabel(selectedDocument.documentType)
                      : "Case details"}
                  </h2>
                </div>
                <RuledListData className="text-ink-2">
                  {selectedFields.length} fields
                </RuledListData>
              </div>

              {selectedFields.length === 0 ? (
                <div className="border-y border-line py-8">
                  <FileSearch aria-hidden="true" className="text-ink-2" size={22} strokeWidth={1.5} />
                  <p className="mt-3 text-[14px]/[21px] text-ink-2">
                    {selectedDocument?.status === "extracting" || selectedDocument?.status === "queued"
                      ? "Extraction is still running. You can continue and return later."
                      : "No structured fields were returned for this document. Add the missing details in the next step."}
                  </p>
                </div>
              ) : (
                <RuledList>
                  {selectedFields.map((field, index) => {
                    const lowConfidence =
                      field.confidence !== null &&
                      field.confidence < LOW_CONFIDENCE_THRESHOLD;
                    return (
                      <RuledListItem
                        className="grid gap-3"
                        key={`${field.fieldKey}-${field.entityKey ?? "none"}-${field.claimIds.join("-")}`}
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <label
                            className="text-[14px]/[20px] font-medium text-ink"
                            htmlFor={`review-${selectedDocument?.id}-${field.fieldKey}-${index}`}
                          >
                            {field.label}
                          </label>
                          {lowConfidence ? (
                            <Stamp tone="pending">Check source</Stamp>
                          ) : null}
                        </div>
                        <input
                          autoComplete="off"
                          className={`h-11 w-full rounded-md border bg-surface px-3 text-[15px]/[22px] text-ink transition-[border-color,box-shadow] duration-150 ease-[var(--ease-interface)] focus:border-focus-ring focus:outline-none focus:ring-2 focus:ring-focus-ring/20 sm:h-10 ${
                            lowConfidence ? "border-warn" : "border-line-strong"
                          }`}
                          id={`review-${selectedDocument?.id}-${field.fieldKey}-${index}`}
                          name={field.fieldKey}
                          onChange={(event) => onFieldChange(field, event.target.value)}
                          type="text"
                          value={field.value}
                        />
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <ProvenanceChip
                            claim={receiptForReviewField(field)}
                            document={selectedDocument}
                            onOpenDocument={(documentId, page) =>
                              onOpenPreview(documentId, page)
                            }
                          />
                          {field.confidence !== null ? (
                            <span className="font-mono text-[11px]/[16px] text-ink-2 tabular">
                              confidence {Math.round(field.confidence * 100)}%
                            </span>
                          ) : null}
                        </div>
                      </RuledListItem>
                    );
                  })}
                </RuledList>
              )}
            </section>
          </div>
        </FileTabs>
      )}

      <div className="mt-8 flex flex-wrap-reverse items-center gap-3 border-t border-line pt-6">
        <button
          className="min-h-11 rounded-md border border-line-strong bg-surface px-4 text-[14px]/[20px] font-medium text-ink transition-[background-color,transform] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk active:scale-[0.98] sm:min-h-10"
          onClick={onBack}
          type="button"
        >
          Back
        </button>
        {dirtyCount > 0 ? (
          <button
            className="inline-flex min-h-11 items-center gap-2 rounded-md border border-line-strong bg-surface px-4 text-[14px]/[20px] font-medium text-ink transition-[background-color,transform] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk active:scale-[0.98] disabled:pointer-events-none disabled:opacity-45 sm:min-h-10"
            disabled={saveState === "saving"}
            onClick={onSave}
            type="button"
          >
            {saveState === "saved" ? <Check aria-hidden="true" size={15} strokeWidth={1.75} /> : null}
            {saveState === "saving" ? "Saving edits…" : `Save ${dirtyCount} edit${dirtyCount === 1 ? "" : "s"}`}
          </button>
        ) : null}
        <button
          className="min-h-11 rounded-md bg-accent px-4 text-[14px]/[20px] font-medium text-accent-ink transition-[opacity,transform] duration-150 ease-[var(--ease-interface)] hover:opacity-90 active:scale-[0.98] sm:min-h-10"
          onClick={onContinue}
          type="button"
        >
          Complete your profile
        </button>
      </div>
    </section>
  );
}
