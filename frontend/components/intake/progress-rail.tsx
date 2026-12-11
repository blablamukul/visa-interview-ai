import { Check } from "lucide-react";

import {
  INTAKE_STAGES,
  intakeStageForStep,
  type IntakeStep,
} from "./intake-state";

interface ProgressRailProps {
  availableThrough: IntakeStep;
  currentStep: IntakeStep;
  onStepSelect: (step: IntakeStep) => void;
  saveLabel: string;
}

const STAGE_ENTRY_STEPS: readonly IntakeStep[] = [1, 3, 4];

export function ProgressRail({
  availableThrough,
  currentStep,
  onStepSelect,
  saveLabel,
}: ProgressRailProps) {
  const currentStage = intakeStageForStep(currentStep);
  const availableStage = intakeStageForStep(availableThrough);
  const mentalModel =
    "We read your documents → you confirm what we read → you fill what documents can't tell us.";
  const completedRuleWidth = ((availableStage - 1) / 2) * 66.6667;

  return (
    <aside
      aria-label="Case intake progress"
      className="sticky top-0 z-10 -mx-4 w-[calc(100%+2rem)] border-b border-line bg-paper px-4 pb-4 pt-3 sm:-mx-6 sm:w-[calc(100%+3rem)] sm:px-6 lg:top-8 lg:mx-0 lg:w-[248px] lg:shrink-0 lg:border-b-0 lg:px-0 lg:pb-0 lg:pt-0"
    >
      <div className="flex items-baseline justify-between gap-4 lg:block">
        <p className="micro-label">Case intake</p>
        <p
          className="font-mono text-[11px]/[16px] text-ink-2 lg:mt-4"
          role="status"
        >
          {saveLabel}
        </p>
      </div>
      <p className="mt-2 max-w-[62ch] text-[12px]/[18px] text-ink-2 lg:mt-3">
        {mentalModel}
      </p>

      <ol className="relative mt-4 grid grid-cols-3" aria-label="Intake stages">
        <span
          aria-hidden="true"
          className="absolute left-[16.6667%] right-[16.6667%] top-[11px] h-px bg-line"
        />
        <span
          aria-hidden="true"
          className="absolute left-[16.6667%] top-[11px] h-px bg-ink transition-[width] duration-150 ease-[var(--ease-interface)]"
          style={{ width: `${completedRuleWidth}%` }}
        />
        {INTAKE_STAGES.map((stage, index) => {
          const stageNumber = (index + 1) as 1 | 2 | 3;
          const current = stageNumber === currentStage;
          const complete = stageNumber < currentStage;
          const available = stageNumber <= availableStage;

          return (
            <li className="relative min-w-0" key={stage.label}>
              <button
                aria-current={current ? "step" : undefined}
                aria-label={`${stage.label}${current ? ", current stage" : ""}`}
                className="group flex min-h-11 w-full flex-col items-center px-1 text-center disabled:cursor-default"
                disabled={!available}
                onClick={() => onStepSelect(STAGE_ENTRY_STEPS[index])}
                type="button"
              >
                <span
                  aria-hidden="true"
                  className={`relative z-[1] grid size-[22px] place-items-center rounded-[2px] border bg-paper font-mono text-[10px]/[14px] transition-[background-color,border-color,color] duration-150 ease-[var(--ease-interface)] ${
                    complete || current
                      ? "border-ink text-ink"
                      : "border-line-strong text-ink-2"
                  }`}
                >
                  {complete ? <Check size={11} strokeWidth={2} /> : stageNumber}
                </span>
                <span
                  className={`mt-2 block text-[11px]/[15px] font-medium [text-wrap:balance] transition-colors duration-150 ease-[var(--ease-interface)] lg:text-[12px]/[16px] ${
                    current ? "text-ink" : "text-ink-2 group-hover:text-ink"
                  }`}
                >
                  {stage.label}
                </span>
              </button>
            </li>
          );
        })}
      </ol>
    </aside>
  );
}
