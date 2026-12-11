"use client";

import Link from "next/link";
import { useCallback, useEffect, useId, useState } from "react";

import { useAuthToken } from "@/components/auth/auth-provider";
import { RuledList, RuledListItem } from "@/components/design/ruled-list";
import { Stamp } from "@/components/design/stamp";
import {
  fetchInterviewHistory,
  InterviewHistoryError,
  type InterviewHistoryItem,
  type InterviewHistoryPage,
  type InterviewHistoryVerdict,
} from "@/lib/history-api";

const FULL_PAGE_SIZE = 20;
const PREVIEW_PAGE_SIZE = 3;

type HistoryLoadState = "loading" | "ready" | "error";

type HistoryState = Readonly<{
  items: InterviewHistoryItem[];
  nextCursor: string | null;
  state: HistoryLoadState;
}>;

export function HistoryPageContent() {
  const history = useInterviewHistory(FULL_PAGE_SIZE);

  return (
    <main
      className="page-enter mx-auto w-full max-w-[1120px] px-4 py-12 sm:px-6 sm:py-16"
      id="main-content"
    >
      <header className="max-w-[680px]">
        <p className="micro-label mb-4">Your simulations</p>
        <h1 className="font-display text-[2.25rem]/[1.02] tracking-[-0.02em] sm:text-[3rem]">
          Interview history
        </h1>
        <p className="mt-4 max-w-[58ch] text-ink-2">
          Reopen each simulation report or return to its transcript-linked audio moments.
        </p>
      </header>

      <div className="mt-10">
        <HistoryFeed history={history} showEarlier />
      </div>
    </main>
  );
}

export function DashboardHistoryPreview() {
  const history = useInterviewHistory(PREVIEW_PAGE_SIZE);
  const headingId = useId();

  return (
    <section
      aria-labelledby={headingId}
      className="mx-auto w-full max-w-[1120px] border-t border-line px-4 pb-16 pt-10 sm:px-6 sm:pb-24"
    >
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="micro-label mb-2">Recent sessions</p>
          <h2 className="font-display text-[1.75rem]/[1.05] tracking-[-0.02em]" id={headingId}>
            Continue from an earlier interview
          </h2>
        </div>
        <Link
          className="text-[14px]/[20px] font-medium text-accent underline-offset-4 hover:underline"
          href="/app/history"
        >
          View interview history
        </Link>
      </div>

      <div className="mt-6">
        <HistoryFeed history={history} />
      </div>
    </section>
  );
}

type InterviewHistoryController = ReturnType<typeof useInterviewHistory>;

function HistoryFeed({
  history,
  showEarlier = false,
}: {
  history: InterviewHistoryController;
  showEarlier?: boolean;
}) {
  if (history.state === "loading") {
    return (
      <p aria-live="polite" className="border-y border-line py-6 text-ink-2" role="status">
        Loading interview history…
      </p>
    );
  }

  if (history.state === "error") {
    return (
      <div className="border-y border-line py-6">
        <p className="font-medium text-ink">Interview history is unavailable.</p>
        <p className="mt-1 max-w-[54ch] text-[13px]/[19px] text-ink-2">
          Your sessions are still saved. Check the connection and try again.
        </p>
        <button
          className="mt-4 inline-flex min-h-11 items-center rounded-lg border border-line-strong bg-surface px-4 text-[14px]/[20px] font-medium text-ink transition-[background-color,transform] duration-150 ease-out hover:bg-surface-sunk active:scale-[0.98] sm:min-h-10"
          onClick={history.retry}
          type="button"
        >
          Load history again
        </button>
      </div>
    );
  }

  if (history.items.length === 0) {
    return (
      <div className="border-y border-line py-8">
        <p className="font-medium text-ink">No completed interviews yet.</p>
        <p className="mt-1 text-[13px]/[19px] text-ink-2">
          Your reports and replay links will appear here after your first interview.
        </p>
        <Link
          className="mt-4 inline-flex min-h-11 items-center rounded-lg bg-accent px-4 text-[14px]/[20px] font-medium text-accent-ink transition-[background-color,transform] duration-150 ease-out hover:bg-[#15342D] active:scale-[0.98] sm:min-h-10"
          href="/app/pre-interview"
        >
          Start interview
        </Link>
      </div>
    );
  }

  return (
    <>
      <HistoryRows items={history.items} />
      {showEarlier && history.nextCursor ? (
        <div className="border-b border-line py-5">
          <button
            aria-busy={history.loadingMore}
            className="inline-flex min-h-11 items-center rounded-lg border border-line-strong bg-surface px-4 text-[14px]/[20px] font-medium text-ink transition-[background-color,transform] duration-150 ease-out hover:bg-surface-sunk active:scale-[0.98] disabled:cursor-wait disabled:opacity-60 sm:min-h-10"
            disabled={history.loadingMore}
            onClick={history.loadEarlier}
            type="button"
          >
            {history.loadingMore ? "Loading earlier interviews…" : "Load earlier interviews"}
          </button>
        </div>
      ) : null}
      {history.moreError ? (
        <p aria-live="polite" className="mt-3 text-[13px]/[19px] text-bad" role="status">
          Earlier interviews could not be loaded. Try again.
        </p>
      ) : null}
    </>
  );
}

