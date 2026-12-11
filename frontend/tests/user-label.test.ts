import { describe, expect, it } from "vitest";

import {
  applicantInitials,
  applicantLabel,
} from "@/components/auth/user-label";

describe("applicant identity labels", () => {
  it("prefers a display name and derives stable initials", () => {
    const user = {
      displayName: "Priya Nair",
      email: "priya.test@example.com",
      phoneNumber: null,
    };

    expect(applicantLabel(user)).toBe("Priya Nair");
    expect(applicantInitials(user)).toBe("PN");
  });

  it("derives initials from a seeded email and uses a neutral fallback", () => {
    expect(
      applicantInitials({
        displayName: null,
        email: "rohit.sharma@example.com",
        phoneNumber: null,
      }),
    ).toBe("RS");
    expect(applicantInitials(null)).toBe("AP");
    expect(applicantLabel(null)).toBe("Signed-in applicant");
  });
});
