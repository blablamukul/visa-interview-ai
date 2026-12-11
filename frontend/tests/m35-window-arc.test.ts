import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

function source(path: string): string {
  return readFileSync(new URL(path, import.meta.url), "utf8");
}

describe("M3.5 Window arc contracts", () => {
  it("uses a 55/45 file-tab setup with the Window preview before the mobile CTA", () => {
    const setup = source(
      "../components/pre-interview/pre-interview-setup.tsx",
    );
    const persona = source(
      "../components/pre-interview/persona-selector.tsx",
    );
    const realism = source(
      "../components/pre-interview/realism-selector.tsx",
    );

    expect(setup).toContain("<FileTabs");
    expect(setup).toContain("<WindowPreview");
    expect(setup).toContain("minmax(0,55fr)_minmax(360px,45fr)");
    expect(setup).toContain("order-2 min-h-[13rem]");
    expect(setup).toContain("Enter the interview");
    expect(setup).not.toContain("Walk to the window");
    expect(setup).toContain(
      "markInterviewEntry(window.sessionStorage, plan.session_id)",
    );
    expect(setup).toContain("ENTER_TRANSITION_MS = 400");
    expect(setup).toContain('"(prefers-reduced-motion: reduce)"');
    expect(setup).toContain('data-testid="window-entry-transition"');
    expect(persona).toContain("<RuledList");
    expect(persona).not.toContain("md:grid-cols-3");
    expect(realism).toContain("<RuledList");
    expect(realism).toContain('role="radiogroup"');
  });

  it("keeps processing dark and tied to the three persisted pipeline stages", () => {
    const processing = source(
      "../components/interview/processing-state.tsx",
    );

    expect(processing).toContain("window-world");
    expect(processing).toContain("The officer is completing your file.");
    expect(processing).toContain('label: "TRANSCRIPTION"');
    expect(processing).toContain('label: "ASSESSMENT"');
    expect(processing).toContain('label: "REPORT"');
    expect(processing).toContain('role="progressbar"');
    expect(processing).toContain("scaleX(${progressPercent / 100})");
    expect(processing).toContain("motion-reduce:transition-none");
    expect(processing).not.toContain("LoaderCircle");
  });
});
