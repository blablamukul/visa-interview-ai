# 0007 - Mandatory local turn-taking and interruption draining

Date: 2026-07-18
Status: accepted

## Context

The PRD requires provider automatic VAD to remain disabled. Silero VAD and
Smart Turn v3.2 must own user activity boundaries for both Gemini and Azure,
including officer-forced interruption of a still-speaking applicant.

## Decision

- Port Talenoa's 16 kHz, 512-sample Silero framing, per-session recurrent
  state, 256 ms pre-roll, asymmetric barge-in confirmation, and Smart Turn
  candidate-silence policy.
- Treat `local` as the only valid mode. Invalid optional tuning falls back to
  safe local defaults and never enables provider VAD.
- Set the product default Smart Turn completion threshold to `0.70` rather
  than Talenoa's generic `0.50`. A live three-minute fixture replay showed a
  clause-boundary false commit at `0.6525`; `0.70` held that pause while the
  same utterance's final `0.9816` decision committed once. The threshold
  remains registry-configurable for later persona or phase tuning.
- Expose forced turn closure as the provider-neutral
  `LocalTurnEngine.force_interruption(ForcedInterruption(...))` boundary.
  Persona wording and provider event choreography remain outside the engine.
- After forced closure, enter a draining state: continuing speech is observed
  for timing/telemetry but is not forwarded and cannot become a second
  barge-in. Detection re-arms only after the normal silence window.
- Fetch model weights at image build time and verify exact size plus SHA-256.
  Silero is pinned to upstream revision
  `76e3dc408eb2a5c655c34e230d2d5459b4439daa`; Smart Turn v3.2 is pinned to
  Hugging Face revision `f766f81d3cfdf7737ac64aad813d91bbfd56bf93`.
  Runtime loading does not require public-network egress.

## Consequences

- Provider bridges receive one ordered activity-end event per forced
  interruption and cannot accidentally cancel their reply on the ramble tail.
- Model substitution, branch drift, and truncated downloads fail before an
  ONNX session is created.
- ONNX sessions are process-wide while VAD recurrence and policy state remain
  isolated per interview session.
- The checked-in finance-answer regression prevents internal sentence pauses
  from being split into separate applicant turns.
