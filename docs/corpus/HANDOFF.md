# M3.5 Corpus Handoff

Status: `complete`

Updated: 2026-07-23

## Coordination contract

- Corpus Alembic revision: `0005_corpus`
- Parent revision: `0004_judgment_reports`
- The main M3.5 thread must chain any later revision from `0005_corpus`.
- Reserved ADR number: `0038` (corpus trust, weighting, and curation policy).
- No corpus commit will be made until every `PRD-M3.5-CORPUS.md` exit condition is met.

## Schema summary

- `corpus_pipeline_runs`: refresh-run status, configuration, counts, and extraction cost.
- `corpus_posts`: deduplicated, PII-scrubbed relevant source posts with harvest/source keys.
- `corpus_extraction_runs`: per-post idempotent structured-extraction attempts linked to
  `ai_invocations`.
- `corpus_questions`: provenance-complete extracted question occurrences and follow-up order.
- `corpus_question_archetypes`: v2 canonical questions with phrasing, frequency, position,
  follow-up, and era distributions; optional composite link to `question_bank_entries` v2.
- `corpus_heuristic_evidence`: provenance-complete raw adjudication signals.
- `corpus_heuristics`: corroborated, tiered aggregates with structured profile conditions,
  trigger patterns, manual tier override, and kill switch.
- `corpus_tips`: profile-scoped advice artifacts with quality signals and quotes.
- `corpus_outcomes`: per-experience outcomes and profile/consulate/security-question metadata.
- `corpus_era_metrics`: reproducible per-era question-frequency and outcome-rate metrics.
- `corpus_curation_events`: audit trail for superadmin promotions, demotions, and kills.

## Consumption contract

- Planner/officer/judge behavior may consume only `corpus_heuristics.confidence_tier IN
  ('high', 'medium')` with `killed = false`; `low` is deliberately inert.
- Question-bank v2 consumers should read canonical wording from `question_bank_entries` and join
  `corpus_question_archetypes` on `(question_bank_entry_id, question_bank_version)` for observed
  variants, weighted frequency, position, follow-up, and era metadata.
- `source_url` and evidence quote fields are internal receipts. They must never be copied verbatim
  into end-user output.
- Superadmin inspection and curation are exposed at `/admin/corpus`; tier changes, kills, and
  question activation changes append `corpus_curation_events` and survive refreshes.

Representative read queries:

```sql
SELECT id, canonical_question, topic, weighted_frequency,
       position_distribution, followup_distribution, era_distribution
FROM corpus_question_archetypes
WHERE active = true
ORDER BY weighted_frequency DESC, id
LIMIT 100;

SELECT id, claim, direction, confidence_tier,
       profile_conditions, trigger_pattern, corroboration_count, era_distribution
FROM corpus_heuristics
WHERE killed = false
  AND confidence_tier IN ('high', 'medium')
ORDER BY CASE confidence_tier WHEN 'high' THEN 0 ELSE 1 END,
         corroboration_count DESC, id;

SELECT era_label, dimensions ->> 'outcome' AS outcome,
       sample_count, raw_value, weighted_value, period_start, period_end
FROM corpus_era_metrics
WHERE metric_type = 'outcome_rate'
ORDER BY period_start DESC, outcome;
```

## Progress

- 2026-07-22 — `0005_corpus` created and applied locally; `alembic check` reports no schema drift.
- 2026-07-22 — main-thread revision `0006_m35_runtime_truth` is correctly chained from
  `0005_corpus`; implementation continues without touching main-owned runtime files.
- 2026-07-22 — full `r/f1visa` history cached from Arctic Shift: 53,379 posts harvested,
  7,158 relevance-selected (including 1,336 deterministic interview experiences, 1,058 refusal
  analyses, and 297 question compilations). Required additional subreddits remain in progress.
- 2026-07-22 — full `r/usvisascheduling` history cached from Arctic Shift: 34,228 posts
  harvested, 2,491 relevance-selected (including 788 deterministic interview experiences, 626
  refusal analyses, and 125 question compilations). `r/visas` full-history harvest is in progress.
- 2026-07-22 — full `r/visas` history cached from Arctic Shift: 22,240 posts harvested, 356
  relevance-selected (including 31 deterministic interview experiences). Across the three required
  sources, 109,847 posts were harvested and 10,005 were selected; the resumable raw cache is
  complete through the current 2026-07-22 boundary.
