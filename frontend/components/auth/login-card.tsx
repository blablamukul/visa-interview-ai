"use client";

import {
  useEffect,
  useRef,
  useState,
  type FormEvent,
} from "react";
import { useRouter } from "next/navigation";
import {
  CircleAlert,
  KeyRound,
  LoaderCircle,
  Phone,
} from "lucide-react";
import type { RecaptchaVerifier } from "firebase/auth";

import { GoogleMark } from "@/components/auth/google-mark";
import { OtpInput } from "@/components/auth/otp-input";
import { useAuth } from "@/components/auth/auth-provider";
import {
  confirmPhoneOtp,
  createPhoneRecaptcha,
  requestPhoneOtp,
  signInWithGoogle,
  signInWithTestAccount,
  type PhoneOtpConfirmation,
} from "@/lib/auth";
import { authErrorMessage } from "@/lib/auth-errors";
import {
  INDIA_COUNTRY_CODE,
  isValidIndianMobile,
  normalizeIndianMobileInput,
  OTP_LENGTH,
  sanitizeOtpDigits,
} from "@/lib/auth-phone";

type PendingAction = "email" | "google" | "otp" | "phone" | null;

type LoginCardProps = Readonly<{
  nextPath: string;
}>;

const buttonBase =
  "inline-flex min-h-11 w-full items-center justify-center gap-2 rounded-[6px] px-4 text-[0.875rem]/5 font-medium transition-[background-color,color,transform] duration-150 ease-[cubic-bezier(0.2,0,0,1)] active:translate-y-px sm:min-h-10";

