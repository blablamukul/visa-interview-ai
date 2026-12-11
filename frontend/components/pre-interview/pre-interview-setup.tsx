"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowRight, CalendarDays, Check } from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import {
  FileTabs,
  type FileTabItem,
} from "@/components/design/file-tabs";
import { WindowPreview } from "@/components/design/window-preview";
import {
  CaseApiError,
  getConfiguredCaseApi,
  subscribeToCaseApi,
  type CaseApi,
  type InterviewPreference,
  type Persona,
  type RealismLevel,
} from "@/lib/case-api";
import { markInterviewEntry } from "@/lib/interview-entry";

import { MicCheck } from "./mic-check";
import { PersonaSelector } from "./persona-selector";
import {
  canWalkToWindow,
  createInitialPreInterviewDraft,
  daysUntilInterview,
  DEFAULT_PERSONAS,
  parsePreInterviewDraft,
  preInterviewStorageKey,
  REALISM_OPTIONS,
  type PreInterviewDraft,
} from "./pre-interview-state";
import { RealismSelector } from "./realism-selector";

type PreferenceState = "local" | "saving" | "synced" | "error";
type SetupSection = "microphone" | "officer" | "realism";
type CaseSummaryState = Readonly<{
  completeness: number | null;
  intakeStep: number | null;
  status: "loading" | "draft" | "ready" | "unavailable";
}>;
type EnterTransitionState = Readonly<{
  expanded: boolean;
  height: number;
  left: number;
  top: number;
  width: number;
}>;

const ENTER_TRANSITION_MS = 400;

export function mergeHydratedPreference(
  current: PreInterviewDraft,
  preference: InterviewPreference,
  requestRevision: number,
  currentRevision: number,
): PreInterviewDraft {
  return requestRevision === currentRevision
    ? { ...current, ...preference }
    : current;
}

function completenessPercent(value: number): number {
  const percentage = value <= 1 ? value * 100 : value;
  return Math.max(0, Math.min(100, Math.round(percentage)));
}

function messageForError(error: unknown): string {
  if (error instanceof CaseApiError && error.code === "auth_required") {
    return "Your signed-in session is still connecting. Try again in a moment.";
  }
  if (error instanceof CaseApiError && error.code === "case_file_not_ready") {
    return "Finish and confirm your case file before preparing an interview.";
  }
  return error instanceof Error
    ? error.message
    : "The interview plan could not be prepared.";
}

