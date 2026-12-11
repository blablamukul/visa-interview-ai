# 0040 - Canonical transcript and verdict binding

Date: 2026-07-22
Status: accepted
Milestone: M3.5 - Runtime and truth

## Context

Gemini Live side-channel captions contained attribution errors, hallucinated words, and text from
officer responses whose audio was cancelled. They could not remain the report or replay source of
truth. The first M3 reports also allowed the spoken outcome and report outcome to diverge.

The owner requires a report within 60 seconds of session end and has Gemini/GCP credits only.
Gemini Batch is too slow, the Live API is not the transcript-of-record engine, and third-party paid
speech APIs are outside the billing boundary.

## Decision

- Immediately after session end, send both complete synchronized WAVs in one synchronous Gemini
  Interactions request (`client.interactions.create`) using `gemini-3.6-flash`. This is the current
  synchronous equivalent of `generateContent`; it is not the Batch API or Live API. The caller and
  officer files remain separate labeled audio parts in the same request, and `store=false` prevents
  server-side interaction retention.
- Prompt for the finest reliable short-segment boundaries, overlap annotations, honest
  garble/uncertainty labels, and vocabulary including lakh, crore, I-20, DS-160, SEVIS, 214(b),
  university names, and Indian place names. The measured per-word JSON form is not operationally
  viable inside the mandatory synchronous latency/cost envelope; second-level segment replay
  anchors are the permitted §3.2 form used in production.
- Strict Pydantic validation remains the server boundary after using Gemini's supported structural
  response-schema subset. Transcript latency, tokens, pricing and estimated cost are persisted.
- The synchronous transcript interaction uses minimal thinking and the model's full 65,536-token
  output ceiling. Only an exact `completed` interaction status is parseable; `incomplete`,
  `budget_exceeded`, missing status, or any other terminal state fails before JSON parsing with the
  visible output-token count. Input, visible output, and thought tokens are recorded; thought
  tokens are costed at the output rate. Prompt v2 keeps the actual payload compact by requiring
  short utterance segments and empty per-word arrays; the high ceiling prevents a repeat of the
  truncation failure without encouraging longer output.
- If the full-audio result omits a verdict while the final persisted officer turn proves that a
  non-cancelled verdict response was played, make one audio-only recovery interaction over the
  final 15 seconds of both channels. The live side-channel text is a boolean trigger only and is
  never copied into canonical data or the recovery prompt. Recovery accepts only original/global
  timestamps inside that tail window, merges only the audible model-produced verdict segment, and
  shares the original 55-second timeout. Relative timestamps are rejected rather than guessed.
- The judge, report transcript, every report reference and every replay slice use only canonical
  `tx_*` turns. Live captions and generated-but-unplayed officer text are never factual evidence.
- Canonical overlap uses the separated-audio VAD decision in ADR 0039. Gemini's model overlap
  annotations are retained for audit but do not drive the overlap gate or applicant scoring.
- The runtime owns closing behavior and demands exactly one spoken simulated verdict. A closing
  turn without approval or a 214(b) refusal is retried once and cannot complete the session. The
  canonical officer audio extracts that outcome, persistence validates it, and the report outcome
  is structurally rebound to it.
- System/audio-artifact-only negative findings become explicit non-scoring `audio_issue` findings.
  Narrow Gemini schema-subset errors such as excess duplicate refs or malformed coaching sentence
  count are repaired deterministically before strict validation so an otherwise-valid first judge
  response does not spend the deadline on repeated paid calls.
- One shared token-aware matcher now filters profile-matched corpus heuristics to only those
  triggered by canonical applicant turns. Judge prompt v7 receives their exact matched turn IDs;
  the server drops unavailable or untriggered citations, canonicalizes tier/direction metadata,
  and attaches an omitted required heuristic only when one finding unambiguously cites its matched
  turn. The deployed harness imports the same matcher and rejects both missing and untriggered
  report grounding.
- The judge deadline is absolute from `session.ended_at + 60 seconds`, not a new budget after
  transcription. Two seconds are reserved for report construction and persistence. Every primary,
  correction, and fallback timeout is clamped to the remaining monotonic deadline; shortened
  release windows scale the fallback reserve, and validation hints carry across providers. An
  outer absolute timeout also guards canonical transcription, metric persistence, report assembly,
  attempt writes, and the final ready-state commit, so a slow non-provider phase cannot publish a
  late report.
- No transcript fallback is active. Google Cloud Speech-to-Text/Chirp is the only permitted escape
  hatch, and it requires a separate evidence ADR before implementation. Gemini Batch, Gemini Live
  transcription, Deepgram, AssemblyAI and other third-party paid APIs are not permitted here.

## Consequences

- Canonical transcript creation and judgment are auditable, costed, tenant-scoped and replayable.
- Completed sessions without a recognized spoken verdict remain delayed instead of producing an
  unbound report.
- Retained production session `b33c04e4bea54f32b935fd6d39ca60e7` exposed the tail omission: the
  full-audio request missed the final played 214(b) line. A synchronous Interactions proof over the
  final 15 seconds recovered `I cannot approve your visa under Section 214(b).` at global
  243,917-247,157 ms using 861 input, 214 output, and zero thought tokens. Commit `090e9ce` turns
  that evidence into the guarded recovery path without promoting live caption text.
- Retained production session `72998ebfa63c4ea2a2231424c8c404af` exposed the prior 6,000-token
  ceiling: the interaction ended `incomplete` after 5,983 visible tokens and cut its JSON at
  58,000 ms of a 251,371 ms recording. A full-ceiling per-word replay completed and captured the
  final 214(b) verdict, but required 29,697 output tokens, 116,496 ms, and an estimated INR 20.56.
  The same audio with prompt v2 produced 37 labeled short segments through 250,500 ms, captured
  `I cannot approve your visa under section 214(b).`, and completed in 27,588 ms using 12,841
  input and 3,263 output tokens at an estimated INR 3.72. This measured deadline/cost result is why
  production uses the §3.2-accepted segment-anchor form while retaining the model's full ceiling.
- Local Priya session `5897c36691804e4cb12b7928904aff3e` produced 22 labeled canonical turns,
  zero VAD-measured unplanned overlap, a `refused_214b` spoken/report match, and report
  `faeee870a8b74684a6087bcddf353fbb`. Transcript latency was 45,975 ms, estimated transcript cost
  was INR 2.7699, one Gemini 3.6 Flash judge call took 9,106 ms, and the report was ready
  55,786 ms after it was queued at session end.
- The minimal-thinking configuration was benchmarked directly against retained synchronized audio
  from session `e1abadef54e04e46ac91d70a8c01160e`: 243 seconds of audio produced 37 segments in
  29,802 ms using 12,395 input and 4,198 output tokens. This replaces the prior configuration that
  exhausted the 55-second transcript timeout on the same long-session class.
- The guarded fresh-account closeout independently confirmed the production-shaped deadline on two
  live sessions. Strict session `33df8929f6a7494fa2c9c1d532c28ead` reached the 240-second budget,
  waited for the active applicant turn, replaced the ordinary in-flight response with the mandatory
  verdict, and persisted `time_budget_completed`; Neutral session
  `bdecc6b0e872460186c8ae3cf27f0ad2` completed naturally. Their canonical transcripts took
  24,486/25,695 ms, their full reports were ready in 35,258/37,005 ms, and both spoken/report
  outcomes were `refused_214b`.