- 2026-07-22 — first 50-post live-model diagnostic completed: 39 structured successes, 11 final
  validation failures, 15 nominal experience-bearing classifications, 22 archetypes, 16 heuristic
  aggregates, 19 tips, 14 outcomes, zero provenance/PII gaps, and $0.805852 cost. Audit found only
  11 truly F1-scoped experiences plus cross-visa/duplicate contamination, so this run is explicitly
  not acceptance evidence; extraction v2 scope, normalization, deduplication, and budget fixes are
  in progress before the clean pilot and full load.
- 2026-07-22 — v2 clean-pilot run `71357dfa4d3b4ef9a399a23e6b230746` reharvested 109,865
  posts and retained 9,012 after stricter F1 filtering. Of 50 extraction candidates, 34 succeeded,
  16 failed, and 33 were usable F1 experiences at $1.608823 new spend. This still missed the
  35-experience, failure-rate, and unit-cost gates and exposed stale artifacts on requeued rows;
  artifact invalidation, evidence-level salvage, and prompt v3 are now in progress before retry.
- 2026-07-22 — prompt-v3 pilot run `20adcac10fa347f1bca4a78187284632` passed the scale gate:
  49/50 succeeded, 47 usable F1 experiences, 95.9% F1 purity among classified successes, one
  final failure, zero provenance/PII gaps, and $1.162650 new spend ($0.0247 per usable F1
  experience). This validated extraction v3 before the owner later superseded the conservative
  staged-scale policy with a full selected-corpus run and a $500 ceiling.
- 2026-07-22 — explicit Gemini cache smoke run `d1998ac5147a4f789beaab8ad4e791b9` created
  `cachedContents/o7dkbla2sf00jwm9rkpk92x22y5rcd7oeydqhn5m` for `gemini-3.6-flash` with
  3,119 cached tokens and a 24-hour TTL. Both initial and repair calls reported
  `cached_content_token_count=3119`; `ai_invocations` records cache creation/reuse, cached tokens,
  and the $0.074856 maximum-TTL storage estimate.
- 2026-07-22 — cached `gemini-3.6-flash` quality run `cf29a0fab9c84dd19aa489fb6ff33b7d`
  completed 50/50 successfully with 48 usable F1 experiences, zero provenance/PII gaps, and
  $0.948738 new model spend. Full extraction of all 9,012 relevance-selected posts is authorized
  with bounded concurrency 32, no 1,000-usable early stop, and a $500 lifetime ceiling.
- 2026-07-22 — full selected-corpus run `3319b1bad6a447de99a28659adffffc7` started with
  four-worker comment preparation under the unchanged 750 ms global Arctic Shift cadence, 32
  bounded Gemini calls, failed-row retry enabled, and the verified explicit cache above.
- 2026-07-22 — full selected-corpus run `3319b1bad6a447de99a28659adffffc7`
  completed across every prepared nonduplicate row: 8,374 new successes and 57 failures at
  $43.754588. Retry run `dac1d8480c244006a526c86b4345ce2b` recovered 50 of those failures for
  $0.465152; the remaining seven are terminal after two extraction runs and four model calls each.
- 2026-07-22 — final local corpus contains 8,474 succeeded posts and seven failed posts. All 8,481
  relevance-selected nonduplicates are terminal, including 1,476 usable F1 experiences. The seven
  failures are retained as audited terminal rows; six are off-scope/receipt edge cases and one
  reports an interview without an officer question or explicit applicant outcome, so the current
  strict schema cannot create an artifact without inventing evidence.
- 2026-07-22 — aggregation is complete: 3,861 question observations, 2,150 active linked question
  archetypes (1,604 verifier-complete), 1,720 heuristic evidence rows, 1,691 heuristic aggregates
  with 25 medium/high, 3,182 tips, 1,381 outcomes, and 2,264 era metrics. Four current posts carry
  the observed two-question screening sequence, deterministically classified as prior/current
  harm or persecution followed by feared harm or persecution on return.
- 2026-07-22 — default read-only corpus verification passes every check. All current backing calls
  use `gemini-3.6-flash`, the exact four-rate pricing snapshot, and the original explicit cache
  `cachedContents/o7dkbla2sf00jwm9rkpk92x22y5rcd7oeydqhn5m`; every backing call has positive
  cached-token telemetry and prior cache-creation evidence. Lifetime extraction telemetry is 9,151
  invocations and $48.950699, with zero provenance gaps and zero PII findings.
- 2026-07-22 — completion-targeted checks pass: corpus Ruff plus 123 tests and nine PostgreSQL
  subtests; backend corpus-admin eight tests; frontend corpus-admin 11 tests, ESLint, and TypeScript.
- 2026-07-22 — `corpus-snapshot.v2` exported and uploaded to
  `gs://visavoice-gcp-project-user-docs/system/corpus/visavoice-corpus.json.gz`; local validation and
  remote byte readback match SHA-256
  `09356432a7bbbd2b1d22bd77e1cfbb919eae9a75fb47a10ae33a5b2a09351a8e`.
