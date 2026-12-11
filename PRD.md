# PRD — VisaVoice (working name): AI Visa Interview Simulator

**Version:** 1.0 · **Date:** 2026-07-17 · **Status:** Approved for build
**Owner:** Mukul · **Builders:** Autonomous coding agents (with subagents)

---

## 0. How to read this document

- `[MANDATORY]` — build exactly as specified. These encode product decisions, architecture ports, and design-quality bars that are NOT open for reinterpretation.
- `[AGENT DISCRETION]` — the outcome is specified; the implementation approach is yours. You are strong engineers: choose well, document your choice in code comments or `docs/decisions/`.
- Anything not mentioned at all: use your judgment, biased toward the patterns in the Talenoa reference repo (§2).

**Non-negotiable quality bar:** this product must feel like a top-tier YC-gen consumer product. If a screen would look at home in a template marketplace or an AI-generated demo, it is wrong. §14 (Design System) is `[MANDATORY]` in full and exists specifically because UI/UX is the builders' weak spot. When in doubt on any visual/interaction question, §14 wins over your instincts.

---

## 1. Product summary

**One-liner:** A voice AI that simulates the US F1 visa interview — the officer behind the glass, the muffled window speaker, the interruptions, the 3-minute verdict — grounded in the applicant's *actual* case file, followed by a brutally detailed, transcript-referenced readiness report and targeted drill practice.

**Why:** The real F1 interview decision happens in 90 seconds–3 minutes. F1 denial rates run ~41% (vs ~18% for other categories), overwhelmingly under 214(b), and overwhelmingly due to interview *performance*: hesitation, vagueness, inconsistency. Indian agencies charge ₹2,000–10,000 per human mock; ex-consular coaching runs $100–400/hr. Realtime voice AI serves the same practice at ₹5–50/session of inference cost. Existing AI competitors (Permito, MockVisa, YMGrad, VisaInterviewAI, Atlys) all share the same gaps: generic questions not grounded in the applicant's case, shallow feedback, no India-first UX.

**Our wedge:** *Your case. Your officer. Your verdict. Your fixes.*
1. Case-grounded interviews — the officer interrogates YOUR university choice, YOUR loan, YOUR gap years.
2. The deepest post-interview report in the market — every finding pinned to a transcript moment you can replay.
3. Unmatched realism — glass-window audio, consulate ambience, officer interruptions, real interview length.

### 1.1 V1 scope `[MANDATORY]`

**IN:** F1 visa · US · India-first · English interviews · web app (mobile-responsive) · Firebase Auth · docs-first full profile onboarding · Interview Planner · live voice interview (Gemini Live default, gpt-realtime swappable) · officer personas · glass audio + ambience · officer-interruption engine · judge pipeline · hero results screen · deep drill mode · session history/progress · superadmin panel with live monitoring · full observability · multi-tenant data model.

**OUT (do not build):** payments/billing (Razorpay later; everything free in v1, quota-gated), B1/B2 and other visa types (schema must not preclude them — `visa_type` fields everywhere), other countries, B2B white-label UI (tenancy seams only), vernacular languages, native mobile apps, document *advisory/review* features, automated eval harness (design the seam, skip the build), marketing site beyond a minimal landing page.

### 1.2 Success criteria for v1

- A first-time user goes from signup → onboarded case file → completed live interview → in-depth report in under 20 minutes, unassisted.
- Interview feels real in manual talking tests: officer stays in character 100% of session, interrupts ramblers, follows up on case-file specifics, ends abruptly.
- End-to-end officer response latency (user stops speaking → officer audio starts) p50 ≤ 1.2s, p90 ≤ 2.0s from Indian broadband.
- Report generation ≤ 60s after session end; every scored finding carries at least one playable transcript reference.
- Zero sessions lost to crashes across a 20-session demo run.

---

## 2. Reference implementation: Talenoa `[MANDATORY]`

The builders have local read access to the production repo of **Talenoa**, our AI-calling-agent platform, at:

```
<reference-realtime-agents-repo>
```

**Strategy: PORT AND ADAPT.** Copy proven modules into this new repo and let them diverge. Do not import Talenoa as a dependency; do not refactor Talenoa; do not build on the Talenoa deployment. Port modules *wholesale* where they are product-agnostic; adapt only in bridge/config layers.

Key references (start here, then explore the repo — these paths are known-good):

| Concern | Reference |
|---|---|
| Overall architecture | `docs/architecture/ARCHITECTURE.md` |
| Browser WS session flow | `backend/app/realtime_routes.py` (~line 762) |
| Runtime config assembly | `backend/app/runtime/bot_config.py` (~line 1110) |
| Gemini Live bridge (two concurrent loops) | `backend/app/realtime/bridges/gemini_browser.py` (~line 182) |
| Turn-taking / VAD (Silero + Smart Turn v3.2, LocalTurnEngine) | `docs/platform/TURN_TAKING.md` |
| Server-side ambience engine | `docs/platform/BACKGROUND_AMBIENCE.md` |
| GCP production setup | `docs/operations/GCP_PRODUCTION_INFRA.md` |
| Browser audio capture (AudioWorklet PCM16) | `frontend/src/hooks/useAudioCapture.ts` |
| Browser audio playback (queue + fade) | `frontend/src/hooks/useAudioPlayback.ts` |

**Port list (product-agnostic — copy, keep structure, minimal edits):**
- LocalTurnEngine: Silero VAD (512-sample/32ms frames, shared ONNX session, per-session recurrent state, idle/pending/active states, ~256ms pre-roll) + Smart Turn v3.2 (runs on candidate silences, 8s window, log-mel features, commit/hold, silence-endpoint fallback).
- Explicit activity mode: `activity_start` / audio / `activity_end` signaling (Gemini automatic VAD OFF — this is load-bearing for the interruption engine, §7.4).
- Barge-in handling: interrupted-turn marking, browser `barge_in` event, queued-audio clear, ~35ms fade-out.
- Ambience engine: continuous bed + ducking under speech + one-shots + composed typing sequences; mono PCM16 24kHz WAV assets preloaded at startup; ambience excluded from assistant playback-state calculations.
- Audio path: browser `getUserMedia` (mono, EC, NS, 16kHz) → AudioWorklet Float32→PCM16 → binary WS; Gemini in `audio/pcm;rate=16000`; Gemini out PCM16 24kHz → browser Float32 playback queue.
- Session lifecycle: WS auth → session row → config load → bridge connect → synthetic `BEGIN_CALL` (mic discarded until greeting completes) → dual loops → disconnect → finalizer.
- Persistence pattern: sessions / transcripts / events tables; events capture VAD decisions, Smart Turn probabilities, barge-ins, latency metrics, config snapshots, failures.
- Redis usage: presence heartbeat (15s refresh / 45s TTL), config generation counters for cross-instance cache invalidation, monitoring pub/sub, idempotency keys.
- Live monitoring: `/ws/monitor/{session_id}`, Redis pub/sub of both audio directions + transcripts + events, best-effort and isolated from the live session.
- Cloud Run service topology, same-origin LB routing, GitHub Actions deploy flow, service startup phases (contract validation, model preload, ambience preload).

**Adapt list (visa-specific changes):** officer-interruption logic (§7.4), glass-window DSP (§7.5), consulate ambience assets (§7.6), interview-plan-driven prompting instead of Talenoa's bot/skill/overlay prompt rendering (§6), judge pipeline (§8), and the Azure OpenAI realtime bridge (§7.3 — Talenoa had one historically but it no longer exists; treat as net-new using the Gemini bridge as the structural template).

---

## 3. Users & jobs

