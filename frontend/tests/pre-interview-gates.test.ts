import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import { mergeHydratedPreference } from "@/components/pre-interview/pre-interview-setup";

function source(path: string): string {
  return readFileSync(new URL(path, import.meta.url), "utf8");
}

describe("pre-interview journey gates", () => {
  it("does not let late server hydration overwrite a newer user selection", () => {
    const strictDraft = {
      interviewDate: "",
      persona_id: "strict",
      realism_level: "standard" as const,
    };
    const serverPreference = {
      persona_id: "neutral",
      realism_level: "clean" as const,
    };

    expect(
      mergeHydratedPreference(strictDraft, serverPreference, 4, 4),
    ).toEqual({
      ...strictDraft,
      ...serverPreference,
    });
    expect(
      mergeHydratedPreference(strictDraft, serverPreference, 4, 5),
    ).toBe(strictDraft);
  });

  it("rechecks the authenticated case before creating a planner reservation", () => {
    const setup = source(
      "../components/pre-interview/pre-interview-setup.tsx",
    );
    const reviewIndex = setup.indexOf(
      "const review = await activeApi.getCurrentReview()",
    );
    const planIndex = setup.indexOf(
      "const plan = await activeApi.createInterviewPlan",
    );

    expect(reviewIndex).toBeGreaterThan(-1);
    expect(planIndex).toBeGreaterThan(reviewIndex);
    expect(setup).toContain('if (review.case_file.status !== "ready")');
    expect(setup).toContain("disabled={starting || !readyToWalk}");
  });

  it("reports mic readiness only after a non-silent recording finishes echo playback", () => {
    const micCheck = source("../components/pre-interview/mic-check.tsx");

    expect(micCheck).toContain("hasNonSilentCapture(");
    expect(micCheck).toContain('setStatus("recorded")');
    expect(micCheck).toContain("onEnded={() => {");
    expect(micCheck.indexOf("onReadyChange(true)")).toBeGreaterThan(
      micCheck.indexOf("onEnded={() => {")
    );
    expect(micCheck.match(/onReadyChange\(true\)/g)).toHaveLength(1);
  });
});
