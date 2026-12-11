"use client";

import Link from "next/link";
import {
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  RefreshCw,
  Search,
  ShieldCheck,
} from "lucide-react";
import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
} from "react";

import { useAuthToken } from "@/components/auth/auth-provider";
import { Brand } from "@/components/brand";
import { StatusChip } from "@/components/status-chip";
import {
  CorpusAdminApiError,
  createCorpusAdminApi,
  type CorpusAdminApi,
  type CorpusConfidenceTier,
  type CorpusHeuristic,
  type CorpusOutcome,
  type CorpusPagedResponse,
  type CorpusPost,
  type CorpusQuestion,
  type CorpusSummary,
  type CorpusTip,
} from "@/lib/corpus-admin-api";

type TableKey = "heuristics" | "questions" | "posts" | "tips" | "outcomes";
type CorpusRow =
  | CorpusHeuristic
  | CorpusQuestion
  | CorpusPost
  | CorpusTip
  | CorpusOutcome;
type CorpusPage = CorpusPagedResponse<CorpusRow>;
type LoadState = "idle" | "loading" | "ready" | "error";

type Filters = Readonly<{
  dateFrom: string;
  dateTo: string;
  direction: string;
  outcome: string;
  postType: string;
  search: string;
  security: string;
  status: string;
  subreddit: string;
  tier: string;
  topic: string;
}>;

const EMPTY_FILTERS: Filters = {
  dateFrom: "",
  dateTo: "",
  direction: "",
  outcome: "",
  postType: "",
  search: "",
  security: "",
  status: "",
  subreddit: "",
  tier: "",
  topic: "",
};

const TABLES: readonly Readonly<{
  key: TableKey;
  label: string;
  description: string;
}>[] = [
  {
    key: "heuristics",
    label: "Heuristics",
    description: "Review corroborated claims, receipts, trust tiers, and kill state.",
  },
  {
    key: "questions",
    label: "Questions",
    description: "Inspect canonical archetypes, observed phrasings, and source receipts.",
  },
  {
    key: "posts",
    label: "Posts",
    description: "Audit sanitized source material and extraction status.",
  },
  {
    key: "tips",
    label: "Tips",
    description: "Inspect preparation advice retained for later drill modes.",
  },
  {
    key: "outcomes",
    label: "Outcomes",
    description: "Review interview outcomes and profile-level provenance.",
  },
] as const;

const FIELD_CLASS =
  "h-11 w-full rounded-lg border border-line-strong bg-surface px-3 text-[14px]/[20px] text-ink transition-colors placeholder:text-ink-3 hover:border-ink-3 sm:h-10";
const SECONDARY_BUTTON =
  "inline-flex min-h-11 items-center justify-center gap-2 rounded-lg border border-line-strong bg-surface px-3 text-[13px]/[18px] font-medium text-ink-2 transition-[background-color,color,transform] duration-150 hover:bg-surface-sunk hover:text-ink active:scale-[0.98] sm:min-h-10";
const PRIMARY_BUTTON =
  "inline-flex min-h-11 items-center justify-center gap-2 rounded-lg bg-accent px-4 text-[13px]/[18px] font-medium text-accent-ink transition-[background-color,transform] duration-150 hover:bg-[#14332C] active:scale-[0.98] sm:min-h-10";
const NUMBER_FORMAT = new Intl.NumberFormat("en-US");

