"use client";

import { useRef, useState } from "react";
import {
  AlertTriangle,
  FileText,
  RefreshCw,
  Trash2,
  Upload,
} from "lucide-react";

import {
  RuledList,
  RuledListData,
  RuledListItem,
} from "@/components/design/ruled-list";

import {
  documentTypeLabel,
  isAcceptedIntakeFile,
  type IntakeDocumentAction,
  type IntakeDocumentDraft,
} from "./intake-state";

interface UploadStepProps {
  actionByDocumentId: Record<string, IntakeDocumentAction | undefined>;
  documents: IntakeDocumentDraft[];
  onBack: () => void;
  onContinueToReview: () => void;
  onFiles: (files: File[]) => void;
  onReextract: (documentId: string) => void;
  onRemove: (documentId: string) => void;
  onRetry: (documentId: string) => void;
  onSkipToGapFill: () => void;
  selectedDocumentTypes: string[];
}

function formatBytes(bytes: number): string {
  if (bytes < 1024 * 1024) {
    return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function documentStage(document: IntakeDocumentDraft): {
  className: string;
  label: string;
} {
  switch (document.status) {
    case "uploading":
      return { className: "text-ink-2", label: `uploading · ${document.progress}%` };
    case "queued":
      return { className: "text-ink-2", label: "uploaded · waiting to read" };
    case "extracting":
      return {
        className: "text-ink",
        label: document.pageCount
          ? `reading · ${document.pageCount} page${document.pageCount === 1 ? "" : "s"}`
          : "reading document",
      };
    case "done":
      return { className: "text-good", label: "done" };
    case "needs_review":
      return { className: "text-warn", label: "done · review required" };
    case "failed":
      return { className: "text-bad", label: "failed" };
    case "local":
      return { className: "text-ink-2", label: "selected · on this device" };
  }
}

export function UploadStep({
  actionByDocumentId,
  documents,
  onBack,
  onContinueToReview,
  onFiles,
  onReextract,
  onRemove,
  onRetry,
  onSkipToGapFill,
  selectedDocumentTypes,
}: UploadStepProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [pendingDeleteId, setPendingDeleteId] = useState<string | null>(null);
  const [selectionError, setSelectionError] = useState<string | null>(null);

  const acceptFiles = (incoming: File[]) => {
    const supported = incoming.filter(isAcceptedIntakeFile);
    const rejected = incoming.length - supported.length;
    setSelectionError(
      rejected > 0
        ? `${rejected} file${rejected === 1 ? " was" : "s were"} skipped. Use a PDF or image under 20 MB.`
        : null,
    );
    if (supported.length > 0) {
      onFiles(supported);
    }
  };
  const savedDocumentCount = documents.filter(
    (document) => !document.id.startsWith("local-"),
  ).length;
  const hasActiveExtraction = documents.some(
    (document) =>
      document.status === "uploading" ||
      document.status === "queued" ||
      document.status === "extracting",
  );

  return (
    <section aria-labelledby="intake-upload-title" className="page-enter max-w-[820px]">
      <p className="micro-label mb-3">Upload &amp; extract</p>
      <h1
        className="font-display text-[36px]/[38px] font-semibold tracking-[-0.02em]"
        id="intake-upload-title"
      >
        Add what is ready today.
      </h1>
      <p className="mt-4 max-w-[60ch] text-[15px]/[24px] text-ink-2">
        Upload several files at once. Every extracted detail stays attached to its source receipt.
      </p>

      {savedDocumentCount > 0 ? (
        <div className="mt-6 grid gap-1 border-y border-line py-3 sm:grid-cols-[9rem_minmax(0,1fr)] sm:gap-5" role="status">
          <span className="micro-label">Attached</span>
          <span className="text-[13px]/[20px] text-ink-2">
            {savedDocumentCount} saved file{savedDocumentCount === 1 ? "" : "s"} already belong to this case.
          </span>
        </div>
      ) : null}

      {selectedDocumentTypes.length > 0 ? (
        <div className="mt-4 grid gap-1 border-b border-line pb-3 sm:grid-cols-[9rem_minmax(0,1fr)] sm:gap-5" aria-label="Documents selected on the previous step">
          <span className="micro-label">Planned upload</span>
          <span className="font-mono text-[11px]/[18px] text-ink-2">
            {selectedDocumentTypes.map(documentTypeLabel).join(" · ")}
          </span>
        </div>
      ) : null}

      <div className="mt-8">
        <button
          className={`flex w-full min-h-44 flex-col items-start justify-center rounded-md border border-dashed px-5 py-8 text-left transition-[background-color,border-color] duration-150 ease-[var(--ease-interface)] sm:px-7 ${
            dragging
              ? "border-focus-ring bg-surface-sunk"
              : "border-line-strong bg-surface hover:border-focus-ring hover:bg-surface-sunk"
          }`}
          onClick={() => inputRef.current?.click()}
          onDragEnter={(event) => {
            event.preventDefault();
            setDragging(true);
          }}
          onDragLeave={(event) => {
            event.preventDefault();
            setDragging(false);
          }}
          onDragOver={(event) => event.preventDefault()}
          onDrop={(event) => {
            event.preventDefault();
            setDragging(false);
            acceptFiles(Array.from(event.dataTransfer.files));
          }}
          type="button"
        >
          <Upload aria-hidden="true" className="text-ink-2" size={20} strokeWidth={1.5} />
          <span className="mt-4 text-[15px]/[22px] font-medium text-ink">
            Drop files here or choose from your device
          </span>
          <span className="mt-1 font-mono text-[11px]/[18px] text-ink-2">
            PDF · JPG · PNG · WEBP · HEIC · HEIF / 20 MB each
          </span>
        </button>
        <input
          accept=".pdf,.jpg,.jpeg,.png,.webp,.heic,.heif,application/pdf,image/jpeg,image/png,image/webp,image/heic,image/heif"
          aria-hidden="true"
          className="hidden"
          name="case-documents"
          multiple
          onChange={(event) => {
            acceptFiles(Array.from(event.target.files ?? []));
            event.target.value = "";
          }}
          ref={inputRef}
          tabIndex={-1}
          type="file"
        />
        {selectionError ? (
          <p className="mt-3 flex items-start gap-2 border-l-2 border-bad pl-3 text-[13px]/[19px] text-bad" role="alert">
            <AlertTriangle aria-hidden="true" className="mt-0.5 shrink-0" size={16} strokeWidth={1.5} />
            {selectionError}
          </p>
        ) : null}
      </div>

      <section className="mt-10" aria-labelledby="uploaded-files-title" aria-live="polite">
        <div className="flex items-end justify-between gap-4 pb-3">
          <div>
            <p className="micro-label">Extraction register</p>
            <h2
              className="mt-1 font-display text-[22px]/[26px] font-semibold tracking-[-0.02em]"
              id="uploaded-files-title"
            >
              Files in this case
            </h2>
          </div>
          <RuledListData className="text-ink-2">{documents.length} added</RuledListData>
        </div>

        {documents.length === 0 ? (
          <div className="border-y border-line py-8">
            <p className="text-[14px]/[21px] text-ink-2">No files added yet.</p>
            <p className="mt-1 text-[13px]/[19px] text-ink-2">
              You can continue and fill the case file manually.
            </p>
          </div>
        ) : (
          <RuledList>
            {documents.map((document) => {
              const stage = documentStage(document);
              const active =
                document.status === "uploading" ||
                document.status === "queued" ||
                document.status === "extracting";
              const action = actionByDocumentId[document.id];
              const localDocument = document.id.startsWith("local-");
              const canActOnServerDocument =
                !localDocument && Boolean(document.latestExtractionRunId);
              const canDelete = localDocument || (canActOnServerDocument && !active);
              const canReextract =
                canActOnServerDocument &&
                (document.status === "done" ||
                  document.status === "needs_review" ||
                  document.status === "failed");

              return (
                <RuledListItem key={document.id}>
                  <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-start">
                    <div className="min-w-0">
                      <div className="flex items-start gap-3">
                        <FileText aria-hidden="true" className="mt-0.5 shrink-0 text-ink-2" size={18} strokeWidth={1.5} />
                        <div className="min-w-0">
                          <p className="truncate text-[14px]/[20px] font-medium text-ink">
                            {document.filename}
                          </p>
                          <p className="mt-1 font-mono text-[11px]/[17px] text-ink-2">
                            {formatBytes(document.sizeBytes)} · {documentTypeLabel(document.documentType)}
                          </p>
                        </div>
                      </div>

                      {document.status === "uploading" ? (
                        <div
                          aria-label={`Upload ${document.progress}% complete`}
                          aria-valuemax={100}
                          aria-valuemin={0}
                          aria-valuenow={document.progress}
                          className="mt-3 h-px bg-line"
                          role="progressbar"
                        >
                          <div
                            className="h-px bg-ink transition-[width] duration-150 ease-[var(--ease-interface)]"
                            style={{ width: `${document.progress}%` }}
                          />
                        </div>
                      ) : null}

                      {document.error ? (
                        <div className="mt-3 border-l-2 border-bad pl-3">
                          <p className="text-[13px]/[19px] text-bad">{document.error}</p>
                          {localDocument ? (
                            <button
                              className="mt-2 inline-flex min-h-11 items-center gap-1.5 rounded-md px-2 text-[13px]/[18px] font-medium text-ink-2 transition-colors duration-150 hover:bg-surface-sunk hover:text-ink sm:min-h-10"
                              onClick={() => onRetry(document.id)}
                              type="button"
                            >
                              <RefreshCw aria-hidden="true" size={14} strokeWidth={1.5} />
                              Try upload again
                            </button>
                          ) : null}
                        </div>
                      ) : null}
                    </div>

                    <div className="sm:text-right">
                      <p className={`font-mono text-[11px]/[17px] ${stage.className}`}>
                        {stage.label}
                      </p>
                      <div className="mt-2 flex flex-wrap gap-1 sm:justify-end">
                        {canReextract ? (
                          <button
                            className="inline-flex min-h-11 items-center gap-1.5 rounded-md px-2.5 text-[12px]/[18px] font-medium text-ink-2 transition-colors duration-150 hover:bg-surface-sunk hover:text-ink disabled:pointer-events-none disabled:opacity-50 sm:min-h-10"
                            disabled={Boolean(action)}
                            onClick={() => onReextract(document.id)}
                            type="button"
                          >
                            <RefreshCw aria-hidden="true" size={14} strokeWidth={1.5} />
                            {action === "reextracting" ? "Starting extraction…" : "Extract again"}
                          </button>
                        ) : null}

                        {pendingDeleteId === document.id ? (
                          <div
                            aria-label={`Confirm removal of ${document.filename}`}
                            className="w-full border-l-2 border-bad pl-3 text-left sm:max-w-[18rem]"
                          >
                            <span className="text-[12px]/[18px] text-bad">
                              Remove from this case?
                            </span>
                            <div className="mt-1 flex flex-wrap gap-1">
                              <button
                                className="min-h-9 rounded-md px-2 text-[12px]/[18px] font-medium text-ink-2 hover:bg-surface-sunk"
                                onClick={() => setPendingDeleteId(null)}
                                type="button"
                              >
                                Cancel
                              </button>
                              <button
                                className="min-h-9 rounded-md border border-bad px-2.5 text-[12px]/[18px] font-medium text-bad disabled:opacity-50"
                                disabled={action === "deleting"}
                                onClick={() => {
                                  onRemove(document.id);
                                  setPendingDeleteId(null);
                                }}
                                type="button"
                              >
                                {action === "deleting" ? "Removing…" : "Remove from case"}
                              </button>
                            </div>
                          </div>
                        ) : (
                          <button
                            className="inline-flex min-h-11 items-center gap-1.5 rounded-md px-2.5 text-[12px]/[18px] font-medium text-ink-2 transition-colors duration-150 hover:bg-surface-sunk hover:text-bad disabled:pointer-events-none disabled:opacity-45 sm:min-h-10"
                            disabled={!canDelete || Boolean(action)}
                            onClick={() => setPendingDeleteId(document.id)}
                            title={
                              active
                                ? "Wait for the current upload or extraction to finish before removing this file from the case."
                                : undefined
                            }
                            type="button"
                          >
                            <Trash2 aria-hidden="true" size={14} strokeWidth={1.5} />
                            {action === "deleting"
                              ? "Removing…"
                              : active
                                ? "Remove when finished"
                                : "Remove from case"}
                          </button>
                        )}
                      </div>
                    </div>
                  </div>
                  {canDelete && !localDocument ? (
                    <p className="mt-2 text-[11px]/[16px] text-ink-3">
                      Removing detaches this file from the current case. The original remains retained.
                    </p>
                  ) : null}
                </RuledListItem>
              );
            })}
          </RuledList>
        )}
      </section>

      <div className="mt-8 flex flex-wrap-reverse items-center gap-3 border-t border-line pt-6">
        <button
          className="min-h-11 rounded-md border border-line-strong bg-surface px-4 text-[14px]/[20px] font-medium text-ink transition-[background-color,transform] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk active:scale-[0.98] sm:min-h-10"
          onClick={onBack}
          type="button"
        >
          Back
        </button>
        {documents.length > 0 ? (
          <button
            className="min-h-11 rounded-md bg-accent px-4 text-[14px]/[20px] font-medium text-accent-ink transition-[opacity,transform] duration-150 ease-[var(--ease-interface)] hover:opacity-90 active:scale-[0.98] sm:min-h-10"
            onClick={onContinueToReview}
            type="button"
          >
            Confirm extracted details
          </button>
        ) : (
          <button
            className="min-h-11 rounded-md bg-accent px-4 text-[14px]/[20px] font-medium text-accent-ink transition-[opacity,transform] duration-150 ease-[var(--ease-interface)] hover:opacity-90 active:scale-[0.98] sm:min-h-10"
            onClick={onSkipToGapFill}
            type="button"
          >
            Fill details manually
          </button>
        )}
        {documents.length > 0 ? (
          <button
            className="min-h-11 rounded-md px-4 text-[14px]/[20px] font-medium text-ink-2 transition-[background-color,color,transform] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk hover:text-ink active:scale-[0.98] sm:min-h-10"
            onClick={onSkipToGapFill}
            type="button"
          >
            {hasActiveExtraction
              ? "Complete your profile while extraction runs"
              : "Continue to complete your profile"}
          </button>
        ) : null}
      </div>
    </section>
  );
}
