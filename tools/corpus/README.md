# VisaVoice corpus refresh

This tool turns public F1 interview experience posts into a provenance-carrying, tiered corpus.
Raw source caches stay under `tools/corpus/data/` and are ignored by Git. Production data lives in
the `corpus_*` tables created by Alembic revision `0005_corpus`.

## Cache smoke and one-command full refresh

From `backend/`, after the database is at revision `0005_corpus` or later:

```bash
export DATABASE_URL='postgresql+asyncpg://...'
export GOOGLE_API_KEY="$(gcloud secrets versions access latest \
  --project=visavoice-gcp-project --secret=google-api-key)"
export CORPUS_INVOCATION_ORG_ID='m1-demo-org'

# Required preflight. It creates the explicit cache, makes one real call, and
# fails if Gemini reports zero cached-content tokens.
PYTHONPATH=.. uv run python -m tools.corpus refresh \
  --database-url "$DATABASE_URL" \
  --max-extractions 1 --concurrency 1 --retry-failed \
  --minimum-question-archetypes 0

# Copy explicit_cache.name from the JSON above and reuse it for the complete
# relevance-selected corpus.
PYTHONPATH=.. uv run python -m tools.corpus refresh \
  --database-url "$DATABASE_URL" --retry-failed \
  --cached-content-name 'cachedContents/...'
```

The cache name is reusable only until the API-observed expiry time. A later extraction refresh
must create and smoke-test a fresh cache; do not copy the historical cache name from
`docs/corpus/HANDOFF.md` after its TTL has elapsed. Reaggregation-only refreshes do not use Gemini
and therefore do not require a live cache.

Defaults:

- sources: `r/f1visa`, `r/usvisascheduling`, and `r/visas`;
- full history from Reddit's epoch through the current time;
- four comment-preparation workers with Arctic Shift request starts still spaced at least 750 ms
  apart globally, so network wait overlaps without increasing service request frequency;
- 24 highest-scoring useful comments per selected post sent to extraction;
- Gemini `gemini-3.6-flash`, 32 bounded concurrent calls, one validation repair;
- one explicit 24-hour cached-content object containing stable system instructions and the schema
  reference; every call requires a positive `cached_content_token_count`;
- the pinned Gemini 3.6 Flash standard-tier pricing snapshot observed 2026-07-22 ($1.50/M input,
  $0.15/M cached input, $7.50/M output including candidate and thinking tokens, plus $1.00/M
  cached tokens/hour storage) persisted with each
  `ai_invocations` row; the CLI rejects model overrides so these rates cannot silently price a
  different model;
- a hard $500 lifetime extraction ceiling, with conservative per-post reservation shrinking each
  concurrent batch near the limit, and no usable-count early stop;
- minimum 75 question archetypes before aggregation is accepted.

Useful bounded invocations:

```bash
# Resume caches and claim the next 1,200 incomplete filtered posts.
PYTHONPATH=.. uv run python -m tools.corpus refresh \
  --database-url "$DATABASE_URL" --max-extractions 1200 \
  --cached-content-name 'cachedContents/...'

# Retry quarantined provider/validation failures explicitly.
PYTHONPATH=.. uv run python -m tools.corpus refresh \
  --database-url "$DATABASE_URL" --retry-failed \
  --cached-content-name 'cachedContents/...'

# Reaggregate already extracted data without network or model calls.
PYTHONPATH=.. uv run python -m tools.corpus refresh \
  --database-url "$DATABASE_URL" --skip-harvest --skip-extraction
```

## Rerun and idempotency behavior

1. Harvest is split into monthly JSONL files plus atomic state sidecars. Closed months are never
   fetched twice; the open month fetches only its delta. Torn trailing cache writes are repaired.
2. `corpus_posts` upserts on `(source_platform, source_id)`. A changed content hash returns the post
   to `pending`; unchanged content retains extraction state.
3. Extraction idempotency includes post content, model, prompt/schema version, and input hash.
   Successful identical work is skipped. A model or prompt change requeues old successes and
   removes stale artifacts. Failed attempts are quarantined unless `--retry-failed` is supplied,
   and every real model attempt is written to `ai_invocations`. Cache creation/reuse, name, TTL,
   cached tokens, and storage estimate are retained in invocation parameters. Production readback
   audits every invocation linked to each currently succeeded post's latest succeeded extraction
   run. Every backing attempt must use `gemini-3.6-flash`, carry the exact four-rate pricing
   snapshot, recompute to the logged token/storage charge, and show positive explicit-cache use.
   The latest completed extraction-bearing pipeline run is reported separately and must declare
   the smoke-created cache name in `source_config`, reuse that exact cache on every call, and have
   a valid same-name creation event before the scaled run began. With
   `--max-extractions`, posts outside the current
   prepared batch remain `skipped` as a resumable queue; rerunning advances by excluding already
   successful source IDs and preparing the next batch. Skipped rows are reported but never counted
   as processed. Production verification instead fails if any extraction rows remain `running`.
4. Raw artifacts for a changed post are transactionally replaced. Aggregates are recomputed from
   the current evidence set. Prior raw-to-aggregate assignments seed a global one-to-one identity
   match, so a new representative wording does not rekey an existing question or heuristic and a
   cluster split cannot reuse one ID twice. Before re-extraction deletes receipts, a bounded,
   collision-safe assignment history is retained in DB-owned post metadata. Manual deactivations,
   tier overrides, heuristic kills, and question-bank history therefore survive refreshes; merge
   conflicts inherit the safer inactive/killed/lower-tier state. Aggregate replacement is serialized
   with a PostgreSQL advisory transaction lock.
5. Question-bank projection preserves historical versions. Only the linked current version can be
   active, preventing fallback to an older wording after a superadmin deactivates an archetype.