export function CorpusCuration() {
  const { idToken, refreshIdToken, status: authStatus } = useAuthToken();
  const api = useMemo(
    () =>
      createCorpusAdminApi({
        getIdToken: async (forceRefresh = false) =>
          forceRefresh ? refreshIdToken() : idToken,
      }),
    [idToken, refreshIdToken],
  );
  const [activeTable, setActiveTable] = useState<TableKey>("heuristics");
  const [draftFilters, setDraftFilters] = useState<Filters>(EMPTY_FILTERS);
  const [filters, setFilters] = useState<Filters>(EMPTY_FILTERS);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(25);
  const [pageData, setPageData] = useState<CorpusPage | null>(null);
  const [tableState, setTableState] = useState<LoadState>("idle");
  const [tableError, setTableError] = useState<string | null>(null);
  const [tableReload, setTableReload] = useState(0);
  const [summary, setSummary] = useState<CorpusSummary | null>(null);
  const [summaryState, setSummaryState] = useState<LoadState>("idle");
  const [summaryError, setSummaryError] = useState<string | null>(null);
  const [summaryReload, setSummaryReload] = useState(0);
  const [pendingAction, setPendingAction] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [killTarget, setKillTarget] = useState<CorpusHeuristic | null>(null);
  const [killReason, setKillReason] = useState("");
  const [killError, setKillError] = useState<string | null>(null);

  useEffect(() => {
    if (authStatus !== "authenticated" || !idToken) return;
    const controller = new AbortController();
    let current = true;
    setSummaryState("loading");
    setSummaryError(null);
    void api
      .getSummary(controller.signal)
      .then((nextSummary) => {
        if (!current) return;
        setSummary(nextSummary);
        setSummaryState("ready");
      })
      .catch((error: unknown) => {
        if (!current) return;
        setSummaryError(errorMessage(error));
        setSummaryState("error");
      });
    return () => {
      current = false;
      controller.abort();
    };
  }, [api, authStatus, idToken, summaryReload]);

  useEffect(() => {
    if (authStatus !== "authenticated" || !idToken) return;
    const controller = new AbortController();
    let current = true;
    setTableState("loading");
    setTableError(null);
    setPageData(null);
    void fetchCorpusPage(
      api,
      activeTable,
      filters,
      page,
      pageSize,
      controller.signal,
    )
      .then((nextPage) => {
        if (!current) return;
        setPageData(nextPage);
        setTableState("ready");
      })
      .catch((error: unknown) => {
        if (!current) return;
        setTableError(errorMessage(error));
        setTableState("error");
      });
    return () => {
      current = false;
      controller.abort();
    };
  }, [activeTable, api, authStatus, filters, idToken, page, pageSize, tableReload]);

  function selectTable(nextTable: TableKey): void {
    setActiveTable(nextTable);
    setDraftFilters(EMPTY_FILTERS);
    setFilters(EMPTY_FILTERS);
    setPage(1);
    setActionError(null);
    setNotice(null);
  }

  function applyFilters(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    setFilters(draftFilters);
    setPage(1);
  }

  function clearFilters(): void {
    setDraftFilters(EMPTY_FILTERS);
    setFilters(EMPTY_FILTERS);
    setPage(1);
  }

  function replaceRow(nextRow: CorpusRow): void {
    setPageData((current) =>
      current
        ? {
            ...current,
            items: current.items.map((item) =>
              item.id === nextRow.id ? nextRow : item,
            ),
          }
        : current,
    );
  }

  async function changeTier(
    heuristic: CorpusHeuristic,
    confidenceTier: CorpusConfidenceTier,
  ): Promise<void> {
    const actionKey = `tier:${heuristic.id}`;
    setPendingAction(actionKey);
    setActionError(null);
    setNotice(null);
    try {
      const updated = await api.setHeuristicTier(heuristic.id, confidenceTier);
      replaceRow(updated);
      setSummaryReload((value) => value + 1);
      setNotice(`Heuristic moved to ${confidenceTier} confidence.`);
    } catch (error) {
      setActionError(errorMessage(error));
    } finally {
      setPendingAction(null);
    }
  }

  async function changeQuestionActive(question: CorpusQuestion): Promise<void> {
    const actionKey = `question:${question.id}`;
    setPendingAction(actionKey);
    setActionError(null);
    setNotice(null);
    try {
      const updated = await api.setQuestionActive(question.id, !question.active);
      replaceRow(updated);
      setSummaryReload((value) => value + 1);
      setNotice(
        updated.active
          ? "Question archetype activated."
          : "Question archetype deactivated across its linked bank versions.",
      );
    } catch (error) {
      setActionError(errorMessage(error));
    } finally {
      setPendingAction(null);
    }
  }

  function requestKillChange(heuristic: CorpusHeuristic): void {
    setKillTarget(heuristic);
    setKillReason("");
    setKillError(null);
    setActionError(null);
    setNotice(null);
  }

  async function confirmKillChange(): Promise<void> {
    if (!killTarget) return;
    const reason = killReason.trim();
    if (reason.length < 3) {
      setKillError("Enter a reason of at least three characters.");
      return;
    }
    const nextKilled = !killTarget.killed;
    const actionKey = `kill:${killTarget.id}`;
    setPendingAction(actionKey);
    setKillError(null);
    try {
      const updated = await api.setHeuristicKilled(
        killTarget.id,
        nextKilled,
        reason,
      );
      replaceRow(updated);
      setSummaryReload((value) => value + 1);
      setNotice(nextKilled ? "Heuristic killed and excluded." : "Heuristic revived.");
      setKillTarget(null);
      setKillReason("");
    } catch (error) {
      setKillError(errorMessage(error));
    } finally {
      setPendingAction(null);
    }
  }

  const tableDefinition =
    TABLES.find((table) => table.key === activeTable) ?? TABLES[0];

  return (
    <div className="min-h-[100dvh] bg-paper">
      <a className="skip-link" href="#main-content">
        Skip to corpus tables
      </a>
      <header className="border-b border-line bg-paper">
        <div className="mx-auto flex min-h-16 w-full max-w-[1280px] flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <Brand />
          <div className="flex items-center gap-3">
            <Link
              className="rounded-lg px-3 py-2 text-[13px]/[18px] font-medium text-ink-2 transition-colors hover:bg-surface-sunk hover:text-ink"
              href="/admin"
            >
              Admin overview
            </Link>
            <StatusChip tone="accent">Corpus curation</StatusChip>
          </div>
        </div>
      </header>

      <main className="page-enter mx-auto w-full max-w-[1280px] px-4 py-8 sm:px-6 sm:py-10" id="main-content">
        <div className="flex flex-col gap-5 border-b border-line pb-7 lg:flex-row lg:items-end lg:justify-between">
          <div>
            <p className="micro-label mb-3">Internal grounding</p>
            <h1 className="text-[32px]/[36px] font-semibold tracking-[-0.025em] sm:text-[38px]/[42px]">
              Corpus curation
            </h1>
            <p className="mt-3 max-w-[70ch] text-[14px]/[22px] text-ink-2">
              Inspect provenance, curate trust, and exclude unsafe signals before they can influence interview behavior.
            </p>
          </div>
          <div className="rounded-lg border border-line bg-surface-sunk px-4 py-3 text-[12px]/[18px] text-ink-2">
            <strong className="font-semibold text-ink">Trust rule:</strong> low-tier evidence is stored for review but remains inert. Killed evidence is always excluded.
          </div>
        </div>

        <SummaryPanel
          error={summaryError}
          onRetry={() => setSummaryReload((value) => value + 1)}
          state={summaryState}
          summary={summary}
        />

        <nav aria-label="Corpus tables" className="mt-9 overflow-x-auto border-b border-line">
          <ul className="flex min-w-max gap-1">
            {TABLES.map((table) => (
              <li key={table.key}>
                <button
                  aria-current={activeTable === table.key ? "page" : undefined}
                  className={`min-h-11 rounded-t-lg border-b-2 px-4 text-[13px]/[18px] font-medium transition-colors ${
                    activeTable === table.key
                      ? "border-accent bg-accent-soft text-accent"
                      : "border-transparent text-ink-2 hover:bg-surface-sunk hover:text-ink"
                  }`}
                  onClick={() => selectTable(table.key)}
                  type="button"
                >
                  {table.label}
                  {summary ? (
                    <span className="ml-2 font-mono text-[11px] tabular">
                      {formatNumber(tableCount(summary, table.key))}
                    </span>
                  ) : null}
                </button>
              </li>
            ))}
          </ul>
        </nav>

        <section aria-labelledby="corpus-table-title" className="pt-6">
          <div className="flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
            <div>
              <h2 className="text-[24px]/[29px] font-semibold" id="corpus-table-title">
                {tableDefinition.label}
              </h2>
              <p className="mt-1 text-[13px]/[20px] text-ink-2">
                {tableDefinition.description}
              </p>
            </div>
            <button
              className={SECONDARY_BUTTON}
              onClick={() => setTableReload((value) => value + 1)}
              type="button"
            >
              <RefreshCw aria-hidden="true" size={15} strokeWidth={1.5} />
              Refresh table
            </button>
          </div>

          <FilterBar
            filters={draftFilters}
            onApply={applyFilters}
            onChange={(patch) =>
              setDraftFilters((current) => ({ ...current, ...patch }))
            }
            onClear={clearFilters}
            table={activeTable}
          />

          {actionError ? (
            <div aria-live="assertive" className="mt-4 rounded-lg border border-bad/30 bg-bad-soft px-4 py-3 text-[13px]/[20px] text-bad" role="alert">
              {actionError}
            </div>
          ) : null}
          {notice ? (
            <div aria-live="polite" className="mt-4 rounded-lg border border-good/30 bg-good-soft px-4 py-3 text-[13px]/[20px] text-good" role="status">
              {notice}
            </div>
          ) : null}

          <div aria-busy={tableState === "loading"} className="mt-4">
            {tableState === "loading" ? <LoadingState label={`Loading ${tableDefinition.label.toLowerCase()}`} /> : null}
            {tableState === "error" ? (
              <ErrorState
                message={tableError ?? "The corpus table could not be loaded."}
                onRetry={() => setTableReload((value) => value + 1)}
              />
            ) : null}
            {tableState === "ready" && pageData ? (
              pageData.items.length > 0 ? (
                <>
                  <CorpusTable
                    busyAction={pendingAction}
                    data={pageData}
                    onQuestionActiveChange={(question) => void changeQuestionActive(question)}
                    onRequestKill={requestKillChange}
                    onTierChange={(heuristic, tier) => void changeTier(heuristic, tier)}
                    table={activeTable}
                  />
                  <Pagination
                    onPageChange={setPage}
                    onPageSizeChange={(nextSize) => {
                      setPageSize(nextSize);
                      setPage(1);
                    }}
                    page={pageData.page}
                    pageSize={pageData.page_size}
                    total={pageData.total}
                  />
                </>
              ) : (
                <div className="surface-card px-5 py-10 text-center">
                  <p className="font-medium">No matching records</p>
                  <p className="mt-2 text-[13px]/[20px] text-ink-2">Clear or broaden the current filters.</p>
                </div>
              )
            ) : null}
          </div>
        </section>
      </main>

      <KillDialog
        error={killError}
        heuristic={killTarget}
        onCancel={() => {
          if (!pendingAction) setKillTarget(null);
        }}
        onConfirm={() => void confirmKillChange()}
        onReasonChange={setKillReason}
        pending={Boolean(killTarget && pendingAction === `kill:${killTarget.id}`)}
        reason={killReason}
      />
    </div>
  );
}

