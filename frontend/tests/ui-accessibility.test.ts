import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

function source(path: string): string {
  return readFileSync(new URL(path, import.meta.url), "utf8");
}

describe("auth, intake, and pre-interview accessibility contracts", () => {
  it("provides skip links and named main targets on each reviewed surface", () => {
    const appShell = source("../components/app/app-shell.tsx");
    const login = source("../app/login/page.tsx");
    const intake = source("../components/intake/intake-wizard.tsx");
    const preInterview = source(
      "../components/pre-interview/pre-interview-setup.tsx",
    );

    for (const file of [login, appShell]) {
      expect(file).toContain('className="skip-link"');
      expect(file).toContain('href="#main-content"');
    }
    for (const file of [login, intake, preInterview]) {
      expect(file).toContain('id="main-content"');
    }
  });

  it("keeps clipped native controls visibly focused and removes the upload proxy from tab order", () => {
    const welcome = source("../components/intake/welcome-step.tsx");
    const upload = source("../components/intake/upload-step.tsx");
    const persona = source(
      "../components/pre-interview/persona-selector.tsx",
    );

    expect(welcome).toContain("focus-within:ring-2");
    expect(persona).toContain("focus-within:ring-2");
    expect(upload).toContain('aria-hidden="true"');
    expect(upload).toContain("tabIndex={-1}");
  });

  it("contains modal focus, restores it, and prevents background interaction", () => {
    const preview = source("../components/intake/document-preview.tsx");

    expect(preview).toContain('setAttribute("inert", "")');
    expect(preview).toContain('document.body.style.overflow = "hidden"');
    expect(preview).toContain("FOCUSABLE_SELECTOR");
    expect(preview).toContain("previouslyFocused?.focus()");
    expect(preview).toContain("overscroll-contain");
  });

  it("uses roving radio focus and arrow-key selection for realism", () => {
    const realism = source(
      "../components/pre-interview/realism-selector.tsx",
    );

    expect(realism).toContain("tabIndex={active ? 0 : -1}");
    expect(realism).toContain('key === "ArrowRight"');
    expect(realism).toContain('key === "ArrowLeft"');
    expect(realism).toContain("radios?.[nextIndex]?.focus()");
  });

  it("honors reduced motion, renders a real source thumbnail, and keeps mobile step targets at 44px", () => {
    const globals = source("../app/globals.css");
    const wizard = source("../components/intake/intake-wizard.tsx");
    const review = source("../components/intake/review-step.tsx");
    const progress = source("../components/intake/progress-rail.tsx");

    expect(globals).toContain("animation-duration: 0.01ms !important");
    expect(globals).toContain("animation: page-fade 120ms ease-out both !important");
    expect(wizard).toContain('"(prefers-reduced-motion: reduce)"');
    expect(review).toContain("onLoadPreview");
    expect(review).toContain("<iframe");
    expect(progress).toContain("sticky top-0");
    expect(progress).toContain("min-h-11");
  });

  it("states the three-stage mental model and exposes all profile sections on mobile", () => {
    const progress = source("../components/intake/progress-rail.tsx");
    const gapFill = source("../components/intake/gap-fill-step.tsx");
    const fileTabs = source("../components/design/file-tabs.tsx");
    const fileTabStyles = source(
      "../components/design/design-system.module.css",
    );
    const intakeState = source("../components/intake/intake-state.ts");

    expect(progress).toContain(
      "We read your documents → you confirm what we read → you fill what documents can't tell us.",
    );
    expect(intakeState).toContain('label: "Upload & extract"');
    expect(intakeState).toContain('label: "Confirm extracted details"');
    expect(intakeState).toContain('label: "Complete your profile"');
    expect(progress).toContain("grid grid-cols-3");
    expect(progress).not.toContain("backdrop-blur");
    expect(gapFill).toContain('ariaLabel="Profile sections"');
    expect(gapFill).toContain("FileTabs");
    expect(fileTabs).toContain('role="tablist"');
    expect(fileTabs).toContain('role="tab"');
    expect(fileTabs).toContain('role="tabpanel"');
    expect(fileTabs).toContain('event.key === "ArrowRight"');
    expect(fileTabs).toContain('event.key === "Home"');
    expect(fileTabs).toContain('event.key === "End"');
    expect(fileTabStyles).toContain("min-height: 44px");
  });

  it("uses the paper-world signature patterns without card, pill, blur, or spinner substitutes", () => {
    const conflict = source("../components/intake/conflict-review.tsx");
    const gapFill = source("../components/intake/gap-fill-step.tsx");
    const provenance = source("../components/intake/provenance-chip.tsx");
    const upload = source("../components/intake/upload-step.tsx");

    expect(gapFill).toContain("FileTabs");
    expect(gapFill).toContain("RuledList");
    expect(conflict).toContain("sm:grid-cols-2");
    expect(conflict).toContain("RuledList");
    expect(upload).toContain("RuledList");
    expect(upload).toContain("uploaded · waiting to read");
    expect(upload).toContain("reading document");
    expect(upload).not.toContain("LoaderCircle");
    expect(upload).not.toContain("animate-spin");
    expect(provenance).toContain("group-hover:visible");
    expect(provenance).not.toContain("rounded-full");
  });

  it("uses live case completeness and authenticated identity instead of hard-coded readiness", () => {
    const appShell = source("../components/app/app-shell.tsx");
    const preInterview = source(
      "../components/pre-interview/pre-interview-setup.tsx",
    );

    expect(preInterview).toContain("getCurrentReview()");
    expect(appShell).toContain("getCurrentReview()");
    expect(appShell).toContain("Case file · ${completeness ?? 0}%");
    expect(appShell).toContain("applicantInitials(user)");
    expect(appShell).not.toContain("Case file ready");
    expect(appShell).not.toContain(">AM<");
  });
});
