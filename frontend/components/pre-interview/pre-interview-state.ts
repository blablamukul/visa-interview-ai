import type {
  CaseFileSnapshot,
  InterviewPreference,
  Persona,
  RealismLevel,
} from "@/lib/case-api";
import {
  INTAKE_STAGES,
  intakeStageForStep,
  type IntakeStep,
} from "@/components/intake/intake-state";

export const PRE_INTERVIEW_STORAGE_KEY = "visavoice:pre-interview:v1";

export function preInterviewStorageKey(firebaseUid: string): string {
  return `${PRE_INTERVIEW_STORAGE_KEY}:${encodeURIComponent(firebaseUid)}`;
}

export type AppJourney = Readonly<{
  caseStatus: "draft" | "ready";
  ctaLabel: string;
  description: string;
  eyebrow: string;
  href: "/app/intake" | "/app/pre-interview";
  intakeStep: number;
  intakeStepLabel: string;
  title: string;
}>;

function intakeStep(value: number | null | undefined): number {
  return Number.isInteger(value) && value !== undefined && value !== null
    ? Math.max(1, Math.min(5, value))
    : 1;
}

export function appJourneyForCase(
  caseFile: Pick<
    CaseFileSnapshot,
    "intake_step" | "status" | "version"
  > | null,
): AppJourney {
  const currentStep = intakeStep(caseFile?.intake_step);
  const currentStage = intakeStageForStep(currentStep as IntakeStep);
  const currentStageLabel = INTAKE_STAGES[currentStage - 1].label;
  if (caseFile?.status === "ready") {
    return {
      caseStatus: "ready",
      ctaLabel: "Prepare interview",
      description:
        "Your case file is ready. Choose an officer, set the room sound, and check your microphone before the simulation begins.",
      eyebrow: "Case file ready",
      href: "/app/pre-interview",
      intakeStep: currentStep,
      intakeStepLabel: currentStageLabel,
      title: "Your first officer is waiting.",
    };
  }

  const hasStarted = Boolean(caseFile && (caseFile.version > 0 || currentStep > 1));
  return {
    caseStatus: "draft",
    ctaLabel: hasStarted ? "Continue case intake" : "Start case intake",
    description: hasStarted
      ? `Resume at stage ${currentStage} of 3: ${currentStageLabel.toLowerCase()}. Your saved details stay in place.`
      : "Upload what you have, confirm the extracted details, and add the facts your documents cannot explain.",
    eyebrow: hasStarted ? `Intake · Stage ${currentStage} of 3` : "Next step",
    href: "/app/intake",
    intakeStep: currentStep,
    intakeStepLabel: currentStageLabel,
    title: hasStarted ? "Continue your case file" : "Assemble your case file",
  };
}

export function canWalkToWindow(
  caseStatus: "loading" | "draft" | "ready" | "unavailable",
  microphoneReady: boolean,
): boolean {
  return caseStatus === "ready" && microphoneReady;
}

export const DEFAULT_PERSONAS: Persona[] = [
  {
    id: "strict",
    display_name: "Strict",
    temperament: "Terse, skeptical, and quick to interrupt.",
    patience_label: "Low",
    patience_ms: 11_000,
  },
  {
    id: "neutral",
    display_name: "Neutral",
    temperament: "Professional, efficient, and probing.",
    patience_label: "Medium",
    patience_ms: 18_000,
  },
  {
    id: "warm_probing",
    display_name: "Warm but probing",
    temperament: "Courteous delivery with equally sharp follow-ups.",
    patience_label: "High",
    patience_ms: 25_000,
  },
];

export const REALISM_OPTIONS: Array<{
  description: string;
  id: RealismLevel;
  label: string;
}> = [
  {
    id: "clean",
    label: "Clean",
    description: "Clear officer audio with no ambience. Best for reduced audio complexity.",
  },
  {
    id: "standard",
    label: "Standard",
    description: "Window-speaker audio with low consulate ambience. Recommended.",
  },
  {
    id: "full_consulate",
    label: "Full",
    description: "Full ambience with distant counters and occasional procedural sounds.",
  },
];

export interface PreInterviewDraft extends InterviewPreference {
  interviewDate: string;
}

export function createInitialPreInterviewDraft(): PreInterviewDraft {
  return {
    interviewDate: "",
    persona_id: "neutral",
    realism_level: "standard",
  };
}

function isRealism(value: unknown): value is RealismLevel {
  return value === "clean" || value === "standard" || value === "full_consulate";
}

export function parsePreInterviewDraft(value: string | null): PreInterviewDraft {
  const initial = createInitialPreInterviewDraft();
  if (!value) return initial;
  try {
    const parsed = JSON.parse(value) as Partial<PreInterviewDraft>;
    return {
      interviewDate:
        typeof parsed.interviewDate === "string" ? parsed.interviewDate : "",
      persona_id:
        typeof parsed.persona_id === "string" && parsed.persona_id.trim()
          ? parsed.persona_id
          : initial.persona_id,
      realism_level: isRealism(parsed.realism_level)
        ? parsed.realism_level
        : initial.realism_level,
    };
  } catch {
    return initial;
  }
}

export function daysUntilInterview(dateValue: string, now = new Date()): number | null {
  if (!dateValue) return null;
  const target = new Date(`${dateValue}T12:00:00`);
  if (Number.isNaN(target.getTime())) return null;
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 12);
  return Math.ceil((target.getTime() - today.getTime()) / 86_400_000);
}