async function fetchCorpusPage(
  api: CorpusAdminApi,
  table: TableKey,
  filters: Filters,
  page: number,
  pageSize: number,
  signal: AbortSignal,
): Promise<CorpusPage> {
  if (table === "heuristics") {
    return api.listHeuristics(
      {
        confidenceTier: optionalTier(filters.tier),
        direction:
          filters.direction === "raises" || filters.direction === "lowers"
            ? filters.direction
            : undefined,
        evidenceLimit: 5,
        killed:
          filters.status === "killed"
            ? true
            : filters.status === "live"
              ? false
              : undefined,
        page,
        pageSize,
        q: filters.search,
        topic: filters.topic,
      },
      signal,
    ) as Promise<CorpusPage>;
  }
  if (table === "questions") {
    return api.listQuestions(
      {
        active:
          filters.status === "active"
            ? true
            : filters.status === "inactive"
              ? false
              : undefined,
        evidenceLimit: 5,
        page,
        pageSize,
        q: filters.search,
        topic: filters.topic,
      },
      signal,
    ) as Promise<CorpusPage>;
  }
  if (table === "posts") {
    return api.listPosts(
      {
        createdFrom: filters.dateFrom,
        createdTo: filters.dateTo,
        extractionStatus: filters.status,
        page,
        pageSize,
        postType: filters.postType,
        q: filters.search,
        subreddit: filters.subreddit,
      },
      signal,
    ) as Promise<CorpusPage>;
  }
  if (table === "tips") {
    return api.listTips(
      {
        page,
        pageSize,
        postFrom: filters.dateFrom,
        postTo: filters.dateTo,
        q: filters.search,
        topic: filters.topic,
      },
      signal,
    ) as Promise<CorpusPage>;
  }
  return api.listOutcomes(
    {
      consulate: filters.subreddit,
      interviewFrom: filters.dateFrom,
      interviewTo: filters.dateTo,
      outcome:
        filters.outcome === "approved" ||
        filters.outcome === "refused_214b" ||
        filters.outcome === "refused_other" ||
        filters.outcome === "ap"
          ? filters.outcome
          : undefined,
      page,
      pageSize,
      securityQuestionsPresent:
        filters.security === "yes"
          ? true
          : filters.security === "no"
            ? false
            : undefined,
    },
    signal,
  ) as Promise<CorpusPage>;
}