**Primary persona — "Arjun", 22, Tier-2 city, Fall-2026 F1 applicant.** Loan-funded (₹35–45L), first-generation study-abroad, admit from a mid-ranked US university. Interview slot in 3–6 weeks. Anxiety is high; one 214(b) refusal makes reapplying dramatically harder under the current regime. Has watched 40 YouTube visa-experience videos; has never once spoken his answers out loud under pressure. Device: mid-range Android phone (Chrome) and/or shared laptop; Jio/Airtel network.

Jobs to be done: (1) *Feel what the window actually feels like before it counts.* (2) *Find the weaknesses in MY story before the officer does.* (3) *Fix them through repetition and see myself improving.*

Secondary (v1-supported, not optimized): masters/PhD applicants with scholarships; reapplicants after a 214(b).

---

## 4. End-to-end user journey `[MANDATORY]`

```
Landing → Sign up (Firebase: Google or phone OTP) → Case Intake wizard (docs-first, §5)
→ Dashboard ("Readiness: not yet assessed") → Pre-interview setup (persona, realism, mic check)
→ [Planner runs, §6] → LIVE INTERVIEW (2–6 min, §7) → Processing state (~30–60s, §8)
→ RESULTS (hero screen, §9) → Drill weak areas (§10) → Re-interview → progress over time (§11)
```

Every step must be resumable: a user who abandons intake at step 3 returns to step 3. Session state survives refresh wherever technically possible; a dropped WS during an interview ends the interview gracefully (partial session is judged with an "interview ended early" note, not discarded).

---

## 5. Case Intake — full profile onboarding `[MANDATORY]`

The case file is the product's soul: it's what makes the officer ask "Why Wright State when you had a Purdue admit?" Docs-first because typing 40 fields on a phone kills conversion.

### 5.1 Flow (wizard, 5 steps, progress rail always visible)

1. **Welcome / what to keep ready** — one screen listing the docs worth uploading (i-20, admit letter, bank statements, loan sanction letter, academic transcripts, resume). Skippable individually; nothing hard-blocks.
2. **Upload** — drag-drop / tap-to-upload, multi-file, PDF + images (phone photos of documents are the norm, not the exception). Per-file: type auto-detected, upload progress, extraction status chip. Files → GCS.
3. **Extraction & review** — each doc parsed by **`gemini-3.5-flash` with structured outputs** (response schema per doc type) into case-file fields. UI shows extracted fields grouped by source doc for confirm/correct. Every extracted value is editable inline. Confidence < threshold → field visually flagged for review. `[AGENT DISCRETION]` on schema details per doc type, but extraction must populate §5.2.
4. **Gap fill** — short conversational-feeling forms for what docs can't tell us: post-study plans, family ties, why-this-university reasoning, prior refusals, social media handles. Chunked into small cards (max 3–4 inputs visible at once), never one giant form.
5. **Case summary** — the assembled case file presented as a clean, readable "your story on one page" with a **completeness meter** and per-section edit links. CTA: "Start your first interview."

### 5.2 Case file schema (core fields)

`[MANDATORY]` as minimum field set; `[AGENT DISCRETION]` to extend.

- **Identity:** name, age, city/state, passport country.
- **Admission:** university, program/major, degree level, program start, I-20 SEVIS ID (optional), other admits + rejections (important: officers probe "did you apply elsewhere?"), university ranking tier (derive), why-this-university free text.
- **Academics:** degrees with scores, backlogs count, gap years + explanation, English test (IELTS/TOEFL/Duolingo) score, GRE/GMAT if any.
- **Finances:** total first-year cost (I-20 figure), funding mix — savings / education loan (bank, sanctioned amount, co-signer) / sponsor (relation, occupation, annual income) / scholarship (amount, source); liquid-funds evidence summary.
- **Ties & intent:** family in India (occupations), family already in US/abroad (officers always probe this), property/business ties, post-study plan free text, target roles/employers back home.
- **History:** prior US refusals (visa type, date, section), prior visas/travel, work experience.
- **Vetting-era extras:** social media handles (DS-160 requires them since Dec 2025 — the officer persona may reference having "reviewed the application"; it must NOT claim to have actually viewed real social profiles).
- **Meta:** completeness score, per-field provenance (`extracted:<doc_id>` | `user_entered` | `unknown`), tenant/org id, timestamps.

### 5.3 Rules

- Docs retained in GCS (retention policy deferred — do not build deletion flows beyond account deletion).
- The case file has versions; the planner and judge record which version a session used.
- Case file is *never* shown to the realtime officer wholesale — only what the plan (§6) selects.
- Users can re-run extraction after uploading new docs at any time from the dashboard.

### 5.4 Mock profiles, seed data & test accounts `[MANDATORY]`

The product must be testable end to end — by the building agents throughout every milestone, and by the owner the moment they open the deployed app — without manually assembling a case file first.

**Mock applicant profiles (3, covering distinct archetypes):**
1. *"Arjun Mehta"* — loan-funded (₹38L sanctioned, father co-signer, pharmacist ~₹14L/yr), MS CS at a mid-ranked university, one Purdue rejection on record, 1 gap year. The canonical borderline case.
2. *"Priya Nair"* — PhD Biology, 80% scholarship + savings, strong academics, no gaps; sister already in the US on H1B (plants the family-abroad probe). The "strong but not clean" case.
3. *"Rohit Sharma"* — reapplicant with a prior 214(b) (Feb 2026), uncle-sponsored, low IELTS, 2 backlogs. The high-risk case.

For each: a complete case file **and a full set of realistic mock documents** (generated PDFs: I-20-style form, admit letter, bank statement, loan sanction letter, transcript) with plausible internally-consistent data, so the extraction pipeline is exercised for real — not bypassed with pre-filled case files. Documents must be unmistakably fictional: fictional universities/banks ("Middlebrook State University", "Bank of Ashwapur"), a diagonal `SPECIMEN` watermark, no real seals or logos. Data across each profile's docs must be internally consistent *except one planted inconsistency in profile 1* (loan amount differs between bank letter and gap-fill answers — verifies trap/consistency machinery end to end).

