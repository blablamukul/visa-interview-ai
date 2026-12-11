"use client";

import { useMemo } from "react";
import { Check, ChevronLeft, ChevronRight } from "lucide-react";

import { FileTabs, type FileTabItem } from "@/components/design/file-tabs";
import {
  RuledList,
  RuledListItem,
} from "@/components/design/ruled-list";
import type { CaseClaim } from "@/lib/case-api";

import {
  GAP_CHUNKS,
  gapSectionCompletion,
  type IntakeDocumentDraft,
  type ReviewFieldDraft,
} from "./intake-state";
import { ProvenanceChip } from "./provenance-chip";

interface GapFillStepProps {
  chunkIndex: number;
  documents: IntakeDocumentDraft[];
  gapFields: Record<string, string>;
  manualFieldKeys: string[];
  onBack: () => void;
  onChunkChange: (chunkIndex: number) => void;
  onContinue: () => void;
  onFieldBlur: (fieldKey: string, value: string) => void;
  onFieldChange: (fieldKey: string, value: string) => void;
  onOpenSource: (documentId: string, page: number | null) => void;
  provenanceByField: Record<string, ReviewFieldDraft | undefined>;
  saveState: "idle" | "saving" | "saved" | "error";
}

const INPUT_CLASS =
  "w-full rounded-md border border-line-strong bg-surface px-3 text-[15px]/[22px] text-ink transition-[border-color,box-shadow] duration-150 ease-[var(--ease-interface)] focus:border-focus-ring focus:outline-none focus:ring-2 focus:ring-focus-ring/20";

function receiptForField(
  fieldKey: string,
  value: string,
  provenance: ReviewFieldDraft | undefined,
  manual: boolean,
): CaseClaim | null {
  if (manual) {
    return {
      field_key: fieldKey,
      id: `gap-fill:${fieldKey}`,
      provenance: "user_entered",
      source: { context: "gap_fill", kind: "user_entered" },
      value,
    };
  }
  if (!provenance) return null;
  return {
    confidence: provenance.confidence,
    currency: provenance.currency,
    entity_key: provenance.entityKey,
    field_key: provenance.fieldKey,
    id: provenance.claimIds.at(-1) ?? `receipt:${fieldKey}`,
    page: provenance.page,
    provenance: provenance.provenance,
    source: {
      context: provenance.sourceContext ?? undefined,
      document_id: provenance.sourceDocumentId ?? undefined,
      kind: provenance.sourceKind ?? undefined,
    },
    source_document_id: provenance.sourceDocumentId,
    value: provenance.value,
    verbatim: provenance.verbatim,
  };
}

function saveStateLabel(saveState: GapFillStepProps["saveState"]): string {
  switch (saveState) {
    case "saving":
      return "saving";
    case "saved":
      return "saved";
    case "error":
      return "saved on this device";
    case "idle":
      return "autosaves on field exit";
  }
}