function FilterBar({
  filters,
  onApply,
  onChange,
  onClear,
  table,
}: Readonly<{
  filters: Filters;
  onApply: (event: FormEvent<HTMLFormElement>) => void;
  onChange: (patch: Partial<Filters>) => void;
  onClear: () => void;
  table: TableKey;
}>) {
  const hasSearch = table !== "outcomes";
  const hasTopic = table === "heuristics" || table === "questions" || table === "tips";
  const hasDates = table === "posts" || table === "tips" || table === "outcomes";
  return (
    <form className="surface-card mt-5 grid gap-4 p-4 sm:grid-cols-2 lg:grid-cols-4" onSubmit={onApply}>
      {hasSearch ? (
        <label className="grid gap-1.5 sm:col-span-2">
          <span className="text-[12px]/[18px] font-medium text-ink-2">Search</span>
          <span className="relative">
            <Search aria-hidden="true" className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-3" size={15} strokeWidth={1.5} />
            <input
              className={`${FIELD_CLASS} pl-9`}
              onChange={(event) => onChange({ search: event.target.value })}
              placeholder="Search corpus text"
              type="search"
              value={filters.search}
            />
          </span>
        </label>
      ) : null}
      {hasTopic ? (
        <FilterInput label="Topic" onChange={(value) => onChange({ topic: value })} placeholder="e.g. finances" value={filters.topic} />
      ) : null}
      {table === "heuristics" ? (
        <>
          <FilterSelect label="Tier" onChange={(value) => onChange({ tier: value })} options={[["", "All tiers"], ["high", "High"], ["medium", "Medium"], ["low", "Low (inert)"]]} value={filters.tier} />
          <FilterSelect label="Direction" onChange={(value) => onChange({ direction: value })} options={[["", "Either direction"], ["raises", "Raises approval odds"], ["lowers", "Lowers approval odds"]]} value={filters.direction} />
          <FilterSelect label="Lifecycle" onChange={(value) => onChange({ status: value })} options={[["", "All records"], ["live", "Live"], ["killed", "Killed"]]} value={filters.status} />
        </>
      ) : null}
      {table === "questions" ? (
        <FilterSelect label="Status" onChange={(value) => onChange({ status: value })} options={[["", "All records"], ["active", "Active"], ["inactive", "Inactive"]]} value={filters.status} />
      ) : null}
      {table === "posts" ? (
        <>
          <FilterInput label="Subreddit" onChange={(value) => onChange({ subreddit: value })} placeholder="f1visa" value={filters.subreddit} />
          <FilterSelect label="Post type" onChange={(value) => onChange({ postType: value })} options={[["", "All types"], ["interview_experience", "Interview experience"], ["tips", "Tips"], ["question_compilation", "Question compilation"], ["rejection_analysis", "Rejection analysis"], ["officer_ama", "Officer AMA"], ["discussion", "Discussion"]]} value={filters.postType} />
          <FilterSelect label="Extraction" onChange={(value) => onChange({ status: value })} options={[["", "Any status"], ["pending", "Pending"], ["running", "Running"], ["succeeded", "Succeeded"], ["failed", "Failed"], ["skipped", "Skipped"]]} value={filters.status} />
        </>
      ) : null}
      {table === "outcomes" ? (
        <>
          <FilterInput label="Consulate" onChange={(value) => onChange({ subreddit: value })} placeholder="Mumbai" value={filters.subreddit} />
          <FilterSelect label="Outcome" onChange={(value) => onChange({ outcome: value })} options={[["", "Any outcome"], ["approved", "Approved"], ["refused_214b", "Refused 214(b)"], ["refused_other", "Other refusal"], ["ap", "Administrative processing"]]} value={filters.outcome} />
          <FilterSelect label="Security questions" onChange={(value) => onChange({ security: value })} options={[["", "Either"], ["yes", "Present"], ["no", "Not present"]]} value={filters.security} />
        </>
      ) : null}
      {hasDates ? (
        <>
          <FilterInput label="From date" onChange={(value) => onChange({ dateFrom: value })} type="date" value={filters.dateFrom} />
          <FilterInput label="To date" onChange={(value) => onChange({ dateTo: value })} type="date" value={filters.dateTo} />
        </>
      ) : null}
      <div className="flex items-end gap-2 sm:col-span-2 lg:col-span-4 lg:justify-end">
        <button className={SECONDARY_BUTTON} onClick={onClear} type="button">Clear</button>
        <button className={PRIMARY_BUTTON} type="submit">Apply filters</button>
      </div>
    </form>
  );
}

function FilterInput({ label, onChange, placeholder, type = "text", value }: Readonly<{ label: string; onChange: (value: string) => void; placeholder?: string; type?: "date" | "text"; value: string }>) {
  return (
    <label className="grid gap-1.5">
      <span className="text-[12px]/[18px] font-medium text-ink-2">{label}</span>
      <input className={FIELD_CLASS} onChange={(event) => onChange(event.target.value)} placeholder={placeholder} type={type} value={value} />
    </label>
  );
}

function FilterSelect({ label, onChange, options, value }: Readonly<{ label: string; onChange: (value: string) => void; options: readonly (readonly [string, string])[]; value: string }>) {
  return (
    <label className="grid gap-1.5">
      <span className="text-[12px]/[18px] font-medium text-ink-2">{label}</span>
      <select className={FIELD_CLASS} onChange={(event) => onChange(event.target.value)} value={value}>
        {options.map(([optionValue, optionLabel]) => <option key={optionValue} value={optionValue}>{optionLabel}</option>)}
      </select>
    </label>
  );
}