export function LoginCard({ nextPath }: LoginCardProps) {
  const router = useRouter();
  const { error: providerError, status, user } = useAuth();
  const mobileInputRef = useRef<HTMLInputElement | null>(null);
  const recaptchaContainerRef = useRef<HTMLDivElement | null>(null);
  const recaptchaRef = useRef<RecaptchaVerifier | null>(null);
  const redirectedRef = useRef(false);
  const [pending, setPending] = useState<PendingAction>(null);
  const [localError, setLocalError] = useState<string | null>(null);
  const [mobile, setMobile] = useState("");
  const [otp, setOtp] = useState("");
  const [confirmation, setConfirmation] =
    useState<PhoneOtpConfirmation | null>(null);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");

  useEffect(() => {
    if (status !== "authenticated" || !user || redirectedRef.current) {
      return;
    }
    redirectedRef.current = true;
    router.replace(nextPath);
    router.refresh();
  }, [nextPath, router, status, user]);

  useEffect(
    () => () => {
      recaptchaRef.current?.clear();
      recaptchaRef.current = null;
    },
    [],
  );

  function completeSignIn(): void {
    redirectedRef.current = true;
    router.replace(nextPath);
    router.refresh();
  }

  function clearRecaptcha(): void {
    recaptchaRef.current?.clear();
    recaptchaRef.current = null;
  }

  async function handleGoogleSignIn(): Promise<void> {
    setPending("google");
    setLocalError(null);
    try {
      await signInWithGoogle();
      completeSignIn();
    } catch (error) {
      setLocalError(authErrorMessage(error));
    } finally {
      setPending(null);
    }
  }

  async function handleSendOtp(event?: FormEvent): Promise<void> {
    event?.preventDefault();
    setLocalError(null);
    setOtp("");

    if (!isValidIndianMobile(mobile)) {
      setLocalError("Enter a valid 10-digit Indian mobile number.");
      return;
    }
    if (!recaptchaContainerRef.current) {
      setLocalError("The reCAPTCHA check is not ready. Try again.");
      return;
    }

    setPending("phone");
    clearRecaptcha();
    try {
      const verifier = await createPhoneRecaptcha(
        recaptchaContainerRef.current,
      );
      recaptchaRef.current = verifier;
      const result = await requestPhoneOtp(mobile, verifier);
      setConfirmation(result);
    } catch (error) {
      setConfirmation(null);
      setLocalError(authErrorMessage(error));
    } finally {
      clearRecaptcha();
      setPending(null);
    }
  }

  async function handleConfirmOtp(event: FormEvent): Promise<void> {
    event.preventDefault();
    const code = sanitizeOtpDigits(otp);
    if (!confirmation || code.length !== OTP_LENGTH) {
      setLocalError("Enter all six digits from the verification message.");
      return;
    }

    setPending("otp");
    setLocalError(null);
    try {
      await confirmPhoneOtp(confirmation, code);
      completeSignIn();
    } catch (error) {
      setLocalError(authErrorMessage(error));
    } finally {
      setPending(null);
    }
  }

  async function handleTestAccountSignIn(event: FormEvent): Promise<void> {
    event.preventDefault();
    setPending("email");
    setLocalError(null);
    try {
      await signInWithTestAccount(email, password);
      completeSignIn();
    } catch (error) {
      setLocalError(authErrorMessage(error));
    } finally {
      setPending(null);
    }
  }

  const error = localError ?? providerError;
  const codeWasSent = confirmation !== null;
  const maskedMobile = mobile.length >= 4 ? `•••••• ${mobile.slice(-4)}` : mobile;

  return (
    <div className="mt-7">
      <button
        className={`${buttonBase} border border-line bg-surface text-ink hover:bg-surface-sunk`}
        data-auth-option="google"
        disabled={pending !== null}
        onClick={() => void handleGoogleSignIn()}
        type="button"
      >
        <span className="grid size-[18px] place-items-center" aria-hidden="true">
          {pending === "google" ? (
            <LoaderCircle className="animate-spin" size={14} strokeWidth={1.5} />
          ) : (
            <GoogleMark className="size-[18px]" />
          )}
        </span>
        {pending === "google" ? "Connecting to Google…" : "Continue with Google"}
      </button>

      <div className="my-6 flex items-center gap-3" aria-hidden="true">
        <span className="h-px flex-1 bg-line" />
        <span className="text-[0.75rem]/4 font-medium uppercase tracking-[0.06em] text-ink-2">
          or
        </span>
        <span className="h-px flex-1 bg-line" />
      </div>

      <section aria-labelledby="phone-auth-title" data-auth-option="phone">
        <h2
          className="mb-4 font-sans text-[0.875rem]/5 font-medium text-ink"
          id="phone-auth-title"
        >
          Use your mobile number
        </h2>

        {codeWasSent ? (
          <form
            className="grid gap-5"
            onSubmit={(event) => void handleConfirmOtp(event)}
          >
            <div>
              <p
                aria-live="polite"
                className="text-[0.875rem]/5 font-medium text-ink-2"
                role="status"
              >
                Code sent to {INDIA_COUNTRY_CODE} {maskedMobile}
              </p>
              <button
                className="mt-1 inline-flex min-h-11 items-center rounded-[6px] text-[0.875rem]/5 font-medium text-accent underline decoration-line underline-offset-4 transition-colors duration-150 hover:decoration-accent sm:min-h-10"
                disabled={pending !== null}
                onClick={() => {
                  setConfirmation(null);
                  setOtp("");
                  setLocalError(null);
                  window.requestAnimationFrame(() =>
                    mobileInputRef.current?.focus(),
                  );
                }}
                type="button"
              >
                Change number
              </button>
            </div>

            <OtpInput
              disabled={pending !== null}
              error={localError}
              focusOnMount
              onChange={(value) => {
                setOtp(value);
                setLocalError(null);
              }}
              value={otp}
            />

            <button
              className={`${buttonBase} bg-accent text-accent-ink hover:bg-accent/90`}
              disabled={
                pending !== null || sanitizeOtpDigits(otp).length !== OTP_LENGTH
              }
              type="submit"
            >
              <span className="grid size-4 place-items-center" aria-hidden="true">
                {pending === "otp" ? (
                  <LoaderCircle
                    className="animate-spin"
                    size={14}
                    strokeWidth={1.5}
                  />
                ) : (
                  <KeyRound size={16} strokeWidth={1.5} />
                )}
              </span>
              {pending === "otp" ? "Checking code…" : "Verify code"}
            </button>

            <button
              className="inline-flex min-h-11 items-center justify-self-start rounded-[6px] text-[0.875rem]/5 font-medium text-ink-2 transition-colors duration-150 hover:text-ink sm:min-h-10"
              disabled={pending !== null}
              onClick={() => void handleSendOtp()}
              type="button"
            >
              Send another code
            </button>
          </form>
        ) : (
          <form
            className="grid gap-4"
            onSubmit={(event) => void handleSendOtp(event)}
          >
            <label className="grid gap-1.5">
              <span className="text-[0.875rem]/5 font-medium text-ink-2">
                Mobile number
              </span>
              <span className="flex min-h-11 overflow-hidden rounded-[6px] border border-line bg-surface transition-[border-color,box-shadow] duration-150 ease-[cubic-bezier(0.2,0,0,1)] focus-within:border-accent focus-within:ring-2 focus-within:ring-accent focus-within:ring-offset-2 sm:min-h-10">
                <span className="tabular inline-flex items-center border-r border-line bg-surface-sunk px-3 font-mono text-[14px]/[20px] text-ink-2">
                  {INDIA_COUNTRY_CODE}
                </span>
                <input
                  aria-describedby={`mobile-helper${localError ? " auth-error" : ""}`}
                  aria-invalid={Boolean(localError)}
                  autoComplete="tel-national"
                  className="tabular min-w-0 flex-1 bg-transparent px-3 font-mono text-[16px]/[20px] text-ink placeholder:text-ink-3 focus-visible:outline-none sm:text-[15px]"
                  disabled={pending !== null}
                  inputMode="numeric"
                  maxLength={10}
                  name="mobile-number"
                  onChange={(event) => {
                    setMobile(normalizeIndianMobileInput(event.target.value));
                    setLocalError(null);
                  }}
                  pattern="[6-9][0-9]{9}"
                  placeholder="98765 43210"
                  ref={mobileInputRef}
                  required
                  spellCheck={false}
                  type="tel"
                  value={mobile}
                />
              </span>
              <span className="text-[0.75rem]/5 text-ink-2" id="mobile-helper">
                A six-digit verification code will be sent by SMS.
              </span>
            </label>

            <button
              className={`${buttonBase} bg-accent text-accent-ink hover:bg-accent/90`}
              disabled={pending !== null}
              type="submit"
            >
              <span className="grid size-4 place-items-center" aria-hidden="true">
                {pending === "phone" ? (
                  <LoaderCircle
                    className="animate-spin"
                    size={14}
                    strokeWidth={1.5}
                  />
                ) : (
                  <Phone size={16} strokeWidth={1.5} />
                )}
              </span>
              {pending === "phone" ? "Sending code…" : "Send code"}
            </button>
          </form>
        )}
      </section>

      <div ref={recaptchaContainerRef} />

      {error && !codeWasSent ? (
        <p
          className="mt-4 flex items-start gap-1.5 text-[0.875rem]/5 text-bad"
          id="auth-error"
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

      <details className="mt-8 border-t border-line pt-5">
        <summary className="inline-flex min-h-11 cursor-pointer items-center rounded-[6px] text-[0.75rem]/5 font-medium uppercase tracking-[0.06em] text-ink-2 transition-colors duration-150 hover:text-ink sm:min-h-10">
          Use a test account
        </summary>
        <form
          className="mt-4 grid gap-4"
          onSubmit={(event) => void handleTestAccountSignIn(event)}
        >
          <p className="text-[0.75rem]/5 text-ink-2">
            For seeded email/password accounts only.
          </p>
          <label className="grid gap-1.5">
            <span className="text-[0.875rem]/5 font-medium text-ink-2">
              Email
            </span>
            <input
              aria-describedby={localError ? "auth-error" : undefined}
              aria-invalid={Boolean(localError)}
              autoComplete="username"
              className="min-h-11 rounded-[6px] border border-line bg-surface px-3 text-[1rem]/5 text-ink transition-[border-color,box-shadow] duration-150 ease-[cubic-bezier(0.2,0,0,1)] focus:border-accent sm:min-h-10 sm:text-[0.875rem]"
              disabled={pending !== null}
              name="email"
              onChange={(event) => {
                setEmail(event.target.value);
                setLocalError(null);
              }}
              required
              spellCheck={false}
              type="email"
              value={email}
            />
          </label>
          <label className="grid gap-1.5">
            <span className="text-[0.875rem]/5 font-medium text-ink-2">
              Password
            </span>
            <input
              aria-describedby={localError ? "auth-error" : undefined}
              aria-invalid={Boolean(localError)}
              autoComplete="current-password"
              className="min-h-11 rounded-[6px] border border-line bg-surface px-3 text-[1rem]/5 text-ink transition-[border-color,box-shadow] duration-150 ease-[cubic-bezier(0.2,0,0,1)] focus:border-accent sm:min-h-10 sm:text-[0.875rem]"
              disabled={pending !== null}
              minLength={6}
              name="password"
              onChange={(event) => {
                setPassword(event.target.value);
                setLocalError(null);
              }}
              required
              type="password"
              value={password}
            />
          </label>
          <button
            className={`${buttonBase} border border-line bg-surface text-ink hover:bg-surface-sunk`}
            disabled={pending !== null}
            type="submit"
          >
            <span className="grid size-4 place-items-center" aria-hidden="true">
              {pending === "email" ? (
                <LoaderCircle className="animate-spin" size={14} strokeWidth={1.5} />
              ) : (
                <KeyRound size={16} strokeWidth={1.5} />
              )}
            </span>
            {pending === "email" ? "Checking account…" : "Sign in to test account"}
          </button>
        </form>
      </details>
    </div>
  );
}
