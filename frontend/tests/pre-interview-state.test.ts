import { describe, expect, it } from "vitest";

import {
  appJourneyForCase,
  canWalkToWindow,
  createInitialPreInterviewDraft,
  daysUntilInterview,
  parsePreInterviewDraft,
  preInterviewStorageKey,
  REALISM_OPTIONS,
} from "@/components/pre-interview/pre-interview-state";
import { nextRealismIndex } from "@/components/pre-interview/realism-selector";

describe("pre-interview preferences", () => {
  it("defaults first-time users to Neutral and Standard realism", () => {
    expect(createInitialPreInterviewDraft()).toEqual({
      interviewDate: "",
      persona_id: "neutral",
      realism_level: "standard",
    });
  });

  it("keeps a valid saved preference and repairs invalid realism", () => {
    expect(
      parsePreInterviewDraft(
        JSON.stringify({
          interviewDate: "2026-09-14",
          persona_id: "strict",
          realism_level: "full_consulate",
        }),
      ),
    ).toEqual({
      interviewDate: "2026-09-14",
      persona_id: "strict",
      realism_level: "full_consulate",
    });

    expect(
      parsePreInterviewDraft(
        JSON.stringify({ persona_id: "strict", realism_level: "cinematic" }),
      ).realism_level,
    ).toBe("standard");
  });

  it("scopes local preferences to the authenticated Firebase user", () => {
    expect(preInterviewStorageKey("firebase-user-a")).toBe(
      "visavoice:pre-interview:v1:firebase-user-a",
    );
    expect(preInterviewStorageKey("firebase-user-a")).not.toBe(
      preInterviewStorageKey("firebase-user-b"),
    );
    expect(preInterviewStorageKey("user/with spaces")).toBe(
      "visavoice:pre-interview:v1:user%2Fwith%20spaces",
    );
  });

  it("routes fresh and draft cases back to their resumable intake", () => {
    expect(appJourneyForCase(null)).toMatchObject({
      ctaLabel: "Start case intake",
      href: "/app/intake",
      intakeStep: 1,
    });
    expect(
      appJourneyForCase({ intake_step: 4, status: "draft", version: 7 }),
    ).toMatchObject({
      ctaLabel: "Continue case intake",
      description:
        "Resume at stage 3 of 3: complete your profile. Your saved details stay in place.",
      eyebrow: "Intake · Stage 3 of 3",
      href: "/app/intake",
      intakeStep: 4,
      intakeStepLabel: "Complete your profile",
    });
  });

  it("routes only ready cases to pre-interview and requires the mic check", () => {
    expect(
      appJourneyForCase({ intake_step: 5, status: "ready", version: 8 }),
    ).toMatchObject({
      ctaLabel: "Prepare interview",
      href: "/app/pre-interview",
    });
    expect(canWalkToWindow("ready", false)).toBe(false);
    expect(canWalkToWindow("draft", true)).toBe(false);
    expect(canWalkToWindow("ready", true)).toBe(true);
  });

  it("calculates a quiet interview-date reminder in whole days", () => {
    expect(daysUntilInterview("2026-08-03", new Date("2026-07-18T09:00:00+05:30"))).toBe(16);
    expect(daysUntilInterview("", new Date("2026-07-18T09:00:00+05:30"))).toBeNull();
  });

  it("uses the PRD realism labels and wraps arrow-key navigation", () => {
    expect(REALISM_OPTIONS.map((option) => option.label)).toEqual([
      "Clean",
      "Standard",
      "Full",
    ]);
    expect(nextRealismIndex(1, "ArrowRight", 3)).toBe(2);
    expect(nextRealismIndex(2, "ArrowRight", 3)).toBe(0);
    expect(nextRealismIndex(0, "ArrowLeft", 3)).toBe(2);
    expect(nextRealismIndex(1, "Tab", 3)).toBeNull();
  });
});
