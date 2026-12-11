"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { ArrowRight, FilePenLine, RotateCcw } from "lucide-react";

import { PendingReportNotice } from "@/components/app/pending-report-notice";
import { useAuth } from "@/components/auth/auth-provider";
import { ButtonLink } from "@/components/button-link";
import { RuledList, RuledListData, RuledListItem } from "@/components/design/ruled-list";
import { Stamp } from "@/components/design/stamp";
import {
  getConfiguredCaseApi,
  subscribeToCaseApi,
  type CaseApi,
  type CaseReviewResponse,
} from "@/lib/case-api";

import { appJourneyForCase } from "./pre-interview-state";

type LoadState = "loading" | "ready" | "error";
type CaseLoad = Readonly<{
  ownerUid: string | null;
  review: CaseReviewResponse | null;
  state: LoadState;
}>;

export function AppJourney({ pendingReportId }: { pendingReportId?: string }) {
  const { user } = useAuth();
  const [api, setApi] = useState<CaseApi | null>(() => getConfiguredCaseApi());
  const [caseLoad, setCaseLoad] = useState<CaseLoad>({
    ownerUid: null,
    review: null,
    state: "loading",
  });
  const [refreshKey, setRefreshKey] = useState(0);
  const userUid = user?.uid ?? null;

  useEffect(() => subscribeToCaseApi(setApi), []);

  useEffect(() => {
    if (!api || !userUid) return;
    let cancelled = false;
    setCaseLoad({ ownerUid: userUid, review: null, state: "loading" });
    void api
      .getCurrentReview()
      .then((response) => {
        if (cancelled) return;
        setCaseLoad({ ownerUid: userUid, review: response, state: "ready" });
      })
      .catch(() => {
        if (!cancelled) {
          setCaseLoad({ ownerUid: userUid, review: null, state: "error" });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [api, refreshKey, userUid]);

  const activeCaseLoad =
    caseLoad.ownerUid === userUid
      ? caseLoad
      : { ownerUid: userUid, review: null, state: "loading" as const };
  const { review, state: loadState } = activeCaseLoad;
  const journey = useMemo(
    () => appJourneyForCase(review?.case_file ?? null),
    [review],
  );
  const retry = useCallback(() => setRefreshKey((current) => current + 1), []);
  const applicantName = user?.displayName?.trim() || "Your case file";
  const completeness = review?.case_file.completeness ?? 0;

  return (
    <div className="bg-paper">
      <main
        className="page-enter mx-auto w-full max-w-[1120px] px-4 py-12 sm:px-6 sm:py-16"
        id="main-content"
      >
        {pendingReportId ? <PendingReportNotice sessionId={pendingReportId} /> : null}
        <article
          aria-labelledby="workspace-title"
          className="border border-line bg-surface px-5 py-7 shadow-[var(--shadow-paper)] sm:px-8 sm:py-9"
        >
          <header className="flex flex-wrap items-start justify-between gap-6 border-b border-line pb-7">
            <div>
              <p className="micro-label">F1 applicant case file</p>
              <h1
                className="mt-3 max-w-[16ch] font-display text-[2.25rem]/[1] tracking-[-0.02em] sm:text-[3rem]"
                id="workspace-title"
              >
                {applicantName}
              </h1>
              <p className="mt-4 max-w-[58ch] text-[1rem]/[1.6] text-ink-2">
                Build the record the officer will probe, then rehearse it under the pressure you
                choose.
              </p>
            </div>
            {loadState === "ready" ? (
              <div className="flex flex-col items-end gap-3">
                <Stamp tone={journey.caseStatus === "ready" ? "approved" : "pending"}>
                  {journey.caseStatus === "ready" ? "Ready" : "In progress"}
                </Stamp>
                <span className="font-mono text-[0.75rem]/[1.35] text-ink-2 tabular-nums">
                  {completeness}% complete
                </span>
              </div>
            ) : null}
          </header>

          <section className="pt-7" aria-labelledby="case-journey-title">
            {loadState === "error" ? (
              <div>
                <p className="micro-label mb-2">Case status unavailable</p>
                <h2 className="font-display text-[1.75rem]/[1.05]" id="case-journey-title">
                  We could not check your saved place.
                </h2>
                <p className="mt-2 max-w-[52ch] text-[13px]/[19px] text-ink-2">
                  Your case file has not been changed. Retry when the connection is stable.
                </p>
                <button
                  className="mt-6 inline-flex min-h-11 items-center gap-2 rounded-lg border border-line-strong bg-surface px-4 text-[14px]/[20px] font-medium text-ink transition-[background-color,transform] duration-150 ease-out hover:bg-surface-sunk active:scale-[0.98] sm:min-h-10"
                  onClick={retry}
                  type="button"
                >
                  <RotateCcw aria-hidden="true" size={15} strokeWidth={1.5} />
                  Check again
                </button>
              </div>
            ) : (
              <>
                <p className="micro-label mb-2">
                  {loadState === "loading" ? "Finding your saved place" : journey.eyebrow}
                </p>
                <h2 className="font-display text-[1.75rem]/[1.05]" id="case-journey-title">
                  {loadState === "loading" ? "Checking your case file" : journey.title}
                </h2>
                <p className="mt-3 max-w-[58ch] text-[0.875rem]/[1.6] text-ink-2">
                  {loadState === "loading"
                    ? "This takes a moment. Your next step will appear here."
                    : journey.description}
                </p>

                <p className="micro-label mb-2 mt-8">Next actions</p>
                <RuledList>
                  <RuledListItem className="flex flex-wrap items-center justify-between gap-4">
                    <div>
                      <p className="font-medium text-ink">{journey.ctaLabel}</p>
                      <p className="mt-1 text-[0.875rem]/[1.5] text-ink-2">
                        Continue from the exact saved state above.
                      </p>
                    </div>
                    {loadState === "ready" ? (
                      <ButtonLink
                        href={journey.href}
                        icon={<ArrowRight aria-hidden="true" size={16} strokeWidth={1.5} />}
                      >
                        {journey.ctaLabel}
                      </ButtonLink>
                    ) : (
                      <RuledListData>Checking…</RuledListData>
                    )}
                  </RuledListItem>
                  {journey.caseStatus === "ready" ? (
                    <RuledListItem className="flex flex-wrap items-center justify-between gap-4">
                      <div>
                        <p className="font-medium text-ink">Update case file</p>
                        <p className="mt-1 text-[0.875rem]/[1.5] text-ink-2">
                          Add documents, correct details, or re-run extraction before another
                          interview.
                        </p>
                      </div>
                      <ButtonLink
                        href="/app/intake"
                        icon={<FilePenLine aria-hidden="true" size={16} strokeWidth={1.5} />}
                        variant="secondary"
                      >
                        Open file
                      </ButtonLink>
                    </RuledListItem>
                  ) : null}
                </RuledList>
              </>
            )}
          </section>
        </article>
      </main>
    </div>
  );
}