function SummaryPanel({ error, onRetry, state, summary }: Readonly<{ error: string | null; onRetry: () => void; state: LoadState; summary: CorpusSummary | null }>) {
  if (state === "loading" && !summary) return <div className="mt-7"><LoadingState label="Loading corpus summary" /></div>;
  if (state === "error" && !summary) return <div className="mt-7"><ErrorState message={error ?? "The summary could not be loaded."} onRetry={onRetry} /></div>;
  if (!summary) return null;
  const cards = [
    ["Source posts", summary.post_count, `${formatNumber(summary.extracted_post_count)} extracted`],
    ["Question archetypes", summary.question_count, `${formatNumber(summary.active_question_count)} active`],
    ["Heuristics", summary.heuristic_count, `${formatNumber(summary.medium_high_heuristic_count)} medium/high`],
    ["Tips", summary.tip_count, "Stored for later drills"],
    ["Outcomes", summary.outcome_count, "Era-queryable"],
  ] as const;
  return (
    <section aria-labelledby="corpus-summary-title" className="mt-7">
      <div className="mb-3 flex items-center justify-between gap-3">
        <h2 className="font-sans text-[15px]/[22px] font-semibold" id="corpus-summary-title">Corpus summary</h2>
        {state === "loading" ? <span aria-live="polite" className="text-[12px]/[18px] text-ink-2">Refreshing…</span> : null}
      </div>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
        {cards.map(([label, value, detail]) => (
          <div className="surface-card p-4" key={label}>
            <p className="micro-label">{label}</p>
            <p className="mt-2 font-mono text-[26px]/[30px] font-medium tabular">{formatNumber(value)}</p>
            <p className="mt-1 text-[11px]/[17px] text-ink-2">{detail}</p>
          </div>
        ))}
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-2 rounded-lg border border-line bg-surface-sunk px-4 py-3 text-[12px]/[18px] text-ink-2">
        <span><strong className="font-semibold text-ink">Active heuristics:</strong> {formatNumber(summary.active_heuristic_count)}</span>
        <span><strong className="font-semibold text-ink">Killed:</strong> {formatNumber(summary.killed_heuristic_count)}</span>
        <span><strong className="font-semibold text-ink">Raw questions:</strong> {formatNumber(summary.raw_question_count)}</span>
        <span className="ml-auto"><strong className="font-semibold text-ink">Latest pipeline:</strong> {summary.latest_pipeline_run ? `${humanize(summary.latest_pipeline_run.status)} · ${formatDate(summary.latest_pipeline_run.completed_at ?? summary.latest_pipeline_run.started_at)}` : "No run recorded"}</span>
      </div>
    </section>
  );
}

function CorpusTable({ busyAction, data, onQuestionActiveChange, onRequestKill, onTierChange, table }: Readonly<{ busyAction: string | null; data: CorpusPage; onQuestionActiveChange: (question: CorpusQuestion) => void; onRequestKill: (heuristic: CorpusHeuristic) => void; onTierChange: (heuristic: CorpusHeuristic, tier: CorpusConfidenceTier) => void; table: TableKey }>) {
  if (table === "heuristics") return <HeuristicTable busyAction={busyAction} items={data.items as readonly CorpusHeuristic[]} onRequestKill={onRequestKill} onTierChange={onTierChange} />;
  if (table === "questions") return <QuestionTable busyAction={busyAction} items={data.items as readonly CorpusQuestion[]} onActiveChange={onQuestionActiveChange} />;
  if (table === "posts") return <PostTable items={data.items as readonly CorpusPost[]} />;
  if (table === "tips") return <TipTable items={data.items as readonly CorpusTip[]} />;
  return <OutcomeTable items={data.items as readonly CorpusOutcome[]} />;
}

function TableFrame({ caption, children, headings }: Readonly<{ caption: string; children: React.ReactNode; headings: readonly string[] }>) {
  return (
    <div className="surface-card overflow-x-auto">
      <table className="w-full min-w-[940px] border-collapse text-left text-[13px]/[19px]">
        <caption className="sr-only">{caption}</caption>
        <thead className="border-b border-line bg-surface-sunk text-[11px]/[16px] font-semibold uppercase tracking-[0.05em] text-ink-2">
          <tr>{headings.map((heading) => <th className="px-4 py-3" key={heading} scope="col">{heading}</th>)}</tr>
        </thead>
        <tbody className="divide-y divide-line">{children}</tbody>
      </table>
    </div>
  );
}

function HeuristicTable({ busyAction, items, onRequestKill, onTierChange }: Readonly<{ busyAction: string | null; items: readonly CorpusHeuristic[]; onRequestKill: (heuristic: CorpusHeuristic) => void; onTierChange: (heuristic: CorpusHeuristic, tier: CorpusConfidenceTier) => void }>) {
  return (
    <TableFrame caption="Corpus heuristics" headings={["Claim and receipts", "Signal", "Trust", "Evidence", "Curation"]}>
      {items.map((item) => {
        const promote = promotedTier(item.confidence_tier);
        const demote = demotedTier(item.confidence_tier);
        const busy = busyAction === `tier:${item.id}` || busyAction === `kill:${item.id}`;
        return (
          <tr className={item.killed ? "bg-surface-sunk" : undefined} key={item.id}>
            <td className="max-w-[460px] px-4 py-4 align-top">
              <p className="font-medium text-ink">{item.claim}</p>
              <JsonDetails label="Profile conditions" value={item.profile_conditions} />
              <JsonDetails label="Trigger pattern" value={item.trigger_pattern} />
              <EvidenceReceipts evidence={item.evidence} total={item.evidence_count} />
            </td>
            <td className="px-4 py-4 align-top"><p>{humanize(item.topic)}</p><p className="mt-1 text-ink-2">{item.direction === "raises" ? "Raises" : "Lowers"} approval odds</p></td>
            <td className="px-4 py-4 align-top"><TierBadge killed={item.killed} tier={item.confidence_tier} /><p className="mt-2 text-[11px]/[17px] text-ink-2">Automated: {item.automated_confidence_tier}</p>{item.kill_reason ? <p className="mt-2 max-w-[22ch] text-[11px]/[17px] text-bad">Reason: {item.kill_reason}</p> : null}</td>
            <td className="px-4 py-4 align-top font-mono text-[12px] tabular"><p>{formatNumber(item.corroboration_count)} corroborations</p><p className="mt-1 text-ink-2">{formatNumber(item.source_post_count)} source posts</p><p className="mt-1 text-ink-2">{Math.round(Number(item.direction_consistency) * 100)}% consistent</p></td>
            <td className="px-4 py-4 align-top"><div aria-label={`Curation actions for ${item.claim}`} className="grid min-w-[130px] gap-2"><button aria-label={`Promote heuristic to ${promote ?? "highest tier"}`} className={SECONDARY_BUTTON} disabled={!promote || busy} onClick={() => promote && onTierChange(item, promote)} type="button">Promote</button><button aria-label={`Demote heuristic to ${demote ?? "lowest tier"}`} className={SECONDARY_BUTTON} disabled={!demote || busy} onClick={() => demote && onTierChange(item, demote)} type="button">Demote</button><button className={`${SECONDARY_BUTTON} ${item.killed ? "text-good" : "text-bad"}`} disabled={busy} onClick={() => onRequestKill(item)} type="button">{item.killed ? "Revive" : "Kill"}</button></div></td>
          </tr>
        );
      })}
    </TableFrame>
  );
}

