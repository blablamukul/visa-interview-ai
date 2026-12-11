# 0038 - Corpus trust, era weighting, and durable curation

Date: 2026-07-22
Status: accepted
Milestone: M3.5 - Corpus

## Context

Reddit interview reports contain unusually dense real-world question and outcome evidence, but a
single report or comment is folk wisdom, not policy. Older posts also describe a different visa
environment from current Indian-post interviews. The runtime needs useful aggregate signals without
turning anecdotes, personal identifiers, or copied source text into product behavior.

The existing question bank versions individual rows rather than a bank release, and its runtime
loader can expose an older active version when a newer version is deactivated. Corpus refreshes also
must not erase deliberate superadmin promotions, demotions, or kills.

## Decision

1. Store raw question, heuristic, tip, and outcome observations separately from their aggregates.
   Every raw artifact carries a permalink and a supporting quote.
2. Weight evidence with a two-year recency half-life and retain an explicit floor for older context.
   Persist distributions for `current_2y`, `recent_3_to_5y`, `historical_2020_plus`, and `pre_2020`.
3. Tier heuristics by independent-post corroboration, direction consistency, recency, and source
   credibility: `officer_stated >= ama_expert > commenter_diagnosis > op_self_diagnosis`.
   Only effective `high`/`medium` rows that are not killed are behavior-driving.
4. Keep curation append-only in `corpus_curation_events`. Refresh recomputes automatic fields while
   preserving manual tier overrides, kill state, and curated question activation.
5. Project canonical questions into immutable versioned `question_bank_entries`; keep full variants,
   frequency, position, follow-up, era, and provenance data in corpus tables. Activating one version
   deactivates every older version of the same corpus question ID.
6. Strip author metadata before local caching and redact direct identifiers before persistence.
   Source permalinks remain internal receipts. User-visible output may summarize aggregates but may
   not republish Reddit text.
7. Treat model output as a proposal, not an authority: deterministic source-scope checks suppress
   non-F1 rows; classification receipts must come from the post; questions and outcomes must come
   from the post or an OP-marked reply; unsupported artifacts are dropped individually; and
   security labels are recomputed from observed wording before persistence. Deterministic
   classification distinguishes questions about past/current harm or persecution from questions
   about feared harm or persecution on return; this verifier-side taxonomy does not alter the
   extraction schema or invalidate the shared cached system instructions.
8. Run extraction on `gemini-3.6-flash` with a reusable explicit cached-content object containing
   only the stable system instructions and response-schema reference. Repair details stay in the
   dynamic request. A smoke call must report positive cached tokens before scale-out. Invocation
   telemetry records cache name, creation/reuse, cached tokens, TTL, and the maximum-TTL storage
   estimate. The owner directive supersedes the earlier $45/$50 staged stop: extraction covers the
   complete relevance-selected corpus, does not stop at 1,000 usable posts, and enforces a hard $500
   ceiling with conservative per-post reservation before each concurrent batch. Cost telemetry is
   pinned to the Gemini 3.6 Flash standard-tier rates observed 2026-07-22: $1.50/M uncached input,
   $0.15/M cached input, $7.50/M output (including thinking tokens), and $1.00/M cached tokens/hour
   of explicit-cache storage. A PostgreSQL advisory lock serializes budget admission across refresh
   processes. Reservations are persisted before calls and remain charged to the ceiling when a
   provider attempt returns no trustworthy usage metadata, including after crashes or retries.
9. Canonicalize a bounded set of synonymous model topic labels before heuristic clustering and use
   a 0.50 claim/structure similarity threshold. A sensitivity pass over the full evidence set
   produced 11 medium/high aggregates at 0.52, 25 at 0.50, and 36 at 0.48; 0.50 was selected after
   cluster-by-cluster review because it cleared the corroboration floor while keeping every
   qualifying cluster to at most three independent posts and avoiding broad concept merges.
10. Seed refresh clustering with the prior raw-question-to-archetype and raw-evidence-to-heuristic
    assignments. Allocate old IDs globally one-to-one by maximum receipt overlap, so representative
    wording changes retain identity while a split cannot reuse the same old ID twice. Before
    re-extraction deletes raw rows, retain a bounded, collision-safe assignment history in DB-owned
    post metadata. Merge/split descendants inherit explicit manual question deactivation and the
    conservative killed/lower-tier heuristic state; stale question-bank versions become inactive.
11. Fail closed after aggregation: a nonzero provenance or table-wide PII audit marks the pipeline
    run failed instead of complete. Snapshot export begins one `REPEATABLE READ, READ ONLY`
    transaction before reading any table, preventing cross-generation exports during concurrent
    refresh or curation. Aggregate replacement itself is serialized with a PostgreSQL advisory
    transaction lock, clears stale raw foreign keys, then batch-applies the complete new mapping.
12. Production `migrate-import` accepts only a new `0004_judgment_reports -> 0005_corpus` load or a
    guarded retry at exactly `0005_corpus` after the default verifier explicitly fails. Verified
    `0005` corpora and later revisions are immutable to this job. Replacement, exact count readback,
    and full invariant verification share one transaction; failed verification rolls back imported
    rows while the schema remains at `0005` for a safe retry.
13. Resolve extraction-local question references only within their source post. Identical
    `question_ref` values emitted for two different posts cannot create a cross-post follow-up edge.
    Aggregate replacement and question-bank projection flush under one advisory-locked transaction
    and commit together, so a projection failure cannot leave partial aggregate state.
14. Version deterministic PII rules independently (`regex-v2` for labeled personal names). Before
    any refresh work, transactionally rescrub persisted post text, comments, and metadata in place,
    recompute the normalized extraction-content hash, and retain extraction status, artifacts,
    aggregate identities, and curation. Refuse a post-only rescrub when any downstream corpus table
    has a PII finding, and require a zero-finding post-flush audit before commit.

## Consequences

- The runtime can distinguish current signal from historical context and cannot consume low-tier
  anecdotes accidentally.
- Superadmin judgment survives deterministic refreshes.
- The main M3.5 thread must select the corpus-backed release explicitly at its Phase C swap seam;
  merely inserting v2 IDs does not retire the legacy v1 bank.
- Refreshes are reproducible and auditable, but canonical clustering remains an engineering model of
  public reports rather than an assertion of official Department of State policy.
- Explicit caching reduces repeated system/schema input cost without weakening per-post receipts;
  a model or prompt change invalidates prior successes and clears their stale artifacts.
- Provider vocabulary drift no longer splits otherwise near-identical evidence across synonymous
  topic labels; claim similarity, independent-post corroboration, direction consistency, and source
  credibility still determine the effective tier.
- Representative wording drift no longer resurrects killed content or detaches manual tiers and
  activation decisions from their aggregates.
- Invalid post-load data is not marked complete or committed by the production import job, and a
  snapshot always represents one consistent database generation.
- Local question references cannot leak across posts, aggregate/question-bank generations are
  failure-atomic, and scrub-rule upgrades do not require destructive re-extraction when downstream
  evidence is already clean.
