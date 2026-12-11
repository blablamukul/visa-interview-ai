# Sub-PRD — VisaVoice Corpus Builder (M3.5 partner thread)

**Version:** 1.0 · **Date:** 2026-07-22 · **Status:** Approved for build
**Owner:** Mukul · **Builder:** a dedicated fresh Codex thread (gpt-5.6-sol), spawned by the M3.5 main thread, working in the same worktree on `main`.
**Parent document:** `PRD-M3.5.md` (§7). Read its §0.1 (operating environment) and §0.2 (development efficiency) — both apply to you verbatim.

You own this workstream **end-to-end and autonomously**: harvest → extract → aggregate → load → document. You do not need to consult the main thread except through the contract in §5. `[MANDATORY]` / `[AGENT DISCRETION]` markers work as in the parent PRD; you are trusted to solve unspecified problems yourself and record significant choices as ADRs in `docs/decisions/`.

---

## 1. Mission

VisaVoice simulates US F1 visa interviews. Its officer, planner, and judge must be grounded in *reality*, and the densest public record of real F1 interviews is Reddit: thousands of experience posts with near-verbatim transcripts, outcomes, self- and community-diagnosis of refusals, and high-quality preparation tips. Your job: turn that record into a structured, provenance-carrying, confidence-tiered corpus in the production database that the interview brain consumes.

Three kinds of knowledge live in these posts, and you extract all three:

1. **What officers ask** — questions, phrasings, ordering, follow-up chains.
2. **How officers judge** — recurring links between answer patterns and outcomes. Canonical example: an MBA applicant with ~9 years' experience answers "I'll build a business back in India" and is refused — the community reads stated entrepreneurship intent as an immigrant-intent signal for high-work-experience profiles. Single anecdotes are folk wisdom and may be wrong; your aggregation layer (§3.3) is what separates signal from noise.
3. **How applicants should answer** — tips and answer patterns (stored for a later drill-mode milestone; not consumed in M3.5).

## 2. Sources `[MANDATORY choices, DISCRETION in mechanics]`

- **Primary — Arctic Shift** (`https://github.com/ArthurHeitmann/arctic_shift`, web tool at `arctic-shift.photon-reddit.com`): complete Reddit dumps through 2026 plus a free no-auth API; supports pulling a subreddit's full post+comment history. Use it for bulk harvest. Be a good citizen of a free academic service: modest concurrency, resumable downloads, cache raw data locally under `tools/corpus/data/` (gitignored) so you never re-fetch.
- **Subreddits:** `r/f1visa`, `r/usvisascheduling`, `r/visas`, plus any others your exploration shows are dense in F1 interview experiences (e.g., India-focused study-abroad subs). Full history, but note the era-weighting rule in §3.3 — recent years matter most; pre-2020 material is context, not guidance.
- **Freshness layer (optional):** the official Reddit API (free script-app tier, 100 req/min OAuth) for the most recent weeks that dumps haven't caught up to. Run it **only if** Reddit credentials are present in the environment/Secret Manager; their absence must not block completion.
- **Optional bonus:** YouTube visa-experience video transcripts via transcript APIs, if cheap to add. Same schema, `source_platform` field distinguishes.
- **Extraction model:** Gemini Flash-class via the project's existing model-invocation patterns (`ai_invocations` logging included). Batch/parallelize; total extraction cost target is trivial (well under $50 — if you're projecting more, your filtering is too loose).

## 3. Pipeline

### 3.1 Harvest & filter `[AGENT DISCRETION]`

Pull full histories, then filter to relevance (keyword/classifier pass: interview experiences, question compilations, tips, refusal analyses, officer/ex-officer AMAs). Expect low-thousands of usable posts. Store raw posts+comments locally; load the filtered set into `corpus_posts` with metadata (subreddit, permalink URL, created date, score, comment count) and a `post_type` tag used for **weighting, not routing**: `interview_experience`, `tips`, `question_compilation`, `rejection_analysis`, `officer_ama`, `discussion`. An ex-consular-officer AMA is gold-tier; tag it so.

**PII rule `[MANDATORY]`:** store permalink URLs for provenance, but do not persist Reddit usernames or other personal identifiers in the corpus tables; strip them from stored text where they appear.

### 3.2 Extraction `[MANDATORY structure, DISCRETION in prompts]`

One structured-output extraction pass per post (post + top comments together — comments carry the diagnoses). A single post may emit artifacts of **all** types:

- **`corpus_questions`** — `{canonical_question, phrasing_variants[], topic, typical_position (opener|mid|closer), followup_of (question ref, for chains), consulate?, post_date, source_post}`. Follow-up chains come free from extraction order: record what was asked after what.
- **`corpus_heuristics`** — `{claim, direction (raises|lowers approval odds), topic, profile_conditions (structured: degree level, work-experience band, funding type, etc.), trigger_pattern (what in an answer activates it), source_kind (officer_stated | ama_expert | commenter_diagnosis | op_self_diagnosis), evidence_quotes[], post_outcome, source_post}`.
- **`corpus_tips`** — `{advice, topic, applies_to_profile, quality_signals (score, author credibility markers), evidence_quotes[], source_post}`.
- **`corpus_outcomes`** — per experience post: `{profile_sketch, consulate, interview_month, outcome (approved|refused_214b|refused_other|ap), refusal_reason_stated?, security_questions_present (bool), duration_hint?, source_post}`.

