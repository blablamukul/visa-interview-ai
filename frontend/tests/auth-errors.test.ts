import { describe, expect, it } from "vitest";

import { authErrorMessage } from "@/lib/auth-errors";

describe("Firebase authentication errors", () => {
  it("turns provider errors into calm, actionable copy", () => {
    expect(authErrorMessage({ code: "auth/popup-blocked" })).toBe(
      "Your browser blocked the Google sign-in window. Allow pop-ups and try again.",
    );
    expect(authErrorMessage({ code: "auth/invalid-verification-code" })).toBe(
      "That code is not correct. Check the six digits and try again.",
    );
    expect(authErrorMessage({ code: "auth/invalid-credential" })).toBe(
      "The email or password does not match a test account.",
    );
  });

  it("does not expose unknown SDK details", () => {
    expect(
      authErrorMessage({
        code: "auth/future-error",
        message: "Internal provider detail",
      }),
    ).toBe("Sign-in could not be completed. Try again.");
  });
});
