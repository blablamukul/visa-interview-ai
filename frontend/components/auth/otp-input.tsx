"use client";

import {
  useEffect,
  useRef,
  type ChangeEvent,
  type ClipboardEvent,
  type KeyboardEvent,
} from "react";
import { CircleAlert } from "lucide-react";

import {
  distributeOtpDigits,
  OTP_LENGTH,
  sanitizeOtpDigits,
} from "@/lib/auth-phone";

type OtpInputProps = Readonly<{
  disabled?: boolean;
  error?: string | null;
  focusOnMount?: boolean;
  onChange: (value: string) => void;
  value: string;
}>;

export function OtpInput({
  disabled = false,
  error,
  focusOnMount = false,
  onChange,
  value,
}: OtpInputProps) {
  const inputRefs = useRef<Array<HTMLInputElement | null>>([]);
  const digits = Array.from(
    { length: OTP_LENGTH },
    (_, index) => sanitizeOtpDigits(value)[index] ?? "",
  );

  useEffect(() => {
    if (!focusOnMount) return;
    const frame = window.requestAnimationFrame(() => {
      inputRefs.current[0]?.focus();
      inputRefs.current[0]?.select();
    });
    return () => window.cancelAnimationFrame(frame);
  }, [focusOnMount]);

  function focusDigit(index: number): void {
    window.requestAnimationFrame(() => {
      inputRefs.current[index]?.focus();
      inputRefs.current[index]?.select();
    });
  }

  function updateDigit(index: number, incoming: string): void {
    const sanitized = sanitizeOtpDigits(incoming);
    if (!sanitized) {
      const next = [...digits];
      next[index] = "";
      onChange(next.join(""));
      return;
    }

    const distributed = distributeOtpDigits(digits, index, sanitized);
    onChange(distributed.digits.join(""));
    focusDigit(distributed.nextIndex);
  }

  function handleKeyDown(
    index: number,
    event: KeyboardEvent<HTMLInputElement>,
  ): void {
    if (event.key === "Backspace" && !digits[index] && index > 0) {
      event.preventDefault();
      const next = [...digits];
      next[index - 1] = "";
      onChange(next.join(""));
      focusDigit(index - 1);
      return;
    }
    if (event.key === "ArrowLeft" && index > 0) {
      event.preventDefault();
      focusDigit(index - 1);
      return;
    }
    if (event.key === "ArrowRight" && index < OTP_LENGTH - 1) {
      event.preventDefault();
      focusDigit(index + 1);
    }
  }

  function handlePaste(
    index: number,
    event: ClipboardEvent<HTMLInputElement>,
  ): void {
    const pasted = sanitizeOtpDigits(event.clipboardData.getData("text"));
    if (!pasted) {
      return;
    }
    event.preventDefault();
    updateDigit(index, pasted);
  }

  return (
    <fieldset>
      <legend className="mb-2 text-[0.875rem]/5 font-medium text-ink-2">
        Verification code
      </legend>
      <div className="flex max-w-[304px] justify-between gap-1">
        {digits.map((digit, index) => (
          <input
            aria-describedby={error ? "otp-error" : undefined}
            aria-invalid={Boolean(error)}
            aria-label={`Verification code digit ${index + 1} of ${OTP_LENGTH}`}
            autoComplete={index === 0 ? "one-time-code" : "off"}
            className="tabular h-[52px] w-11 rounded-[6px] border border-line bg-surface text-center font-mono text-[1.25rem]/6 text-ink transition-[border-color,box-shadow] duration-150 ease-[cubic-bezier(0.2,0,0,1)] focus:border-accent"
            disabled={disabled}
            inputMode="numeric"
            key={index}
            maxLength={index === 0 ? OTP_LENGTH : 1}
            name={`verification-code-${index + 1}`}
            onChange={(event: ChangeEvent<HTMLInputElement>) =>
              updateDigit(index, event.target.value)
            }
            onFocus={(event) => event.currentTarget.select()}
            onKeyDown={(event) => handleKeyDown(index, event)}
            onPaste={(event) => handlePaste(index, event)}
            pattern="[0-9]*"
            ref={(element) => {
              inputRefs.current[index] = element;
            }}
            spellCheck={false}
            type="text"
            value={digit}
          />
        ))}
      </div>
      {error ? (
        <p
          className="mt-2 flex items-start gap-1.5 text-[0.875rem]/5 text-bad"
          id="otp-error"
          role="alert"
        >
          <CircleAlert
            aria-hidden="true"
            className="mt-px shrink-0"
            size={16}
            strokeWidth={1.5}
          />
          {error}
        </p>
      ) : null}
    </fieldset>
  );
}