export function GapFillStep({
  chunkIndex,
  documents,
  gapFields,
  manualFieldKeys,
  onBack,
  onChunkChange,
  onContinue,
  onFieldBlur,
  onFieldChange,
  onOpenSource,
  provenanceByField,
  saveState,
}: GapFillStepProps) {
  const chunk = GAP_CHUNKS[chunkIndex];
  const finalChunk = chunkIndex === GAP_CHUNKS.length - 1;
  const manualFieldKey = manualFieldKeys.join("\u0000");
  const manualFields = useMemo(
    () => new Set(manualFieldKey ? manualFieldKey.split("\u0000") : []),
    [manualFieldKey],
  );
  const documentsById = useMemo(
    () => new Map(documents.map((document) => [document.id, document])),
    [documents],
  );
  const sectionTabs = useMemo<readonly FileTabItem<string>[]>(
    () =>
      GAP_CHUNKS.map((section, index) => {
        const completion = gapSectionCompletion(gapFields, index);
        return {
          label: section.eyebrow,
          meta: completion.complete
            ? "done"
            : `${completion.completed}/${completion.total}`,
          value: String(index),
        };
      }),
    [gapFields],
  );

  return (
    <section aria-labelledby="gap-fill-title" className="page-enter max-w-[900px]">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="micro-label mb-3">Complete your profile</p>
          <h1
            className="font-display text-[36px]/[38px] font-semibold tracking-[-0.02em]"
            id="gap-fill-title"
          >
            {chunk.title}
          </h1>
        </div>
        <span className="font-mono text-[12px]/[18px] text-ink-2 tabular">
          File {String(chunkIndex + 1).padStart(2, "0")} / {String(GAP_CHUNKS.length).padStart(2, "0")}
        </span>
      </div>
      <p className="mt-4 max-w-[64ch] text-[15px]/[24px] text-ink-2">
        {chunk.description}
      </p>

      <FileTabs
        ariaLabel="Profile sections"
        className="mt-8"
        items={sectionTabs}
        onValueChange={(value) => onChunkChange(Number(value))}
        panelClassName="px-4 py-2 sm:px-6"
        panelId="profile-section-panel"
        value={String(chunkIndex)}
      >
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line py-4">
          <div>
            <p className="micro-label">{chunk.eyebrow}</p>
            <p className="mt-1 text-[13px]/[19px] text-ink-2">
              Label, guidance, answer, and source stay together in each ruled row.
            </p>
          </div>
          <p
            aria-live="polite"
            className="font-mono text-[11px]/[16px] text-ink-2"
            role="status"
          >
            {saveState === "saved" ? (
              <span className="inline-flex items-center gap-1.5">
                <Check aria-hidden="true" size={12} strokeWidth={1.75} />
                {saveStateLabel(saveState)}
              </span>
            ) : (
              saveStateLabel(saveState)
            )}
          </p>
        </div>

        <RuledList>
          {chunk.fields.map((field) => {
            const helperId = `gap-spec-${field.fieldKey}`;
            const provenance = provenanceByField[field.fieldKey];
            const receipt = receiptForField(
              field.fieldKey,
              gapFields[field.fieldKey] ?? "",
              provenance,
              manualFields.has(field.fieldKey),
            );
            const sourceDocumentId =
              receipt?.source_document_id ?? receipt?.source?.document_id ?? null;
            const sourceDocument = sourceDocumentId
              ? documentsById.get(sourceDocumentId)
              : undefined;

            return (
              <RuledListItem className="grid gap-3" key={field.fieldKey}>
                <div>
                  <label
                    className="text-[14px]/[20px] font-medium text-ink"
                    htmlFor={`gap-${field.fieldKey}`}
                  >
                    {field.label}
                  </label>
                  <div className="mt-1" id={helperId}>
                    <p className="text-[12px]/[18px] text-ink-2">
                      {field.spec.what}
                    </p>
                    <details className="mt-1 text-[12px]/[18px] text-ink-2">
                      <summary className="min-h-8 cursor-pointer text-accent underline decoration-accent/30 underline-offset-4 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring">
                        Format, example, and source
                      </summary>
                      <dl className="mt-2 grid gap-1 border-l border-line pl-3">
                        <div>
                          <dt className="inline font-medium text-ink">Format: </dt>
                          <dd className="inline">{field.spec.format}</dd>
                        </div>
                        <div>
                          <dt className="inline font-medium text-ink">Example: </dt>
                          <dd className="inline">{field.spec.example}</dd>
                        </div>
                        <div>
                          <dt className="inline font-medium text-ink">Source: </dt>
                          <dd className="inline">{field.spec.source}</dd>
                        </div>
                      </dl>
                    </details>
                  </div>
                </div>

                {field.multiline ? (
                  <textarea
                    aria-describedby={helperId}
                    autoComplete={field.autoComplete ?? "off"}
                    className={`${INPUT_CLASS} min-h-[104px] resize-y py-2.5`}
                    id={`gap-${field.fieldKey}`}
                    inputMode={field.inputMode}
                    name={field.fieldKey}
                    onBlur={(event) =>
                      onFieldBlur(field.fieldKey, event.currentTarget.value)
                    }
                    onChange={(event) =>
                      onFieldChange(field.fieldKey, event.target.value)
                    }
                    spellCheck={
                      field.fieldKey !== "vetting.social_media_identifiers"
                    }
                    value={gapFields[field.fieldKey] ?? ""}
                  />
                ) : (
                  <input
                    aria-describedby={helperId}
                    autoComplete={field.autoComplete ?? "off"}
                    className={`${INPUT_CLASS} h-11 sm:h-10`}
                    id={`gap-${field.fieldKey}`}
                    inputMode={field.inputMode}
                    name={field.fieldKey}
                    onBlur={(event) =>
                      onFieldBlur(field.fieldKey, event.currentTarget.value)
                    }
                    onChange={(event) =>
                      onFieldChange(field.fieldKey, event.target.value)
                    }
                    type="text"
                    value={gapFields[field.fieldKey] ?? ""}
                  />
                )}

                {receipt ? (
                  <div>
                    <ProvenanceChip
                      claim={receipt}
                      document={sourceDocument}
                      onOpenDocument={onOpenSource}
                    />
                  </div>
                ) : null}
              </RuledListItem>
            );
          })}
        </RuledList>
      </FileTabs>

      <div className="mt-8 flex flex-wrap-reverse items-center gap-3 border-t border-line pt-6">
        <button
          className="inline-flex min-h-11 items-center gap-2 rounded-md border border-line-strong bg-surface px-4 text-[14px]/[20px] font-medium text-ink transition-[background-color,transform] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk active:scale-[0.98] sm:min-h-10"
          onClick={() => {
            if (chunkIndex === 0) {
              onBack();
            } else {
              onChunkChange(chunkIndex - 1);
            }
          }}
          type="button"
        >
          <ChevronLeft aria-hidden="true" size={16} strokeWidth={1.5} />
          Back
        </button>
        <button
          className="inline-flex min-h-11 items-center gap-2 rounded-md bg-accent px-4 text-[14px]/[20px] font-medium text-accent-ink transition-[opacity,transform] duration-150 ease-[var(--ease-interface)] hover:opacity-90 active:scale-[0.98] sm:min-h-10"
          onClick={() => {
            if (finalChunk) {
              onContinue();
            } else {
              onChunkChange(chunkIndex + 1);
            }
          }}
          type="button"
        >
          {finalChunk ? "Review your profile" : "Next section"}
          <ChevronRight aria-hidden="true" size={16} strokeWidth={1.5} />
        </button>
      </div>
    </section>
  );
}