- 2026-07-22 — production import remains intentionally held while the main thread repairs its
  planner/realtime gate. In parallel, corpus precommit hardening is closing four local safeguards:
  repeatable-read snapshot export, fatal provenance/PII audit findings, conservative extraction
  budget reservation below the $500 ceiling, and failure-atomic production import verification.
  The corpus thread will reaggregate, reverify, and replace the uploaded snapshot after these
  changes, then wait for the main thread's explicit stable-to-rerun message before the shared gate.
- 2026-07-22 — the four safety guards above are implemented and focused-clean: snapshot export
  begins `REPEATABLE READ, READ ONLY`; audit findings fail the run; extraction batches reserve a
  conservative worst-case amount below the hard ceiling; and `migrate-import` verifies before
  commit in the same transaction. Final local reaggregation is temporarily held while a targeted
  refresh-identity review closes split/merge and re-extraction curation preservation edge cases.
- 2026-07-22 — main-owned Phase C reports 180 targeted tests passed with eight environment skips;
  the shared migration head is now `0007_m35_conflict_exposure` on the agreed
  `0005_corpus -> 0006_m35_runtime_truth -> 0007_m35_conflict_exposure` chain. Production import
  and the repository-wide gate remain held while Phase D frontend files are actively changing.
- 2026-07-22 — final corpus hardening targeted gate is green: Ruff check/format; 153 corpus tests
  plus nine PostgreSQL subtests; backend corpus admin six passed with two environment skips; and
  frontend corpus admin 11 passed. Stable aggregate IDs now survive representative changes and
  re-extraction, split IDs are one-to-one, curation transfers conservatively, audit/import paths
  fail closed, and budget admission is globally serialized with persistent unknown-cost reserves.
- 2026-07-22 — local reaggregation run `66eb378f310440528d79862e40eeed25` completed without
  harvest or model calls. The default read-only verifier passed at shared head
  `0007_m35_conflict_exposure`: 1,476 usable experiences, 2,150 active linked archetypes (1,604
  verifier-complete), 25 medium/high heuristics, four current two-question harm/persecution posts,
  zero provenance/PII gaps, zero unmetered reservation, and $48.950699 metered lifetime cost.
- 2026-07-22 — the verified `corpus-snapshot.v2` was re-exported under one repeatable-read,
  read-only transaction and replaced at
  `gs://visavoice-gcp-project-user-docs/system/corpus/visavoice-corpus.json.gz`. Local and remote
  byte hashes match SHA-256
  `7c16e7a2149e418d65a90bd82c9b0b88b10a3b699a595570667b49ecc25c8e0e` (16,594,341 bytes,
  GCS generation `1784715142444252`). This supersedes the earlier `09356432…a8e` snapshot.
- 2026-07-22 — read-only production preflight confirmed the `visavoice` Artifact Registry,
  `visavoice-seed` runtime service account, `database-url` secret access, user-docs bucket access,
  and `visavoice-vpc` / `visavoice-app` direct-VPC path. `visavoice-corpus-import` does not yet
  exist and will be created only after the explicit shared-gate signal.
- 2026-07-22 — a final privacy/budget review invalidated the current snapshot as completion
  evidence: labeled personal names need a stricter scrub/readback pass, and mixed metered plus
  unmetered repair attempts must retain their unknown-cost reserve. The budget fix and regressions
  are targeted-green; database remediation, reaggregation, reverification, and snapshot replacement
  are in progress. Production import and the shared gate remain held.
- 2026-07-22 — privacy and final transaction hardening are complete. `regex-v2` detects labeled
  personal names, and a fail-closed transactional rescrub upgraded all 10,007 stored posts in place
  while preserving extraction artifacts and curation; the second pass changed zero rows. Follow-up
  references are source-post scoped, aggregate plus question-bank replacement commits atomically,
  and mixed metered/unmetered repair attempts retain their unknown-cost reservation. Corpus Ruff
  and the full corpus suite pass 160 tests plus nine PostgreSQL subtests.
- 2026-07-22 — final no-network/no-model refresh
  `b3c56a12079c495dabfd9bb1d82c4688` reaggregated at shared head
  `0007_m35_conflict_exposure`. The default read-only verifier passed every check: 1,476 usable F1
  experiences, 1,604 verifier-complete linked archetypes, 25 medium/high heuristics, four current
  two-question security posts, 47,119 PII-audited rows with zero findings, zero provenance gaps,
  zero unmetered reservation, and $48.950699 metered lifetime cost.
