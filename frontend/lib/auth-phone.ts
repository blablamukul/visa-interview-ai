export const INDIA_COUNTRY_CODE = "+91";
export const INDIA_MOBILE_LENGTH = 10;
export const OTP_LENGTH = 6;

const INDIA_MOBILE_PATTERN = /^[6-9]\d{9}$/;

export function normalizeIndianMobileInput(value: string): string {
  let digits = value.replace(/\D/g, "");

  if (digits.length > INDIA_MOBILE_LENGTH && digits.startsWith("91")) {
    digits = digits.slice(2);
  }
  if (digits.length > INDIA_MOBILE_LENGTH && digits.startsWith("0")) {
    digits = digits.slice(1);
  }

  return digits.slice(0, INDIA_MOBILE_LENGTH);
}

export function isValidIndianMobile(value: string): boolean {
  return INDIA_MOBILE_PATTERN.test(normalizeIndianMobileInput(value));
}

export function toIndianE164Phone(value: string): string {
  const mobile = normalizeIndianMobileInput(value);
  if (!isValidIndianMobile(mobile)) {
    throw new Error("Enter a valid 10-digit Indian mobile number.");
  }
  return `${INDIA_COUNTRY_CODE}${mobile}`;
}

export function sanitizeOtpDigits(value: string): string {
  return value.replace(/\D/g, "").slice(0, OTP_LENGTH);
}

export type OtpDistribution = Readonly<{
  digits: readonly string[];
  nextIndex: number;
}>;

export function distributeOtpDigits(
  current: readonly string[],
  startIndex: number,
  value: string,
): OtpDistribution {
  const next = Array.from({ length: OTP_LENGTH }, (_, index) =>
    sanitizeOtpDigits(current[index] ?? "").slice(0, 1),
  );
  const incoming = sanitizeOtpDigits(value);
  const safeStart = Math.min(Math.max(startIndex, 0), OTP_LENGTH - 1);

  for (let offset = 0; offset < incoming.length; offset += 1) {
    const target = safeStart + offset;
    if (target >= OTP_LENGTH) {
      break;
    }
    next[target] = incoming[offset];
  }

  return {
    digits: next,
    nextIndex: Math.min(safeStart + Math.max(incoming.length, 1), OTP_LENGTH - 1),
  };
}
