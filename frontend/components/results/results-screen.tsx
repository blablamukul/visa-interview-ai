"use client";

import { AlertCircle, ArrowRight, Check } from "lucide-react";
import Link from "next/link";
import {
  type CSSProperties,
  type ReactNode,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";

import { useAuthToken } from "@/components/auth/auth-provider";
import { Stamp } from "@/components/design/stamp";
import {
  fetchInterviewHistory,
  type InterviewHistoryItem,
} from "@/lib/history-api";
import {
  fetchInterviewReport,
  formatReportTimestamp,
  type AudioReference,
  type InterviewReport,
  type ReadinessBand,
  type ReportCorpusGrounding,
  type ReportFinding,
  type ReportSeverity,
  ReportApiError,
  reportReferenceForTurn,
} from "@/lib/report-api";

import {
  ReportAudioPlayer,
  ReportPlaybackProvider,
  useReportPlayback,
} from "./report-audio";
import styles from "./results-screen.module.css";

const DIMENSION_LABELS: Record<string, string> = {
  intent_to_return: "Intent to return",
  financial_credibility: "Financial credibility",
  academic_purpose_credibility: "Academic and purpose credibility",
  consistency: "Consistency",
  delivery: "Delivery",
};

const BAND_LABELS: Record<ReadinessBand, string> = {
  not_ready: "Not ready",
  borderline: "Borderline",
  nearly_ready: "Nearly ready",
  interview_ready: "Interview-ready",
};

const VERDICT_HOLD_MS = 600;
const VERDICT_STAMP_DURATION_MS = 250;
const SCORE_COUNT_DELAY_MS = VERDICT_HOLD_MS + VERDICT_STAMP_DURATION_MS;
const SCORE_COUNT_DURATION_MS = 800;
const VERDICT_ACTION_DELAY_MS = SCORE_COUNT_DELAY_MS + SCORE_COUNT_DURATION_MS;
const REPORT_SECTION_STAGGER_MS = 30;
const DRILL_CATEGORY_PARAM = "drill_category";
const FULL_SIMULATION_DISCLAIMER =
  "This is a practice simulation. VisaVoice is not affiliated with any government or immigration authority. Simulated outcomes do not predict real visa outcomes and are not legal advice.";
const SESSION_DATE_FORMATTER = new Intl.DateTimeFormat("en-IN", {
  day: "numeric",
  month: "short",
  year: "numeric",
});
const REPORT_NAV_ITEMS = [
  ["Decision", "decision"],
  ["Dimensions", "dimensions"],
  ["Moments", "moments"],
  ["Transcript", "transcript"],
  ["Traps", "traps"],
  ["Delivery", "delivery"],
  ["Next", "next"],
] as const;

type ReportSessionMeta = Pick<InterviewHistoryItem, "persona" | "started_at">;

type LoadedReport = {
  report: InterviewReport;
  sessionMeta: ReportSessionMeta | null;
};

export function ResultsScreen({ sessionId }: { sessionId: string }) {
  const { idToken, refreshIdToken, status } = useAuthToken();
  const [loaded, setLoaded] = useState<LoadedReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retryVersion, setRetryVersion] = useState(0);

  const load = useCallback(
    async (token: string): Promise<LoadedReport> => {
      const loadWithToken = async (activeToken: string): Promise<LoadedReport> => {
        const [report, history] = await Promise.all([
          fetchInterviewReport({ sessionId, idToken: activeToken }),
          fetchInterviewHistory({ idToken: activeToken, limit: 100 }).catch(
            () => null,
          ),
        ]);
        const historyItem = history?.items.find(
          (item) => item.session_id === sessionId,
        );
        return {
          report,
          sessionMeta: historyItem
            ? {
                persona: historyItem.persona,
                started_at: historyItem.started_at,
              }
            : null,
        };
      };

      try {
        return await loadWithToken(token);
      } catch (loadError) {
        if (loadError instanceof ReportApiError && loadError.status === 401) {
          const refreshed = await refreshIdToken();
          if (refreshed) {
            return loadWithToken(refreshed);
          }
        }
        throw loadError;
      }
    },
    [refreshIdToken, sessionId],
  );

  useEffect(() => {
    if (status !== "authenticated" || !idToken) return;
    let cancelled = false;
    void load(idToken)
      .then((next) => {
        if (!cancelled) {
          setLoaded(next);
          setError(null);
        }
      })
      .catch((loadError) => {
        if (!cancelled) {
          setError(
            loadError instanceof Error
              ? loadError.message
              : "We could not load this simulation report.",
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, [idToken, load, retryVersion, status]);

  if (error) {
    return (
      <main className="grid min-h-[100dvh] place-items-center bg-paper px-4 py-16">
        <section
          aria-live="assertive"
          className="surface-card w-full max-w-[560px] p-6 sm:p-8"
          role="alert"
        >
          <AlertCircle aria-hidden="true" className="text-bad" size={24} strokeWidth={1.5} />
          <h1 className="mt-4 text-[28px]/[32px] font-semibold">Report unavailable.</h1>
          <p className="mt-3 text-[16px]/[24px] text-ink-2 sm:text-[15px]/[23px]">{error}</p>
          <div className="mt-6 flex flex-wrap gap-3">
            <button
              className="inline-flex h-11 items-center rounded-lg bg-accent px-4 text-[14px] font-medium text-accent-ink active:scale-[0.98] sm:h-10"
              onClick={() => setRetryVersion((value) => value + 1)}
              type="button"
            >
              Try again
            </button>
            <Link
              className="inline-flex h-11 items-center rounded-lg border border-line-strong bg-surface px-4 text-[14px] font-medium sm:h-10"
              href="/app"
            >
              Return home
            </Link>
          </div>
        </section>
      </main>
    );
  }

  if (!loaded) {
    return (
      <main className="window-world grid min-h-[100dvh] place-items-center px-4 py-16">
        <section aria-live="polite" className="w-full max-w-[560px] border-y border-window-surface py-8">
          <p className="data-type uppercase tracking-[0.06em] text-window-muted">
            Simulation file
          </p>
          <h1 className="mt-3 text-[2.25rem]/[1] font-semibold text-window-text">
            The officer is opening your file.
          </h1>
          <p className="mt-4 max-w-[48ch] text-base/7 text-window-muted">
            Your sealed transcript and assessment are being loaded.
          </p>
        </section>
      </main>
    );
  }

  return (
    <ReportPlaybackProvider>
      <ReportView report={loaded.report} sessionMeta={loaded.sessionMeta} />
    </ReportPlaybackProvider>
  );
}

function ReportView({
  report,
  sessionMeta,
}: {
  report: InterviewReport;
  sessionMeta: ReportSessionMeta | null;
}) {
  const [selectedDrill, setSelectedDrill] = useState<string | null>(null);
  const [fileOpen, setFileOpen] = useState(false);
  const paperFileRef = useRef<HTMLElement | null>(null);
  const reducedMotion = useReducedMotion();

  useEffect(() => {
    if (reducedMotion) setFileOpen(true);
  }, [reducedMotion]);

  useEffect(() => {
    const category = new URLSearchParams(window.location.search).get(DRILL_CATEGORY_PARAM);
    if (!category?.trim()) return;
    setSelectedDrill(category);
    if (window.location.hash !== "#next") return;
    const scrollFrame = requestAnimationFrame(() => {
      document.getElementById("next")?.scrollIntoView({ block: "start" });
    });
    return () => cancelAnimationFrame(scrollFrame);
  }, []);

  const openFile = useCallback(() => {
    setFileOpen(true);
    requestAnimationFrame(() => paperFileRef.current?.focus());
  }, []);

  const findings = useMemo(
    () =>
      new Map(
        report.dimensions.flatMap((dimension) =>
          dimension.findings.map((finding) => [finding.id, finding] as const),
        ),
      ),
    [report.dimensions],
  );
  const findingTargets = useMemo(() => {
    const targets = new Map<string, string>();
    for (const turn of report.transcript) {
      for (const annotation of turn.annotations) {
        if (!targets.has(annotation.finding_id)) {
          targets.set(
            annotation.finding_id,
            findingTargetId(annotation.finding_id, turn.turn_id),
          );
        }
      }
    }
    return targets;
  }, [report.transcript]);

  return (
    <main className={styles.resultsRoot} id="report-content">
      {fileOpen ? (
        <a className="skip-link" href="#report-details">
          Skip to report details
        </a>
      ) : null}
      <VerdictHero
        onOpenFile={openFile}
        reducedMotion={reducedMotion}
        report={report}
        sessionMeta={sessionMeta}
      />
      <section
        aria-hidden={!fileOpen}
        className={`${styles.paperFile} ${fileOpen ? styles.paperFileOpen : styles.paperFileClosed}`}
        inert={!fileOpen}
        ref={paperFileRef}
        tabIndex={-1}
      >
        <div className={styles.paperFileContent}>
          <ReportNav report={report} />
          <div
            className="mx-auto w-full max-w-[1120px] px-4 pb-24 sm:px-6"
            id="report-details"
          >
            <ReportSectionReveal index={0}>
              <VerdictSummary report={report} />
            </ReportSectionReveal>
            <ReportSectionReveal index={1}>
              <DimensionBreakdown findingTargets={findingTargets} report={report} />
            </ReportSectionReveal>
            <ReportSectionReveal index={2}>
              <KeyMoments report={report} />
            </ReportSectionReveal>
            <ReportSectionReveal index={3}>
              <AnnotatedTranscript findings={findings} report={report} />
            </ReportSectionReveal>
            <ReportSectionReveal index={4}>
              <TrapReport report={report} />
            </ReportSectionReveal>
            <ReportSectionReveal index={5}>
              <DeliveryMetrics report={report} />
            </ReportSectionReveal>
            <ReportSectionReveal index={6}>
              <NextSteps report={report} selectedDrill={selectedDrill} />
            </ReportSectionReveal>
          </div>
        </div>
      </section>
    </main>
  );
}

function useReducedMotion(): boolean {
  const [reducedMotion, setReducedMotion] = useState(false);

  useEffect(() => {
    const media = window.matchMedia("(prefers-reduced-motion: reduce)");
    const update = () => setReducedMotion(media.matches);
    update();
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);

  return reducedMotion;
}

function ReportSectionReveal({
  children,
  index,
}: {
  children: ReactNode;
  index: number;
}) {
  const [visible, setVisible] = useState(false);
  const sectionRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const section = sectionRef.current;
    if (!section) return;
    if (
      window.matchMedia("(prefers-reduced-motion: reduce)").matches ||
      !("IntersectionObserver" in window)
    ) {
      setVisible(true);
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (!entries.some((entry) => entry.isIntersecting)) return;
        setVisible(true);
        observer.disconnect();
      },
      { rootMargin: "0px 0px -8%", threshold: 0.08 },
    );
    observer.observe(section);
    return () => observer.disconnect();
  }, []);

  return (
    <div
      className={`${styles.sectionReveal} ${visible ? styles.sectionRevealVisible : ""}`}
      ref={sectionRef}
      style={
        {
          "--section-delay": `${Math.min(index, 5) * REPORT_SECTION_STAGGER_MS}ms`,
        } as CSSProperties
      }
    >
      {children}
    </div>
  );
}

function VerdictHero({
  onOpenFile,
  reducedMotion,
  report,
  sessionMeta,
}: {
  onOpenFile: () => void;
  reducedMotion: boolean;
  report: InterviewReport;
  sessionMeta: ReportSessionMeta | null;
}) {
  const refused = report.verdict.outcome === "refused_214b";
  const [actionReady, setActionReady] = useState(reducedMotion);

  useEffect(() => {
    if (reducedMotion) {
      setActionReady(true);
      return;
    }
    setActionReady(false);
    const timer = window.setTimeout(
      () => setActionReady(true),
      VERDICT_ACTION_DELAY_MS,
    );
    return () => window.clearTimeout(timer);
  }, [reducedMotion]);

  const sessionDate = sessionMeta
    ? formatSessionDate(sessionMeta.started_at)
    : "Interview complete";
  const persona = sessionMeta?.persona ?? "Visa officer";

  return (
    <section className={styles.hero} aria-labelledby="report-title">
      <div className={styles.verdictStage}>
        <header className={styles.verdictMeta}>
          <p>{sessionDate} · {persona}</p>
          <p className={styles.verdictSessionId}>SESSION {report.session_id}</p>
        </header>

        <div className={styles.verdictFocus}>
          <p className={styles.verdictEyebrow}>Simulation outcome</p>
          <div className={styles.stampLanding}>
            <Stamp
              className={styles.verdictStamp}
              size="large"
              tone={refused ? "refused" : "approved"}
              world="window"
            >
              {refused ? "Refused — 214(b)" : "Approved"}
            </Stamp>
          </div>
          <h1 className="sr-only" id="report-title">
            Simulated outcome: {refused ? "Refused under 214(b)" : "Approved"}
          </h1>
          <ScoreDial
            band={report.band}
            reducedMotion={reducedMotion}
            score={report.readiness_score}
          />
          {actionReady ? (
            <button
              className={styles.viewFileButton}
              onClick={onOpenFile}
              type="button"
            >
              View your file
              <ArrowRight aria-hidden="true" size={16} strokeWidth={1.5} />
            </button>
          ) : (
            <span aria-hidden="true" className={styles.viewFilePlaceholder}>
              View your file
            </span>
          )}
        </div>

        <p className={styles.verdictSimulationNote}>
          Practice simulation · not a prediction of a real visa outcome
        </p>
      </div>
    </section>
  );
}

export function ScoreDial({
  score,
  band,
  reducedMotion = false,
}: {
  score: number;
  band: ReadinessBand;
  reducedMotion?: boolean;
}) {
  const [shownScore, setShownScore] = useState(reducedMotion ? score : 0);

  useEffect(() => {
    if (reducedMotion) {
      setShownScore(score);
      return;
    }
    setShownScore(0);
    let frame = 0;
    const delayTimer = window.setTimeout(() => {
      const started = performance.now();
      const tick = (now: number) => {
        const progress = Math.min(1, (now - started) / SCORE_COUNT_DURATION_MS);
        const eased = 1 - Math.pow(1 - progress, 3);
        setShownScore(Math.round(score * eased));
        if (progress < 1) frame = requestAnimationFrame(tick);
      };
      frame = requestAnimationFrame(tick);
    }, SCORE_COUNT_DELAY_MS);
    return () => {
      window.clearTimeout(delayTimer);
      cancelAnimationFrame(frame);
    };
  }, [reducedMotion, score]);

  return (
    <div
      aria-label={`Readiness score ${score}, ${BAND_LABELS[band]}`}
      className={styles.scoreCount}
      role="img"
    >
      <span className={styles.scoreNumber}>{shownScore}</span>
      <span className={styles.scoreDenominator}>/100</span>
      <span className={styles.scoreBand}>{BAND_LABELS[band]}</span>
    </div>
  );
}

function VerdictSummary({ report }: { report: InterviewReport }) {
  const refused = report.verdict.outcome === "refused_214b";
  const turningPointAudio =
    report.audio_refs[report.verdict.turning_point_ref.audio_ref_id];

  return (
    <section className="scroll-mt-20 py-16 sm:py-24" id="decision">
      <SectionHeading eyebrow="Officer decision" title="The decision, filed with its turning point." />
      <div className={styles.decisionDossier}>
        <div className={styles.decisionMargin}>
          <Stamp size="small" tone={refused ? "refused" : "approved"}>
            {refused ? "Refused — 214(b)" : "Approved"}
          </Stamp>
          <p className="data-type mt-3 text-ink-2">
            Readiness {report.readiness_score}/100 · {BAND_LABELS[report.band]}
          </p>
        </div>
        <div className={styles.decisionBody}>
          <p className={styles.decisionFraming}>{report.verdict.framing}</p>
          <blockquote className={styles.officerNote}>
            <span>Officer&apos;s internal note</span>
            {report.verdict.officer_note}
          </blockquote>
          {turningPointAudio ? (
            <ReportAudioPlayer reference={turningPointAudio} />
          ) : (
            <UnavailableAudio />
          )}
        </div>
      </div>
      <aside className={styles.verdictDisclaimer} aria-label="Simulation disclaimer">
        {FULL_SIMULATION_DISCLAIMER}
      </aside>
    </section>
  );
}

function ReportNav({ report }: { report: InterviewReport }) {
  return (
    <div className="sticky top-0 z-20 border-y border-line bg-paper">
      <nav
        aria-label="Report sections"
        className="mx-auto flex h-14 w-full max-w-[1120px] items-center gap-5 overflow-x-auto px-4 sm:px-6"
      >
        <span className="shrink-0 font-mono text-[12px]/[18px] font-semibold tabular">
          {report.readiness_score} · {BAND_LABELS[report.band]}
        </span>
        <span aria-hidden="true" className="h-5 w-px shrink-0 bg-line-strong" />
        {REPORT_NAV_ITEMS.map(([label, id]) => (
          <a
            className="shrink-0 text-[13px]/[18px] font-medium text-ink-2 hover:text-ink"
            href={`#${id}`}
            key={id}
          >
            {label}
          </a>
        ))}
      </nav>
    </div>
  );
}

function DimensionBreakdown({
  findingTargets,
  report,
}: {
  findingTargets: Map<string, string>;
  report: InterviewReport;
}) {
  const [visible, setVisible] = useState(false);
  const sectionRef = useRef<HTMLElement | null>(null);
  useEffect(() => {
    const section = sectionRef.current;
    if (!section) return;
    if (
      window.matchMedia("(prefers-reduced-motion: reduce)").matches ||
      !("IntersectionObserver" in window)
    ) {
      setVisible(true);
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (!entries.some((entry) => entry.isIntersecting)) return;
        setVisible(true);
        observer.disconnect();
      },
      { threshold: 0.2 },
    );
    observer.observe(section);
    return () => observer.disconnect();
  }, []);
  return (
    <section
      className="scroll-mt-20 py-16 sm:py-24"
      id="dimensions"
      ref={sectionRef}
    >
      <SectionHeading
        eyebrow="Readiness dimensions"
        title="Where the interview held and where it broke."
      />
      <div className="mt-10 divide-y divide-line border-y border-line">
        {report.dimensions.map((dimension, index) => (
          <a
            className="grid gap-3 py-5 sm:grid-cols-[220px_minmax(0,1fr)_52px] sm:items-center"
            href={`#${findingTargets.get(dimension.findings[0].id) ?? "transcript"}`}
            key={dimension.key}
          >
            <div>
              <p className="text-[14px]/[20px] font-medium">
                {DIMENSION_LABELS[dimension.key] ?? dimension.key}
              </p>
              <p className="mt-1 font-mono text-[11px]/[16px] text-ink-2">
                WEIGHT {Math.round(dimension.weight * 100)}%
              </p>
            </div>
            <div>
              <div className="h-2 overflow-hidden rounded bg-line">
                <div
                  className={`${styles.dimensionFill} ${visible ? styles.dimensionFillVisible : ""} h-full rounded`}
                  style={{
                    backgroundColor: scoreBandColor(dimension.score),
                    transitionDelay: `${Math.min(index, 5) * REPORT_SECTION_STAGGER_MS}ms`,
                    width: `${dimension.score}%`,
                  }}
                />
              </div>
              <p className={`${styles.bodyCopy} mt-2 text-ink-2`}>{dimension.summary}</p>
            </div>
            <span className="font-mono text-[14px]/[20px] font-semibold tabular sm:text-right">
              {dimension.score}
            </span>
          </a>
        ))}
      </div>
    </section>
  );
}

function KeyMoments({ report }: { report: InterviewReport }) {
  const [selectedIndex, setSelectedIndex] = useState<number | null>(null);
  const playback = useReportPlayback();

  return (
    <section className="scroll-mt-20 py-16 sm:py-24" id="moments">
      <SectionHeading eyebrow="Key moments" title="The turns that changed the simulation." />
      <ol className={styles.momentList}>
        {report.key_moments.map((moment, index) => {
          const audio = report.audio_refs[moment.ref.audio_ref_id];
          const transcript = report.transcript.find(
            (turn) => turn.turn_id === moment.ref.turn_id,
          );
          const tone = severityForMoment(moment.type);
          const selected = selectedIndex === index;
          const detailId = `moment-${index}-detail`;

          return (
            <li
              className={styles.momentRow}
              key={`${moment.type}-${moment.ref.turn_id}-${index}`}
            >
              <button
                aria-controls={detailId}
                aria-expanded={selected}
                className={styles.momentButton}
                onClick={() => {
                  setSelectedIndex((current) => (current === index ? null : index));
                  if (!selected && audio) void playback.play(audio);
                }}
                onFocus={() => setSelectedIndex(index)}
                type="button"
              >
                <span className="data-type text-ink-2">
                  {formatReportTimestamp(moment.ref.start_ms)}
                </span>
                <span className="text-base/6 font-medium text-ink">
                  {moment.text}
                </span>
                <Stamp size="small" tone={severityStampTone(tone)}>
                  {momentLabel(moment.type)}
                </Stamp>
              </button>
              {selected ? (
                <div className={styles.momentDetail} id={detailId}>
                  <p className="micro-label">Synced transcript</p>
                  <blockquote className={styles.momentQuote}>
                    {transcript?.transcript || "Transcript unavailable."}
                    {transcript?.interrupted &&
                    !transcript.transcript.trimEnd().endsWith("—")
                      ? " —"
                      : ""}
                  </blockquote>
                  {audio ? (
                    <ReportAudioPlayer reference={audio} />
                  ) : (
                    <UnavailableAudio />
                  )}
                </div>
              ) : null}
            </li>
          );
        })}
      </ol>
    </section>
  );
}

function AnnotatedTranscript({
  report,
  findings,
}: {
  report: InterviewReport;
  findings: Map<string, ReportFinding>;
}) {
  return (
    <section className="scroll-mt-20 py-16 sm:py-24" id="transcript">
      <SectionHeading eyebrow="Annotated transcript" title="Every judgment stays attached to what you said." />
      <ol className={styles.dossierTranscript}>
        {report.transcript.map((turn) => {
          const strongest = strongestSeverity(turn.annotations.map((item) => item.severity));

          return (
            <li
              className={`${styles.dossierPassage} ${turn.role === "user" && strongest ? styles.dossierPassageAnnotated : ""}`}
              key={turn.turn_id}
            >
              <header className={styles.passageMeta}>
                <p className="micro-label">{turn.role === "user" ? "You" : "Officer"}</p>
                <span className="data-type text-ink-2">
                  {formatReportTimestamp(turn.start_ms)}
                </span>
              </header>
              <blockquote className={styles.passageQuote}>
                {turn.transcript || "Transcript unavailable."}
                {turn.interrupted && !turn.transcript.trimEnd().endsWith("—") ? " —" : ""}
              </blockquote>
              <div className={styles.passageAnnotations}>
                {turn.annotations.length > 0 ? (
                  turn.annotations.map((annotation) => {
                    const finding = findings.get(annotation.finding_id);
                    if (!finding) return null;
                    const currentReference = reportReferenceForTurn(finding, turn.turn_id);
                    const currentAudio = currentReference
                      ? report.audio_refs[currentReference.audio_ref_id]
                      : undefined;

                    return (
                      <article
                        className={styles.marginAnnotation}
                        id={findingTargetId(finding.id, turn.turn_id)}
                        key={`${turn.turn_id}-${annotation.finding_id}`}
                      >
                        <header className={styles.annotationHeader}>
                          <Stamp size="small" tone={severityStampTone(annotation.severity)}>
                            {severityLabel(annotation.severity)}
                          </Stamp>
                          {currentAudio ? (
                            <TimecodePlayChip reference={currentAudio} />
                          ) : null}
                        </header>
                        <p className={styles.annotationLabel}>{annotation.label}</p>
                        <p className={styles.annotationAnalysis}>{finding.text}</p>
                        {annotation.severity === "audio_issue" ? (
                          <p className={styles.audioIssueNote}>
                            Audio issue · excluded from your readiness score
                          </p>
                        ) : null}
                        {finding.corpus_grounding && finding.corpus_grounding.length > 0 ? (
                          <CorpusGroundingFootnotes
                            grounding={finding.corpus_grounding}
                          />
                        ) : null}
                        <details className={styles.modelAnswer}>
                          <summary>A stronger answer</summary>
                          <blockquote>{finding.model_answer}</blockquote>
                        </details>
                        {currentAudio ? null : <UnavailableAudio />}
                        <a
                          aria-describedby="drill-availability"
                          className={styles.drillLink}
                          href={drillDeepLink(report.session_id, finding.drill_category)}
                        >
                          Drill this
                        </a>
                      </article>
                    );
                  })
                ) : null}
              </div>
            </li>
          );
        })}
      </ol>
    </section>
  );
}

function TimecodePlayChip({ reference }: { reference: AudioReference }) {
  const playback = useReportPlayback();
  const active = playback.activeId === reference.id;
  const loading = active && playback.status === "loading";
  const playing = active && playback.status === "playing";

  return (
    <button
      aria-busy={loading}
      aria-label={`${playing ? "Pause" : "Play"} cited moment at ${formatReportTimestamp(reference.start_ms)}`}
      aria-pressed={playing}
      className={styles.timecodeChip}
      disabled={loading}
      onClick={() => void playback.toggle(reference)}
      type="button"
    >
      {loading ? "Loading" : playing ? "Pause" : "Play"} ·{" "}
      {formatReportTimestamp(reference.start_ms)}
    </button>
  );
}

function CorpusGroundingFootnotes({
  grounding,
}: {
  grounding: ReportCorpusGrounding[];
}) {
  return (
    <ul className={styles.corpusFootnotes}>
      {grounding.map((item) => (
        <li key={item.heuristic_id}>
          Corpus grounding · {corroborationLabel(item.corroboration_tier)} ·{" "}
          {item.language}
        </li>
      ))}
    </ul>
  );
}

function TrapReport({ report }: { report: InterviewReport }) {
  return (
    <section className="scroll-mt-20 py-16 sm:py-24" id="traps">
      <SectionHeading eyebrow="Consistency traps" title="What the officer re-checked and what changed." />
      {report.traps.length > 0 ? (
        <div className={styles.trapList}>
          {report.traps.map((trap) => (
            <article className={styles.trapEntry} key={trap.id}>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h3 className="text-xl/[1.2] font-semibold">{trap.detail}</h3>
                <Stamp size="small" tone={trapStampTone(trap.outcome)}>
                  {trap.outcome.replace("_", " ")}
                </Stamp>
              </div>
              <div className={styles.trapComparison}>
                <div>
                  <p className="micro-label">You said</p>
                  <p className={`${styles.bodyCopy} mt-2`}>{trap.applicant_statement}</p>
                </div>
                <div>
                  <p className="micro-label">Case file</p>
                  <p className={`${styles.bodyCopy} mt-2`}>{trap.case_file_statement}</p>
                </div>
              </div>
              <div className="mt-4 grid gap-3 md:grid-cols-2">
                {trap.refs.map((reference) => {
                  const audio = report.audio_refs[reference.audio_ref_id];
                  return audio ? <ReportAudioPlayer key={audio.id} reference={audio} /> : null;
                })}
              </div>
            </article>
          ))}
        </div>
      ) : (
        <p className={`${styles.bodyCopy} mt-8 max-w-[62ch] text-ink-2`}>
          This interview did not contain a scored consistency trap.
        </p>
      )}
    </section>
  );
}

function DeliveryMetrics({ report }: { report: InterviewReport }) {
  const metrics = report.delivery_metrics;
  const items = [
    ["Average response", `${(metrics.avg_response_latency_ms / 1_000).toFixed(1)}s`, "Aim to begin within two seconds."],
    ["Longest pause", `${(metrics.longest_response_latency_ms / 1_000).toFixed(1)}s`, `${metrics.dead_air_count} long hesitation${metrics.dead_air_count === 1 ? "" : "s"}.`],
    ["Longest answer", `${metrics.longest_monologue_sec.toFixed(1)}s`, "Most answers should stop after two or three sentences."],
    ["Speaking pace", `${metrics.wpm} wpm`, "Measured from your recorded answer time."],
    ["Filler words", String(metrics.filler_count), "Counted conservatively from the transcript."],
    ["Officer cut-offs", String(metrics.interruptions_received), "A cut-off means the answer exceeded the officer's patience or missed the requested fact."],
  ] as const;
  return (
    <section className="scroll-mt-20 py-16 sm:py-24" id="delivery">
      <SectionHeading eyebrow="Delivery metrics" title="Measured behavior, not a model impression." />
      <dl className="mt-10 grid border-y border-line sm:grid-cols-2 lg:grid-cols-3">
        {items.map(([label, value, context]) => (
          <div className={`${styles.metricItem} py-6 sm:px-5`} key={label}>
            <dt className="micro-label">{label}</dt>
            <dd className="mt-2 font-mono text-[28px]/[34px] font-semibold tabular">{value}</dd>
            <dd className={`${styles.bodyCopy} mt-2 max-w-[34ch] text-ink-2`}>{context}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

function NextSteps({
  report,
  selectedDrill,
}: {
  report: InterviewReport;
  selectedDrill: string | null;
}) {
  return (
    <section className="scroll-mt-20 py-16 sm:py-24" id="next">
      <SectionHeading eyebrow="Next steps" title="Fix the weakest story first." />
      <div
        aria-live={selectedDrill ? "polite" : undefined}
        className="mt-6 max-w-[68ch] rounded-lg bg-accent-soft p-4"
        id="drill-availability"
      >
        {selectedDrill ? (
          <p className="flex items-center gap-2 text-[14px]/[20px] font-medium text-accent">
            <Check aria-hidden="true" size={16} strokeWidth={1.5} />
            {humanize(selectedDrill)} saved as your drill focus.
          </p>
        ) : null}
        <p className={`${styles.bodyCopy} ${selectedDrill ? "mt-2" : ""} text-ink-2`}>
          Focused drill mode is not available yet. These links keep the category context in this
          report; start a full re-interview below if you want to practice now.
        </p>
      </div>
      <div className="mt-8 divide-y divide-line border-y border-line">
        {report.drill_recommendations
          .toSorted((left, right) => left.priority - right.priority)
          .map((recommendation) => (
            <div className="grid gap-4 py-5 sm:grid-cols-[48px_minmax(0,1fr)_auto] sm:items-center" key={`${recommendation.priority}-${recommendation.category}`}>
              <span className="font-mono text-[13px]/[18px] text-ink-2 tabular">
                0{recommendation.priority}
              </span>
              <div>
                <h3 className="text-[18px]/[24px] font-semibold">{humanize(recommendation.category)}</h3>
                <p className={`${styles.bodyCopy} mt-1 text-ink-2`}>{recommendation.reason}</p>
              </div>
              <a
                aria-current={selectedDrill === recommendation.category ? "true" : undefined}
                aria-describedby="drill-availability"
                className={`inline-flex h-11 items-center justify-center rounded-lg border px-4 text-[14px] font-medium transition-[background-color,transform] duration-150 ease-out active:scale-[0.98] sm:h-10 ${selectedDrill === recommendation.category ? "border-accent bg-accent-soft text-accent" : "border-line-strong bg-surface hover:bg-surface-sunk"}`}
                href={drillDeepLink(report.session_id, recommendation.category)}
              >
                Drill this
              </a>
            </div>
          ))}
      </div>
      <div className="mt-10 flex flex-wrap items-center gap-4">
        <Link
          className="inline-flex h-11 items-center gap-2 rounded-lg bg-accent px-4 text-[14px] font-medium text-accent-ink transition-opacity duration-150 hover:opacity-90 active:scale-[0.98] sm:h-10"
          href="/app/pre-interview"
        >
          Re-interview with a different officer
          <ArrowRight aria-hidden="true" size={16} strokeWidth={1.5} />
        </Link>
        <Link
          className="inline-flex min-h-11 items-center text-[14px] font-medium text-ink-2 underline underline-offset-4 sm:min-h-10"
          href="/app"
        >
          Return home
        </Link>
      </div>
      <p className={`${styles.bodyCopy} mt-14 max-w-[72ch] border-t border-line pt-6 text-ink-2`}>
        {report.disclaimer}
      </p>
    </section>
  );
}

function SectionHeading({ eyebrow, title }: { eyebrow: string; title: string }) {
  return (
    <header className="max-w-[720px]">
      <p className="micro-label">{eyebrow}</p>
      <h2 className="mt-3 text-[28px]/[32px] font-semibold tracking-[-0.02em] sm:text-[32px]/[36px]">
        {title}
      </h2>
    </header>
  );
}

function UnavailableAudio() {
  return (
    <p className="mt-3 rounded-lg border border-bad/30 bg-bad-soft px-3 py-2 text-[13px]/[18px] text-bad">
      This cited audio moment is unavailable. Reload the report or try again shortly.
    </p>
  );
}

function scoreBandColor(score: number): string {
  if (score <= 39) return "var(--bad)";
  if (score <= 64) return "var(--warn)";
  if (score <= 84) return "var(--accent)";
  return "var(--good)";
}

function severityStampTone(
  severity: ReportSeverity,
): "approved" | "pending" | "refused" {
  if (severity === "critical") return "refused";
  if (severity === "good") return "approved";
  return "pending";
}

function strongestSeverity(values: ReportSeverity[]): ReportSeverity | null {
  if (values.includes("critical")) return "critical";
  if (values.includes("warning")) return "warning";
  if (values.includes("audio_issue")) return "audio_issue";
  if (values.includes("good")) return "good";
  return null;
}

function severityForMoment(type: InterviewReport["key_moments"][number]["type"]): ReportSeverity {
  if (type === "strong_answer") return "good";
  if (type === "contradiction") return "critical";
  return "warning";
}

function severityLabel(severity: ReportSeverity): string {
  if (severity === "critical") return "Critical";
  if (severity === "warning") return "Needs work";
  if (severity === "audio_issue") return "Audio issue";
  return "Strong";
}

function momentLabel(type: InterviewReport["key_moments"][number]["type"]): string {
  return humanize(type);
}

function trapStampTone(
  outcome: InterviewReport["traps"][number]["outcome"],
): "approved" | "pending" | "refused" {
  if (outcome === "contradicted") return "refused";
  if (outcome === "passed") return "approved";
  return "pending";
}

function corroborationLabel(
  tier: ReportCorpusGrounding["corroboration_tier"],
): string {
  return tier === "high" ? "Widely reported" : "Occasionally reported";
}

function formatSessionDate(value: string): string {
  const date = new Date(value);
  return Number.isFinite(date.getTime())
    ? SESSION_DATE_FORMATTER.format(date)
    : "Interview complete";
}

function humanize(value: string): string {
  return value
    .replaceAll("_", " ")
    .replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function findingTargetId(findingId: string, turnId: string): string {
  return `finding-${domIdSegment(findingId)}-${domIdSegment(turnId)}`;
}

function domIdSegment(value: string): string {
  return value.replace(/[^a-zA-Z0-9_-]/g, "-");
}

function drillDeepLink(sessionId: string, category: string): string {
  return `/reports/${encodeURIComponent(sessionId)}?${DRILL_CATEGORY_PARAM}=${encodeURIComponent(category)}#next`;
}