function QuestionTable({ busyAction, items, onActiveChange }: Readonly<{ busyAction: string | null; items: readonly CorpusQuestion[]; onActiveChange: (question: CorpusQuestion) => void }>) {
  return (
    <TableFrame caption="Question archetypes" headings={["Canonical question", "Topic", "Frequency", "Bank state", "Action"]}>
      {items.map((item) => (
        <tr className={item.active ? undefined : "bg-surface-sunk"} key={item.id}>
          <td className="max-w-[500px] px-4 py-4 align-top"><p className="font-medium">{item.canonical_question}</p>{item.phrasing_variants.length ? <details className="mt-2"><summary className="cursor-pointer text-[12px] font-medium text-accent">{formatNumber(item.phrasing_variants.length)} phrasing variants</summary><ul className="mt-2 grid gap-1 text-[12px]/[18px] text-ink-2">{item.phrasing_variants.map((variant) => <li key={variant}>“{variant}”</li>)}</ul></details> : null}<QuestionReceipts evidence={item.evidence} total={item.evidence_count} /></td>
          <td className="px-4 py-4 align-top">{humanize(item.topic)}<JsonDetails label="Position distribution" value={item.position_distribution} /></td>
          <td className="px-4 py-4 align-top font-mono text-[12px] tabular"><p>{formatNumber(item.frequency_count)} observed</p><p className="mt-1 text-ink-2">{formatNumber(item.source_post_count)} posts</p><p className="mt-1 text-ink-2">Weight {Number(item.weighted_frequency).toFixed(2)}</p></td>
          <td className="px-4 py-4 align-top"><StateBadge active={item.active} /><p className="mt-2 text-[11px]/[17px] text-ink-2">v{item.version}{item.question_bank_version ? ` · bank v${item.question_bank_version}` : ""}</p></td>
          <td className="px-4 py-4 align-top"><button className={SECONDARY_BUTTON} disabled={busyAction === `question:${item.id}`} onClick={() => onActiveChange(item)} type="button">{item.active ? "Deactivate" : "Activate"}</button></td>
        </tr>
      ))}
    </TableFrame>
  );
}

function PostTable({ items }: Readonly<{ items: readonly CorpusPost[] }>) {
  return <TableFrame caption="Corpus source posts" headings={["Source post", "Classification", "Engagement", "Extraction", "Harvest"]}>{items.map((item) => <tr key={item.id}><td className="max-w-[520px] px-4 py-4 align-top"><p className="font-medium">{item.title}</p><SourceLink url={item.source_url} /><details className="mt-2"><summary className="cursor-pointer text-[12px] font-medium text-accent">Inspect sanitized text</summary><blockquote className="mt-2 max-h-48 overflow-y-auto border-l-2 border-line-strong pl-3 text-[12px]/[19px] text-ink-2">{item.sanitized_text}</blockquote></details></td><td className="px-4 py-4 align-top"><p>{humanize(item.post_type)}</p><p className="mt-1 text-ink-2">{item.subreddit ? `r/${item.subreddit}` : item.source_platform}</p><p className="mt-1 text-[11px] text-ink-2">Relevance {Math.round(Number(item.relevance_score) * 100)}%</p></td><td className="px-4 py-4 align-top font-mono text-[12px] tabular"><p>{formatNumber(item.score)} score</p><p className="mt-1 text-ink-2">{formatNumber(item.comment_count)} comments</p></td><td className="px-4 py-4 align-top"><StatusBadge label={humanize(item.extraction_status)} tone={item.extraction_status === "succeeded" ? "good" : item.extraction_status === "failed" ? "bad" : "neutral"} /><p className="mt-2 text-[11px] text-ink-2">{formatNumber(item.extraction_attempts)} attempts</p></td><td className="px-4 py-4 align-top"><p>{formatDate(item.harvest_date)}</p><p className="mt-1 text-[11px] text-ink-2">Posted {formatDate(item.source_created_at)}</p></td></tr>)}</TableFrame>;
}

function TipTable({ items }: Readonly<{ items: readonly CorpusTip[] }>) {
  return <TableFrame caption="Corpus tips" headings={["Advice and receipt", "Topic", "Applies to", "Quality", "Date"]}>{items.map((item) => <tr key={item.id}><td className="max-w-[520px] px-4 py-4 align-top"><p className="font-medium">{item.advice}</p><QuoteReceipts quotes={item.evidence_quotes} url={item.source_url} /></td><td className="px-4 py-4 align-top">{humanize(item.topic)}</td><td className="px-4 py-4 align-top"><JsonDetails label="Profile" value={item.applies_to_profile} /></td><td className="px-4 py-4 align-top"><JsonDetails label="Quality signals" value={item.quality_signals} /></td><td className="px-4 py-4 align-top">{formatDate(item.post_date)}</td></tr>)}</TableFrame>;
}

function OutcomeTable({ items }: Readonly<{ items: readonly CorpusOutcome[] }>) {
  return <TableFrame caption="Corpus interview outcomes" headings={["Outcome and receipt", "Consulate", "Profile", "Interview", "Security"]}>{items.map((item) => <tr key={item.id}><td className="max-w-[480px] px-4 py-4 align-top"><StatusBadge label={humanize(item.outcome)} tone={item.outcome === "approved" ? "good" : item.outcome === "ap" ? "neutral" : "bad"} /><blockquote className="mt-3 border-l-2 border-line-strong pl-3 text-[12px]/[19px] text-ink-2">“{item.evidence_quote}”</blockquote><SourceLink url={item.source_url} />{item.refusal_reason_stated ? <p className="mt-2 text-[12px]/[18px] text-bad">Stated reason: {item.refusal_reason_stated}</p> : null}</td><td className="px-4 py-4 align-top">{item.consulate ?? "Unknown"}</td><td className="px-4 py-4 align-top"><JsonDetails label="Profile sketch" value={item.profile_sketch} /></td><td className="px-4 py-4 align-top"><p>{formatDate(item.interview_month ?? item.post_date)}</p>{item.duration_hint ? <p className="mt-1 text-ink-2">{item.duration_hint}</p> : null}</td><td className="px-4 py-4 align-top"><StatusBadge label={item.security_questions_present ? "Present" : "Not reported"} tone={item.security_questions_present ? "good" : "neutral"} /></td></tr>)}</TableFrame>;
}

