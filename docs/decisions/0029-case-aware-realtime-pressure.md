# 0029 - Case-aware realtime pressure without generic answer scoring

Date: 2026-07-20
Status: accepted
Milestone: M2 - Case and plan

## Context

The existing officer interruption engine enforced persona patience and could detect a missing plan
`want`, but the M2 voice harness only proved the general long-ramble cutoff. The canonical Arjun
trap also proved a scheduled setup and late probe, not an immediate response to a short explicit
38-lakh/40-lakh contradiction.

## Decision

- Keep the existing duration-based patience cutoff unchanged.
- With a non-empty live applicant transcript, an answer that omits the active plan's required fact
  may be cut off as `missing_plan_want` at `want_grace_ms`, before the general patience limit.
- A transcriptless active answer may use `plan_want_deadline` for the active structured plan
  `want`. The deadline is never earlier than 6,000 ms and remains at least 1,000 ms before persisted
  persona patience. This is explicitly a plan deadline, not proof that the answer was semantically
  wrong or evasive. The forced re-ask retains the same plan question and does not advance the plan
  cursor.
- Immediate contradiction pressure is deterministic and narrow: it applies only when a short,
  completed answer names exactly one normalized amount from a persisted multi-claim consistency
  trap. Vague, unrelated, long, or already reconciled answers are not classified as wrong.
- Trap setup and probe answers keep transcript-backed `missing_plan_want` and persona patience, but
  disable the transcriptless `plan_want_deadline`. This lets the final numeric transcript arrive
  before contradiction comparison instead of cutting a correct case answer at the generic six-second
  plan deadline. Each trap can issue at most one immediate contradiction challenge.
- On the trap setup commit, the realtime provider receives both immutable claim amounts and a
  conditional instruction to challenge exactly one unmatched amount immediately. Final transcript
  detection persists `case_contradiction_challenge`; if the provider began a generic response, the
  runtime suppresses it and queues one sharp, professional reconciliation question.
- Gemini replacement prompts are submitted as a new complete `client_content` turn only after the
  applicant realtime-input activity has closed. The runtime suppresses any already-started generic
  response while Gemini finishes it server-side and delivers the queued challenge. Mixing
  `client_content` or realtime text into an open explicit activity produced deterministic provider
  `1007 Precondition check failed` errors and is forbidden by the bridge contract.
- If the applicant has already opened a new realtime input turn by the time a late transcript is
  evaluated, the runtime records a skipped contradiction challenge and keeps the interview alive;
  it never mixes replacement content into that active turn.
- The immediate challenge is separate from ADR 0025's later final-area trap probe. A challenge reply
  does not consume an unasked planned question.
- The M2 voice gate uses three independent sessions: Arjun case-plan, Priya case-plan, and Priya
  plan-want pressure. Separating pressure from Arjun preserves ADR 0025's complete setup/probe flow
  and keeps the Arjun/Priya case-plan comparison stable.
- The Priya pressure session uses a case-neutral evasive fixture and strict persona patience of
  11,000 ms. Gemini's truthful transcriptless path requires
  `officer_interruption.reason=plan_want_deadline` at or after 6,000 ms while the fixture is still
  streaming, officer audio after that interruption but before the clip completes, and persisted
  event-to-turn linkage. The interruption event records whether a transcript was available at the
  trigger instant. The linked user turn must be interrupted, carry matching plan/probe/question
  metadata, and finish before persisted patience; Gemini may still deliver its final transcript
  after the forced `activity_end`.
- A cutoff is not sufficient by itself. The first subsequent non-interrupted officer turn must
  semantically re-ask the persisted `required_want`, and no applicant turn may intervene. Sanitized
  evidence exposes `plan_want_cutoff_follow_up_turn_sequence` and the SHA-256
  `plan_want_cutoff_follow_up_question_fingerprint` without exposing credentials.
- Arjun evidence requires `case_contradiction_challenge` to link the short 40-lakh setup answer to
  the exact persisted 38-lakh conflicting claim. The first subsequent non-interrupted officer turn
  must mention both amounts and demand reconciliation before any later applicant turn. The later
  setup/probe trap assertion still runs independently.
- The deployed suite reports `m2_case_plan_verified`,
  `m2_immediate_case_contradiction_verified`, and `m2_plan_want_cutoff_verified`, with one
  contradiction verification and one pressure verification per M2 iteration.
- Gemini is the M2 launch-gated pressure provider. Azure realtime remains swappable for other live
  scenarios, but reliable live-streaming semantic pressure is provider-limited and deferred beyond
  M2; an Azure run cannot replace the Gemini M2 pressure gate.

## Consequences

- M2 proves case-aware plan pressure through the public voice protocol and persisted evidence, not
  model prompt intent alone. `plan_want_deadline` is duration-backed; only `missing_plan_want` is a
  transcript-backed semantic omission.
- The runtime does not add random intimidation, semantic "wrong answer" scoring, or any M3 judge
  behavior.
- A provider can still pass general patience interruption and ordinary case-plan interviews without
  qualifying for the M2 plan-pressure gate. This keeps provider limitations explicit instead of
  weakening the launch assertion.
