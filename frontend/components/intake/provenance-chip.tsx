"use client";

import { ChevronRight, ExternalLink, FileText, PenLine } from "lucide-react";

import type { CaseClaim } from "@/lib/case-api";

import type { IntakeDocumentDraft } from "./intake-state";

export interface ProvenanceChipProps {
  claim: CaseClaim;
  document?: IntakeDocumentDraft | null;
  onOpenDocument?: (documentId: string, page: number | null) => void;
}

const MANUAL_LABEL = "You entered this during gap filling";
const CHIP_CLASS =
  "inline-flex min-h-8 max-w-full items-center gap-1.5 rounded-md border border-line bg-surface px-2.5 py-1 font-mono text-[11px]/[16px] text-ink-2";

function sourceDocumentId(claim: CaseClaim): string | null {
  return claim.source?.document_id ?? claim.source_document_id ?? null;
}

function manualLabel(claim: CaseClaim): string | null {
  if (claim.source?.context === "gap_fill") return MANUAL_LABEL;
  if (claim.source?.context === "review") {
    return "You confirmed or edited this";
  }
  if (
    claim.source?.kind === "user_entered" || claim.provenance === "user_entered"
  ) {
    return "You entered this";
  }
  return null;
}

function isExtractedClaim(claim: CaseClaim): boolean {
  return (
    claim.source?.kind === "extracted" ||
    claim.provenance?.startsWith("extracted") === true ||
    Boolean(sourceDocumentId(claim))
  );
}

function unavailableSourceLabel(claim: CaseClaim): string {
  return claim.source?.kind === "system_derived"
    ? "Calculated from your case"
    : "Source unavailable";
}

function dossierDocumentName(filename: string): string {
  return filename.replace(/\.(?:pdf|jpe?g|png|webp|heic|heif)$/i, "");
}

export function ProvenanceChip({
  claim,
  document,
  onOpenDocument,
}: ProvenanceChipProps) {
  const enteredLabel = manualLabel(claim);
  if (enteredLabel) {
    return (
      <span className={CHIP_CLASS}>
        <PenLine aria-hidden="true" className="shrink-0" size={13} strokeWidth={1.5} />
        <span>{enteredLabel}</span>
      </span>
    );
  }

  if (!isExtractedClaim(claim)) {
    return (
      <span className={CHIP_CLASS}>
        <FileText aria-hidden="true" className="shrink-0" size={13} strokeWidth={1.5} />
        <span>{unavailableSourceLabel(claim)}</span>
      </span>
    );
  }

  const citedDocumentId = sourceDocumentId(claim);
  const receiptDocument =
    document && (!citedDocumentId || document.id === citedDocumentId)
      ? document
      : null;
  const documentId = citedDocumentId ?? receiptDocument?.id ?? null;
  const page = typeof claim.page === "number" && claim.page > 0 ? claim.page : null;
  const documentName = receiptDocument
    ? dossierDocumentName(receiptDocument.filename)
    : "Source document unavailable";
  const sourceLabel = `${documentName}${page ? ` · p.${page}` : ""}`;
  const quote = claim.verbatim?.trim() || claim.source_excerpt?.trim() || null;

  if (!quote) {
    return onOpenDocument && documentId ? (
      <button
        aria-label={`Open ${sourceLabel}`}
        className={`${CHIP_CLASS} min-h-11 cursor-pointer transition-[background-color,color,transform] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk hover:text-ink active:scale-[0.98] sm:min-h-10`}
        onClick={() => onOpenDocument(documentId, page)}
        type="button"
      >
        <FileText aria-hidden="true" className="shrink-0" size={13} strokeWidth={1.5} />
        <span className="truncate">{sourceLabel}</span>
        <ExternalLink aria-hidden="true" className="shrink-0" size={12} strokeWidth={1.5} />
      </button>
    ) : (
      <span className={CHIP_CLASS}>
        <FileText aria-hidden="true" className="shrink-0" size={13} strokeWidth={1.5} />
        <span className="truncate">{sourceLabel}</span>
      </span>
    );
  }

  return (
    <details className="group relative max-w-full">
      <summary
        className={`${CHIP_CLASS} min-h-11 cursor-pointer list-none transition-[background-color,color] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk hover:text-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring sm:min-h-10`}
      >
        <FileText aria-hidden="true" className="shrink-0" size={13} strokeWidth={1.5} />
        <span className="truncate">{sourceLabel}</span>
        <ChevronRight
          aria-hidden="true"
          className="shrink-0 transition-transform duration-150 ease-[var(--ease-interface)] group-open:rotate-90"
          size={13}
          strokeWidth={1.5}
        />
      </summary>
      <div className="pointer-events-none invisible z-10 mt-2 block w-full rounded-md border border-line bg-surface p-3 opacity-0 shadow-[var(--shadow-paper)] transition-[opacity,visibility] duration-150 ease-[var(--ease-interface)] group-hover:pointer-events-auto group-hover:visible group-hover:opacity-100 group-focus-within:pointer-events-auto group-focus-within:visible group-focus-within:opacity-100 group-open:pointer-events-auto group-open:visible group-open:opacity-100 sm:absolute sm:left-0 sm:top-full sm:w-[min(22rem,calc(100vw-2rem))]">
        <p className="micro-label">Verbatim source</p>
        <blockquote className="mt-2 border-l border-line-strong pl-3 text-[12px]/[19px] text-ink-2">
          “{quote}”
        </blockquote>
        {onOpenDocument && documentId ? (
          <button
            className="mt-3 inline-flex min-h-11 items-center gap-1.5 rounded-md px-2 text-[12px]/[18px] font-medium text-accent transition-[background-color,transform] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk active:scale-[0.98] sm:min-h-10"
            onClick={() => onOpenDocument(documentId, page)}
            type="button"
          >
            {page ? `Open page ${page}` : "Open source document"}
            <ExternalLink aria-hidden="true" size={13} strokeWidth={1.5} />
          </button>
        ) : null}
      </div>
    </details>
  );
}