function EvidenceReceipts({ evidence, total }: Readonly<{ evidence: readonly CorpusHeuristic["evidence"][number][]; total: number }>) {
  return <details className="mt-3"><summary className="cursor-pointer text-[12px] font-medium text-accent">Inspect {formatNumber(total)} provenance receipts</summary><div className="mt-2 grid gap-3">{evidence.map((receipt) => <div className="rounded-lg border border-line bg-surface-sunk p-3" key={receipt.id ?? `${receipt.source_url}:${receipt.post_date}`}><p className="micro-label">{humanize(receipt.source_kind)} · {formatDate(receipt.post_date)}</p>{receipt.evidence_quotes.map((quote) => <blockquote className="mt-2 border-l-2 border-line-strong pl-3 text-[12px]/[19px] text-ink-2" key={quote}>“{quote}”</blockquote>)}<SourceLink url={receipt.source_url} /></div>)}</div></details>;
}

function QuestionReceipts({ evidence, total }: Readonly<{ evidence: readonly CorpusQuestion["evidence"][number][]; total: number }>) {
  return <details className="mt-3"><summary className="cursor-pointer text-[12px] font-medium text-accent">Inspect {formatNumber(total)} question receipts</summary><div className="mt-2 grid gap-3">{evidence.map((receipt) => <div className="rounded-lg border border-line bg-surface-sunk p-3" key={receipt.id}><p className="micro-label">{humanize(receipt.typical_position)} · {formatDate(receipt.post_date)}</p><blockquote className="mt-2 border-l-2 border-line-strong pl-3 text-[12px]/[19px] text-ink-2">“{receipt.evidence_quote}”</blockquote><SourceLink url={receipt.source_url} /></div>)}</div></details>;
}

function QuoteReceipts({ quotes, url }: Readonly<{ quotes: readonly string[]; url: string }>) {
  return <details className="mt-3"><summary className="cursor-pointer text-[12px] font-medium text-accent">Inspect provenance</summary>{quotes.map((quote) => <blockquote className="mt-2 border-l-2 border-line-strong pl-3 text-[12px]/[19px] text-ink-2" key={quote}>“{quote}”</blockquote>)}<SourceLink url={url} /></details>;
}

function SourceLink({ url }: Readonly<{ url: string }>) {
  const href = safeSourceUrl(url);
  return href ? <a className="mt-2 inline-flex items-center gap-1 text-[12px]/[18px] font-medium text-accent underline-offset-2 hover:underline" href={href} rel="noopener noreferrer" target="_blank">Open source <ExternalLink aria-hidden="true" size={13} strokeWidth={1.5} /></a> : <span className="mt-2 block text-[11px] text-bad">Invalid source URL</span>;
}

function JsonDetails({ label, value }: Readonly<{ label: string; value: Readonly<Record<string, unknown>> }>) {
  if (Object.keys(value).length === 0) return <p className="mt-2 text-[11px] text-ink-3">{label}: none recorded</p>;
  return <details className="mt-2"><summary className="cursor-pointer text-[11px] font-medium text-accent">{label}</summary><pre className="mt-2 max-w-[38ch] overflow-x-auto whitespace-pre-wrap rounded-md bg-surface-sunk p-2 font-mono text-[10px]/[16px] text-ink-2">{JSON.stringify(value, null, 2)}</pre></details>;
}

function TierBadge({ killed, tier }: Readonly<{ killed: boolean; tier: CorpusConfidenceTier }>) {
  if (killed) return <StatusBadge label="Killed · excluded" tone="bad" />;
  if (tier === "low") return <StatusBadge label="Low · inert" tone="neutral" />;
  return <StatusBadge label={humanize(tier)} tone={tier === "high" ? "good" : "warn"} />;
}

function StateBadge({ active }: Readonly<{ active: boolean }>) {
  return <StatusBadge label={active ? "Active" : "Inactive"} tone={active ? "good" : "neutral"} />;
}

function StatusBadge({ label, tone }: Readonly<{ label: string; tone: "bad" | "good" | "neutral" | "warn" }>) {
  const toneClass = tone === "good" ? "bg-good-soft text-good" : tone === "warn" ? "bg-warn-soft text-warn" : tone === "bad" ? "bg-bad-soft text-bad" : "bg-surface-sunk text-ink-2";
  return <span className={`inline-flex min-h-6 items-center rounded-full px-2.5 text-[11px]/[16px] font-medium ${toneClass}`}>{label}</span>;
}

function Pagination({ onPageChange, onPageSizeChange, page, pageSize, total }: Readonly<{ onPageChange: (page: number) => void; onPageSizeChange: (pageSize: number) => void; page: number; pageSize: number; total: number }>) {
  const pageCount = Math.max(1, Math.ceil(total / pageSize));
  const start = total === 0 ? 0 : (page - 1) * pageSize + 1;
  const end = Math.min(total, page * pageSize);
  return <div className="mt-4 flex flex-col gap-3 text-[12px]/[18px] text-ink-2 sm:flex-row sm:items-center sm:justify-between"><p aria-live="polite">Showing {formatNumber(start)}–{formatNumber(end)} of {formatNumber(total)}</p><div className="flex flex-wrap items-center gap-2"><label className="flex items-center gap-2">Rows <select aria-label="Rows per page" className="h-10 rounded-lg border border-line-strong bg-surface px-2" onChange={(event) => onPageSizeChange(Number(event.target.value))} value={pageSize}><option value={10}>10</option><option value={25}>25</option><option value={50}>50</option></select></label><button aria-label="Previous page" className={SECONDARY_BUTTON} disabled={page <= 1} onClick={() => onPageChange(page - 1)} type="button"><ChevronLeft aria-hidden="true" size={15} /> Previous</button><span className="font-mono tabular">{page} / {pageCount}</span><button aria-label="Next page" className={SECONDARY_BUTTON} disabled={page >= pageCount} onClick={() => onPageChange(page + 1)} type="button">Next <ChevronRight aria-hidden="true" size={15} /></button></div></div>;
}

