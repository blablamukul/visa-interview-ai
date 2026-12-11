import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

function source(path: string): string {
  return readFileSync(new URL(path, import.meta.url), "utf8");
}

describe("interview history UI", () => {
  it("is discoverable from primary navigation and the dashboard", () => {
    const navigation = source("../components/app/app-navigation.ts");
    const dashboard = source("../app/app/page.tsx");
    const preview = source("../components/history/interview-history.tsx");

    expect(navigation).toContain('{ href: "/app/history", label: "History" }');
    expect(dashboard).toContain("<DashboardHistoryPreview />");
    expect(preview).toContain('href="/app/history"');
    expect(preview).toContain("View interview history");
  });

  it("renders every required history datum and only follows API-provided links", () => {
    const component = source("../components/history/interview-history.tsx");

    for (const label of ["Date", "Persona", "Duration", "Score", "Verdict", "Actions"]) {
      expect(component).toContain(`'${label}'`);
    }
    expect(component).toContain("item.report_path");
    expect(component).toContain("item.replay_path");
    expect(component).toContain("Open report");
    expect(component).toContain("Replay interview");
    expect(component).not.toContain("`/reports/${");
  });

  it("supports keyboard pagination, loading, error, and empty states", () => {
    const component = source("../components/history/interview-history.tsx");
    const page = source("../app/app/history/page.tsx");

    expect(page).toContain("<HistoryPageContent />");
    expect(component).toContain('id="main-content"');
    expect(component).toContain('aria-busy={history.loadingMore}');
    expect(component).toContain("Load earlier interviews");
    expect(component).toContain("Load history again");
    expect(component).toContain("No completed interviews yet.");
    expect(component).toContain('aria-live="polite"');
  });

  it("uses the shared Case File patterns instead of stat cards and bespoke verdict pills", () => {
    const dashboard = source("../components/pre-interview/app-journey.tsx");
    const history = source("../components/history/interview-history.tsx");

    expect(dashboard).toContain('from "@/components/design/ruled-list"');
    expect(dashboard).toContain('from "@/components/design/stamp"');
    expect(dashboard).toContain("F1 applicant case file");
    expect(history).toContain('from "@/components/design/ruled-list"');
    expect(history).toContain('from "@/components/design/stamp"');
    expect(history).toContain("<Stamp tone={tone}>{label}</Stamp>");
    expect(history).not.toContain("rounded-full px-3");
  });
});
