import { describe, expect, it } from "vitest";

import {
  distributeOtpDigits,
  isValidIndianMobile,
  normalizeIndianMobileInput,
  sanitizeOtpDigits,
  toIndianE164Phone,
} from "@/lib/auth-phone";

describe("Indian phone authentication input", () => {
  it("normalizes local, trunk-prefixed, and +91 numbers", () => {
    expect(normalizeIndianMobileInput("98765 43210")).toBe("9876543210");
    expect(normalizeIndianMobileInput("09876543210")).toBe("9876543210");
    expect(normalizeIndianMobileInput("+91 98765 43210")).toBe("9876543210");
  });

  it("accepts only ten-digit Indian mobile ranges", () => {
    expect(isValidIndianMobile("9876543210")).toBe(true);
    expect(isValidIndianMobile("5876543210")).toBe(false);
    expect(isValidIndianMobile("98765")).toBe(false);
    expect(toIndianE164Phone("+91 98765 43210")).toBe("+919876543210");
    expect(() => toIndianE164Phone("1234")).toThrow(
      "Enter a valid 10-digit Indian mobile number.",
    );
  });
});

describe("phone OTP input", () => {
  it("keeps only six numeric characters", () => {
    expect(sanitizeOtpDigits("1a 2-3 4567")).toBe("123456");
  });

  it("distributes pasted digits from the focused box", () => {
    expect(
      distributeOtpDigits(["1", "", "", "", "", ""], 1, "234567"),
    ).toEqual({
      digits: ["1", "2", "3", "4", "5", "6"],
      nextIndex: 5,
    });
  });

  it("advances one position for a single typed digit", () => {
    expect(distributeOtpDigits(["", "", "", "", "", ""], 2, "8")).toEqual(
      {
        digits: ["", "", "8", "", "", ""],
        nextIndex: 3,
      },
    );
  });
});
