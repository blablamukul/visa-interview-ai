"use client";

import { useEffect, useId, useMemo, useState } from "react";
import { Check } from "lucide-react";

import {
  RuledList,
  RuledListItem,
} from "@/components/design/ruled-list";
import type { CaseClaim, CaseConflict } from "@/lib/case-api";

import type { IntakeDocumentDraft } from "./intake-state";
import { ProvenanceChip } from "./provenance-chip";

export interface ConflictReviewSelection {
  entityKey: string | null;
  fieldKey: string;
  selectedClaimId: string;
}

export interface ConflictReviewExposure {
  claimIds: string[];
  entityKey: string | null;
  fieldKey: string;
}

export interface ConflictReviewProps {
  conflicts: readonly CaseConflict[];
  documents: readonly IntakeDocumentDraft[];
  onConfirm: (selection: ConflictReviewSelection) => Promise<void> | void;
  onExpose?: (exposure: ConflictReviewExposure) => Promise<void> | void;
  onOpenDocument?: (documentId: string, page: number | null) => void;
}

type ConflictSaveState = "idle" | "saving" | "saved" | "error";

function conflictKey(conflict: CaseConflict): string {
  return `${conflict.field_key}\u0000${conflict.entity_key ?? ""}`;
}

function sourceDocumentId(claim: CaseClaim): string | null {
  return claim.source?.document_id ?? claim.source_document_id ?? null;
}

function exposureClaimIds(conflict: CaseConflict): string[] {
  const claims =
    conflict.claims ?? conflict.options?.flatMap((option) => option.claims ?? []) ?? [];
  return [...new Set(claims.map((claim) => claim.id).filter(Boolean))].sort();
}

export function conflictExposurePayloads(
  conflicts: readonly CaseConflict[],
): ConflictReviewExposure[] {
  return conflicts
    .filter(
      (conflict) =>
        conflict.status === "unresolved" && (conflict.options?.length ?? 0) > 1,
    )
    .map((conflict) => ({
      claimIds: exposureClaimIds(conflict),
      entityKey: conflict.entity_key ?? null,
      fieldKey: conflict.field_key,
    }))
    .filter((exposure) => exposure.claimIds.length >= 2);
}

