# PRD — VisaVoice M3.5: Real-User Hardening, Brain, Face & DS-160

**Version:** 1.0 · **Date:** 2026-07-22 · **Status:** Approved for build
**Owner:** Mukul · **Builder:** Codex (gpt-5.6-sol, ultra reasoning, sub-agents enabled)
**Base document:** `PRD.md` (v1.0). Where this document conflicts with `PRD.md`, **this document wins**. Where this document is silent, `PRD.md` and existing repo patterns govern.

---

## 0. How to read this document

- `[MANDATORY]` — build exactly as specified. These encode product decisions settled after the first real-user test. Not open for reinterpretation.
- `[AGENT DISCRETION]` — the outcome is specified; the approach is yours. You are a strong engineer running with sub-agents: choose well, record significant choices as ADRs in `docs/decisions/` (continue the existing numbering).
- **Trust clause:** this PRD gives precise guidance because the failures it fixes were precisely diagnosed. It does not attempt to pre-solve every implementation problem. When you hit something this document doesn't cover, do not stall or guess at the owner's intent from thin air — reason from the product goals in §1, decide, document, and move. You are trusted to innovate.

### 0.1 Operating environment `[MANDATORY]`

- Work directly on `main`. You have full authenticated CLIs: `git`, `gh`, `gcloud` (project `visavoice-gcp-project`), and all secrets via Secret Manager. Deploy, test in production, and iterate as you see fit.
- Spawn sub-agents freely. Additionally, §7 requires you to hand one workstream (the corpus builder) to a **separate fresh Codex thread** — the protocol is in §7.2.
- Documentation follows the M1–M3 pattern exactly: `docs/progress.md` is the evidence ledger (checkbox + Evidence lines, items checked only after the stated command or observation succeeded); significant decisions become numbered ADRs in `docs/decisions/`.

### 0.2 Development efficiency `[MANDATORY]`

M1–M3 development wasted large amounts of time running the full verification suite after every small change. That stops. Work smart:

- **During iteration:** run only the tests for the module you touched (single test file or `-k` pattern). Use the running local stack (`docker compose` Postgres/Redis + `local_main`) — do not rebuild containers or redeploy to test a Python or TypeScript change.
- **At gates only:** the full `make verify` suite, container smoke, and deployed verification run at exactly three moments: (1) a phase's exit checklist, (2) before any production deploy, (3) final M3.5 closeout. Never in between.
- **Reuse fixtures:** `backend/backend/scripts/m3_fixture.py` and the voice-harness seeds exist so you don't need live model calls to test plumbing. Prefer harness replay and recorded/canned model outputs during iteration; hit live models only when the behavior under test is the model interaction itself.
- **Batch deploys:** accumulate a phase's changes and deploy once per phase (plus at closeout), not per fix. CI runs the full suite on push — that is your regression net; don't duplicate it locally.
- **Time-box debugging:** if a diagnosis loop exceeds ~30 minutes without progress, write down the hypothesis state, move to another task, return fresh.

---

## 1. Why M3.5 exists

M3 shipped, and the first end-to-end test with a real F1 applicant (Sujal Kumar) exposed that the product fails its own bar. Forensic analysis of both his interview recordings (Gemini-3.6-flash diarization of the separated, time-aligned officer/caller WAVs) established:

1. **The turn-taking engine talks over the applicant almost every turn.** Nine overlap/cut-off events in one 151-second session; the officer began its next question ~1s before the applicant finished nearly every time, once **repeated a question verbatim while the applicant was actively answering it**, and delivered the final verdict while he was mid-sentence.
2. **The transcript of record is fabricated in places.** The only transcript source is Gemini Live's built-in side-channel transcription (`backend/backend/app/realtime/bridges/gemini.py:208`). It hallucinated "fit at NC State's MFM program" into Spanish ("Me hacen programa a"), misattributed applicant speech to the officer during overlaps, and persisted officer text whose audio was never played (generated-then-cancelled turns).
3. **A phantom discrepancy trap fired in both interviews.** Extracted loan value and the user's manual value were both ₹78 lakh, yet the officer asked *"Your sanction letter shows ₹78 lakh, but you previously stated ₹78 lakh… why did your answer change?"* Root causes (all three must be fixed, see §3.3): gap-fill saves never link back to the extracted claim; value comparison is string-based and unit-blind; the planner fires a hardcoded trap archetype without checking the values actually differ.
4. **Both officers spoke a verdict aloud ("Your visa is approved") while one report said refused (43, 214(b)).** The applicant's answers were independently assessed as strong; the refusal was manufactured by our own bugs, and the judge additionally penalized system artifacts (barge-in glitches, corrupted ASR) as if they were applicant performance, and invented a contradiction between "Patna, Bihar" and "family based in Delhi NCR."
5. **Two different personas produced byte-identical questions** (8 of 9 identical): the planner is a deterministic question-bank lookup, prior `questions_asked` are loaded but never used, and the persona changes only the opener and pacing.
6. **The UI failed a technically-capable real user:** unclear field semantics (his passport has a given name and *no surname*), no way to jump between the nine Fill-gaps sections, no discoverable history of interviews/reports, an opaque conflict UI that hides the competing values and their sources — while the backend already stores document IDs, page numbers, and verbatim extraction text for every claim.
7. **The interview content is not grounded in reality.** Real applicants prepare from Reddit's dense corpus of real interview transcripts, outcomes, and tips. Our invented questions ("what salary do you expect") feel off; the current-era pattern of two security/harm questions is absent; and nuanced adjudication signals (e.g., "I'll start a business back home" reading as immigrant intent for high-work-experience applicants) don't exist anywhere in the system.