function KillDialog({ error, heuristic, onCancel, onConfirm, onReasonChange, pending, reason }: Readonly<{ error: string | null; heuristic: CorpusHeuristic | null; onCancel: () => void; onConfirm: () => void; onReasonChange: (value: string) => void; pending: boolean; reason: string }>) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const reasonRef = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (heuristic && !dialog.open) {
      dialog.showModal();
      reasonRef.current?.focus();
    } else if (!heuristic && dialog.open) {
      dialog.close();
    }
    return () => {
      if (dialog.open) dialog.close();
    };
  }, [heuristic]);
  const nextKilled = heuristic ? !heuristic.killed : true;
  return <dialog aria-describedby="kill-dialog-description" aria-labelledby="kill-dialog-title" className="m-auto w-[calc(100%-2rem)] max-w-[520px] rounded-2xl border border-line bg-surface p-0 text-ink shadow-[0_8px_30px_rgb(22_21_15/0.16)] backdrop:bg-[#16150F]/40" onCancel={(event) => { event.preventDefault(); if (!pending) onCancel(); }} ref={dialogRef}><form className="p-6 sm:p-8" onSubmit={(event) => { event.preventDefault(); onConfirm(); }}><div className={`flex size-10 items-center justify-center rounded-lg ${nextKilled ? "bg-bad-soft text-bad" : "bg-good-soft text-good"}`}><ShieldCheck aria-hidden="true" size={20} strokeWidth={1.5} /></div><h2 className="mt-5 text-[26px]/[31px] font-semibold" id="kill-dialog-title">{nextKilled ? "Kill this heuristic?" : "Revive this heuristic?"}</h2><p className="mt-3 text-[14px]/[21px] text-ink-2" id="kill-dialog-description">{nextKilled ? "It will remain available for audit but will be excluded from planner, officer, and judge behavior." : "It will re-enter behavior only according to its current confidence tier. Low tier remains inert."}</p>{heuristic ? <blockquote className="mt-4 border-l-2 border-line-strong pl-3 text-[13px]/[20px]">{heuristic.claim}</blockquote> : null}<label className="mt-5 grid gap-2"><span className="text-[12px]/[18px] font-medium text-ink-2">Reason (required)</span><textarea className="min-h-28 rounded-lg border border-line-strong bg-surface p-3 text-[14px]/[21px]" maxLength={1000} minLength={3} onChange={(event) => onReasonChange(event.target.value)} placeholder={nextKilled ? "Why should this signal be excluded?" : "Why is this signal safe to restore?"} ref={reasonRef} required value={reason} /></label>{error ? <p aria-live="assertive" className="mt-3 text-[13px]/[20px] text-bad" role="alert">{error}</p> : null}<div className="mt-6 flex flex-col-reverse gap-2 sm:flex-row sm:justify-end"><button className={SECONDARY_BUTTON} disabled={pending} onClick={onCancel} type="button">Cancel</button><button className={`${PRIMARY_BUTTON} ${nextKilled ? "bg-bad hover:bg-[#92231C]" : "bg-good hover:bg-[#185B33]"}`} disabled={pending} type="submit">{pending ? "Saving…" : nextKilled ? "Confirm kill" : "Confirm revive"}</button></div></form></dialog>;
}

function LoadingState({ label }: Readonly<{ label: string }>) {
  return <div aria-live="polite" className="surface-card flex min-h-40 items-center justify-center gap-3 px-5 py-10 text-[13px]/[20px] text-ink-2" role="status"><RefreshCw aria-hidden="true" className="animate-spin" size={17} strokeWidth={1.5} />{label}…</div>;
}

function ErrorState({ message, onRetry }: Readonly<{ message: string; onRetry: () => void }>) {
  return <div className="surface-card border-bad/30 bg-bad-soft p-5" role="alert"><p className="font-medium text-bad">Corpus data unavailable</p><p className="mt-2 text-[13px]/[20px] text-ink-2">{message}</p><button className={`${SECONDARY_BUTTON} mt-4`} onClick={onRetry} type="button"><RefreshCw aria-hidden="true" size={15} />Try again</button></div>;
}

function promotedTier(tier: CorpusConfidenceTier): CorpusConfidenceTier | null {
  return tier === "low" ? "medium" : tier === "medium" ? "high" : null;
}

function demotedTier(tier: CorpusConfidenceTier): CorpusConfidenceTier | null {
  return tier === "high" ? "medium" : tier === "medium" ? "low" : null;
}

function optionalTier(value: string): CorpusConfidenceTier | undefined {
  return value === "high" || value === "medium" || value === "low" ? value : undefined;
}

function tableCount(summary: CorpusSummary, table: TableKey): number {
  if (table === "posts") return summary.post_count;
  if (table === "questions") return summary.question_count;
  if (table === "heuristics") return summary.heuristic_count;
  if (table === "tips") return summary.tip_count;
  return summary.outcome_count;
}

function errorMessage(error: unknown): string {
  if (error instanceof CorpusAdminApiError || error instanceof Error) return error.message;
  return "The corpus service could not complete this request.";
}

function humanize(value: string): string {
  return value.replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function formatNumber(value: number): string {
  return NUMBER_FORMAT.format(value);
}

function formatDate(value: string | null | undefined): string {
  if (!value) return "Not recorded";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en-US", { dateStyle: "medium" }).format(date);
}

function safeSourceUrl(value: string): string | null {
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url.toString() : null;
  } catch {
    return null;
  }
}