- 2026-07-22 — `corpus-snapshot.v2` was re-exported after the passing verifier and replaced at
  `gs://visavoice-gcp-project-user-docs/system/corpus/visavoice-corpus.json.gz`. Local validation and
  remote byte readback match SHA-256
  `58e0d293e89fe260db02dd25a6780f75a42139bddc33cc61148520f5ff865974` (16,893,852 bytes,
  GCS generation `1784718509774150`). This supersedes `7c16e7a2…c8e0e`.
- 2026-07-22 — the main thread has advanced the shared local head to `0008_m35_ds160`, chained
  after `0007_m35_conflict_exposure`. The corpus snapshot remains intentionally rooted at the
  production import contract (`0004_judgment_reports -> 0005_corpus`); the single shared gate was
  held while the main thread completed its Fresh browser/DS-160 stabilization.
- 2026-07-22 — the main thread reports Phase D product/evidence files stable and the Phase B Fresh
  browser gate passing. The shared `make verify` and production import remained held while final
  targeted Phase E DS-160 frontend/browser fixes were written; the release is recorded below.
- 2026-07-23 — the frozen-tree completion `make verify` passed with Ruff check/format, ESLint,
  TypeScript, 598 backend tests plus 27 explicit environment skips, 158 tools tests, 242 frontend
  tests, the production Next.js build, and all 35 infrastructure/workflow validation contracts.
- 2026-07-23 — the pinned snapshot was re-read from GCS immediately before import and still matched
  SHA-256 `58e0d293e89fe260db02dd25a6780f75a42139bddc33cc61148520f5ff865974`,
  16,893,852 bytes, and generation `1784718509774150`. A clean `linux/amd64` corpus image built
  from commit `5291d0a` plus only the corpus overlays passed its containerized CLI smoke and was
  pushed under an immutable tag.
- 2026-07-23 — production import execution `visavoice-corpus-import-kmv5l` completed successfully
  in 1m24.1s with one succeeded task and zero retries. The guarded command observed exactly
  `0004_judgment_reports`, applied only `0005_corpus`, imported all declared snapshot rows, and
  committed only after the 52-check atomic verifier passed with zero failures.

## Authoritative local counts

- Full Arctic Shift harvest: 109,873 posts across `r/f1visa`, `r/usvisascheduling`, and `r/visas`.
- Relevance-selected: 9,013; selected nonduplicate terminal rows: 8,481; duplicate exemptions:
  532; deactivated exemptions: 6.
- Extraction: 8,474 succeeded, seven terminal failures, 1,476 usable F1 experiences.
- Artifacts: 3,861 questions; 2,150 active linked archetypes (1,604 verifier-complete); 1,720
  heuristic evidence rows; 1,691 aggregates with 25 medium/high; 3,182 tips; 1,381 outcomes; 2,264
  era metrics.
- Current security evidence: four posts show the observed two-question sequence, classified as
  past/current harm or persecution followed by feared harm or persecution on return.
- Model telemetry: 9,151 corpus invocations, $48.950699 metered cost, zero unmetered reservation,
  and zero provenance or PII findings. The completed extraction used `gemini-3.6-flash` and the
  3,119-token explicit cache
  `cachedContents/o7dkbla2sf00jwm9rkpk92x22y5rcd7oeydqhn5m` with positive cached-token telemetry.

## Refresh

The complete extraction refresh and cache-smoke procedure is documented in `tools/corpus/README.md`.
To recompute aggregates without network or model calls:

```bash
cd backend
PYTHONPATH=.. uv run python -m tools.corpus refresh \
  --database-url "$DATABASE_URL" --skip-harvest --skip-extraction
```

The historical cache name above is evidence for the completed run, not a reusable future default.
After its API-observed TTL expires, a future extraction refresh must create a new cache and pass the
one-call positive-cached-token smoke check before scaling.

## Known limitations

- Reddit reports are public anecdotal evidence, not Department of State policy. Trust tiers,
  source-kind credibility, recency weighting, and manual curation reduce but do not erase bias.
- Seven selected nonduplicate posts remain terminal failures after two extraction runs/four calls;
  six are off-scope or receipt edge cases, and one lacks any officer question or explicit outcome.
  They remain visible and audited rather than being padded with invented artifacts.
- Corpus-backed question release selection is an explicit main-thread integration step; loading v2
  rows does not silently retire the legacy planner release. The production data swap is complete;
  planner release selection remains downstream main-thread ownership.
- `migrate-import` allows a guarded retry only at an unverified failed `0005_corpus`; it refuses a
  verified corpus and every later revision. Import data and full verification share one transaction,
  so failed verification rolls back rows while leaving the schema at `0005` for retry.