Forensic reference material (read-only; no obligation to re-run anything against these): case file `86cd13ff16b74ae698e1a5c3ce666644`, sessions `009d951c092e4b2daf2fbf547bdac9bd` (Neutral) and `2fb3797503674e82a5e9e8d64554dfd9` (Strict), audio at `gs://visavoice-gcp-project-session-audio/sessions/{session_id}/`.

**M3.5 in one line:** make the officer stop talking over people and stop lying, make every datum in the UI show its receipts, replace the question lookup-table with a corpus-grounded dynamic brain, give the product a face worthy of it, and add the DS-160 layer that legitimizes discrepancy detection.

### 1.1 Phase structure `[MANDATORY sequence]`

| Phase | Name | Contents |
|---|---|---|
| A | Runtime & Truth | §3 — turn-taking, transcript of record, phantom conflicts, verdict, judge |
| B | Transparency & IA | §4 — provenance, conflict UI, intake mental model, tooltips, history |
| C | Brain | §5–§7 — dynamic planner, live officer behavior, judge grounding, corpus |
| D | Face | §8 — full design revamp |
| E | DS-160 | §9 — structured form, import, reconciliation |

Phases execute A → B → C → D → E. The corpus partner thread (§7.2) is spawned **at the start of Phase A** so it runs concurrently with A/B and is ready when C needs it. Within a phase, parallelize with sub-agents at will.

---

## 2. Global product decisions settled in M3.5 `[MANDATORY]`

These override anything contrary in `PRD.md`:

1. **The officer speaks the verdict aloud.** Real officers announce the outcome at the window; suppressing it fought both realism and the model. The prohibition in `PRD.md` §8 and in `BASE_OFFICER_RULES` (`backend/backend/app/planner/prompt.py`) is repealed. The spoken verdict and the report verdict MUST agree (§3.4).
2. **Traps are silent-by-default.** Discrepancy traps arm only for high-confidence, semantically-verified, *unresolved* conflicts that the user has already been shown in the UI and left unresolved. Most careful applicants will never hit one, and that is correct behavior. The interview's core value is realistic, profile-specific grilling — not gotchas.
3. **The transcript of record is produced post-session from the separated audio channels**, not from the live model's side-channel transcription (§3.2).
4. **Nothing user-visible asserts a fact without provenance.** Every extracted value shows its source document, page, and verbatim text; every conflict shows all competing values and where each came from; every report finding cites a playable transcript moment (already required) and, where applicable, its corpus grounding tier (§6.3).
5. **"Consular Modernism" is retired as the aesthetic direction.** Phase D (§8) defines its successor. The *rigor* of `PRD.md` §14 (token discipline, motion system, accessibility, responsiveness) survives; the visual direction does not.

---

## 3. Phase A — Runtime & Truth

### 3.1 Turn-taking and interruption integrity `[MANDATORY]`

The single worst defect. Fix the endpointing so the officer does not systematically begin speaking ~1s before the applicant finishes.

- Diagnose the commit-too-early behavior in the LocalTurnEngine / Smart Turn integration (thresholds, silence-endpoint fallback, pre-roll handling) and the interruption engine's arbitrary firing. `[AGENT DISCRETION]` on the mechanics; the outcome is not negotiable:
  - In a scripted voice-harness run with realistic answer pacing, officer speech onset must not overlap applicant speech except when the interruption engine **deliberately** fires.
  - Deliberate interruptions must honor the persona's advertised patience budget (a persona advertising ~11s of patience must not cut in at ~6s).
  - The officer must never re-ask a question it already asked because turn state got confused (the verbatim-repeat-mid-answer bug).
- Add a harness assertion for overlap: from the time-aligned recorded channels, compute overlap segments and fail the gate if unplanned overlap exceeds a small tolerance (~250ms of incidental overlap per session is human-plausible; 9 multi-second overlaps is not). `[AGENT DISCRETION]` on exact thresholds; record them in an ADR.