function fieldLabel(fieldKey: string): string {
  const tail = fieldKey.split(".").at(-1) ?? fieldKey;
  return tail
    .split("_")
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

function optionValue(value: unknown): string {
  if (value === null || value === undefined) return "Not provided";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  if (Array.isArray(value)) {
    return value.map(optionValue).join(", ");
  }
  try {
    return JSON.stringify(value);
  } catch {
    return "Recorded value";
  }
}

function errorMessage(error: unknown): string {
  return error instanceof Error
    ? error.message
    : "This choice could not be saved. Try again.";
}

export function ConflictReview({
  conflicts,
  documents,
  onConfirm,
  onExpose,
  onOpenDocument,
}: ConflictReviewProps) {
  const id = useId();
  const [selections, setSelections] = useState<Record<string, string>>({});
  const [saveStates, setSaveStates] = useState<
    Record<string, ConflictSaveState | undefined>
  >({});
  const [errors, setErrors] = useState<Record<string, string | undefined>>({});

  const documentsById = useMemo(
    () => new Map(documents.map((document) => [document.id, document])),
    [documents],
  );
  const actionableConflicts = useMemo(
    () =>
      conflicts.filter(
        (conflict) =>
          conflict.status === "unresolved" && (conflict.options?.length ?? 0) > 1,
      ),
    [conflicts],
  );
  const exposurePayloads = useMemo(
    () => conflictExposurePayloads(actionableConflicts),
    [actionableConflicts],
  );
  const anySaving = Object.values(saveStates).some(
    (state) => state === "saving",
  );

  useEffect(() => {
    if (!onExpose) return;
    let cancelled = false;
    const retryTimers: Array<ReturnType<typeof setTimeout>> = [];
    const record = async (
      exposure: ConflictReviewExposure,
      attempt: number,
    ): Promise<void> => {
      try {
        await onExpose(exposure);
      } catch {
        if (cancelled || attempt >= 2) return;
        retryTimers.push(
          setTimeout(() => void record(exposure, attempt + 1), 750 * (attempt + 1)),
        );
      }
    };
    for (const exposure of exposurePayloads) {
      void record(exposure, 0);
    }
    return () => {
      cancelled = true;
      for (const timer of retryTimers) clearTimeout(timer);
    };
  }, [exposurePayloads, onExpose]);

  if (actionableConflicts.length === 0) return null;

  const confirmSelection = async (conflict: CaseConflict) => {
    const key = conflictKey(conflict);
    const selectedClaimId = selections[key];
    if (!selectedClaimId || saveStates[key] === "saving") return;

    setSaveStates((current) => ({ ...current, [key]: "saving" }));
    setErrors((current) => ({ ...current, [key]: undefined }));
    try {
      await onConfirm({
        entityKey: conflict.entity_key ?? null,
        fieldKey: conflict.field_key,
        selectedClaimId,
      });
      setSaveStates((current) => ({ ...current, [key]: "saved" }));
    } catch (error) {
      setSaveStates((current) => ({ ...current, [key]: "error" }));
      setErrors((current) => ({ ...current, [key]: errorMessage(error) }));
    }
  };

  return (
    <section
      aria-busy={anySaving}
      aria-labelledby={`${id}-title`}
      className="mt-10"
    >
      <p className="micro-label">Review differences</p>
      <h2
        className="mt-2 font-display text-[28px]/[30px] font-semibold tracking-[-0.02em] text-ink"
        id={`${id}-title`}
      >
        Choose the detail that belongs in your case.
      </h2>
      <p className="mt-3 max-w-[64ch] text-[14px]/[22px] text-ink-2">
        These sources disagree. Compare the two ruled receipts, then confirm the value you want to keep.
      </p>

      <RuledList className="mt-6">
        {actionableConflicts.map((conflict, conflictIndex) => {
          const key = conflictKey(conflict);
          const options = conflict.options ?? [];
          const selectedClaimId = options.some(
            (option) => option.selected_claim_id === selections[key],
          )
            ? selections[key]
            : "";
          const saveState = saveStates[key] ?? "idle";
          const conflictSaving = saveState === "saving";
          const statusId = `${id}-status-${conflictIndex}`;
          const legend = fieldLabel(conflict.field_key);

          return (
            <RuledListItem key={key}>
              <fieldset
                aria-busy={conflictSaving}
                aria-describedby={statusId}
                className="min-w-0"
              >
                <legend className="text-[15px]/[22px] font-medium text-ink">
                  Which {legend.toLowerCase()} is correct?
                </legend>

                <div className="mt-4 grid border-y border-line sm:grid-cols-2">
                  {options.map((option, optionIndex) => {
                    const selected = option.selected_claim_id === selectedClaimId;
                    const optionId = `${id}-option-${conflictIndex}-${optionIndex}`;
                    const receipts = option.claims ?? [];
                    const mobileRule = optionIndex > 0 ? "border-t border-line" : "";
                    const desktopRules = `${
                      optionIndex % 2 === 1 ? "sm:border-l sm:border-t-0" : ""
                    } ${optionIndex >= 2 ? "sm:border-t" : ""}`;

                    return (
                      <div
                        className={`min-w-0 cursor-pointer p-4 transition-colors duration-150 ease-[var(--ease-interface)] focus-within:outline focus-within:outline-2 focus-within:outline-offset-[-2px] focus-within:outline-focus-ring hover:bg-surface-sunk ${mobileRule} ${desktopRules} ${
                          selected ? "bg-surface-sunk" : "bg-surface"
                        }`}
                        key={option.selected_claim_id}
                      >
                        <label className="block cursor-pointer" htmlFor={optionId}>
                          <span className="flex items-start justify-between gap-4">
                            <span className="min-w-0">
                              <span className="micro-label block">
                                Source {String(optionIndex + 1).padStart(2, "0")}
                              </span>
                              <span className="mt-3 block break-words font-display text-[22px]/[25px] font-semibold tracking-[-0.02em] text-ink">
                                {optionValue(option.value)}
                              </span>
                              {option.currency ? (
                                <span className="mt-1 block font-mono text-[11px]/[16px] uppercase tracking-[0.06em] text-ink-2">
                                  Currency · {option.currency}
                                </span>
                              ) : null}
                            </span>
                            <span
                              aria-hidden="true"
                              className={`mt-0.5 grid size-5 shrink-0 place-items-center rounded-full border ${
                                selected
                                  ? "border-ink bg-ink text-surface"
                                  : "border-line-strong bg-surface text-transparent"
                              }`}
                            >
                              <Check size={11} strokeWidth={2} />
                            </span>
                          </span>
                          <input
                            checked={selected}
                            className="sr-only"
                            disabled={conflictSaving}
                            id={optionId}
                            name={`${id}-conflict-${conflictIndex}`}
                            onChange={() => {
                              setSelections((current) => ({
                                ...current,
                                [key]: option.selected_claim_id,
                              }));
                              setSaveStates((current) => ({
                                ...current,
                                [key]: "idle",
                              }));
                              setErrors((current) => ({
                                ...current,
                                [key]: undefined,
                              }));
                            }}
                            type="radio"
                            value={option.selected_claim_id}
                          />
                        </label>

                        <div className="mt-5 border-t border-line pt-3">
                          <p className="micro-label">Provenance</p>
                          {receipts.length > 0 ? (
                            <div className="mt-2 flex flex-wrap gap-2">
                              {receipts.map((claim) => {
                                const documentId = sourceDocumentId(claim);
                                return (
                                  <ProvenanceChip
                                    claim={claim}
                                    document={
                                      documentId
                                        ? documentsById.get(documentId)
                                        : undefined
                                    }
                                    key={claim.id}
                                    onOpenDocument={onOpenDocument}
                                  />
                                );
                              })}
                            </div>
                          ) : (
                            <p className="mt-2 text-[12px]/[18px] text-bad">
                              Source receipt unavailable
                            </p>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>

                <div className="mt-4 flex flex-wrap items-center gap-3">
                  <button
                    className="inline-flex min-h-11 items-center gap-2 rounded-md bg-accent px-4 text-[14px]/[20px] font-medium text-accent-ink transition-[opacity,transform] duration-150 ease-[var(--ease-interface)] hover:opacity-90 active:scale-[0.98] disabled:pointer-events-none disabled:opacity-45 sm:min-h-10"
                    disabled={
                      !selectedClaimId || conflictSaving || saveState === "saved"
                    }
                    onClick={() => void confirmSelection(conflict)}
                    type="button"
                  >
                    {saveState === "saving"
                      ? "Saving choice…"
                      : saveState === "saved"
                        ? "Choice saved"
                        : "Confirm this value"}
                  </button>

                  <div
                    aria-live="polite"
                    className="min-h-5 font-mono text-[11px]/[16px] text-ink-2"
                    id={statusId}
                    role="status"
                  >
                    {saveState === "saving" ? "recording selection" : null}
                    {saveState === "saved" ? "selection recorded" : null}
                  </div>
                </div>

                {saveState === "error" && errors[key] ? (
                  <p
                    className="mt-3 border-l-2 border-bad pl-3 text-[12px]/[18px] text-bad"
                    role="alert"
                  >
                    {errors[key]}
                  </p>
                ) : null}
              </fieldset>
            </RuledListItem>
          );
        })}
      </RuledList>
    </section>
  );
}