function HistoryRows({ items }: { items: InterviewHistoryItem[] }) {
  return (
    <div>
      <div
        aria-hidden="true"
        className="hidden grid-cols-[minmax(158px,1.2fr)_minmax(116px,1fr)_82px_72px_118px_minmax(176px,auto)] gap-4 px-1 pb-3 sm:grid"
      >
        {['Date', 'Persona', 'Duration', 'Score', 'Verdict', 'Actions'].map((label) => (
          <span className="micro-label" key={label}>
            {label}
          </span>
        ))}
      </div>
      <RuledList>
        {items.map((item) => (
          <RuledListItem
            className="[content-visibility:auto] [contain-intrinsic-size:auto_112px] px-1"
            key={item.session_id}
          >
            <dl className="grid grid-cols-2 gap-x-4 gap-y-4 sm:grid-cols-[minmax(158px,1.2fr)_minmax(116px,1fr)_82px_72px_118px_minmax(176px,auto)] sm:items-center sm:gap-4">
              <HistoryDatum label="Date">
                <time className="font-mono text-[12px]/[18px] tabular" dateTime={item.started_at}>
                  {formatHistoryDate(item.started_at)}
                </time>
              </HistoryDatum>
              <HistoryDatum label="Persona">
                <span className="text-[14px]/[20px] font-medium">{item.persona}</span>
              </HistoryDatum>
              <HistoryDatum label="Duration">
                <span
                  aria-label={durationAccessibleLabel(item.duration_ms)}
                  className="font-mono text-[12px]/[18px] tabular"
                >
                  {formatDuration(item.duration_ms)}
                </span>
              </HistoryDatum>
              <HistoryDatum label="Score">
                <span
                  aria-label={
                    item.score === null
                      ? "Score pending"
                      : `Score ${item.score} out of 100`
                  }
                  className="font-mono text-[12px]/[18px] tabular"
                >
                  {item.score ?? "—"}
                </span>
              </HistoryDatum>
              <HistoryDatum label="Verdict">
                <VerdictStamp verdict={item.verdict} />
              </HistoryDatum>
              <HistoryDatum label="Actions">
                <HistoryActions item={item} />
              </HistoryDatum>
            </dl>
          </RuledListItem>
        ))}
      </RuledList>
    </div>
  );
}