**Test accounts (Firebase — the project's Firebase is already linked to `visavoice-gcp-project`):**
- Enable **email/password** provider alongside Google + phone: three seeded user accounts (one per mock profile, e.g. `arjun.test@…` / documented password) with their case files attached, plus one **fresh account with no case file** (for testing the intake wizard from zero — the mock document PDFs are provided in-repo for the owner to upload manually).
- Configure **Firebase test phone numbers** (fictional numbers with fixed OTP codes) so the phone-OTP path is testable without real SMS.
- One superadmin account.
- All credentials, profile summaries, and "what each profile is for" documented in **`docs/testing.md`** — this is the owner's entry point for manual testing.

**Seed script:** one idempotent command (`make seed` or equivalent) that provisions Firebase test users, mock profiles, case files, uploaded mock docs (through the real extraction pipeline where feasible), question bank, personas, and default model/prompt registries — against local dev AND the deployed environment. Agents must run their own end-to-end verification on these profiles at every milestone exit from M2 onward.

---

## 6. Interview Planner `[MANDATORY]`

A pre-session text-model layer that turns (case file + question bank + session history + persona) into a **structured interview plan**. The realtime officer receives a *small* prompt: persona + rules + plan. Never dump the full question bank or full case file into the realtime context.

### 6.1 Question bank (DB, versioned, superadmin-editable)

Schema (minimum): `question_bank_entries(id, visa_type, category, question_text, intent, follow_up_chains jsonb, trigger_conditions jsonb, red_flag_mappings jsonb → rubric dimensions, difficulty, version, active)`.

Trigger conditions key off profile archetypes: `loan_funded`, `low_ranked_university`, `gap_years`, `prior_refusal`, `relative_sponsor`, `family_in_us`, `low_english_score`, `high_savings_low_income`, `stem_masters_default`, etc. `[AGENT DISCRETION]`: archetype derivation logic from case files.

**Seeding `[MANDATORY]`:** ship with ≥120 curated entries across categories (study plans, university choice, academics, finances, sponsor, post-study intent, ties, prior refusal, work) with realistic follow-up chains. Source from public F1 interview-experience reports (r/f1visa and similar, YouTube debrief transcripts, agency question lists) — *rewrite, don't copy verbatim*. This is content work; do it seriously, it is the realism moat.

### 6.2 Plan generation

On "Start interview": planner model (default **`gemini-3.1-pro`**, swappable per §12) receives case file + matched bank entries + summaries of past sessions (questions asked, weak dimensions, surviving traps) + persona config, and emits strict JSON:

```jsonc
{
  "plan_id": "...", "persona_id": "strict_male_1", "time_budget_sec": 240,
  "opening": "Pass your passport. Why are you going to the United States?",
  "probe_areas": [ // 4–6, ranked by red-flag likelihood for THIS profile
    {"area": "financing", "risk_rationale": "loan covers 60%, sponsor income modest",
     "questions": ["...", "..."], "follow_up_branches": {"vague_answer": "...", "gives_number": "..."},
     "wants": ["exact loan amount", "who repays"]}
  ],
  "traps": [ // 1–2 consistency traps with ground truth from the case file
    {"id": "t1", "setup": "ask sponsor occupation early", "probe": "re-ask framed differently near the end",
     "ground_truth": "father, pharmacist, ~₹14L/yr", "checks": "answers must match each other and case file"}
  ],
  "interruption_policy": {"patience_sec": 12, "style": "curt re-ask"},
  "closing_behavior": "abrupt; deliver simulated verdict line only after session end, not in-voice",
  "history_notes": "user previously weak on post-study plans; re-probe from new angle"
}
```

The officer has explicit license to deviate and improvise follow-ups from what the user actually says — the plan is a scaffold, not a script. Plans are persisted per session (superadmin-inspectable) and passed to the judge, which scores trap outcomes against `ground_truth`.

**Drill plans** (§10) are degenerate plans: one probe area, 3–5 question variations, feedback interludes enabled.

---

## 7. Live interview runtime

### 7.1 Session flow `[MANDATORY]`

Mirror Talenoa's browser flow: frontend opens `/ws/browser/{...}` → WS authenticated (Firebase ID token, §13) → access verified → `interview_sessions` row created → plan loaded (planner already ran during the pre-interview screen; if not ready, the "walking to the window" pre-roll (§7.6) covers up to ~5s of wait) → bridge connects to the configured realtime model → synthetic `BEGIN_CALL` triggers the officer's opener; mic audio discarded until opener completes → dual concurrent loops (browser→model, model→browser) → on disconnect/end, finalizer completes the session and enqueues the judge task (Cloud Tasks).

Hard limits `[MANDATORY]`: interview wall-clock cap 8 min (default plan budget 4 min — real interviews are short and shortness IS the realism; cap only guards runaways), drill cap 10 min, server-enforced. Configurable in superadmin.

### 7.2 Gemini Live bridge (launch default)

Port from Talenoa. Model default: **`gemini-3.1-flash-live-preview`** (Talenoa's current production default — reuse its exact integration). Audio response modality, rendered system instruction (persona + rules + plan), selected voice, input+output transcription enabled, **automatic VAD disabled — local mode always** (required by §7.4). Function declarations: v1 officer needs no tools except an optional `end_interview` declaration `[AGENT DISCRETION]`.

### 7.3 Azure OpenAI realtime bridge (net-new)

Same structural shape as the Gemini bridge (two loops, LocalTurnEngine-driven explicit turns). Models: **`gpt-realtime-2.1`**, `gpt-realtime-2.1.5`, `gpt-realtime-mini` via **Azure AI Foundry** (creds provided via Secret Manager). Explicit-turn equivalent: server VAD off; `input_audio_buffer.append` → `input_audio_buffer.commit` + `response.create` on turn commit; `response.cancel` + audio-queue clear on barge-in; out-of-band instruction injection via conversation items. `[AGENT DISCRETION]` on exact event choreography — verify against current Azure realtime API docs at build time, and **verify model availability + measure asia-south1→Azure-region round-trip in M1** (§17). If latency makes gpt-realtime unusable from Mumbai, document it and proceed Gemini-only; the bridge still ships (superadmin-swappable) for testing.

### 7.4 Officer-interruption engine `[MANDATORY]` — signature feature

Real officers cut ramblers off mid-sentence. Realtime models never do this on their own. Because we run local turn mode, the server owns the turn — so we can take it away:

**Triggers** (evaluated continuously during user speech, per Silero speech-segment timing):
1. **Patience budget** — persona-level continuous-speech allowance (strict ~10–12s, neutral ~18s, warm ~25s), modulated by plan (`interruption_policy`).
2. **Drift** `[AGENT DISCRETION]` — streaming input transcription watched by cheap heuristics (word count vs. `wants`, repetition) and/or an occasional flash-tier micro-call: "is this still answering the question?"
3. **Plan `wants`** — the plan marks what a question demands (e.g., "exact loan amount"); if the user speaks ≥ Ns without producing it, interrupt and demand it directly.

**Mechanism:** mark the user turn interrupted → force-send `activity_end` (Gemini) / `commit`+`response.create` (OpenAI) mid-user-speech → inject instruction: *"Interrupt now. Be curt. Re-ask for exactly: {want}."* → officer audio plays over the user's tail; user's continued speech in the overlap window is captured but the officer proceeds → log `officer_interruption` event `{ts, reason, question_context, user_speech_duration_ms}`.

These events are gold for the judge: *"You were cut off at 0:47 — the officer asked your loan amount; you were still describing your uncle's business."*

User-barges-in-on-officer (Talenoa's existing direction) stays enabled with the existing raised-threshold-while-bot-speaks behavior, and is logged — the judge treats interrupting the officer as a (minor, contextual) negative delivery signal.

### 7.5 Glass-window audio DSP `[MANDATORY]`

Server-side, in the bridge, applied to officer output PCM only (consistent with Talenoa's server-side ambience mixing; monitoring hears what the user hears; user mic audio to the model stays clean so comprehension/scoring is never contaminated):

- Band-pass ~300 Hz–3.4 kHz (the "cheap window speaker" sound) + gentle saturation/compression + optional very short slap-back. Implementation `[AGENT DISCRETION]` (scipy biquads on the 24kHz stream is fine; must add < 10ms processing latency).
- **Realism levels** (user-selectable pre-interview, persisted per user): `Clean` (no DSP, no ambience — also the accessibility mode), `Standard` (DSP + low ambience) — **default**, `Full Consulate` (DSP + full ambience + one-shots).

### 7.6 Consulate ambience `[MANDATORY]`

Reuse the ambience engine wholesale. New assets to source/produce (mono PCM16 24kHz WAV, preloaded at startup): `consulate_hall` bed (crowd murmur, distant counter voices, occasional token-number PA), one-shots (paper shuffle, passport-on-counter, stamp thunk, keyboard). The existing tool-lookup typing engine fires on **probe-area transitions** — the officer "types into the system" between question clusters. Existing ducking/mixing rules apply unchanged (ambience ducks under officer speech, runs through silence, excluded from playback-state calculations).

**Pre-roll:** on session start, 3–5s of hall ambience + a muffled "Window 7" call before the officer's opener. Covers planner latency; sets the scene. `[AGENT DISCRETION]` on exact sound design; keep it subtle, not theme-park.

### 7.7 Officer personas `[MANDATORY]` (3 at launch, superadmin-configurable)

| Persona | Patience | Style | Pace |
|---|---|---|---|
| **Strict** | ~10–12s | Terse, skeptical, frequent interruptions, zero warmth | Fast |
| **Neutral** | ~18s | Professional, efficient, probing | Medium |
| **Warm-but-probing** | ~25s | Courteous, but follow-ups are just as sharp | Measured |

Each: provider voice mapping (Gemini voice + OpenAI voice), prompt fragment, patience budget, interruption style. First-time users default to Neutral; the pre-interview screen lets them choose thereafter. Persona prompts `[MANDATORY]` must enforce: never break character during the session; never give feedback or encouragement in-voice; 1–2 sentence utterances typical; no verdict spoken aloud (the verdict is delivered on the results screen); no claims of real government authority; if the user asks "how did I do" mid-session, the officer deflects in character ("I ask the questions here.").

### 7.8 Interview-room client behavior

Captions OFF by default (realism), toggleable. Mute/end controls. Connection-quality indicator. On WS drop: graceful end + partial-session judging. Detailed visual spec: §14.8.4.

### 7.9 Voice test harness `[MANDATORY]` — how agents test bi-directional voice without ears

Builders cannot speak or listen; they must not attempt manual browser testing of audio. Build this harness early (it is an M1 deliverable) and use it for all voice verification:

1. **Headless voice client** (`tools/voice_client.py` or equivalent): speaks the exact browser WS protocol — authenticates, streams 16kHz PCM16 binary frames as mic input, receives officer audio + transcripts + events. Scenario-scriptable: "wait for officer turn end → stream clip X → assert event Y within Z ms."
2. **Applicant audio library**: TTS-generated (gcloud Text-to-Speech is available in-project) spoken answers for the §5.4 mock profiles, plus pathological clips — a 30s ramble (must trigger officer interruption), long silence (endpointing), speech overlapping officer audio (barge-in), a mumbled/quiet answer. Checked into the repo as WAVs with a regeneration script.
3. **Programmatic assertions** (no listening required): opener plays before mic is accepted; turn commits at expected boundaries; `officer_interruption` fires within the persona patience budget with the correct logged reason; barge-in clears queued audio; glass DSP verified spectrally (out-of-band 300–3400Hz energy attenuated on officer output vs. Clean mode); turns/events/recordings persisted; offsets resolve to playable slices; judge runs and report refs are valid.
4. **Frontend audio path**: Playwright/Chrome with `--use-fake-device-for-media-stream` + `--use-file-for-fake-audio-capture=<wav>` to drive the real UI end to end (AudioWorklet capture, playback queue, captions, barge-in fade) headlessly.
5. **What the harness cannot judge — escalate, don't guess:** naturalness, voice feel, immersion, latency *feel*. At each milestone gate from M1 onward, surface a deployed URL + a short "what to listen for" checklist for the owner's manual talking test. Owner sign-off on feel is part of milestone completion; do not block on it silently — proceed with the next milestone's agent-verifiable work while awaiting it.

---

## 8. Judge pipeline `[MANDATORY]`

Async, post-session, via Cloud Tasks → worker (Talenoa finalizer pattern).

**Inputs:** full transcript (provider transcripts are trusted — both Gemini Live and gpt-realtime user+assistant transcription are near-perfect; NO separate re-STT layer) · the interview plan (incl. traps + ground truth) · case file version · the complete event timeline (VAD decisions, per-turn latency, officer interruptions, barge-ins, Smart Turn probabilities) · derived deterministic metrics.

**Derived metrics (computed in code, never by the LLM `[MANDATORY]`):** per-question response latency (officer turn-end → user speech-start, from VAD events), answer durations, WPM per turn, filler-word counts from transcript text ("um", "uh", "like", "you know", "basically", "actually" + `[AGENT DISCRETION]` Indian-English fillers e.g. "only", "itself" — count conservatively), interruption/barge-in events, longest monologue, dead-air moments.

**Audio deep-links:** the bridge persists the session recording (both directions, GCS) plus **per-turn byte/time offsets** and the event timeline, so every report annotation resolves to `{turn_id, start_ms, end_ms}` and is playable in the report UI. `[AGENT DISCRETION]` on recording format (separate channel files or offset-mapped single file) — the contract is: any turn or event timestamp → playable audio slice, cheaply.

**Judge model:** default **`gpt-5.6-sol` at extra-high thinking** (via Azure AI Foundry); alternate `gemini-3.1-pro`; swappable per §12. Strict-JSON output validated against the report schema; on validation failure retry once, then fall back to the alternate judge model, then surface a "report delayed" state — never a broken report screen.

**Judge constraints `[MANDATORY]`:** scores only against the rubric (§8.1); every claim must cite ≥1 transcript ref; no invented immigration policy or legal advice — probability-of-visa claims are forbidden; model answers must be grounded in the user's own case file, 2–3 spoken-style sentences, sound like a person not an essay; tone per §14.10 (direct, specific, respectful; harsh on the answer, never on the person).

### 8.1 Scoring rubric `[MANDATORY]`

Five dimensions, 0–100 each, with defined sub-criteria; weights configurable in superadmin (defaults below):

| Dimension | Wt | Sub-criteria |
|---|---|---|
| **Intent to return** (214b core) | 30% | specificity of post-study plan; strength/concreteness of ties; coherence of the "why return" story |
| **Financial credibility** | 20% | command of own numbers; funding-source explainability; sponsor-story strength |
| **Academic & purpose credibility** | 20% | why-this-program/university specificity; program–background–goal coherence; rehearsed-fluff detection |
| **Consistency** | 15% | trap outcomes vs. ground truth; internal contradictions; contradictions vs. case file |
| **Delivery** | 15% | hesitation (measured latencies); rambling (interruption events, monologue lengths); answer-length discipline (officers want 2–3 sentences); composure after interruptions; **memorized-sounding delivery is itself penalized** (it is a real refusal trigger) |

**Readiness Score** = weighted sum, shown 0–100 with bands: 0–39 **Not ready** · 40–64 **Borderline** · 65–84 **Nearly ready** · 85–100 **Interview-ready**.

**Simulated verdict** (the harsh layer, shown WITH the soft distributed scores): `APPROVED` or `REFUSED — 214(b)` plus a 2–3 sentence "officer's internal note" explaining the exact moment/reason the interview was won or lost. Framing `[MANDATORY]`: "In this simulation, this officer would have…" — plus persistent disclaimer: practice tool; no affiliation with any government; simulated outcomes do not predict real outcomes.

### 8.2 Report JSON (contract sketch — `[AGENT DISCRETION]` to finalize, keep the shape)

```jsonc
{
  "session_id": "...", "readiness_score": 58, "band": "borderline",
  "verdict": {"outcome": "refused_214b", "officer_note": "...", "turning_point_ref": {"turn_id": 14, "start_ms": 47200, "end_ms": 61900}},
  "dimensions": [{"key": "intent_to_return", "score": 41, "weight": 0.30, "summary": "...",
      "findings": [{"severity": "critical|warning|good", "text": "...", "refs": [{"turn_id": 9, "start_ms": ..., "end_ms": ...}],
                    "model_answer": "...", "drill_category": "post_study_plans"}]}],
  "traps": [{"id": "t1", "outcome": "contradicted", "detail": "loan stated ₹35L at 1:12 vs ₹40L in case file", "refs": [ ... ]}],
  "key_moments": [{"type": "officer_interruption|strong_answer|contradiction|long_hesitation", "ref": {...}, "text": "..."}],
  "delivery_metrics": {"avg_response_latency_ms": 2100, "filler_count": 14, "interruptions_received": 3, "longest_monologue_sec": 34, "wpm": 148},
  "drill_recommendations": [{"category": "post_study_plans", "reason": "...", "priority": 1}],
  "judge_meta": {"model": "...", "prompt_version": "...", "rubric_version": "...", "tokens": ..., "cost_usd": ...}
}
```

---

## 9. Results screen — THE hero `[MANDATORY]`

This is the screen the product is judged by; the user just finished a stressful interview and this must repay them instantly. Full visual spec §14.8.6; functional spec here.

**Structure (single scrolling page, choreographed reveal §14.9.3):**
1. **Verdict moment** — full-viewport opening: the simulated verdict rendered as a document artifact (approved: passport-with-visa-foil motif; refused: the dreaded white 214(b) slip motif — tasteful abstractions, not literal forgeries of government documents: no seals, no agency names, a clearly fictional "SIMULATION" treatment baked in). Readiness score counts up; band label; officer's internal note in a distinct "typed" style.
2. **Dimension breakdown** — five horizontal bars with score, weight, one-line summary; anchor-links to detail sections.
3. **Key moments timeline** — the interview as a horizontal timeline; markers for interruptions, contradictions, strong answers, hesitations; click → plays that audio slice with synced transcript.
4. **Annotated transcript** — full transcript; user turns carry inline annotation chips (critical/warning/good); expanding a chip: finding text, playable audio of that exact moment, the model answer for their case, "Drill this" CTA.
5. **Trap report** — what the officer planted, what happened, side-by-side ("You said X at 1:12; your case file says Y").
6. **Delivery metrics** — measured numbers with honest context lines.
7. **Next steps** — prioritized drill recommendations (deep-linked) + "Re-interview with a different officer."

**Rules:** every judgment visually pinned to a playable moment — no free-floating criticism · audio player is one global singleton (playing a new ref stops the old) · report shareability OUT of v1 · processing state (§14.8.5) covers the 30–60s judge latency and must feel premium, not like a spinner.

---

## 10. Drill mode `[MANDATORY]`

Deep targeted practice; same runtime, drill-shaped plans.

**Entry:** from report findings/recommendations ("Drill this") or dashboard weak-dimension cards.
**Loop:** drill plan = one category, 3–5 question variations escalating in pressure, `feedback_interludes: true` → after each answer the officer persona *steps out of character briefly* — a distinct "coach voice" (same session, different audio treatment: NO glass DSP on coach lines, subtle visual mode-switch in UI) delivers ≤15s of pointed feedback ("Too long. The number, then stop.") → next variation. After the set: mini-report (category score delta vs. last measurement, per-answer refs, remaining gaps) and the category score updates on the dashboard.
**Cap:** 10 min. `[AGENT DISCRETION]`: whether coach feedback is generated by the realtime model via instruction injection (preferred: no added latency) or a fast text model + TTS interlude.

---

## 11. Dashboard, history & progress `[MANDATORY]`

- **Dashboard:** current readiness score + band (latest), per-dimension mini-bars with trend deltas, case-file completeness card (with re-extract/edit entry), "Start interview" (persona/realism pre-selected from last time), drill recommendations, days-until-interview-date (optional user-set date — if set, show it prominently; urgency is the retention mechanic).
- **History:** every session (interview + drill) with score, band, persona, duration → full past reports.
- **Progress:** readiness-over-time chart; per-dimension progression; "questions you've survived" count.
- Quotas (since v1 is unpaid): per-account daily caps, superadmin-configurable, defaults: 3 interviews + 10 drills/day. Friendly limit screen; no dark patterns.

---

## 12. Model registry & AI roles `[MANDATORY]`

Every model-touching component reads from a DB-backed registry (Talenoa-style config with Redis generation-counter invalidation), editable in superadmin, per role:

| Role | Default | Alternates |
|---|---|---|
| **Officer (realtime)** | `gemini-3.1-flash-live-preview` (Gemini API / Vertex, as Talenoa does) | `gpt-realtime-2.1`, `gpt-realtime-2.1.5`, `gpt-realtime-mini` (Azure AI Foundry) |
| **Planner** | `gemini-3.1-pro` | `gpt-5.6-sol` |
| **Judge** | `gpt-5.6-sol` @ extra-high thinking (Azure) | `gemini-3.1-pro` |
| **Extractor** | `gemini-3.5-flash` (structured outputs) | `gemini-3.1-pro` |
| **Drift micro-check** (§7.4) | flash-tier `[AGENT DISCRETION]` | — |

Registry entry: `{role, provider, model_id, params (voice, thinking level, temperature, max_tokens), active, fallback_chain}`. Model swaps take effect on next session, no deploy. Every session/judgment/plan/extraction persists the exact model+params+prompt-version used (`ai_invocations` log with tokens + computed cost). Prompts themselves are DB-versioned artifacts (§12.1) — a "prompt registry" alongside the model registry, with rollback.

### 12.1 Prompt architecture

Layered assembly (adapt Talenoa's two-layer rendering): `base officer rules` (safety, never-break-character, brevity) + `persona fragment` + `plan JSON` + `session context`. Planner/judge prompts: `role instructions` + `rubric (versioned)` + structured inputs. All templates versioned in DB, hot-reloadable, superadmin-editable with diff view `[AGENT DISCRETION on editor niceties]`.

---

## 13. Superadmin panel `[MANDATORY]`

Separate Next.js route-group (`/admin`), separate Firebase-auth allowlist (env-configured admin emails), server-enforced role checks on every admin API.

1. **Model registry** — per-role provider/model/params editing, fallback chains, kill-switches.
2. **Prompt & rubric registry** — versioned editing, rollback, diff.
3. **Question bank manager** — CRUD, archetype tagging, follow-up chain editing, versioning, bulk import (JSON/CSV).
4. **Persona manager** — voices per provider, patience budgets, prompt fragments, DSP/ambience defaults.
5. **Session inspector** — any session: timeline visualization (turns, VAD decisions, Smart Turn probabilities, interruptions with reasons, latencies), full transcript, plan JSON, judge input/output, audio playback with timeline scrubbing, cost breakdown. This is the debugging surface for "the interview felt off."
6. **Live monitor** — Talenoa's `/ws/monitor/{session_id}` pattern: list of active sessions (Redis presence), join to hear both directions + live transcript/events. Best-effort, isolated from the live session.
7. **Dashboards** — sessions/day, completion rates, judge latency, per-session and aggregate model costs (from `ai_invocations`), error rates.
8. **Users & tenants** — user list, quota overrides, org management (seam for future B2B).
9. **Feature flags & limits** — session caps, quotas, realism defaults, registered flags.

---

## 14. System architecture & infra

### 14.0 (This section number intentionally re-used below for design; architecture first.)

### Architecture `[MANDATORY]`

Talenoa's topology, ported:

```mermaid
flowchart LR
    B["Browser<br/>Next.js UI"] -->|HTTPS /api| LB["Regional HTTPS LB"]
    B -->|"WS /ws/browser"| LB
    LB --> FE["Cloud Run: frontend"]
    LB --> API["Cloud Run: api"]
    LB --> RT["Cloud Run: realtime"]
    RT --> GEM["Gemini Live"]
    RT --> AZ["Azure AI Foundry<br/>gpt-realtime"]
    RT --> TE["Silero VAD + Smart Turn v3.2<br/>LocalTurnEngine"]
    RT --> AMB["Ambience + Glass DSP"]
    RT --> SQL["Cloud SQL Postgres (private)"]
    RT --> RED["Memorystore Redis"]
    API --> SQL & RED & GCS["Cloud Storage"] & TASKS["Cloud Tasks"]
    TASKS --> WK["Cloud Run: worker<br/>judge + extraction + finalizers"]
    WK --> SQL & GCS & JUDGE["gpt-5.6-sol / gemini-3.1-pro"] & EXT["gemini-3.5-flash"]
```

- Region **asia-south1** primarily (Talenoa precedent). Same-origin LB routing: `/` `/app/*` `/admin/*` → frontend · `/api/*` → api · `/ws/*` → realtime.
- Realtime service sizing (start from Talenoa's proven numbers): 2 CPU/2 GiB, concurrency ~5, min 1 warm instance, 3600s timeout, session affinity, models+ambience preloaded at startup. Others: 1 CPU, concurrency 40 (frontend/api), worker 10.
- Redis is REQUIRED (fail startup without it, Talenoa-style): presence, config generation counters, monitor pub/sub, idempotency keys.
- Postgres: private IP, connector from Cloud Run. Migrations via a Cloud Run job in the deploy pipeline, never at service startup.
- GCS buckets: `*-user-docs`, `*-session-audio`, `*-ambience-assets` (assets also baked into the image `[AGENT DISCRETION]`).
- Secrets in Secret Manager: `GOOGLE_API_KEY` (or Vertex SA), `AZURE_OPENAI_*` (endpoint, key, deployments), Firebase admin creds, DB/Redis URLs.

### Data model (minimum tables) `[MANDATORY names/shape, DISCRETION on details]`

`organizations` · `users` (firebase_uid, org_id, quotas) · `case_files` (jsonb + version + completeness) · `case_documents` (gcs_uri, doc_type, extraction jsonb, status) · `question_bank_entries` · `personas` · `model_registry` · `prompt_registry` · `interview_plans` · `interview_sessions` (channel, persona, plan_id, model snapshot, status, timing, recording refs) · `session_turns` (role, transcript, start_ms, end_ms, audio offsets) · `session_events` (append-only: VAD, smart-turn probs, interruptions+reasons, barge-ins, latencies, config snapshots, failures — Talenoa `call_events` pattern) · `reports` (judge output jsonb, rubric/prompt/model versions) · `drill_runs` · `ai_invocations` (role, model, tokens, cost, latency, session_id) · `feature_flags`. All user-owned rows carry `org_id`; queries are tenant-scoped from day one.

### Environments & bootstrap `[MANDATORY]`

- GCP project: **`visavoice-gcp-project`** — builders have `gcloud` CLI access and must bootstrap all infra in it. **Firebase is already linked to this GCP project** — configure Auth providers (Google, phone, email/password for test accounts per §5.4) in the existing Firebase project; do not create a new one. (`[AGENT DISCRETION]`: raw gcloud scripts vs Terraform; either way, committed to the repo under `infra/` and re-runnable).
- GitHub: builders create a **private repo** under the owner's account (suggested name `visa-interview-ai`). Monorepo: `frontend/` (Next.js + TS) · `backend/` (Python FastAPI: api, realtime, worker as one codebase with service entrypoints, Talenoa-style `local_main` combined app for dev) · `infra/` · `docs/` (incl. `docs/decisions/`) · `assets/ambience/`.
- CI/CD: GitHub Actions → Workload Identity Federation → build → Artifact Registry → migration job → registry sync → deploy worker→api→realtime→frontend → health checks (Talenoa's flow).
- Local dev: `uvicorn backend.app.local_main:app --port 8000` + `npm run dev` with `/api` `/ws` rewrites; local Postgres+Redis (docker compose). Local must run the full loop against real model APIs.
- Environments: `prod` + local. No staging in v1 (superadmin flags are the safety valve).

### Security & privacy `[MANDATORY]`

Firebase Auth (Google + phone OTP; phone OTP doubles as duplicate-account friction). Backend verifies Firebase ID tokens; WS auth at connection. All user data tenant-scoped; docs and audio in GCS with no public access, signed URLs only, short TTL. Secrets never in code or client. Admin surface allowlisted + role-checked server-side. Prominent product disclaimers (§8.1). No payment data exists in v1. Account deletion: hard-delete user rows + GCS objects `[AGENT DISCRETION on mechanics]`.

---

# §14 (continued) — FRONTEND DESIGN SYSTEM `[MANDATORY — highest-priority section]`

The building agents are excellent engineers and poor designers. This section is therefore prescriptive to the pixel where it matters. Do not "improve" it with your own taste. Where a value is given, use it. Where something is unspecified, derive it from the closest specified pattern, never from generic component-library defaults.

## 14.1 Design direction: "Consular Modernism"

The feeling: a serious instrument that respects a high-stakes moment — calm, precise, quietly premium — with warmth in the details, not in decoration. Think: the confidence of a fintech (Mercury, Linear-era polish) crossed with the materiality of official documents (paper, ink, stamps) used *sparingly* as motif, never as costume.

**Hard bans (the AI-slop list — violations are bugs):**
- No purple/indigo-gradient anything; no gradient text; no `bg-gradient-to-r` hero washes.
- No glassmorphism cards, no floating 3D blobs, no particle backgrounds, no sparkles/✨, no robot/AI iconography, no "Powered by AI" badges.
- No emoji in product UI (marketing copy included).
- No untouched shadcn/Radix default styling — tokens below must be applied throughout.
- No centered-everything layouts; default is left-aligned, grid-disciplined.
- No generic illustration packs (unDraw etc.), no stock 3D characters.
- No `Inter` for display headings (body is fine); no default-blue links.
- No skeleton shimmer overuse; use the specified processing states.
- Never more than one accent color in view at a time (verdict states excepted).

## 14.2 Tokens

**Color (light theme only in v1 — dark mode OUT, do not half-ship it):**

```css
--paper:        #FAFAF7;  /* app background — warm off-white, never pure white */
--surface:      #FFFFFF;  /* cards */
--surface-sunk: #F4F4EF;  /* wells, code/transcript backgrounds */
--ink:          #16150F;  /* primary text — warm near-black */
--ink-2:        #5C5A50;  /* secondary text */
--ink-3:        #8B897D;  /* tertiary/captions */
--line:         #E7E5DC;  /* hairline borders */
--line-strong:  #D6D4C8;
--accent:       #1A3C34;  /* consular deep green — THE brand color: primary buttons, active states, focus */
--accent-ink:   #F2F7F2;  /* text on accent */
--accent-soft:  #E4EEE7;  /* accent-tinted fills, selected states */
--good:         #1E6B3C;  --good-soft:  #E3F0E3;
--warn:         #9A6B15;  --warn-soft:  #F7EED9;
--bad:          #A3271F;  --bad-soft:   #F8E5E1;
--verdict-refusal-paper: #FBF7EE; /* the 214(b) slip artifact */
--focus-ring:   #1A3C34 (2px, offset 2px);
```

**Typography** (self-host via `next/font`, no CDN):
- **Display/headings:** `Fraunces` (variable; use optical size; SemiBold for H1/H2). Distinctive, serious, editorial.
- **UI/body:** `Inter` (variable). 15px base on desktop, 16px mobile; line-height 1.55 body, 1.15 headings.
- **Mono (scores, timestamps, metrics, transcript meta):** `JetBrains Mono`. All numerals in metrics/scores use `font-variant-numeric: tabular-nums`.
- Scale (desktop): H1 40/44 · H2 28/32 · H3 20/26 · body 15/23 · small 13/18 · micro 11/16 (uppercase, tracked +0.06em, used for labels like "WINDOW 7", section eyebrows).

**Space & shape:** 4px base grid; component paddings from {8,12,16,20,24,32}; section rhythm 64/96. Radii: inputs+buttons **8px**, cards **12px**, modals/hero artifacts **16px**, pills **999px**. Never mix radii within one component family.

**Elevation:** borders-first, shadows-second. Default card = `1px solid var(--line)` + `box-shadow: 0 1px 2px rgb(22 21 15 / 0.04)`. Raised (popovers/menus): `0 4px 16px rgb(22 21 15 / 0.08), 0 1px 2px rgb(22 21 15 / 0.04)`. Nothing floats higher than that. No colored shadows.

## 14.3 Core components

**Buttons** (height 40px desktop / 44px touch; padding-x 16px; radius 8px; font Inter Medium 14px; transition 150ms ease-out on background, color, transform):
- *Primary:* bg `--accent`, text `--accent-ink`; hover: darken bg ~6%; active: `transform: scale(0.98)`; disabled: 40% opacity, no pointer events. Loading state: label fades to 60%, inline 14px spinner replaces left padding — button width must NOT change.
- *Secondary:* bg `--surface`, `1px solid --line-strong`, text `--ink`; hover bg `--surface-sunk`.
- *Ghost:* text `--ink-2`, no border; hover: bg `--surface-sunk`, text `--ink`.
- *Destructive:* secondary style with `--bad` text/border; solid `--bad` only inside confirmation modals.
- Icon buttons 40×40, 20px icons. Icons: **Lucide** exclusively, 1.5px stroke, `--ink-2` default.

**Inputs:** 40px, radius 8px, bg `--surface`, `1px solid --line-strong`; focus: border `--accent` + focus ring; error: border `--bad` + 13px message below with 16px Lucide `circle-alert`; label 13px Inter Medium `--ink-2` above, 6px gap. Never placeholder-as-label.

**Cards:** default per elevation spec; interactive cards hover: border `--line-strong` + shadow raises one step + 150ms; no lift-translate.

**Chips/annotations:** pill, 12px Inter Medium, 10px padding-x, 24px height; severity chips use `*-soft` bg with matching text color (`critical`=bad, `warning`=warn, `good`=good).

**Audio player (the signature component — build once, use everywhere):** a compact inline bar: 32px circular play button (accent), waveform strip (pre-rendered peaks from the audio slice, drawn in `--line-strong`, played portion `--accent`), mono timestamp `0:47–1:02`. One global playback singleton: starting any player stops the previous with a 100ms fade. Keyboard: space toggles when focused.

**Score dial:** SVG arc 270°, 8px stroke, track `--line`, fill = band color (bad/warn/accent/good), number in Fraunces 40px tabular, band label micro-caps beneath. Count-up + arc-sweep animation 900ms `cubic-bezier(0.22, 1, 0.36, 1)`, triggered on viewport entry, once.

**Dimension bars:** horizontal, 8px tall, radius 4px, track `--line`, fill band-colored; score right-aligned mono; animate width on first view (600ms, same easing, 60ms stagger between bars).

**Progress rail (wizards):** left rail desktop / top bar mobile; steps as 24px nodes — done: accent-filled with 12px check; current: accent ring, ink label; future: `--line` node, `--ink-3` label; connecting 1px line fills with accent as steps complete (300ms).

**Toasts:** bottom-center mobile / bottom-right desktop, surface card style, auto-dismiss 5s, max 1 visible. **Modals:** 16px radius, max-w 480px, overlay `rgb(22 21 15 / 0.4)`, enter: fade + scale 0.97→1 over 200ms; exit 150ms.

## 14.4 Motion system

- Durations: micro (hover/press) 150ms · standard (reveal/expand) 200–250ms · emphasis (score dial, verdict) 600–900ms. Easing: `ease-out` for micro; `cubic-bezier(0.22, 1, 0.36, 1)` ("confident settle") for everything larger. Nothing bounces. Nothing loops except audio waveforms and the live-interview presence indicator.
- Page/route transitions: content fades+rises 8px over 200ms. No slide-in-from-side theatrics.
- List/section reveals: 60ms stagger, max 6 items staggered (rest appear together).
- `prefers-reduced-motion`: all choreography collapses to simple fades ≤150ms. `[MANDATORY]`
- Implementation `[AGENT DISCRETION]`: Framer Motion or CSS; whatever you choose, centralize tokens (durations/easings) in one file.

## 14.5 Layout & responsiveness

Max content width 1120px, 24px gutters (16px mobile). App shell: slim top bar (wordmark left; readiness pill + avatar right), no sidebar for users (superadmin gets a left sidebar). Breakpoints: 640/1024. Mobile is a first-class citizen — Arjun is on a phone: all flows fully usable at 375px; interview room and results designed mobile-first, verified desktop.

## 14.6 Voice & copy `[MANDATORY]`

Calm, precise, second-person, zero hype. No exclamation marks anywhere in product UI. No "awesome/amazing/magic/supercharge". Feedback copy is direct and specific ("Your loan amount changed between two answers. Officers check this.") — harsh on the answer, respectful of the person; anxiety is the user's baseline state, so never mock, never catastrophize, and pair every criticism with the fix. Buttons are verbs: "Start interview", "Play this moment", "Drill this". The word "simulation" appears on every verdict surface.

## 14.7 Landing page (minimal, one screen + footer)

Eyebrow micro-caps "F1 VISA INTERVIEW PRACTICE" · H1 in Fraunces: "The window is brutal. Practice makes it boring." (or equal quality — this bar, not template-speak) · one-paragraph sub · primary CTA "Try your first interview" · a single self-playing muted demo artifact: a stylized 20s transcript-with-audio snippet of the officer interrupting a rambling answer (real product output, not a mockup) · three plain-text proof points (real questions from real interview patterns · every verdict explained, moment by moment · built for Indian applicants). Footer: disclaimer + terms/privacy. Nothing else. No pricing page, no testimonial carousel, no logo wall.

## 14.8 Screen-by-screen specs

**14.8.1 Auth:** single card on `--paper`, wordmark, "Continue with Google" (secondary style w/ Google mark) + phone OTP (inline country code, default +91; 6-digit OTP boxes 44×52, auto-advance, mono digits). No marketing copy on auth.

**14.8.2 Intake wizard (§5):** progress rail; one decision per screen; upload zone = dashed `--line-strong` well (radius 12) with doc-type chips appearing per file as `detected: Bank statement` with status (uploading → extracting [subtle pulse] → done [check] / needs review [warn chip]). Extraction review: two-column desktop (doc thumbnail left, fields right; tap-to-zoom doc), stacked mobile; each field shows provenance chip; edited fields mark `user_entered`. Gap-fill: card stacks, max 3–4 inputs visible, autosave, "back" never loses data. Case summary: the "your story on one page" document — Fraunces section heads, generous whitespace, completeness meter as thin accent bar with percentage; this page should feel like a beautifully typeset dossier.

**14.8.3 Pre-interview:** persona select as three cards (name, one-line temperament, patience hint as micro-caps e.g. "PATIENCE: LOW"); realism level segmented control (Clean/Standard/Full); mic check with live input-level waveform and a 3s "say something" echo test; interview date reminder if set; primary CTA "Walk to the window".

**14.8.4 Interview room — restraint is the design:** full-viewport, `--ink`-on-dark exception: room bg `#101511` (near-black green-tinted), all chrome minimal. Center: an abstract window — a thin 1px light rounded-rect frame (the glass) containing only a micro-caps sign "WINDOW 7" and a **presence indicator**: a 6px horizontal amplitude bar that animates with officer speech (officer = warm white), idle = slow 3s breathing pulse. NO avatar, NO face, NO waveform theatrics. Bottom rail: elapsed time (mono, dim), mute, end (ghost, dim red), captions toggle. Captions (off default): single line, bottom-third, 15px, officer lines only. User speech: hairline ring around the frame glows softly on user VAD activity. Connection chip top-right (dim; amber/red only on degradation). When the officer interrupts: captions (if on) show the cut — old line truncates with "—". The room must feel *quiet, procedural, slightly tense*. Session end: officer's final line, 800ms hold on silence, then auto-transition to processing.

**14.8.5 Processing state:** not a spinner. Dark→paper transition; centered card sequence, each line appearing as a checked step (300ms apart, mono micro-caps): "TRANSCRIPT SEALED" → "REVIEWING 23 ANSWERS" → "CHECKING AGAINST YOUR CASE FILE" → "PREPARING DECISION". Steps map loosely to real pipeline stages via WS/poll updates; if judging exceeds ~75s, swap final line to "This is taking longer than usual — we'll notify you" + allow leaving (dashboard card shows "Report ready" when done).

**14.8.6 Results (functional spec §9):** verdict artifact fills first viewport on `--paper`; the slip/stamp artifact is a CSS/SVG composition (subtle paper texture allowed ≤3% noise, 1px letterpress-style borders, mono typewriter details, an angled "SIMULATION" watermark at 8% opacity) — elegant, unmistakably fictional. Choreography on load: artifact fades/settles (600ms) → score dial sweep → officer's note types in (no per-character typewriter longer than 1.2s total). Then standard scroll sections per §9 with reveal staggers. Sticky mini-header appears after scrolling past the verdict: score + band + jump-nav (Moments · Transcript · Traps · Delivery · Next). Transcript annotations: user turns with findings get a 3px left border in severity color + chip; expanded state is an inset `--surface-sunk` panel with finding, audio player, model answer (styled as a quote block with accent left border), "Drill this" primary-small. Key-moments timeline: horizontal scroll on mobile; markers are 8px dots in severity colors on a 1px line with mono timestamps.

**14.8.7 Drill room:** interview room, but honest about mode: paper-light background version, window frame thinner, sign reads "PRACTICE — {CATEGORY}". Coach interludes: presence bar switches to accent green + a "COACH" micro-caps tag while feedback plays. Between variations: tiny progress dots (3–5). Mini-report: single card — category bar with animated delta ("+9 since Tuesday" in mono), per-answer chips linking to audio, one next-step line.

**14.8.8 Dashboard:** greeting ("Good evening, Arjun" — no exclamation), readiness card (dial + band + delta chip), interview-date countdown card if set (mono day count, quiet urgency: "23 days"), dimension mini-bars, primary "Start interview" card, drill recommendation cards (severity-tinted left border, one line of why), recent sessions list. Empty states: designed, warm, specific ("Your case file is ready. Your first officer is waiting." / illustration = none; typography carries it).

**14.8.9 History/Progress:** sessions table (date, type, persona, duration, score chip → report); progress chart: readiness over time as a stepped line (accent, 2px) with band regions as faint horizontal tints; per-dimension small multiples beneath. Charts: minimal axes, mono tick labels, no gridline soup, no chart-library default theming visible.

**14.8.10 Superadmin:** function over beauty but same tokens (it will be demoed): left sidebar nav, dense tables (13px, mono for ids/numbers), session-inspector timeline as horizontal lanes (officer audio / user audio / events) with zoom + click-to-play; JSON viewers collapsed by default. No design heroics required beyond consistency.

## 14.9 Accessibility `[MANDATORY]`

WCAG AA contrast throughout (the token palette passes; verify `--ink-3` usage stays ≥14px). Full keyboard operability incl. audio players and transcript chips; visible focus rings (never `outline: none` without replacement); ARIA live regions for processing steps and interview captions; Clean realism mode doubles as the reduced-audio-complexity mode; reduced-motion per §14.4.

---

## 15. Observability `[MANDATORY]`

Port Talenoa's event discipline wholesale: every session accumulates an append-only `session_events` timeline — VAD state changes, Smart Turn probabilities, turn commits, officer interruptions (with trigger reason), barge-ins, per-turn latency (user-speech-end → officer-audio-start, broken into model/network/processing where measurable), bridge lifecycle, config snapshot at session start, failures with context. Judge/planner/extractor runs log to `ai_invocations` (model, prompt version, tokens, computed cost, latency, outcome). Cloud Logging structured logs; Cloud Monitoring alerts `[AGENT DISCRETION]` on: realtime error rate, judge failure rate, p90 officer latency, session-drop rate. Superadmin dashboards read from these tables. Cost per session must be answerable to the paisa from day one.

---

## 16. Non-functional requirements

- **Latency:** §1.2 targets; measure and log per turn. The glass DSP+ambience path must add <10ms.
- **Reliability:** dropped WS → graceful partial-session handling everywhere; judge retries + model fallback chain; no user-visible dead ends (every error state has designed copy + a way forward).
- **Cost control:** server-enforced session caps (§7.1), per-user quotas (§11), superadmin kill-switches per model role; `ai_invocations` cost tracking.
- **Concurrency v1:** sized for demo/pilot — ~20 concurrent interviews (realtime max 3 instances × concurrency 5 baseline; bump via config if needed).
- **Legal posture:** simulation disclaimers on landing, verdict surfaces, and footer; no government names/seals in artifacts; judge never outputs real-world probability claims or legal advice.

---

## 17. Milestones & acceptance `[MANDATORY sequence; DISCRETION on internals]`

**M0 — Bootstrap.** Private GitHub repo, monorepo scaffold, GCP project `visavoice-gcp-project` infra up (LB, Cloud Run ×4, Cloud SQL, Redis, GCS, Secret Manager, Artifact Registry), CI/CD deploying hello-world services through the LB, local dev loop working. *Exit:* deployed skeleton reachable; local `local_main` + frontend runs.

**M1 — Talking officer (the tracer bullet).** Ported voice core (WS bridge, LocalTurnEngine, Silero+Smart Turn, barge-in, audio hooks) + Gemini Live bridge + hardcoded Neutral persona + glass DSP + basic consulate ambience + minimal interview room UI + session/turn/event persistence + recording w/ offsets. Also: the §7.9 voice test harness (client, audio library, assertion suite); Azure gpt-realtime bridge built; **latency spike measured and documented for both providers from asia-south1** (`docs/decisions/latency.md`). *Exit (agent-verifiable):* harness completes a full 3-minute scripted interview; officer interruption fires on the 30s-ramble clip with correct event logging; glass DSP spectrally verified; session fully inspectable in DB. *Exit (owner):* a real human talking test on the deployed URL, with a "what to listen for" checklist provided — owner sign-off on feel.

**M2 — Case & plan.** Firebase auth, intake wizard with gemini-3.5-flash extraction, case file, question bank schema + ≥120 seeded entries, Interview Planner, plan-driven officer prompts, personas ×3, pre-interview screen. *Exit:* seed script provisions all §5.4 mock profiles + test accounts through the real extraction pipeline; two different mock profiles get visibly different, case-specific interviews incl. one working trap.

**M3 — Judgment & the hero.** Judge pipeline (Cloud Tasks worker, gpt-5.6-sol + fallback), derived metrics, report schema, processing state, full results screen per spec (verdict artifact, dial, timeline, annotated transcript with playable refs, traps, metrics, drill CTAs). *Exit:* end-to-end signup→report in <20 min; every finding plays audio; design review against §14 passes.

**M4 — Drill & progress.** Drill mode with coach interludes + mini-reports, dashboard, history, progress charts, quotas. *Exit:* report → drill → measurable delta on dashboard.

**M5 — Superadmin & ops.** Full §13 panel incl. session inspector + live monitor, model/prompt registries wired everywhere, dashboards, flags, alerts. *Exit:* swap officer model from panel with no deploy; live-monitor a session; inspect any past session's full timeline.

**M6 — Polish & demo.** Landing page, copy pass (§14.6 audit), motion/choreography audit, mobile audit at 375px, accessibility pass, empty/error states, a scripted 10-minute demo flow documented in `docs/demo.md` (using the §5.4 test accounts), `docs/testing.md` complete and verified against the deployed environment, 20-session burn-in without a lost session.

Every milestone: update `docs/decisions/` with significant choices made under `[AGENT DISCRETION]`.

---

## 18. Explicit agent freedoms

You are trusted to decide (and document): Python framework internals, ORM/migrations tooling, state management on the frontend, exact Azure realtime event choreography, extraction schemas per doc type, drift-detection implementation, recording storage format, Terraform-vs-gcloud, chart rendering approach, test strategy (minimum: unit tests for the turn engine port and judge-schema validation; the rest is yours), and anything §14 doesn't specify visually. You are NOT trusted to reinterpret: scope (§1.1), the port-and-adapt strategy (§2), the plan/officer/judge separation (§6–8), the rubric (§8.1), local-turn-mode-always (§7.2), the design system (§14), or the milestone sequence (§17).

Build it like you'd want to use it the night before your own interview.

— End of PRD —