### 3.2 Transcript of record `[MANDATORY]`

- After session end, transcribe **each channel independently** (caller.wav 16kHz, officer.wav 24kHz — already persisted, time-aligned, identical durations) with a proper STT engine, then merge chronologically by word timestamps into the canonical transcript.
- Engine `[MANDATORY]`: **gemini-3.6-flash** via a standard synchronous `generateContent` call immediately after session end, both channels as labeled audio parts in one request — the owner-validated approach; see the forensic analyses referenced in §1. Explicitly NOT the Gemini Batch API (its up-to-24h turnaround would break the ≤60s report deadline) and NOT the Live API. Prompt it for the finest timestamps it will emit (per-word where possible, else short segments) plus overlap annotation, and prompt-boost domain vocabulary so `lakh`, `crore`, `I-20`, `DS-160`, `SEVIS`, `214(b)`, university names, and Indian place names survive transcription. Cost per 3-minute session must stay trivial (< ₹5). Replay anchors use the finest granularity the engine returns; second-level anchors are acceptable. Escape hatch `[AGENT DISCRETION]`: only if measured accuracy or timestamp quality materially fails the §3.5 judge or replay UX, you may add a dedicated aligner or STT fallback — and it must run on Gemini or Google Cloud (e.g., Cloud Speech-to-Text/Chirp, which has word-level timestamps and bills to this GCP project). Billing constraint: the owner has Gemini/GCP credits only — never introduce third-party paid APIs (Deepgram, AssemblyAI, etc.) anywhere in M3.5 without explicit owner approval. Document the fallback evidence in an ADR first.
- The judge, the report, and all replay links consume ONLY this transcript. Word timestamps drive the report's playable moments (this is an upgrade to existing replay precision — keep the existing contract, improve the anchors).
- Overlap structure (who talked over whom, with timestamps, derived from the two channels) is attached to the transcript as data. The judge receives it (§3.5).
- Live captions during the interview: demote to clearly-best-effort or remove entirely. `[AGENT DISCRETION]` — note that the consulate window has no subtitles, so hiding them is arguably *more* realistic; if kept, they must be visually marked as live/draft and must never be confused with the transcript of record.
- Live-path hygiene regardless: officer turns whose audio was cancelled by barge-in must be persisted as `cancelled` with the unplayed text flagged, never rendered as spoken dialogue.

### 3.3 Phantom-conflict chain `[MANDATORY]` — all three layers

1. **Frontend linking:** `createGapFieldUpdate` (`frontend/components/intake/intake-state.ts:984`) sends no `resolves_claim_ids`, `entity_key`, or `currency`, unlike the Review path (`intake-state.ts:975`). Fix: every gap-fill save that touches a field with existing extracted claims must link them via `resolves_claim_ids` (and carry entity/currency), so confirming or refining a prefilled value registers as **resolution**, not as a competing claim.
2. **Semantic value equality:** `_normalized_value` (`backend/backend/app/case_intake/claims.py:533`) is string-based and unit-blind — "₹78 lakh" ≠ "7800000". Replace with semantic normalization for monetary fields: parse Indian units (lakh/L/lac, crore/Cr), currency symbols and codes, digit grouping; compare canonical (amount, currency) pairs. Non-monetary fields get sensible equivalents (case/whitespace/punctuation folding stays). Two claims that are semantically equal must never form a conflict.
3. **Planner sanity gate:** the hardcoded `planted_financial_conflict` archetype (`backend/backend/app/planner/context.py:122`) fires on any unresolved loan conflict without verifying the values differ. Under §2.2 the entire trap path is rebuilt in Phase C, but the sanity invariant lands now: **no trap may ever be generated whose competing values are semantically equal.** Enforce this in code, not in a prompt.

### 3.4 Verdict integrity `[MANDATORY]`

- The officer announces the verdict in-character at session end (approval or a 214(b)-style refusal), consistent with how real interviews conclude.
- The spoken verdict and the report verdict MUST be the same verdict. Mechanism `[AGENT DISCRETION]`; two viable shapes: (a) a fast pre-verdict judgment call before the closing turn whose output binds both the officer's closing line and the report, or (b) capture the officer's spoken verdict as structured data and constrain the judge's verdict to it, with the report explaining the *why* and the readiness score remaining fully independent. Whichever you choose, an inconsistent pair must be structurally impossible, not prompt-discouraged.
- The judge/report pipeline keeps its depth: score, findings, transcript-pinned evidence — none of that is diluted by the verdict binding.

### 3.5 Judge robustness `[MANDATORY]`