export function PreInterviewSetup() {
  const router = useRouter();
  const { user } = useAuth();
  const [draft, setDraft] = useState<PreInterviewDraft>(createInitialPreInterviewDraft);
  const [personas, setPersonas] = useState<Persona[]>(DEFAULT_PERSONAS);
  const [api, setApi] = useState<CaseApi | null>(() => getConfiguredCaseApi());
  const [hydratedUid, setHydratedUid] = useState<string | null>(null);
  const [preferenceState, setPreferenceState] = useState<PreferenceState>("local");
  const [caseSummary, setCaseSummary] = useState<CaseSummaryState>({
    completeness: null,
    intakeStep: null,
    status: "loading",
  });
  const [micReady, setMicReady] = useState(false);
  const [activeSection, setActiveSection] =
    useState<SetupSection>("officer");
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);
  const [enterTransition, setEnterTransition] =
    useState<EnterTransitionState | null>(null);
  const draftRef = useRef(draft);
  const apiRef = useRef(api);
  const preferenceRevisionRef = useRef(0);
  const previewRef = useRef<HTMLDivElement | null>(null);
  const enterFrameRef = useRef<number | null>(null);
  const enterTimerRef = useRef<number | null>(null);
  const userUid = user?.uid ?? null;
  const hydrated = userUid !== null && hydratedUid === userUid;

  useEffect(() => {
    draftRef.current = draft;
  }, [draft]);

  useEffect(() => {
    apiRef.current = api;
  }, [api]);

  useEffect(() => {
    return () => {
      if (enterFrameRef.current !== null) {
        window.cancelAnimationFrame(enterFrameRef.current);
      }
      if (enterTimerRef.current !== null) {
        window.clearTimeout(enterTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
    return subscribeToCaseApi(setApi);
  }, []);

  useEffect(() => {
    setHydratedUid(null);
    setMicReady(false);
    setStartError(null);
    if (!userUid) {
      const initial = createInitialPreInterviewDraft();
      draftRef.current = initial;
      setDraft(initial);
      return;
    }
    const restored = parsePreInterviewDraft(
      window.localStorage.getItem(preInterviewStorageKey(userUid)),
    );
    draftRef.current = restored;
    setDraft(restored);
    setHydratedUid(userUid);
  }, [userUid]);

  useEffect(() => {
    if (!hydrated || !userUid) return;
    window.localStorage.setItem(
      preInterviewStorageKey(userUid),
      JSON.stringify(draft),
    );
  }, [draft, hydrated, userUid]);

  useEffect(() => {
    if (!api || !hydrated) {
      setPreferenceState("local");
      return;
    }
    let cancelled = false;
    const requestRevision = preferenceRevisionRef.current;
    void api
      .getPersonas()
      .then((response) => {
        if (cancelled) return;
        if (response.personas.length > 0) setPersonas(response.personas);
        const preference = response.preference;
        if (preference) {
          setDraft((current) =>
            mergeHydratedPreference(
              current,
              preference,
              requestRevision,
              preferenceRevisionRef.current,
            ),
          );
        }
        setPreferenceState("synced");
      })
      .catch(() => {
        if (!cancelled) setPreferenceState("local");
      });
    return () => {
      cancelled = true;
    };
  }, [api, hydrated]);

  useEffect(() => {
    if (!hydrated) return;
    if (!api) {
      setCaseSummary({ completeness: null, intakeStep: null, status: "unavailable" });
      return;
    }

    let cancelled = false;
    setCaseSummary({ completeness: null, intakeStep: null, status: "loading" });
    void api
      .getCurrentReview()
      .then((response) => {
        if (cancelled) return;
        setCaseSummary({
          completeness: completenessPercent(response.case_file.completeness),
          intakeStep: response.case_file.intake_step ?? 1,
          status: response.case_file.status,
        });
      })
      .catch(() => {
        if (!cancelled) {
          setCaseSummary({ completeness: null, intakeStep: null, status: "unavailable" });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [api, hydrated]);

  const savePreference = useCallback(
    async (nextDraft: PreInterviewDraft) => {
      const activeApi = apiRef.current;
      if (!activeApi) {
        setPreferenceState("local");
        return;
      }
      setPreferenceState("saving");
      try {
        await activeApi.saveInterviewPreference({
          persona_id: nextDraft.persona_id,
          realism_level: nextDraft.realism_level,
        });
        setPreferenceState("synced");
      } catch {
        setPreferenceState("error");
      }
    },
    [],
  );

  const updatePreference = useCallback(
    (updates: Partial<Pick<PreInterviewDraft, "persona_id" | "realism_level">>) => {
      setStartError(null);
      preferenceRevisionRef.current += 1;
      setDraft((current) => {
        const next = { ...current, ...updates };
        void savePreference(next);
        return next;
      });
    },
    [savePreference],
  );

  const selectedPersona =
    personas.find((persona) => persona.id === draft.persona_id) ?? personas[0];
  const dayCount = useMemo(
    () => daysUntilInterview(draft.interviewDate),
    [draft.interviewDate],
  );

  const moveIntoInterview = useCallback(
    (href: string) => {
      const preview = previewRef.current;
      const reducedMotion = window.matchMedia(
        "(prefers-reduced-motion: reduce)",
      ).matches;
      if (!preview || reducedMotion) {
        router.push(href);
        return;
      }

      const rect = preview.getBoundingClientRect();
      setEnterTransition({
        expanded: false,
        height: rect.height,
        left: rect.left,
        top: rect.top,
        width: rect.width,
      });
      enterFrameRef.current = window.requestAnimationFrame(() => {
        enterFrameRef.current = window.requestAnimationFrame(() => {
          setEnterTransition((current) =>
            current ? { ...current, expanded: true } : current,
          );
          enterFrameRef.current = null;
        });
      });
      enterTimerRef.current = window.setTimeout(() => {
        enterTimerRef.current = null;
        router.push(href);
      }, ENTER_TRANSITION_MS);
    },
    [router],
  );

  const enterInterview = async () => {
    const activeApi = apiRef.current;
    setStartError(null);
    if (!micReady) {
      setStartError("Record a clear sample and listen to the full echo before continuing.");
      return;
    }
    if (!activeApi) {
      setStartError("Sign in to prepare a case-specific interview plan.");
      return;
    }
    setStarting(true);
    try {
      const review = await activeApi.getCurrentReview();
      const nextCaseSummary: CaseSummaryState = {
        completeness: completenessPercent(review.case_file.completeness),
        intakeStep: review.case_file.intake_step ?? 1,
        status: review.case_file.status,
      };
      setCaseSummary(nextCaseSummary);
      if (review.case_file.status !== "ready") {
        setStartError("Finish and confirm your case file before preparing an interview.");
        setStarting(false);
        return;
      }
      await activeApi.saveInterviewPreference({
        persona_id: draftRef.current.persona_id,
        realism_level: draftRef.current.realism_level,
      });
      const plan = await activeApi.createInterviewPlan({
        persona_id: draftRef.current.persona_id,
        realism_level: draftRef.current.realism_level,
      });
      const params = new URLSearchParams({
        plan: plan.plan_id,
        realism: draftRef.current.realism_level,
        session: plan.session_id,
      });
      markInterviewEntry(window.sessionStorage, plan.session_id);
      moveIntoInterview(`/interview?${params.toString()}`);
    } catch (error) {
      setStartError(messageForError(error));
      setStarting(false);
    }
  };

  const preferenceLabel =
    preferenceState === "saving"
      ? "Saving preferences…"
      : preferenceState === "synced"
        ? "Preferences saved"
        : preferenceState === "error"
          ? "Saved on this device"
          : "Saved on this device";
  const readyToWalk = canWalkToWindow(caseSummary.status, micReady);
  const setupTabs: readonly FileTabItem<SetupSection>[] = [
    {
      label: "Officer",
      meta: selectedPersona?.display_name ?? "Choose",
      value: "officer",
    },
    {
      label: "Room",
      meta: REALISM_OPTIONS.find((option) => option.id === draft.realism_level)
        ?.label,
      value: "realism",
    },
    {
      label: "Microphone",
      meta: micReady ? "Ready" : "Check",
      value: "microphone",
    },
  ];

  return (
    <div className="paper-world">
      <main
        className="case-container section-pad page-enter"
        id="main-content"
      >
        <header className="max-w-[720px]">
          <p className="micro-label">Pre-interview room</p>
          <h1 className="mt-3 font-display text-[2.25rem]/[1.02] font-semibold tracking-[-0.02em] sm:text-[3rem]">
            Set the room before you enter it.
          </h1>
          <p className="mt-5 max-w-[62ch] text-[1rem]/[1.6] text-ink-2">
            Your case file decides what the officer probes. Choose the pressure,
            check your microphone, then enter once.
          </p>
        </header>

        <div className="mt-10 grid gap-6 lg:min-h-[680px] lg:grid-cols-[minmax(0,55fr)_minmax(360px,45fr)] lg:grid-rows-[1fr_auto] lg:gap-x-8 lg:gap-y-0">
          <section className="min-w-0 lg:col-start-1 lg:row-start-1">
            <FileTabs
              ariaLabel="Pre-interview setup sections"
              items={setupTabs}
              onValueChange={setActiveSection}
              panelClassName="min-h-[28rem] p-5 sm:p-7"
              value={activeSection}
            >
              {activeSection === "officer" ? (
                <div>
                  <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
                    <div>
                      <p className="micro-label">Officer</p>
                      <h2
                        className="mt-2 font-display text-[1.75rem]/[1.02] font-semibold"
                        id="persona-title"
                      >
                        Choose a temperament
                      </h2>
                    </div>
                    <p
                      className="inline-flex min-h-6 items-center gap-1.5 text-[0.75rem]/5 text-ink-2"
                      role="status"
                    >
                      {preferenceState === "synced" ? (
                        <Check aria-hidden="true" size={13} strokeWidth={1.5} />
                      ) : null}
                      {preferenceLabel}
                    </p>
                  </div>
                  <PersonaSelector
                    onChange={(personaId) =>
                      updatePreference({ persona_id: personaId })
                    }
                    personas={personas}
                    selectedPersonaId={draft.persona_id}
                  />
                </div>
              ) : null}

              {activeSection === "realism" ? (
                <div>
                  <p className="micro-label">Room</p>
                  <h2
                    className="mt-2 font-display text-[1.75rem]/[1.02] font-semibold"
                    id="realism-title"
                  >
                    Set the room sound
                  </h2>
                  <p className="mt-3 max-w-[54ch] text-[0.875rem]/[1.55] text-ink-2">
                    Realism changes the ambience and pressure, never the facts in
                    your case file.
                  </p>
                  <div className="mt-6">
                    <RealismSelector
                      onChange={(level: RealismLevel) =>
                        updatePreference({ realism_level: level })
                      }
                      value={draft.realism_level}
                    />
                  </div>

                  <div className="mt-8 border-t border-line pt-6">
                    <label
                      className="field-label"
                      htmlFor="interview-date"
                    >
                      Interview date reminder
                    </label>
                    <div className="relative mt-2 max-w-[320px]">
                      <CalendarDays
                        aria-hidden="true"
                        className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-2"
                        size={16}
                        strokeWidth={1.5}
                      />
                      <input
                        autoComplete="off"
                        className="h-11 w-full rounded-[6px] border border-line bg-surface pl-10 pr-3 text-[0.875rem]/5 text-ink sm:h-10"
                        id="interview-date"
                        min={new Date().toISOString().slice(0, 10)}
                        name="interview-date"
                        onChange={(event) =>
                          setDraft((current) => ({
                            ...current,
                            interviewDate: event.target.value,
                          }))
                        }
                        type="date"
                        value={draft.interviewDate}
                      />
                    </div>
                    {dayCount !== null ? (
                      <p className="data-type mt-2 text-ink-2">
                        {dayCount < 0
                          ? "Date has passed"
                          : dayCount === 0
                            ? "Interview is today"
                            : `${dayCount} day${dayCount === 1 ? "" : "s"} remaining`}
                      </p>
                    ) : (
                      <p className="mt-2 text-[0.75rem]/5 text-ink-2">
                        Optional. Used only as a quiet reminder.
                      </p>
                    )}
                  </div>
                </div>
              ) : null}

              {activeSection === "microphone" ? (
                <MicCheck onReadyChange={setMicReady} />
              ) : null}
            </FileTabs>
          </section>

          <div
            className="order-2 min-h-[13rem] lg:col-start-2 lg:row-span-2 lg:row-start-1 lg:min-h-0"
            ref={previewRef}
          >
            <WindowPreview
              className="h-full min-h-[13rem] lg:min-h-[680px]"
              compact
              description={
                selectedPersona?.temperament ??
                "Direct, neutral, and focused on the details in your file."
              }
              eyebrow={`Patience · ${selectedPersona?.patience_label ?? "Medium"}`}
              title={selectedPersona?.display_name ?? "Neutral officer"}
            />
          </div>

          <section className="order-3 border-t border-line pt-6 lg:col-start-1 lg:row-start-2 lg:pr-8">
            <div className="flex flex-col items-start gap-5 sm:flex-row sm:items-start sm:justify-between">
              <button
                aria-busy={starting}
                aria-describedby="enter-interview-requirement"
                className="inline-flex min-h-11 items-center justify-center gap-2 rounded-[6px] bg-accent px-5 text-[0.875rem]/5 font-medium text-accent-ink transition-[opacity,transform] duration-150 ease-[cubic-bezier(0.2,0,0,1)] hover:opacity-90 active:translate-y-px sm:min-h-10"
                disabled={starting || !readyToWalk}
                onClick={() => void enterInterview()}
                type="button"
              >
                <span className={starting ? "opacity-60" : ""}>
                  {starting ? "Preparing your interview…" : "Enter the interview"}
                </span>
                <ArrowRight aria-hidden="true" size={16} strokeWidth={1.5} />
              </button>

              <dl className="grid min-w-[220px] gap-1 text-[0.75rem]/5 text-ink-2 sm:text-right">
                <div>
                  <dt className="sr-only">Case file</dt>
                  <dd className="data-type">
                    CASE FILE · {caseSummary.completeness ?? 0}%
                  </dd>
                </div>
                <div>
                  <dt className="sr-only">Microphone</dt>
                  <dd className="data-type">
                    MICROPHONE · {micReady ? "READY" : "CHECK REQUIRED"}
                  </dd>
                </div>
              </dl>
            </div>

            {caseSummary.status === "draft" ? (
              <p
                className="mt-3 max-w-[58ch] text-[0.75rem]/5 text-ink-2"
                id="enter-interview-requirement"
              >
                Finish and confirm your case file before an interview plan is
                created. {" "}
                <Link
                  className="font-medium text-accent underline-offset-4 hover:underline"
                  href="/app/intake"
                >
                  Continue case intake
                </Link>
              </p>
            ) : caseSummary.status !== "ready" ? (
              <p
                className="mt-3 max-w-[58ch] text-[0.75rem]/5 text-ink-2"
                id="enter-interview-requirement"
              >
                Wait until your ready case file can be confirmed before
                continuing.
              </p>
            ) : !micReady ? (
              <p
                className="mt-3 max-w-[58ch] text-[0.75rem]/5 text-ink-2"
                id="enter-interview-requirement"
              >
                Record a clear three-second sample and listen to the full echo
                to continue.
              </p>
            ) : (
              <p className="sr-only" id="enter-interview-requirement">
                Case file and microphone check are ready.
              </p>
            )}
            {startError ? (
              <p className="mt-3 text-[0.875rem]/[1.45] text-bad" role="alert">
                {startError}
              </p>
            ) : null}
          </section>
        </div>
      </main>

      {enterTransition ? (
        <div
          aria-hidden="true"
          className="window-world pointer-events-none fixed inset-0 z-[70] origin-top-left transition-transform duration-[400ms] ease-[cubic-bezier(0.2,0,0,1)]"
          data-testid="window-entry-transition"
          style={{
            transform: enterTransition.expanded
              ? "translate3d(0, 0, 0) scale(1, 1)"
              : `translate3d(${enterTransition.left}px, ${enterTransition.top}px, 0) scale(${enterTransition.width / window.innerWidth}, ${enterTransition.height / window.innerHeight})`,
          }}
        />
      ) : null}
    </div>
  );
}
