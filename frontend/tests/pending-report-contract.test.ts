import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const root = fileURLToPath(new URL("..", import.meta.url));

describe("pending report return contract", () => {
  it("polls the saved session and exposes the ready report without adding an M4 dashboard", () => {
    const page = readFileSync(`${root}/app/app/page.tsx`, "utf8");
    const notice = readFileSync(
      `${root}/components/app/pending-report-notice.tsx`,
      "utf8",
    );

    expect(page).toContain("params.pending_report");
    expect(notice).toContain("fetchInterviewSessionStatus");
    expect(notice).toContain("Report ready");
    expect(notice).toContain("Open report");
    expect(notice).toContain('next.report_status !== "delayed"');
    expect(notice).toContain("failed || delayed || error");
    expect(notice).toContain("failed || delayed");
    expect(notice).toContain("Check again to retry the report status.");
    expect(notice).toContain("retryInterviewReport({ idToken, sessionId })");
    expect(notice).not.toContain("progress chart");
    expect(notice).not.toContain("daily quota");
  });
});
