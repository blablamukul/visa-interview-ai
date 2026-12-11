import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { ScoreDial } from "@/components/results/results-screen";

function source(path: string): string {
  return readFileSync(new URL(path, import.meta.url), "utf8");
}

describe("M3 simulation report UI contract", () => {
  it("keeps the report authenticated and includes every required M3 section", () => {
    const route = source("../app/reports/[sessionId]/page.tsx");
    const results = source("../components/results/results-screen.tsx");

    expect(route).toContain("<RequireAuth>");
    for (const section of [
      "VerdictHero",
      "VerdictSummary",
      "DimensionBreakdown",
      "KeyMoments",
      "AnnotatedTranscript",
      "TrapReport",
      "DeliveryMetrics",
      "NextSteps",
    ]) {
      expect(results).toContain(`<${section}`);
    }
  });

  it("uses one playback provider, a 100ms handoff fade, and keyboard-operable controls", () => {
    const results = source("../components/results/results-screen.tsx");
    const audio = source("../components/results/report-audio.tsx");

    expect(results.match(/<ReportPlaybackProvider>/g)).toHaveLength(1);
    expect(audio).toContain("fadeAudio(audio, 100)");
    expect(audio).toContain('event.code === "Space"');
    expect(audio).toContain('type="button"');
    expect(audio).toContain("focus-visible:");
  });

  it("runs the mandated dark verdict choreography before opening the file", () => {
    const results = source("../components/results/results-screen.tsx");
    const css = source("../components/results/results-screen.module.css");

    expect(results).toContain("VERDICT_HOLD_MS = 600");
    expect(results).toContain("VERDICT_STAMP_DURATION_MS = 250");
    expect(results).toContain("SCORE_COUNT_DURATION_MS = 800");
    expect(results).toContain("VERDICT_ACTION_DELAY_MS");
    expect(results).toContain('world="window"');
    expect(results).toContain("View your file");
    expect(css).toContain("animation: verdict-stamp-land 250ms");
    expect(css).toContain("transform: scale(1.15) rotate(2deg)");
    expect(css).toContain("transform 400ms var(--ease-interface)");
  });

  it("renders an accessible tabular score count in its reduced-motion end state", () => {
    const markup = renderToStaticMarkup(
      createElement(ScoreDial, {
        band: "nearly_ready",
        reducedMotion: true,
        score: 72,
      }),
    );

    expect(markup).toContain('aria-label="Readiness score 72, Nearly ready"');
    expect(markup).toContain(">72<");
    expect(markup).toContain("/100");
    expect(markup).toContain("Nearly ready");
    expect(markup).not.toContain("<svg");
  });

  it("keeps the complete simulation disclaimer in the opened dossier", () => {
    const results = source("../components/results/results-screen.tsx");
    const css = source("../components/results/results-screen.module.css");

    expect(results).toContain("This is a practice simulation.");
    expect(results).toContain("not affiliated with any government or immigration authority");
    expect(results).toContain("do not predict real visa outcomes");
    expect(results).toContain('aria-label="Simulation disclaimer"');
    expect(css).toContain(".verdictDisclaimer");
    expect(css).toContain(".bodyCopy");
    expect(css).toContain("font-size: var(--type-3)");
  });

  it("raises the paper dossier over the Window world and preserves the full report", () => {
    const results = source("../components/results/results-screen.tsx");
    const css = source("../components/results/results-screen.module.css");

    expect(results).toContain("setFileOpen(true)");
    expect(results).toContain("styles.paperFileOpen");
    expect(results).toContain("<VerdictSummary report={report} />");
    expect(css).toContain("position: fixed");
    expect(css).toContain("transform: translateY(100%)");
    expect(css).toContain("@keyframes dossier-unfold");
    expect(css).not.toContain(".visaFoil");
  });

  it("reveals the exact transcript and audio slice when a key moment is clicked or focused", () => {
    const results = source("../components/results/results-screen.tsx");

    expect(results).toContain("turn.turn_id === moment.ref.turn_id");
    expect(results).toContain("if (!selected && audio) void playback.play(audio)");
    expect(results).toContain("onFocus={() => setSelectedIndex(index)}");
    expect(results).toContain("<ReportAudioPlayer reference={audio} />");
    expect(results.match(/<ReportPlaybackProvider>/g)).toHaveLength(1);
  });

  it("renders ruled dossier annotations with playable timestamps and corpus grounding", () => {
    const results = source("../components/results/results-screen.tsx");
    const css = source("../components/results/results-screen.module.css");

    expect(results).toContain("<TimecodePlayChip reference={currentAudio} />");
    expect(results).toContain("reportReferenceForTurn(finding, turn.turn_id)");
    expect(results).toContain("<CorpusGroundingFootnotes");
    expect(results).toContain("Widely reported");
    expect(results).toContain("Occasionally reported");
    expect(results).toContain("excluded from your readiness score");
    expect(css).toContain(".dossierPassage");
    expect(css).toContain("content-visibility: auto");
    expect(css).toContain(".marginAnnotation");
    expect(css).toContain(".timecodeChip");
    expect(css).toContain(".corpusFootnotes");
  });

  it("honors reduced motion without glass effects or invalid nth utility syntax", () => {
    const results = source("../components/results/results-screen.tsx");
    const css = source("../components/results/results-screen.module.css");

    expect(css).toContain("@media (prefers-reduced-motion: reduce)");
    expect(results).toContain("new IntersectionObserver");
    expect(results).toContain("observer.observe(section)");
    expect(results).toContain("observer.disconnect()");
    expect(results).toContain('matchMedia("(prefers-reduced-motion: reduce)")');
    expect(results).not.toContain("backdrop-blur");
    expect(results).not.toContain("nth-[");
    expect(results).toContain("findingTargetId(finding.id, turn.turn_id)");
    expect(results).not.toContain("bg-warn-soft text-warn");
    expect(results).toContain("REPORT_SECTION_STAGGER_MS = 30");
    expect(results).toContain("if (reducedMotion) setFileOpen(true)");
    expect(css).toContain("@media (prefers-reduced-motion: reduce)");
    expect(css).toContain("animation: none !important");
    expect(css).toContain("position: relative");
    expect(css).not.toContain("note-reveal");
    expect(css).not.toContain("scoreDialFill");
  });

  it("shows the honest three-stage processing rule and holds ready before navigating", () => {
    const processing = source("../components/interview/processing-state.tsx");

    expect(processing).toContain("READY_REDIRECT_DELAY_MS = 300");
    expect(processing).toContain("setSession(next)");
    expect(processing).toContain("steps.filter((step) => step.complete).length");
    expect(processing).toContain('label: "TRANSCRIPTION"');
    expect(processing).toContain('label: "ASSESSMENT"');
    expect(processing).toContain('label: "REPORT"');
    expect(processing).toContain("view.answersReviewed && view.caseChecked");
    expect(processing).toContain("The officer is completing your file.");
    expect(processing).toContain('role="progressbar"');
    expect(processing).toContain("scaleX(${progressPercent / 100})");
    expect(processing).toContain("transition-transform");
    expect(processing).toContain("motion-reduce:transition-none");
    expect(processing).not.toContain("PROCESSING_STEP_STAGGER_MS");
    expect(processing).not.toContain("revealedStepCount");
    expect(processing).toContain("const readyTimer = window.setTimeout");
    expect(processing).toContain("window.clearTimeout(readyTimer)");
    expect(processing).toContain('view.phase === "checking_case"');
    expect(processing).toContain('view.phase === "preparing_decision"');
  });

  it("uses honest category deep-links without claiming the M4 drill runtime exists", () => {
    const results = source("../components/results/results-screen.tsx");

    expect(results).toContain('DRILL_CATEGORY_PARAM = "drill_category"');
    expect(results).toContain("drillDeepLink(report.session_id");
    expect(results).toContain("encodeURIComponent(category)");
    expect(results).toContain("Focused drill mode is not available yet.");
    expect(results.match(/Drill this/g)?.length).toBeGreaterThanOrEqual(2);
    expect(results).toContain('window.location.hash !== "#next"');
    expect(results).not.toContain("event.preventDefault()");
    expect(results).not.toContain('href="/drill');
  });

  it("announces asynchronous report and processing failures", () => {
    const results = source("../components/results/results-screen.tsx");
    const processing = source("../components/interview/processing-state.tsx");

    expect(results).toContain('aria-live="assertive"');
    expect(results).toContain('role="alert"');
    expect(processing).toContain('aria-live="assertive"');
    expect(processing).toContain('role="alert"');
  });
});
