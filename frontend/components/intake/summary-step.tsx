import { AlertTriangle, ArrowRight } from "lucide-react";

import {
  RuledList,
  RuledListItem,
} from "@/components/design/ruled-list";
import { Stamp } from "@/components/design/stamp";

import {
  fieldLabel,
  SUMMARY_SECTIONS,
  type IntakeDraft,
  type IntakeStep,
  valueForField,
} from "./intake-state";

interface SummaryStepProps {
  completeness: number;
  draft: IntakeDraft;
  finalizeError: string | null;
  isFinalized: boolean;
  isFinalizing: boolean;
  onBack: () => void;
  onEditStep: (step: IntakeStep) => void;
  onFinalize: () => void;
  onReturnDashboard: () => void;
  onStartInterview: () => void;
}

export function SummaryStep({
  completeness,
  draft,
  finalizeError,
  isFinalized,
  isFinalizing,
  onBack,
  onEditStep,
  onFinalize,
  onReturnDashboard,
  onStartInterview,
}: SummaryStepProps) {
  return (
    <section aria-labelledby="case-summary-title" className="page-enter max-w-[860px]">
      <p className="micro-label mb-3">Complete your profile</p>
      <div className="flex flex-wrap items-end justify-between gap-5">
        <div>
          <h1
            className="font-display text-[36px]/[38px] font-semibold tracking-[-0.02em]"
            id="case-summary-title"
          >
            Read it like an officer would.
          </h1>
          <p className="mt-4 max-w-[62ch] text-[15px]/[24px] text-ink-2">
            This dossier is the source for your interview plan. Return to any section if a detail is missing or unclear.
          </p>
        </div>
        <div className="flex items-end gap-4">
          <div className="text-right">
            <span className="font-display text-[30px]/[32px] font-semibold text-ink tabular">
              {completeness}%
            </span>
            <p className="micro-label mt-1">Complete</p>
          </div>
          <Stamp tone={isFinalized ? "approved" : "pending"}>
            {isFinalized ? "Ready" : "Draft"}
          </Stamp>
        </div>
      </div>

      <div
        aria-label={`Case file ${completeness}% complete`}
        aria-valuemax={100}
        aria-valuemin={0}
        aria-valuenow={completeness}
        className="mt-5 h-px bg-line"
        role="progressbar"
      >
        <div
          className="h-px bg-ink transition-[width] duration-150 ease-[var(--ease-interface)]"
          style={{ width: `${completeness}%` }}
        />
      </div>

      {draft.conflicts.length > 0 ? (
        <div className="mt-6 flex items-start gap-3 border-y border-line py-4">
          <AlertTriangle aria-hidden="true" className="mt-0.5 shrink-0 text-warn" size={18} strokeWidth={1.5} />
          <div>
            <p className="text-[14px]/[20px] font-medium text-ink">
              {draft.conflicts.length} detail{draft.conflicts.length === 1 ? " needs" : "s need"} a final check
            </p>
            <button
              className="mt-1 min-h-8 text-[13px]/[19px] font-medium text-accent underline decoration-accent/30 underline-offset-4"
              onClick={() => onEditStep(3)}
              type="button"
            >
              Review differences
            </button>
          </div>
        </div>
      ) : null}

      <article className="mt-8">
        <header className="flex flex-wrap items-start justify-between gap-5 border-y border-line py-5">
          <div>
            <p className="micro-label">F1 applicant case file</p>
            <p className="mt-2 font-mono text-[11px]/[17px] text-ink-2 tabular">
              Version {Math.max(1, draft.caseVersion)} · practice use only
            </p>
          </div>
          <span className="font-mono text-[11px]/[17px] text-ink-2">
            {SUMMARY_SECTIONS.length} sections
          </span>
        </header>

        <RuledList className="border-t-0">
          {SUMMARY_SECTIONS.map((section) => {
            const values = section.fieldKeys
              .map((fieldKey) => ({
                fieldKey,
                value: valueForField(draft, fieldKey).trim(),
              }))
              .filter((item) => item.value.length > 0);

            return (
              <RuledListItem
                className="grid gap-4 sm:grid-cols-[170px_minmax(0,1fr)] sm:gap-7"
                key={section.title}
              >
                <div>
                  <h2 className="font-display text-[22px]/[25px] font-semibold tracking-[-0.02em]">
                    {section.title}
                  </h2>
                  <button
                    className="mt-2 inline-flex min-h-11 items-center rounded-sm text-[12px]/[18px] font-medium text-accent underline decoration-accent/30 underline-offset-4 sm:min-h-10"
                    onClick={() => onEditStep(section.editStep)}
                    type="button"
                  >
                    Edit section
                  </button>
                </div>
                {values.length > 0 ? (
                  <dl className="grid gap-4">
                    {values.map((item) => (
                      <div key={item.fieldKey}>
                        <dt className="micro-label">{fieldLabel(item.fieldKey)}</dt>
                        <dd className="mt-1 break-words whitespace-pre-line text-[15px]/[23px] text-ink">
                          {item.value}
                        </dd>
                      </div>
                    ))}
                  </dl>
                ) : (
                  <div>
                    <p className="text-[14px]/[21px] text-ink-2">Not added yet.</p>
                    <button
                      className="mt-2 inline-flex min-h-11 items-center text-[13px]/[19px] font-medium text-accent underline decoration-accent/30 underline-offset-4 sm:min-h-10"
                      onClick={() => onEditStep(section.editStep)}
                      type="button"
                    >
                      Add these details
                    </button>
                  </div>
                )}
              </RuledListItem>
            );
          })}
        </RuledList>
      </article>

      <div className="mt-8 flex flex-wrap-reverse items-center gap-3 border-t border-line pt-6">
        <button
          className="min-h-11 rounded-md border border-line-strong bg-surface px-4 text-[14px]/[20px] font-medium text-ink transition-[background-color,transform] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk active:scale-[0.98] sm:min-h-10"
          onClick={onBack}
          type="button"
        >
          {isFinalized ? "Update case file" : "Back"}
        </button>
        {isFinalized ? (
          <button
            className="min-h-11 rounded-md px-4 text-[14px]/[20px] font-medium text-ink-2 transition-[background-color,color,transform] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk hover:text-ink active:scale-[0.98] sm:min-h-10"
            onClick={onReturnDashboard}
            type="button"
          >
            Return to dashboard
          </button>
        ) : null}
        <button
          aria-busy={isFinalizing}
          className="inline-flex min-h-11 min-w-[222px] items-center justify-center gap-2 rounded-md bg-accent px-4 text-[14px]/[20px] font-medium text-accent-ink transition-[opacity,transform] duration-150 ease-[var(--ease-interface)] hover:opacity-90 active:scale-[0.98] disabled:pointer-events-none disabled:opacity-40 sm:min-h-10"
          disabled={isFinalizing}
          onClick={isFinalized ? onStartInterview : onFinalize}
          type="button"
        >
          {isFinalizing
            ? "Preparing case file"
            : isFinalized
              ? "Start interview"
              : "Start your first interview"}
          {!isFinalizing ? (
            <ArrowRight aria-hidden="true" size={16} strokeWidth={1.5} />
          ) : null}
        </button>
        {finalizeError ? (
          <p className="w-full border-l-2 border-bad pl-3 text-[13px]/[19px] text-bad" role="alert">
            {finalizeError}
          </p>
        ) : null}
      </div>
    </section>
  );
}
