import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { VoiceLevelMeter } from "@/components/interview/voice-level-meter";

function source(path: string): string {
  return readFileSync(new URL(path, import.meta.url), "utf8");
}

describe("M3.5 live Window contracts", () => {
  it("bootstraps only after the one-shot entry handoff and otherwise shows recovery", () => {
    const room = source("../components/interview/interview-room.tsx");

    expect(room).toContain("const { idToken } = useAuthToken();");
    expect(room).toContain("consumeInterviewEntry(window.sessionStorage, sessionId)");
    expect(room).toContain('entryMode !== "auto"');
    expect(room).toContain("const bootstrapTimer = window.setTimeout");
    expect(room).toContain("void startInterview();");
    expect(room).toContain("browserStartupError ? (");
    expect(room).toContain('entryMode === "manual" && !browserReady');
    expect(room).toContain("Start interview");
    expect(room).toContain('data-testid="startup-retry"');
    expect(room).toContain('data-testid="connection-retry"');
    expect(room).not.toContain("Enter interview");
    expect(room).not.toContain('data-testid="start-interview"');
  });

  it("removes live captions and keeps the sparse top and bottom controls", () => {
    const room = source("../components/interview/interview-room.tsx");
    const controls = source("../components/interview/interview-controls.tsx");

    expect(room).not.toContain("assistantCaption");
    expect(room).not.toContain("officer-caption");
    expect(controls).not.toContain("Captions");
    expect(controls).not.toContain("captionsEnabled");
    expect(room).toContain("End interview");
    expect(controls).toContain("<ConnectionChip");
    expect(controls).toContain("microphoneLabel");
    expect(controls).toContain("elapsed");
  });

  it("times and cleans up the cool interruption treatment", () => {
    const room = source("../components/interview/interview-room.tsx");
    const css = source("../components/interview/interview-room.module.css");

    expect(room).toContain("INTERRUPTION_GLOW_MS = 1_000");
    expect(room).toContain("window.clearTimeout(interruptionTimerRef.current)");
    expect(css).toContain("animation: interruption-sharpen 1000ms");
    expect(css).toContain("rgb(168 190 222 / 0.34)");
  });

  it("uses only Window surfaces, exact radii, no shadows, and reduced motion", () => {
    const css = source("../components/interview/interview-room.module.css");

    for (const color of ["#0c0e13", "#141821", "#e9e6de", "#8b887e"]) {
      expect(css).toContain(color);
    }
    expect(css).toContain("opacity: var(--presence-opacity)");
    expect(css).toContain("rgb(217 164 65 / 1)");
    expect(css).toContain("border-radius: 6px");
    expect(css).toContain("border-radius: 10px");
    expect(css).not.toContain("box-shadow");
    expect(css).not.toContain("backdrop-filter");
    expect(css).toContain("@media (prefers-reduced-motion: reduce)");
  });

  it("renders a visible, accessible five-bar user level meter", () => {
    const markup = renderToStaticMarkup(
      createElement(VoiceLevelMeter, { level: 0.18, muted: false }),
    );

    expect(markup).toContain('role="meter"');
    expect(markup).toContain('data-testid="mic-level"');
    expect(markup.match(/data-voice-bar=""/g)).toHaveLength(5);
  });

  it("contains modal focus, restores it, and prevents background interaction", () => {
    const room = source("../components/interview/interview-room.tsx");
    const dialog = source("../components/interview/end-interview-dialog.tsx");

    expect(room).toContain("inert={dialogVisible ? true : undefined}");
    expect(dialog).toContain("FOCUSABLE_SELECTOR");
    expect(dialog).toContain('event.key === "Escape"');
    expect(dialog).toContain("document.body.style.overflow = \"hidden\"");
    expect(dialog).toContain("previousFocusRef.current?.focus()");
  });
});