## Completion evidence

### Shared completion gate

- Command: `make verify`
- Result: exit `0` on the frozen shared tree.
- Passed: Ruff checks; tools and backend Ruff format checks (53 and 202 files); ESLint; TypeScript;
  598 backend tests with 27 explicit environment skips; 158 tools tests; 242 frontend tests; the
  production Next.js build; and validation of all 35 infrastructure shell/workflow contracts.
- The separate corpus-owned gate remains 160 corpus tests plus nine PostgreSQL subtests, alongside
  the backend and frontend corpus-admin targets recorded above. `make verify` does not discover
  `tools/corpus/tests`, so both evidence sets are required and retained.

### Pinned snapshot and immutable image

- Snapshot URI:
  `gs://visavoice-gcp-project-user-docs/system/corpus/visavoice-corpus.json.gz`
- Snapshot SHA-256:
  `58e0d293e89fe260db02dd25a6780f75a42139bddc33cc61148520f5ff865974`
- Snapshot size / GCS generation: 16,893,852 bytes / `1784718509774150`.
- Image tag:
  `asia-south1-docker.pkg.dev/visavoice-gcp-project/visavoice/visavoice-corpus:m35-corpus-20260722t192409z-58e0d293`
- Artifact Registry OCI-index digest:
  `sha256:57abb08ef94e5c874f1328e74b5d9c9e90331db77156f15538caeb31e83d4e51`
- Cloud Run-resolved `linux/amd64` manifest digest:
  `sha256:73997658c21f88ecd11da3c9734af81cee997a9a559781f02ca2ab671b7b5ee5`
- The synthetic build context came from `git archive 5291d0a` plus only `tools/corpus/**`,
  `0005_corpus.py`, `models/corpus.py`, and the corpus-only model-registry imports/exports. Its
  deterministic file-manifest digest was
  `abe4c7fdb155f1e2fd6bbb2a37f14f8e939c0c5f04e9e6531fcb7e1dc0cea714`; Alembic reported
  `0005_corpus (head)`, Ruff check/format passed, and the built container's CLI smoke passed.

### Production migration, import, and atomic verification

- Cloud Run job / execution / region: `visavoice-corpus-import` /
  `visavoice-corpus-import-kmv5l` / `asia-south1`.
- Execution identity and network: `visavoice-seed@visavoice-gcp-project.iam.gserviceaccount.com`,
  direct VPC `visavoice-vpc`, subnet `visavoice-app`, private-ranges-only egress, and
  `DATABASE_URL=database-url:latest`.
- Execution result: `Completed=True`, one succeeded task, zero retries, exit `0`; started
  `2026-07-22T19:27:21.653146Z`, completed `2026-07-22T19:28:45.762011Z`.
- Alembic log: `Running upgrade 0004_judgment_reports -> 0005_corpus, Add the M3.5 Reddit corpus
  schema.`
- `migrate-import` result: `passed: true`, `revision_before: ["0004_judgment_reports"]`,
  `revision_after: ["0005_corpus"]`, `migration_action: "apply_corpus_revision"`, and
  `resume_guard: null`.
- Snapshot-declared and committed counts matched exactly:

| Table | Rows |
|---|---:|
| `ai_invocations` | 9,151 |
| `corpus_curation_events` | 0 |
| `corpus_era_metrics` | 2,264 |
| `corpus_extraction_runs` | 8,635 |
| `corpus_heuristic_evidence` | 1,720 |
| `corpus_heuristics` | 1,691 |
| `corpus_outcomes` | 1,381 |
| `corpus_pipeline_runs` | 14 |
| `corpus_posts` | 10,007 |
| `corpus_question_archetypes` | 2,513 |
| `corpus_questions` | 3,861 |
| `corpus_tips` | 3,182 |
| `question_bank_entries` | 2,700 |

- Atomic verifier: `passed: true` at `2026-07-22T19:28:41.172608Z` against database/user
  `visavoice` / `visavoice`; mode `atomic_import`; current revision `0005_corpus`; expected corpus
  revision present in Alembic history; no missing required tables or revision-resolution errors;
  all 52 checks passed; `failures: []`.
- The production import now satisfies the corpus data-swap obligation. Later migrations remain
  ordered `0005_corpus -> 0006_m35_runtime_truth -> 0007_m35_conflict_exposure -> 0008_m35_ds160`.

All nine `PRD-M3.5-CORPUS.md` exit conditions are met. This complete handoff and the isolated
`M3.5-Corpus` evidence ledger are included in the single scoped corpus completion commit.
