import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

function source(path: string): string {
  return readFileSync(new URL(path, import.meta.url), "utf8");
}

describe("corpus superadmin surface", () => {
  it("is a protected descendant route with its own curation page", () => {
    const layout = source("../app/admin/layout.tsx");
    const page = source("../app/admin/corpus/page.tsx");

    expect(layout).toContain("<RequireSuperadmin>{children}</RequireSuperadmin>");
    expect(page).toContain("<CorpusCuration />");
    expect(page).toContain('title: "Corpus curation"');
  });

  it("loads every corpus table through authenticated admin APIs", () => {
    const component = source("../components/admin/corpus-curation.tsx");

    expect(component).toContain("useAuthToken()");
    expect(component).toContain("getSummary(controller.signal)");
    for (const method of [
      "listPosts(",
      "listQuestions(",
      "listHeuristics(",
      "listTips(",
      "listOutcomes(",
    ]) {
      expect(component).toContain(method);
    }
    expect(component).toContain("pageSize");
    expect(component).toContain("Apply filters");
  });

  it("uses responsive semantic tables and exposes source receipts", () => {
    const component = source("../components/admin/corpus-curation.tsx");

    expect(component).toContain('className="surface-card overflow-x-auto"');
    expect(component).toContain("<table");
    expect(component).toContain("<caption");
    expect(component).toContain('scope="col"');
    expect(component).toContain("Inspect provenance");
    expect(component).toContain("Inspect sanitized text");
    expect(component).toContain('target="_blank"');
    expect(component).toContain("evidence_quote");
  });

  it("makes low-tier and killed semantics explicit and curatable", () => {
    const component = source("../components/admin/corpus-curation.tsx");

    expect(component).toContain("low-tier evidence is stored for review but remains inert");
    expect(component).toContain('label="Low · inert"');
    expect(component).toContain('label="Killed · excluded"');
    expect(component).toContain("Promote");
    expect(component).toContain("Demote");
    expect(component).toContain("setHeuristicTier");
  });

  it("requires an accessible confirmation reason for kill and revive", () => {
    const component = source("../components/admin/corpus-curation.tsx");

    expect(component).toContain("dialog.showModal()");
    expect(component).toContain('aria-labelledby="kill-dialog-title"');
    expect(component).toContain('aria-describedby="kill-dialog-description"');
    expect(component).toContain("Reason (required)");
    expect(component).toContain("minLength={3}");
    expect(component).toContain("Confirm kill");
    expect(component).toContain("Confirm revive");
    expect(component).toContain("setHeuristicKilled(");
  });

  it("announces loading, failures, and successful writes", () => {
    const component = source("../components/admin/corpus-curation.tsx");

    expect(component).toContain('aria-busy={tableState === "loading"}');
    expect(component).toContain('aria-live="assertive"');
    expect(component).toContain('aria-live="polite"');
    expect(component).toContain('role="alert"');
    expect(component).toContain('role="status"');
    expect(component).toContain("Try again");
  });
});