Every artifact carries provenance (source post URL + supporting quote). Nothing enters the corpus without a receipt — same principle as the app's case-file claims.

### 3.3 Aggregation & trust `[MANDATORY]`

- **Questions:** cluster phrasing variants into canonical archetypes with frequency weights, position distributions, and follow-up-chain statistics (for each archetype: the distribution of what was asked next). This becomes question bank v2.
- **Heuristics:** aggregate identical/near-identical claims across posts into one heuristic with `corroboration_count`, direction consistency, and a **confidence tier**: `high` (many corroborations, consistent direction, includes officer_stated/ama_expert sources) · `medium` · `low/anecdotal`. Source-kind credibility ordering: officer_stated ≥ ama_expert > commenter_diagnosis > op_self_diagnosis. **Only `high` and `medium` tiers may drive planner/officer/judge behavior**; `low` is stored, visible in superadmin, inert.
- **Era weighting:** all aggregates carry date structure; recent ~2 years dominate weights. Compute per-era views of outcome base rates and question frequencies (the two-security-questions pattern is recent and must show up as such; 2019 folk wisdom must not shape a 2026 officer).
- **Curation surface:** expose the corpus tables through the existing superadmin panel patterns so the owner can inspect, promote/demote tiers, and kill bad heuristics by hand. `[AGENT DISCRETION]` on UI depth — a functional table view with edit actions suffices; this is an internal tool.

### 3.4 Load `[MANDATORY]`

- Corpus lives in production Postgres in `corpus_*` tables. **Your first deliverable** is the Alembic revision creating them — commit it early and record the revision ID in `docs/corpus/HANDOFF.md` so the main thread chains its migrations after yours (see §5).
- Wire question archetypes into the versioned question-bank structure as **v2 entries** with the new metadata (frequency, position, chains, source), following the existing question-bank conventions so the superadmin editor keeps working.
- Content-usage rule `[MANDATORY]`: corpus text is internal grounding material. The app must never republish Reddit content verbatim to end users; user-facing language derived from heuristics is aggregate and anonymized ("a widely reported refusal trigger"), per parent PRD §6.3.

## 4. Boundaries

- You own `tools/corpus/**` (pipeline code), the `corpus_*` tables + their migration, question-bank v2 data loading, the superadmin corpus views, and `docs/corpus/**`. You do not modify planner/officer/judge/runtime code — the main thread consumes your data through the schemas above. If you believe a schema change is needed after the main thread has started building against it, record the proposal in `HANDOFF.md` rather than changing it unilaterally.
- Commit and push to `main` like any other workstream; keep commits scoped to your owned paths so the two threads never conflict.

## 5. Handoff contract `[MANDATORY]`

Maintain `docs/corpus/HANDOFF.md` from day one:

- **Immediately after the migration lands:** status `in_progress`, migration revision ID, schema summary, stub-consumption notes for the main thread.
- **Progress updates** at each pipeline stage completion (harvested N posts, extracted N artifacts, aggregation done…) — cheap one-line appends, so the main thread can see momentum without asking.
- **When completely done** (every §6 condition met): flip status to `complete` with final counts, known caveats/limitations, and how-to-consume notes (example queries, tier semantics, refresh instructions). Committing that flip **is** the notification — the main thread polls this file at its Phase C integration point and will defer final Phase C acceptance until it reads `complete`.

## 6. Exit conditions `[MANDATORY]`

This sub-PRD is **done** when all of the following are true and evidenced in `docs/corpus/HANDOFF.md` (with pipeline run evidence in `docs/progress.md` under an "M3.5-Corpus" section, per repo convention):

1. Full history of the chosen subreddits harvested via Arctic Shift, filtered, and loaded into `corpus_posts` — at minimum **1,000 usable experience-bearing posts** processed through extraction (if the real yield is lower after honest filtering, document the actual number and why; do not pad with junk).
2. Question bank v2 loaded: at least **75 canonical question archetypes** with phrasing variants, frequency weights, position data, and follow-up-chain statistics, including the current-era security/harm screening questions with real observed phrasings.
3. Heuristics aggregated and tiered, with at least **20 medium-or-high-tier heuristics** carrying structured profile conditions and trigger patterns (the entrepreneurship/immigrant-intent pattern should emerge naturally if the data supports it — do not hardcode it).
4. Tips and outcomes tables populated; per-era outcome base rates computable by query.
5. Every artifact provenance-complete (permalink + quote); zero Reddit usernames persisted; extraction costs logged via `ai_invocations`.
6. Superadmin curation surface functional (inspect, tier-edit, kill).
7. The pipeline is **rerunnable**: documented one-command refresh (`tools/corpus/README.md`) that re-harvests deltas and re-aggregates without duplicating artifacts — the schema carries `harvest_date`/source keys to make this safe. (Scheduled automation is explicitly out of scope; rerunnability is in.)
8. Targeted tests for the pipeline's parsing/aggregation logic pass; you have run the repo's full verify gate once at completion (not per-iteration — parent §0.2 applies to you too).
9. `HANDOFF.md` flipped to `complete` and committed.