6. Post-load provenance and table-wide PII audits are fail-closed: any finding marks the pipeline
   run failed and prevents it from becoming an exportable completed run.

## Trust and consumption contract

- `corpus_questions` and `corpus_heuristic_evidence` are raw, receipt-carrying observations.
- `corpus_question_archetypes` holds aggregate frequency, position, follow-up, and era structure.
- `corpus_heuristics.confidence_tier` is the effective tier. Only `high` and `medium` rows with
  `killed = false` may influence planner/officer/judge behavior. `low` is inspectable but inert.
- Question-bank v2 rows contain anonymized aggregate metadata only. Full URLs and quotes remain in
  corpus tables and must not be placed in model-visible `source_notes` or end-user output.
- "v2" names the corpus-backed metadata contract. A changed aggregate creates content version 3+
  under the same entry ID; the archetype must link to the latest version and only that version may
  be active. Snapshot export preserves those historical versions.
- The current planner has a separate release-selection integration seam. See
  `docs/corpus/HANDOFF.md` before swapping the stub bank.

## Privacy and content usage

The harvester removes Reddit author fields before caching. Persisted text is scrubbed for Reddit
usernames, email addresses, phone numbers, social handles/profile URLs, SSNs, passport/SEVIS/DS-160
identifiers, and labeled identity fields. Permalinks remain as provenance.

Corpus quotes are internal receipts. User-facing language must be aggregate and anonymized (for
example, "a widely reported refusal trigger"), never copied from a Reddit post.

Every refresh first reapplies the current deterministic scrubber to existing `corpus_posts` in one
transaction, before harvest or extraction selection. The rescrub updates the declared scrub version
and normalized content hash without requeueing posts or deleting extraction artifacts; it refuses
to run if any downstream corpus table already contains PII. The same maintenance step can be run
without harvest, model calls, or aggregation:

```bash
cd backend
PYTHONPATH=.. uv run python -m tools.corpus rescrub --database-url "$DATABASE_URL"
```

## Verification

The production readback is a read-only PostgreSQL transaction. It emits JSON and exits nonzero if
any mandatory invariant fails: the 1,000/75/20 corpus thresholds, current security questions,
the observed same-post two-security-question pattern, question/follow-up metadata, current
question-bank links, tips/outcomes, provenance, aggregate assignments, table-wide PII audit, era
metrics, current-post backing extraction runs and every params-linked extraction/repair invocation,
exact Gemini 3.6 pricing/cost/cache evidence, smoke-before-scale cache reuse, the hard $500
extraction cost ceiling, required tables, or the `0005_corpus` migration ancestry.
Provider attempts without trustworthy usage metadata retain their conservative admitted-cost
reservation in the pipeline ledger; verification counts those reservations against the ceiling.

```bash
cd backend
PYTHONPATH=.. uv run python -m tools.corpus verify --database-url "$DATABASE_URL"
```

Threshold flags exist for bounded local smoke inspection, but completion and production evidence
must use the defaults. The JSON includes the database name/user, active Alembic revision, table
counts, tier counts, cost totals, PII fields by table (never leaked values), checks, and failures.

## Snapshot export and production load

Exports use `corpus-snapshot.v2`, declare every table count, and carry a SHA-256 checksum over the
whole snapshot document. Export starts one `REPEATABLE READ, READ ONLY` transaction before the
first table query so concurrent refresh/curation cannot mix generations. Imports validate the
checksum and declared counts before writing, upsert in bounded 500-row batches, and compare every
imported table with a post-import database readback. Legacy v1 snapshots remain readable, but new
exports are always v2.

```bash
cd backend
PYTHONPATH=.. uv run python -m tools.corpus export \
  --database-url "$DATABASE_URL" \
  --output /tmp/visavoice-corpus.json.gz \
  --gcs-uri gs://visavoice-gcp-project-user-docs/system/corpus/visavoice-corpus.json.gz

# Import into a database whose schema already includes 0005_corpus or later.
PYTHONPATH=.. uv run python -m tools.corpus import \
  --database-url "$DATABASE_URL" \
  --input /tmp/visavoice-corpus.json.gz
```

The production Cloud Run load job uses `migrate-import`. This command is intentionally strict: it
downloads and validates the snapshot first and accepts only either (a) an initial database at
exactly `0004_judgment_reports`, where it applies only `0005_corpus`, or (b) a database at exactly
`0005_corpus` whose default preflight verifier explicitly fails, allowing guarded recovery from an
incomplete earlier attempt. It refuses an already verified `0005` corpus and every later revision.
The replacement import, exact count readback, and full invariant verifier share one transaction;
the command commits only when verification passes and otherwise rolls back the imported rows.

```bash
cd backend
PYTHONPATH=.. uv run python -m tools.corpus migrate-import \
  --database-url "$DATABASE_URL" \
  --revision 0005_corpus \
  --gcs-uri gs://visavoice-gcp-project-user-docs/system/corpus/visavoice-corpus.json.gz
```

## Developer checks

```bash
cd backend
PYTHONPATH=.. uv run python -m unittest discover -s ../tools/corpus/tests -v
PYTHONPATH=.. uv run pytest ../tools/corpus/tests/test_extraction.py -q
PLANNER_TEST_DATABASE_URL="$DATABASE_URL" PYTHONPATH=.. \
  uv run pytest ../tools/corpus/tests/test_db_postgres.py -q
uv run pytest tests/test_corpus_admin_api.py -q

cd ../frontend
npm test -- tests/admin-corpus.test.ts tests/corpus-admin-api.test.ts
npm run lint
npx tsc --noEmit --pretty false
```

The repository-wide completion gate remains `make verify`, run once after the real corpus has been
loaded and audited.
