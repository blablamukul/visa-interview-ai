"use client";

import { CircleAlert } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { useAuthToken } from "@/components/auth/auth-provider";
import {
  fetchInterviewSessionStatus,
  InterviewStatusError,
  processingViewFor,
  retryInterviewReport,
  type InterviewSessionStatus,
} from "@/lib/interview-status";

const POLL_INTERVAL_MS = 1_500;
const READY_REDIRECT_DELAY_MS = 300;
const SLOW_THRESHOLD_MS = 75_000;

interface ProcessingStateProps {
  answerCount?: number;
  partial?: boolean;
  sessionId: string;
}

export function ProcessingState({
  answerCount,
  partial = false,
  sessionId,
}: ProcessingStateProps) {
  const router = useRouter();
  const { idToken, refreshIdToken, status: authStatus } = useAuthToken();
  const [session, setSession] = useState<InterviewSessionStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [slow, setSlow] = useState(false);
  const [retryVersion, setRetryVersion] = useState(0);

  useEffect(() => {
    const timer = window.setTimeout(() => setSlow(true), SLOW_THRESHOLD_MS);
    return () => window.clearTimeout(timer);
  }, [retryVersion, sessionId]);

  const loadStatus = useCallback(
    async (token: string): Promise<InterviewSessionStatus> => {
      try {
        return await fetchInterviewSessionStatus({ idToken: token, sessionId });
      } catch (loadError) {
        if (
          loadError instanceof InterviewStatusError &&
          loadError.status === 401
        ) {
          const refreshed = await refreshIdToken();
          if (refreshed) {
            return fetchInterviewSessionStatus({
              idToken: refreshed,
              sessionId,
            });
          }
        }
        throw loadError;
      }
    },
    [refreshIdToken, sessionId],
  );

  useEffect(() => {
    if (authStatus !== "authenticated" || !idToken || sessionId === "pending") {
      return;
    }
    let cancelled = false;
    let pollTimer: number | undefined;

    const poll = async (): Promise<void> => {
      try {
        const next = await loadStatus(idToken);
        if (cancelled) return;
        setSession(next);
        setError(null);
        if (next.report_ready && next.report_path) {
          return;
        }
        if (next.report_status !== "failed") {
          pollTimer = window.setTimeout(() => void poll(), POLL_INTERVAL_MS);
        }
      } catch (loadError) {
        if (cancelled) return;
        setError(
          loadError instanceof Error
            ? loadError.message
            : "We could not check this interview yet.",
        );
      }
    };

    void poll();
    return () => {
      cancelled = true;
      if (pollTimer !== undefined) window.clearTimeout(pollTimer);
    };
  }, [authStatus, idToken, loadStatus, retryVersion, sessionId]);

  const view = processingViewFor(session, slow);
  const savedAnswerCount = session?.answer_count ?? answerCount ?? 0;
  const isPartial = session?.partial ?? partial;
  const partialNote = isPartial
    ? " The connection ended early, but your completed answers are safe."
    : "";
  const answerLabel = `${savedAnswerCount || "Your"} answer${savedAnswerCount === 1 ? "" : "s"}`;
  const answerVerb = savedAnswerCount === 1 ? "is" : "are";
  const steps = [
    { label: "TRANSCRIPTION", complete: view.transcriptSealed },
    {
      label: "ASSESSMENT",
      complete: view.answersReviewed && view.caseChecked,
    },
    { label: "REPORT", complete: view.decisionPrepared },
  ];
  const completedStepCount = steps.filter((step) => step.complete).length;
  const readyStepVisible =
    view.phase === "ready" && completedStepCount === steps.length;

  useEffect(() => {
    if (!readyStepVisible || !session?.report_path) return;
    const reportPath = session.report_path;
    const readyTimer = window.setTimeout(() => {
      router.replace(reportPath);
    }, READY_REDIRECT_DELAY_MS);
    return () => window.clearTimeout(readyTimer);
  }, [readyStepVisible, router, session?.report_path]);

  const description =
    readyStepVisible
      ? "Your decision is ready. Opening the simulation report."
      : view.phase === "ready"
        ? "The review is complete. Preparing your decision."
        : view.phase === "delayed"
          ? "This is taking longer than usual — we'll notify you. You can leave safely while the review continues."
          : view.phase === "failed"
            ? "Your interview is safe, but the report could not be completed yet. Try checking again."
            : view.phase === "preparing_decision"
              ? "Your answers and case file are checked. The simulated decision is being prepared."
              : view.phase === "checking_case"
                ? `${answerLabel} ${answerVerb} being checked against your case file.${partialNote}`
                : view.phase === "reviewing"
                  ? `${answerLabel} ${answerVerb} being reviewed for transcript-backed findings.${partialNote}`
                  : view.phase === "queued"
                    ? `Your transcript is sealed and waiting for review.${partialNote}`
                    : `Your transcript is being sealed.${partialNote}`;

  const retry = async () => {
    setError(null);
    setSlow(false);
    if (session?.report_status === "delayed" || session?.report_status === "failed") {
      if (!idToken) return;
      try {
        const result = await retryInterviewReport({ idToken, sessionId });
        if (result.status === "ready") {
          setSession((current) =>
            current
              ? {
                  ...current,
                  processing_stage: "ready",
                  report_path: result.path,
                  report_ready: true,
                  report_status: "ready",
                }
              : current,
          );
          return;
        }
      } catch (retryError) {
        setError(
          retryError instanceof Error
            ? retryError.message
            : "We could not retry this report yet.",
        );
        return;
      }
    }
    setRetryVersion((current) => current + 1);
  };

  const progressPercent = Math.round((completedStepCount / steps.length) * 100);

  return (
    <main className="window-world grid min-h-[100dvh] place-items-center px-4 py-16 sm:px-6 sm:py-24">
      <section
        aria-labelledby="processing-title"
        className="w-full max-w-[760px]"
      >
        <p aria-atomic="true" aria-live="polite" className="sr-only">
          {description}
        </p>
        <p className="font-mono text-[0.75rem]/[1.2] uppercase tracking-[0.06em] text-[#8B887E]">
          Consular window · file in review
        </p>
        <h1
          className="mt-5 max-w-[15ch] font-display text-[2.25rem]/[1.02] tracking-[-0.02em] sm:text-[3rem]"
          id="processing-title"
        >
          The officer is completing your file.
        </h1>
        <p className="mt-5 max-w-[58ch] text-[1rem]/[1.6] text-[#8B887E]">
          {description}
        </p>

        <div
          aria-label="Report pipeline progress"
          aria-valuemax={100}
          aria-valuemin={0}
          aria-valuenow={progressPercent}
          className="relative mt-12 h-px overflow-hidden bg-[#30333A]"
          role="progressbar"
        >
          <span
            className="absolute inset-0 origin-left bg-[#E9E6DE] transition-transform duration-150 ease-[cubic-bezier(0.2,0,0,1)] motion-reduce:transition-none"
            style={{ transform: `scaleX(${progressPercent / 100})` }}
          />
        </div>

        <ol aria-live="polite" className="mt-4 grid grid-cols-3 gap-3">
          {steps.map((step, index) => (
            <li className="min-w-0" key={step.label}>
              <span className="block font-mono text-[0.75rem]/[1.35] tabular-nums text-[#8B887E]">
                {String(index + 1).padStart(2, "0")}
              </span>
              <span
                className={`mt-1 block font-mono text-[0.75rem]/[1.35] tracking-[0.06em] ${
                  step.complete ? "text-[#E9E6DE]" : "text-[#8B887E]"
                }`}
              >
                {step.label}
              </span>
            </li>
          ))}
        </ol>

        {error ? (
          <div
            aria-live="assertive"
            className="mt-8 flex items-start gap-2 rounded-[6px] border border-[#E06055]/45 px-3 py-3 text-[0.875rem]/[1.45] text-[#E06055]"
            role="alert"
          >
            <CircleAlert
              aria-hidden="true"
              className="mt-px shrink-0"
              size={16}
              strokeWidth={1.5}
            />
            <div>
              <p>{error}</p>
              <button
                className="mt-2 font-medium underline underline-offset-4"
                onClick={() => void retry()}
                type="button"
              >
                Check again
              </button>
            </div>
          </div>
        ) : null}

        {view.phase === "failed" || view.phase === "delayed" ? (
          <div className="mt-6 flex flex-wrap gap-3">
            <button
              className="inline-flex h-11 items-center justify-center rounded-[6px] bg-[#E9E6DE] px-4 text-[0.875rem] font-medium text-[#0C0E13] transition-[background-color,transform] duration-150 ease-[cubic-bezier(0.2,0,0,1)] hover:bg-white active:scale-[0.98] sm:h-10"
              onClick={() => void retry()}
              type="button"
            >
              Check again
            </button>
            <Link
              className="inline-flex h-11 items-center justify-center rounded-[6px] border border-[#E9E6DE]/25 px-4 text-[0.875rem] font-medium text-[#E9E6DE] transition-[background-color,transform] duration-150 ease-[cubic-bezier(0.2,0,0,1)] hover:bg-[#141821] active:scale-[0.98] sm:h-10"
              href={`/app?pending_report=${encodeURIComponent(sessionId)}`}
            >
              Return home
            </Link>
          </div>
        ) : null}

        <p className="mt-10 font-mono text-[0.75rem]/[1.35] text-[#8B887E] tabular-nums">
          SESSION {sessionId}
        </p>
      </section>
    </main>
  );
}
