"use client";

import { Check, Clock3, CircleAlert } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { useAuthToken } from "@/components/auth/auth-provider";
import {
  fetchInterviewSessionStatus,
  InterviewStatusError,
  retryInterviewReport,
  type InterviewSessionStatus,
} from "@/lib/interview-status";

const POLL_INTERVAL_MS = 5_000;

export function PendingReportNotice({ sessionId }: { sessionId: string }) {
  const { idToken, refreshIdToken, status: authStatus } = useAuthToken();
  const [session, setSession] = useState<InterviewSessionStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retryVersion, setRetryVersion] = useState(0);

  const load = useCallback(
    async (token: string): Promise<InterviewSessionStatus> => {
      try {
        return await fetchInterviewSessionStatus({ idToken: token, sessionId });
      } catch (loadError) {
        if (loadError instanceof InterviewStatusError && loadError.status === 401) {
          const refreshed = await refreshIdToken();
          if (refreshed) {
            return fetchInterviewSessionStatus({ idToken: refreshed, sessionId });
          }
        }
        throw loadError;
      }
    },
    [refreshIdToken, sessionId],
  );

  useEffect(() => {
    if (authStatus !== "authenticated" || !idToken) return;
    let cancelled = false;
    let timer: number | undefined;

    const poll = async (): Promise<void> => {
      try {
        const next = await load(idToken);
        if (cancelled) return;
        setSession(next);
        setError(null);
        if (
          !next.report_ready &&
          next.report_status !== "failed" &&
          next.report_status !== "delayed"
        ) {
          timer = window.setTimeout(() => void poll(), POLL_INTERVAL_MS);
        }
      } catch (loadError) {
        if (cancelled) return;
        setError(
          loadError instanceof Error
            ? loadError.message
            : "We could not check this report yet.",
        );
      }
    };

    void poll();
    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [authStatus, idToken, load, retryVersion]);

  const ready = session?.report_ready && session.report_path;
  const failed = session?.report_status === "failed";
  const delayed = session?.report_status === "delayed";
  const Icon = ready ? Check : failed || error ? CircleAlert : Clock3;

  return (
    <section
      aria-labelledby="pending-report-title"
      aria-live="polite"
      className={`mb-8 rounded-xl border p-4 sm:p-5 ${
        ready
          ? "border-good/30 bg-good-soft"
          : failed || error
            ? "border-bad/30 bg-bad-soft"
            : "border-line-strong bg-surface"
      }`}
    >
      <div className="flex items-start gap-3">
        <Icon
          aria-hidden="true"
          className={`mt-0.5 shrink-0 ${ready ? "text-good" : failed || error ? "text-bad" : "text-accent"}`}
          size={18}
          strokeWidth={1.5}
        />
        <div className="min-w-0 flex-1">
          <p className="micro-label">Latest simulation</p>
          <h2 className="mt-1 text-[17px]/[23px] font-semibold" id="pending-report-title">
            {ready
              ? "Report ready"
              : failed
                ? "Report needs another review"
                : delayed
                  ? "Report still processing"
                  : "Report processing"}
          </h2>
          <p className="mt-1 text-[13px]/[19px] text-ink-2">
            {ready
              ? "Your transcript-linked simulation report is ready to open."
              : error
                ? error
                : failed || delayed
                  ? "Your interview is safe. Check again to retry the report status."
                  : "You can continue using your workspace. This notice updates when the report is ready."}
          </p>
          {ready ? (
            <Link
              className="mt-3 inline-flex min-h-11 items-center rounded-lg bg-accent px-4 text-[14px] font-medium text-accent-ink transition-[background-color,transform] duration-150 ease-out hover:bg-[#15342D] active:scale-[0.98] sm:min-h-10"
              href={session.report_path ?? `/reports/${encodeURIComponent(sessionId)}`}
            >
              Open report
            </Link>
          ) : failed || delayed || error ? (
            <button
              className="mt-3 inline-flex min-h-11 items-center rounded-lg border border-line-strong bg-surface px-4 text-[14px] font-medium text-ink transition-[background-color,transform] duration-150 ease-out hover:bg-surface-sunk active:scale-[0.98] sm:min-h-10"
              onClick={() => {
                setError(null);
                if (session?.report_status === "delayed" || session?.report_status === "failed") {
                  if (!idToken) return;
                  void retryInterviewReport({ idToken, sessionId })
                    .then(() => setRetryVersion((current) => current + 1))
                    .catch((retryError: unknown) => {
                      setError(
                        retryError instanceof Error
                          ? retryError.message
                          : "We could not retry this report yet.",
                      );
                    });
                  return;
                }
                setRetryVersion((current) => current + 1);
              }}
              type="button"
            >
              Check again
            </button>
          ) : null}
        </div>
      </div>
    </section>
  );
}
