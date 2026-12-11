"use client";

import { useRef, useState } from "react";
import { AlertTriangle, FileText, Upload } from "lucide-react";

import type { CaseDocument } from "@/lib/case-api";

export type Ds160ImportPhase =
  | "idle"
  | "uploading"
  | "extracting"
  | "ready"
  | "error";

export interface Ds160ImportState {
  document: CaseDocument | null;
  error: string | null;
  phase: Ds160ImportPhase;
  progress: number;
}

interface Ds160ImportProps {
  disabled?: boolean;
  importState: Ds160ImportState;
  onFile: (file: File) => void;
}

const MAX_UPLOAD_BYTES = 20 * 1024 * 1024;
const ACCEPTED_MEDIA_TYPES = new Set([
  "application/pdf",
  "image/heic",
  "image/heic-sequence",
  "image/heif",
  "image/heif-sequence",
  "image/jpeg",
  "image/png",
  "image/webp",
  "image/x-heic",
  "image/x-heic-sequence",
  "image/x-heif",
  "image/x-heif-sequence",
]);
const ACCEPTED_EXTENSIONS = new Set([
  ".heic",
  ".heif",
  ".jpeg",
  ".jpg",
  ".pdf",
  ".png",
  ".webp",
]);

export function isAcceptedDs160File(
  file: Pick<File, "name" | "size" | "type">,
): boolean {
  if (file.size <= 0 || file.size > MAX_UPLOAD_BYTES) return false;
  const mediaType = file.type.trim().toLowerCase();
  if (ACCEPTED_MEDIA_TYPES.has(mediaType)) return true;
  const normalizedName = file.name.trim().toLowerCase();
  const extension = normalizedName.includes(".")
    ? `.${normalizedName.split(".").at(-1)}`
    : "";
  return (
    (mediaType === "" || mediaType === "application/octet-stream") &&
    ACCEPTED_EXTENSIONS.has(extension)
  );
}

export function ds160ImportStateFromDocuments(
  documents: readonly CaseDocument[],
): Ds160ImportState | null {
  const document = [...documents]
    .reverse()
    .find((candidate) => candidate.document_type === "ds160_confirmation");
  if (!document) return null;
  if (document.status === "done" || document.status === "needs_review") {
    return { document, error: null, phase: "ready", progress: 100 };
  }
  if (document.status === "failed") {
    return {
      document,
      error:
        "We could not read this artifact. Continue manually or try a clearer copy.",
      phase: "error",
      progress: 100,
    };
  }
  return { document, error: null, phase: "extracting", progress: 100 };
}

export function Ds160Import({
  disabled = false,
  importState,
  onFile,
}: Ds160ImportProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [selectionError, setSelectionError] = useState<string | null>(null);
  const busy =
    importState.phase === "uploading" || importState.phase === "extracting";
  const interactionDisabled = disabled || busy;

  const acceptFile = (file: File | undefined) => {
    if (!file) return;
    if (!isAcceptedDs160File(file)) {
      setSelectionError("Use one PDF or image under 20 MB.");
      return;
    }
    setSelectionError(null);
    onFile(file);
  };

  return (
    <section
      aria-labelledby="ds160-import-title"
      className="border-y border-line py-6"
    >
      <div className="grid gap-6 md:grid-cols-[minmax(0,1fr)_minmax(18rem,0.72fr)] md:items-start">
        <div>
          <p className="micro-label">Optional accelerator</p>
          <h2
            className="mt-2 font-display text-[1.75rem]/[1.05] tracking-[-0.02em] text-ink"
            id="ds160-import-title"
          >
            Import a DS-160 document
          </h2>
          <p className="mt-3 max-w-[62ch] text-[14px]/[22px] text-ink-2">
            Add a confirmation page or supported application copy. We will read
            what the artifact contains, attach source receipts, and prefill the
            matching fields for your confirmation.
          </p>
          <p className="mt-3 max-w-[62ch] text-[13px]/[20px] text-ink-2">
            Import is optional. Every section below remains available for manual entry.
          </p>
        </div>

        <div>
          <button
            aria-busy={busy}
            className={`flex min-h-36 w-full flex-col items-start justify-center rounded-md border border-dashed px-5 py-6 text-left transition-[background-color,border-color,transform] duration-150 ease-[var(--ease-interface)] active:scale-[0.99] motion-reduce:transform-none motion-reduce:transition-none disabled:pointer-events-none disabled:opacity-55 ${
              dragging
                ? "border-focus-ring bg-surface-sunk"
                : "border-line-strong bg-surface hover:border-focus-ring hover:bg-surface-sunk"
            }`}
            disabled={interactionDisabled}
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
              acceptFile(event.dataTransfer.files[0]);
            }}
            type="button"
          >
            <Upload aria-hidden="true" size={19} strokeWidth={1.5} />
            <span className="mt-3 text-[14px]/[20px] font-medium text-ink">
              {busy ? "Reading your DS-160 document…" : "Choose a DS-160 document"}
            </span>
            <span className="mt-1 font-mono text-[10px]/[17px] text-ink-2">
              PDF · JPG · PNG · WEBP · HEIC · HEIF / 20 MB
            </span>
          </button>
          <input
            accept=".pdf,.jpg,.jpeg,.png,.webp,.heic,.heif,application/pdf,image/jpeg,image/png,image/webp,image/heic,image/heif,image/x-heic,image/x-heif,image/heic-sequence,image/heif-sequence"
            aria-hidden="true"
            className="hidden"
            name="ds160-document"
            onChange={(event) => {
              acceptFile(event.target.files?.[0]);
              event.target.value = "";
            }}
            ref={inputRef}
            tabIndex={-1}
            type="file"
          />
        </div>
      </div>

      {selectionError ? (
        <p
          className="mt-4 flex items-start gap-2 border-l-2 border-bad pl-3 text-[13px]/[19px] text-bad"
          role="alert"
        >
          <AlertTriangle
            aria-hidden="true"
            className="mt-0.5 shrink-0"
            size={15}
            strokeWidth={1.5}
          />
          {selectionError}
        </p>
      ) : null}

      {importState.phase !== "idle" || importState.document || importState.error ? (
        <div className="mt-5 grid gap-3 border-t border-line pt-4 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-center">
          <div className="flex min-w-0 items-start gap-3">
            <FileText
              aria-hidden="true"
              className="mt-0.5 shrink-0 text-ink-2"
              size={17}
              strokeWidth={1.5}
            />
            <div className="min-w-0">
              <p className="truncate text-[13px]/[19px] font-medium text-ink">
                {importState.document?.filename ?? "DS-160 import"}
              </p>
              <p className="mt-0.5 text-[12px]/[18px] text-ink-2">
                {importStatusLabel(importState)}
              </p>
            </div>
          </div>
          <p
            aria-live="polite"
            className={`font-mono text-[10px]/[16px] uppercase tracking-[0.06em] ${
              importState.phase === "error" ? "text-bad" : "text-ink-2"
            }`}
            role="status"
          >
            {importState.phase === "uploading"
              ? `${importState.progress}% uploaded`
              : importState.phase}
          </p>
        </div>
      ) : null}
    </section>
  );
}

function importStatusLabel(state: Ds160ImportState): string {
  if (state.error) return state.error;
  switch (state.phase) {
    case "uploading":
      return "Uploading to this case file.";
    case "extracting":
      return "Reading the artifact and attaching source receipts.";
    case "ready":
      return "Import complete. Review the prefilled answers below.";
    case "error":
      return "The import could not be completed. Manual entry remains available.";
    case "idle":
      return "Ready to import.";
  }
}