- The judge consumes the §3.2 transcript of record plus session-event annotations: forced officer interruptions, barge-ins, cancelled turns, overlap segments.
- **System artifacts must not cost the applicant points.** Interruptions the engine initiated, corrupted/garbled segments, and overlap confusion are excluded from performance assessment; garbled segments are flagged in the report as audio issues, not scored.
- Contradiction findings require claim-level evidence: the judge may only assert a contradiction between two specific quoted statements/values that are actually incompatible. "Patna, Bihar" (applicant's origin) vs "family based in Delhi NCR" (where his family lives) is the canonical false positive — encode it as a regression test case for the judge prompt/validator.

### Phase A exit checklist

- [ ] Harness run with realistic pacing: zero unplanned overlap beyond tolerance; deliberate interruption honors persona patience; no verbatim re-asks.
- [ ] A completed session produces a merged, word-timestamped transcript of record from both channels; judge and report consume it; a session containing a barge-in shows the cancelled officer turn correctly flagged.
- [ ] Case with identical extracted+manual loan values (any formatting: "₹78 lakh" vs "7800000") produces zero conflicts and zero traps; gap-fill confirmation of a prefilled value creates a resolving claim.
- [ ] A full interview ends with a spoken verdict; the generated report carries the same verdict.
- [ ] Judge regression set passes: system-artifact session not penalized for artifacts; Patna/Delhi-NCR case yields no contradiction finding.
- [ ] Full `make verify`, deploy, `docs/progress.md` M3.5-A section with evidence.

---

## 4. Phase B — Transparency & IA

### 4.1 Provenance everywhere `[MANDATORY]`

The backend already persists document ID, page number, and verbatim extraction context for every extracted claim (all 22 of the real test user's claims had page numbers). Surface it:

- Every prefilled/extracted value in Review and Fill-gaps renders a source chip: document display name + page (e.g., "Loan sanction note · p.2"), expanding to the verbatim extracted text, with a link/action to view that document page.
- Manually entered values are labeled as such ("You entered this during gap filling").

### 4.2 Honest conflict UI `[MANDATORY]`

- A conflict renders **all competing values side by side**, each with its full provenance (document+page+quote, or manual-entry origin), and a one-tap resolution that writes the resolving claim.
- "Review differences" appears **only** when a genuine (semantic, per §3.3.2) disagreement exists. Zero conflicts → the stage is skipped/invisible.

### 4.3 Intake mental model `[MANDATORY]`

- One sentence, stated on-screen and reflected in stage naming: **"We read your documents → you confirm what we read → you fill what documents can't tell us."** Rename stages accordingly (e.g., *Upload & extract* → *Confirm extracted details* → *Complete your profile*). Kill the Upload/Extracting/Review/Fill-gaps/Review-differences naming soup; the user must always know which of the three mental stages they're in and why.
- Copy tone per `PRD.md` §14.6.

### 4.4 Section navigation `[MANDATORY]`

- The nine Fill-gaps sections become a clickable sub-navigation (visible on desktop, accessible drawer/accordion pattern on mobile) with per-section completion state. Back/Next survives but is never the only path.

### 4.5 Field specification layer `[MANDATORY]`

Every intake field gets a spec surfaced as an inline tooltip/helper: **what we want · exact expected format · one worked example · which document (and later DS-160 field) it corresponds to.** Beyond tooltips, these fields are restructured:

- **Name:** replace any generic "Full name" with passport-semantic **Given name(s)** + **Surname** fields, surname explicitly optional with helper "Leave blank if your passport shows no surname" (common on Indian passports). Store both; never force concatenation ambiguity again.
- **Education loan:** currency + **sanctioned amount** and **disbursed amount** as separate fields; unit-tolerant input (accepts "78 lakh", "₹78,00,000", "7800000" — normalized per §3.3.2).
- **Co-signer:** legal name + relationship as separate fields.
- **Sponsor, liquid funds, other applications, social handles, test scores:** same treatment — decomposed where ambiguous, spec'd everywhere. `[AGENT DISCRETION]` on the full field census; the bar is that a first-time real applicant never has to guess what a field wants.

### 4.6 History `[MANDATORY]`

- List API + UI: all past interview sessions and reports for the signed-in user (date, persona, duration, score, verdict, links to report and replay). Discoverable from the dashboard's primary navigation. Report URLs stop being secret knowledge.

### Phase B exit checklist

- [ ] Every extracted field in the deployed intake shows source chip with page + verbatim text; manual values labeled.
- [ ] A genuinely conflicting case shows side-by-side provenance UI; a clean case never sees conflict UI.
- [ ] Stage naming/copy reflects the three-stage mental model; nine sections directly navigable with completion state.
- [ ] Name/loan/co-signer restructures live; every intake field has the four-part spec.
- [ ] History page lists sessions + reports; deployed E2E (signup → intake → interview → report → history) passes.
- [ ] Full verify, deploy, ledger evidence.

---

## 5. Phase C part 1 — The dynamic planner `[MANDATORY]`

Kill the lookup table. The current planner deterministically maps case archetypes → fixed bank entries, which produced byte-identical interviews across personas. Rebuild plan generation:

- **The plan is coverage goals, not a script.** A plan specifies: risk areas to probe (ranked, derived from the case file + matching corpus heuristics §7), persona style parameters, time budget, opening, closing behavior, trap directives (only under §2.2 conditions), and **exclusions** — the questions asked in the applicant's prior sessions (`questions_asked` is already persisted and loaded; it must now actually constrain generation).
- **Question language is composed fresh per session** by the planner LLM, grounded in the corpus question bank (real phrasings, frequency weights, follow-up chains) with sampling/temperature such that two plans for the same profile differ meaningfully in question selection, order, and wording while both covering the profile's risk surface. Add a plan-diversity check to the acceptance path: two consecutive plans for the same case+different personas must not share more than a small fraction of near-identical questions (`[AGENT DISCRETION]` on the similarity metric; record in ADR).
- **Persona differentiation is substantive:** per-persona probe-area weighting (e.g., Strict leans finances/intent, Neutral leans academics/plans), pacing, follow-up appetite — not just a different opener.
- **Current-era patterns from the corpus** are represented — notably the two security/harm screening questions now standard at Indian posts, phrased as the corpus actually records them, not as we imagine them.
- Until the corpus partner thread delivers (§7.2), build against the corpus schema with a small hand-seeded stub bank; the swap must be a data change, not a code change.

## 6. Phase C part 2 — Live officer behavior & judge grounding

### 6.1 Interruptions: engine decides *when*, model decides *what* `[MANDATORY]`

- The runtime interruption engine remains the deterministic authority on *when* an interruption is permitted or forced (persona patience budget, rambling detection, time budget). It stops supplying canned content.
- When an interruption fires, the officer model composes the utterance **in reaction to what the applicant was actually saying**: redirect ("I didn't ask how long you were there — I asked what you did"), challenge a vague phrase, or demand the number being avoided. Never restart the scripted question after cutting someone off.

### 6.2 Follow-ups `[MANDATORY]`

- The officer is instructed and budgeted to ask 1–2 contextual follow-ups per topic before moving on, guided by the corpus follow-up chains and the plan's risk areas. An officer that never reacts to answer content is a Phase C failure regardless of what else works.
- **Heuristic trigger patterns** (§7 corpus) matching the applicant's profile are injected into the officer's context as things to *react to* — e.g., for a high-work-experience applicant, an answer signaling entrepreneurship-in-home-country triggers sharpened follow-up pressure and weighs on the verdict, mirroring reported real-officer behavior.

### 6.3 Judge grounding `[MANDATORY]`

- The judge's rubric consumes corpus heuristics: findings about answer *content* cite the matched heuristic with honest corroboration language — "a widely reported refusal trigger" vs "occasionally reported" — per the corpus corroboration tiers. No verbatim Reddit content is shown to users; grounding language is aggregate and anonymized.
- Tips artifacts (§7) are **stored but not surfaced** in M3.5 — they are drill-mode fuel for a later milestone.

### Phase C exit checklist

- [ ] Two deployed interviews on the same case with different personas: meaningfully different questions (diversity metric passes), different probe emphasis, zero repeats of prior-session questions.
- [ ] Security-question pattern appears with corpus-sourced phrasing.
- [ ] Forced interruption produces a contextual reaction referencing the applicant's actual words (harness-verifiable with scripted ramble content).
- [ ] At least one follow-up chain observed per interview reacting to answer content.
- [ ] Clean case: zero traps. Genuinely-conflicted case (user shown conflict, left unresolved): trap fires with semantically-differing values quoted correctly.
- [ ] Report findings carry corroboration-tiered grounding language where corpus heuristics matched.
- [ ] Corpus integrated (or stub-swap point proven + corpus swap completed when partner thread delivers — see §7.2 for the deferral rule).
- [ ] Full verify, deploy, ledger evidence.

## 7. Phase C part 3 — The corpus

### 7.1 What and why

All realism in Phase C is grounded in a corpus of real F1 interview experiences harvested from Reddit: real questions with frequencies and follow-up chains; adjudication heuristics (answer patterns → outcomes, e.g., the entrepreneurship-signals-immigrant-intent pattern); high-quality tips; and outcome base rates per era. Design details, schemas, trust tiers, and pipeline stages live in the sub-PRD: **`PRD-M3.5-CORPUS.md`**.

### 7.2 Partner-thread protocol `[MANDATORY]`

- At the **start of Phase A**, spawn a fresh Codex thread in this same worktree and hand it `PRD-M3.5-CORPUS.md` as its complete instruction set. It owns the corpus end-to-end: harvest → extract → aggregate → load → document.
- Coordination contract between the two threads:
  - The corpus thread **owns** everything under `tools/corpus/` and the `corpus_*` database tables. It creates its own Alembic revision for those tables **early** (first deliverable), then tells the main thread the revision ID so the main thread chains later migrations after it. Neither thread edits the other's files.
  - The corpus thread reports status by maintaining `docs/corpus/HANDOFF.md` (status: `in_progress` → `complete`, plus counts, caveats, and how-to-consume notes). It updates this file and commits when **completely done** per its own exit conditions.
  - The main thread builds Phase C against the schema + stub bank and checks `HANDOFF.md` at Phase C integration time. If the corpus isn't complete yet, the main thread proceeds with the stub through Phase C development, continues to Phase D, and performs the corpus swap + Phase C final acceptance when the handoff flips to complete. Do not block; do not abandon the swap either — Phase C's exit checklist is not fully checkable until real corpus data is in.

---

## 8. Phase D — Face: the design revamp

"Consular Modernism" is retired. The replacement direction is **"Case File & Window"**. This section is written as an executable specification: follow it precisely. Where a value is given, use it; where a pattern is described, implement that pattern, not a generic substitute. `[MANDATORY]` throughout except where marked.

### 8.1 Concept

The product inhabits two deliberately contrasting worlds sharing one token system, so it feels like one object with two moods — not two apps:

- **The Case File** — landing, login, intake, dashboard, history, and the report *body*. The world of preparation: calm, paper-warm, editorial, typographic. The metaphor is a meticulously kept dossier: ruled lines, file tabs, stamped statuses, marginal annotations.
- **The Window** — pre-interview room, live interview, processing, and the verdict reveal. The world of the moment: dark, cinematic, stripped. The metaphor is the consulate counter at the decisive minute: one point of light, no chrome, nothing to click that doesn't matter.

### 8.2 Foundations

**Typography.** Self-host all fonts (no CDN calls). Three faces, no more:

- **Display — Fraunces** (Google Fonts; variable, use its optical-size axis). Headings, verdicts, landing headline, section titles. In the paper world use it at high optical size with tight leading (0.95–1.05); it must feel editorial, not "blog serif."
- **Text/UI — General Sans** (Fontshare; fallback choice: Switzer). All body, labels, buttons, navigation. Never Inter, never the system stack presented as a choice.
- **Data — JetBrains Mono** at 0.85em of surrounding text, for: provenance chips, IDs, amounts, timestamps, transcript timecodes. All numerals app-wide use tabular figures (`font-variant-numeric: tabular-nums`).

Type scale (rem): 0.75 / 0.875 / 1 / 1.125 / 1.375 / 1.75 / 2.25 / 3 / 4.5. Body 1rem/1.6. Labels 0.875rem, weight 500. Display sizes use Fraunces; UI sizes use General Sans. Letterspacing: -2% on display sizes, +6% on uppercase micro-labels (stamps, chips).

**Color.** Exact values; do not improvise additional hues.

Paper world: background `#F6F3EC`; raised surface `#FCFAF5`; ink (primary text) `#1D1B16`; muted ink `#6F6A5E`; hairline `#E3DDCF`; hover wash `#EFEAE0`. Accent — "archival blue" `#25459A` — used ONLY for: primary buttons, links, focus rings, active tab underlines. Semantic stamp colors (used only for statuses/verdicts, never decoration): approved green `#2E6B45`, refused red `#A93B32`, pending amber `#996F1F`.

Window world: background `#0C0E13`; raised surface `#141821`; text `#E9E6DE` (warm white — this warmth is what ties the two worlds together); muted `#8B887E`; the officer-presence glow: warm amber `#D9A441` at low opacity, never as text color. Verdict colors in the dark: luminous versions — approved `#5CB97F`, refused `#E06055`.

**Space, line, depth.** 4px base grid; section padding 64px desktop / 32px mobile; app content max-width 1120px; forms single-column max-width 640px. Radii: 6px (inputs, buttons, chips), 10px (cards, panels) — nothing else, no pills except chips. Depth in the paper world comes from **hairline borders and layering, not blur**: card = surface + 1px hairline + `0 1px 2px rgb(29 27 22 / 0.05)`; that is the maximum shadow. Ruled 1px hairlines are the primary separator everywhere lists/tables appear — the dossier is ruled, not carded. Window world: no drop shadows at all; depth via luminance and a subtle radial vignette.

**Motion.** Micro-interactions 150ms `cubic-bezier(0.2, 0, 0, 1)`; entrances 250ms with 8px rise + fade; list items stagger 30ms. The only long choreography in the app is the verdict sequence (§8.3.4). Every animation has a `prefers-reduced-motion` fallback that cuts straight to the end state.

**Signature elements** (build once, reuse — these carry the identity):

1. **File tab** — section navigation rendered as physical folder tabs: trapezoid-shouldered top edge, active tab joins its panel seamlessly (same surface, shared border, no bottom edge), inactive tabs sit 2px lower in muted ink. Used for the nine intake sections (Phase B's sub-nav) and dashboard section switching.
2. **Stamp** — statuses and verdicts rendered as an inked stamp: uppercase Fraunces, +6% letterspacing, 1.5px border in the semantic color, 4px radius, transparent fill, rotated −1.5°. Report verdicts get a large version; row statuses a small one. Never used for interactive elements.
3. **Provenance chip** — JetBrains Mono, document icon, "Loan sanction note · p.2", hairline border, hover reveals the verbatim quote in a popover anchored to the chip. This is the visual signature of §4.1 and appears wherever an extracted value does.
4. **Ruled list** — the dossier list pattern: full-width rows separated by hairlines, generous 16px vertical padding, mono for data columns, no zebra striping, no cards.

**Hard bans** (self-check every screen against this list): default shadcn/Tailwind aesthetic; Inter or system-font-as-design; purple/indigo gradients; glassmorphism; emoji as icons; 3-column icon-feature-card grids; walls of equal-weight cards; skeleton shimmer as decoration; more than one accent hue per world; centered-everything layouts (this design is left-anchored and ruled).

### 8.3 Screen specifications

**8.3.1 Pre-interview room** (paper world, on the threshold). Two-pane desktop layout: left pane (≈55%) is the checklist — persona choice, realism settings, mic check — as a ruled list with file-tab section switching; right pane is a full-height preview of the Window world: dark surface, faint glow, the persona's name and a one-line demeanor description set small in warm white, like a door you're about to walk through. Single primary CTA bottom-left: "Enter the interview". On submit, the dark pane expands to swallow the viewport (400ms; reduced-motion: instant cut) — that expansion IS the transition into the interview. Mobile: panes stack, preview as a band above the CTA.

**8.3.2 Live interview** (window world). Near-fullscreen dark; no app chrome, no navigation. Center: the officer presence — NOT an avatar or face. A tall frosted rectangle of slightly lighter surface (the "glass"), behind it a soft radial amber glow that breathes with officer speech amplitude (subtle: opacity 0.15→0.3). When the officer interrupts, the glow sharpens and cools for ~1s. Bottom rail, single line, mono: elapsed time · connection state · mic state. The user's own voice: a minimal 5-bar level meter, warm white, bottom-center. No captions (per §3.2). "End interview" is a quiet ghost button top-right — present, never prominent.

**8.3.3 Processing** (window world). The dark holds; copy sets the fiction: "The officer is completing your file." A single horizontal progress rule fills left-to-right tied to real pipeline stages (transcription → assessment → report), each stage labeled in mono as it passes. Honest timing; no fake spinners.

**8.3.4 Results — the climax.** Opens dark. Sequence: (1) 600ms of held dark with the session date/persona set small in mono; (2) the verdict stamp lands — large Stamp element scaling 1.15→1.0 in 250ms with a 2° settle, luminous green or red; (3) readiness score counts up beneath it in tabular numerals, 800ms; (4) a "View your file" affordance — on activation the screen performs the inverse of the pre-interview transition: paper rises from the bottom and the report unfolds as a dossier. Reduced motion: all states render immediately, stacked. The report body (paper world): findings as margin-annotated passages — transcript excerpt as an indented pull-quote with a mono timecode play-chip (word-timestamp precise, §3.2), the finding's analysis alongside, severity as a small stamp, corpus grounding tier (§6.3) as a quiet mono footnote. The existing report contract is restyled into this form, not reduced.

**8.3.5 Intake** (paper world). Phase B's IA restyled: the three-stage mental model rendered as a horizontal progress rule with stage names; the nine sections as file tabs; every field row = label + spec helper (§4.5) + input + provenance chip where extracted; conflicts as two ruled columns side-by-side, each value with its chip, resolution as a radio choice + confirm. Upload/extraction runs as a ruled checklist with per-document stage labels in mono (uploaded → reading p.3/12 → done), not spinners.

**8.3.6 Dashboard & history** (paper world). Dashboard: the case file cover — applicant name in Fraunces display, readiness state as a stamp, a ruled list of next actions, then recent sessions. History: one ruled list, one row per session: date (mono) · persona · duration · score (tabular) · verdict (small stamp) · quiet links to report and replay. No stat-card grids anywhere.

**8.3.7 Landing & login.** Landing (one screen + footer, per base PRD): paper world; oversized Fraunces headline (product one-liner), one sub-sentence, one CTA; the only image is a restrained inline rendering of the Window (dark rectangle, glow) — the door motif again. Login: minimal paper card, hairline, the two auth options; no marketing clutter.

### 8.4 Process `[MANDATORY]`

1. Build foundations first (tokens, fonts, the four signature elements) as the shared system.
2. Then the Window arc end-to-end: pre-interview → live → processing → results, since the transitions bind them.
3. Then propagate the paper world: intake, dashboard, history, login, landing.
4. **Self-review loop, since no human reviews during the build:** after each screen, capture Playwright screenshots at 1280px and 375px in both worlds' relevant states, and check them against §8.2's hard-ban list and this spec's explicit values before moving on. Commit the screenshots under `docs/design/m3.5/` as evidence.
5. Owner review happens asynchronously after the fact: queue a before/after gallery in the ledger. It is **not** a gate — do not wait on it.

Accessibility (`PRD.md` §14.9) and 375px responsiveness hold everywhere; verify contrast on the paper palette (muted ink on paper is close to the 4.5:1 line — check it, adjust lightness minimally if it fails, and note the final value in the ledger).

### Phase D exit checklist

- [ ] Foundations + four signature elements built and used consistently; fonts self-hosted; token values match §8.2.
- [ ] All seven screen specs implemented per §8.3, including both world transitions and the verdict sequence with reduced-motion fallbacks.
- [ ] No screen left in the old style; hard-ban self-check documented; contrast verified.
- [ ] Screenshot evidence (1280px + 375px per screen) committed under `docs/design/m3.5/`; before/after gallery queued in ledger for async owner review.
- [ ] Full verify, deploy, ledger evidence.

---

## 9. Phase E — DS-160

### 9.1 Scope `[MANDATORY]`

The DS-160 is what the officer actually has on screen; it is the *legitimate* home of discrepancy detection. Build:

- **Structured DS-160 module:** a form mirroring the DS-160 sections that matter to the interview (personal/name exactly as passport semantics from §4.5, travel plans, US point of contact, family, work/education history, sponsor/funding declarations, prior US travel/refusals, social handles — subsuming the lone existing DS-160 field). Every field carries the §4.5 four-part spec, cross-referencing the real DS-160 item it mirrors.
- **Import path:** the user can upload their DS-160 confirmation document; it runs through the existing extraction pipeline, producing claims with a DS-160 source kind and full provenance, prefilling the module for confirmation exactly like other documents (`[AGENT DISCRETION]` on parsing approach and which DS-160 artifact variants to support; manual entry is the guaranteed path, import is the accelerator).
- **Reconciliation:** DS-160 claims join the same claims/conflict machinery. DS-160-vs-document and DS-160-vs-stated-profile disagreements surface in the Phase B conflict UI with full provenance, feed the planner as genuine (semantically-verified) risk material, and power officer questioning the way real officers cross-examine the form.
- **Guardrails:** this is not a DS-160 filing tool and gives no legal/filing advice (consistent with `PRD.md` §1.1's exclusion of document-advisory features). It models the form for interview realism only; copy must make that plain.

### Phase E exit checklist

- [ ] DS-160 module complete with spec'd fields; import produces provenance-carrying claims; manual path works end-to-end.
- [ ] A seeded DS-160/document mismatch surfaces in conflict UI and produces a legitimate, correctly-quoted interview probe; a consistent case produces none.
- [ ] Planner/judge consume DS-160 material; full verify, deploy, ledger evidence.

---

## 10. M3.5 exit conditions `[MANDATORY]`

M3.5 is **done** when every item below is true, evidenced in `docs/progress.md` per the M1–M3 convention:

1. All five phase exit checklists are fully checked with evidence.
2. The corpus handoff (`docs/corpus/HANDOFF.md`) reads `complete`, its own exit conditions (per `PRD-M3.5-CORPUS.md` §6) are met, and production Phase C runs on real corpus data (stub retired).
3. A fresh end-to-end deployed run on a **new** test account: signup → document upload → intake (provenance visible, spec'd fields, zero phantom conflicts) → two interviews with different personas → both reports. Verifying: no unplanned overlap in either recording; meaningfully different question sets; spoken verdicts matching report verdicts; transcript of record accurate against the audio (spot-check by listening or re-diarization); history page lists both sessions.
4. Design revamp propagated app-wide per §8's spec, with screenshot evidence committed and the before/after gallery queued for async owner review (owner review is not a completion blocker).
5. DS-160 flow demonstrated with both a clean and a mismatched seeded case.
6. Final full `make verify`, CI green, production deploy from an immutable SHA, and a closing `docs/progress.md` M3.5 section — same closeout rigor as M3.
7. Open items that require the owner (feel tests, approvals) are explicitly queued in the ledger rather than silently skipped.

Anything discovered along the way that is broken but out of M3.5 scope: fix it if it's small and load-bearing, otherwise record it in the ledger under "Deferred beyond M3.5" with enough context to act on later.