function HistoryDatum({ children, label }: { children: React.ReactNode; label: string }) {
  return (
    <div className="min-w-0">
      <dt className="micro-label mb-1 sm:sr-only">{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

function HistoryActions({ item }: { item: InterviewHistoryItem }) {
  if (!item.report_path || !item.replay_path) {
    return (
      <span className="text-[12px]/[18px] text-ink-2">
        {reportStatusLabel(item.report_status)}
      </span>
    );
  }
  const date = formatHistoryDate(item.started_at);
  return (
    <div className="flex flex-wrap gap-x-4 gap-y-2">
      <Link
        aria-label={`Open report from ${date}`}
        className="text-[13px]/[19px] font-medium text-accent underline-offset-4 hover:underline"
        href={item.report_path}
      >
        Open report
      </Link>
      <Link
        aria-label={`Replay interview from ${date}`}
        className="text-[13px]/[19px] font-medium text-accent underline-offset-4 hover:underline"
        href={item.replay_path}
      >
        Replay interview
      </Link>
    </div>
  );
}

function VerdictStamp({ verdict }: { verdict: InterviewHistoryVerdict | null }) {
  const label =
    verdict === "approved"
      ? "Approved"
      : verdict === "refused_214b"
        ? "Refused"
        : "Pending";
  const tone: "approved" | "pending" | "refused" =
    verdict === "approved"
      ? "approved"
      : verdict === "refused_214b"
        ? "refused"
        : "pending";
  return (
    <span aria-label={`Verdict: ${label}`}>
      <Stamp tone={tone}>{label}</Stamp>
    </span>
  );
}

function useInterviewHistory(pageSize: number) {
  const { idToken, refreshIdToken, status: authStatus } = useAuthToken();
  const [history, setHistory] = useState<HistoryState>({
    items: [],
    nextCursor: null,
    state: "loading",
  });
  const [loadingMore, setLoadingMore] = useState(false);
  const [moreError, setMoreError] = useState(false);
  const [retryVersion, setRetryVersion] = useState(0);

  const loadPage = useCallback(
    async (cursor: string | null, signal?: AbortSignal): Promise<InterviewHistoryPage> => {
      if (!idToken) {
        throw new InterviewHistoryError({
          code: "auth_required",
          message: "Sign in to load interview history.",
          status: 401,
        });
      }
      try {
        return await fetchInterviewHistory({
          cursor,
          idToken,
          limit: pageSize,
          signal,
        });
      } catch (error) {
        if (error instanceof InterviewHistoryError && error.status === 401) {
          const refreshed = await refreshIdToken();
          if (refreshed) {
            return fetchInterviewHistory({
              cursor,
              idToken: refreshed,
              limit: pageSize,
              signal,
            });
          }
        }
        throw error;
      }
    },
    [idToken, pageSize, refreshIdToken],
  );

  useEffect(() => {
    if (authStatus !== "authenticated" || !idToken) return;
    const controller = new AbortController();
    setHistory({ items: [], nextCursor: null, state: "loading" });
    setMoreError(false);
    void loadPage(null, controller.signal)
      .then((page) => {
        if (controller.signal.aborted) return;
        setHistory({
          items: page.items,
          nextCursor: page.next_cursor,
          state: "ready",
        });
      })
      .catch(() => {
        if (controller.signal.aborted) return;
        setHistory({ items: [], nextCursor: null, state: "error" });
      });
    return () => controller.abort();
  }, [authStatus, idToken, loadPage, retryVersion]);

  const loadEarlier = useCallback(() => {
    if (!history.nextCursor || loadingMore) return;
    setLoadingMore(true);
    setMoreError(false);
    void loadPage(history.nextCursor)
      .then((page) => {
        setHistory((current) => ({
          items: mergeHistoryItems(current.items, page.items),
          nextCursor: page.next_cursor,
          state: "ready",
        }));
      })
      .catch(() => setMoreError(true))
      .finally(() => setLoadingMore(false));
  }, [history.nextCursor, loadPage, loadingMore]);

  const retry = useCallback(() => {
    setRetryVersion((current) => current + 1);
  }, []);

  return {
    items: history.items,
    loadEarlier,
    loadingMore,
    moreError,
    nextCursor: history.nextCursor,
    retry,
    state: history.state,
  };
}

function mergeHistoryItems(
  current: InterviewHistoryItem[],
  incoming: InterviewHistoryItem[],
): InterviewHistoryItem[] {
  const bySession = new Map(current.map((item) => [item.session_id, item]));
  for (const item of incoming) bySession.set(item.session_id, item);
  return [...bySession.values()];
}

function formatHistoryDate(value: string): string {
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}

function formatDuration(durationMs: number): string {
  const totalSeconds = Math.max(0, Math.round(durationMs / 1_000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
}

function durationAccessibleLabel(durationMs: number): string {
  const totalSeconds = Math.max(0, Math.round(durationMs / 1_000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes} minute${minutes === 1 ? "" : "s"}, ${seconds} second${seconds === 1 ? "" : "s"}`;
}

function reportStatusLabel(status: string | null): string {
  if (status === "failed") return "Report unavailable";
  if (status === "ready") return "Report unavailable";
  return "Report processing";
}
