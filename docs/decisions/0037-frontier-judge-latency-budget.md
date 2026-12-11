# 0037 - Frontier judge latency budget

Date: 2026-07-21
Status: accepted by owner
Milestone: M3 - Judgment and results

## Context

An earlier deployed M3 acceptance attempt reached the strict Gemini report
boundary after a 26-second frontier-model call. Two model answers required a
grounding repair, but the original 56-second evaluator ceiling left only 12
seconds for the full strict-JSON correction. The correction timed out even
though authentication, five-document intake, interview persistence, task
dispatch, and the initial judge response all worked.

The owner explicitly chose judge quality over an artificial short cutoff: the
frontier judge must keep high reasoning effort and may take longer to finish.
Weakening grounding, citation, schema, or legal-safety validation is not an
acceptable way to satisfy a latency counter.

## Decision

- Keep Azure `gpt-5.6-sol` at `xhigh` as the primary judge and Gemini Pro as the
  configured fallback.
- Give each provider call up to 60 seconds inside a 120-second evaluator
  ceiling, reserving 60 seconds after the initial primary window.
- After a primary transport timeout, Gemini receives a complete 60-second
  window. If Gemini returns earlier but fails strict validation, the correction
  receives the remaining evaluator budget.
- Keep the existing 75-second honest slow-processing state and manual retry
  behavior. The unattended acceptance permits up to 180 seconds from voice end
  to report readiness while retaining the mandatory under-20-minute complete
  signup-to-report journey.
- Preserve every strict report invariant: transcript references, playable audio,
  exact trap IDs, case-grounded two-to-three-sentence model answers, rubric-only
  scores, and no legal advice or real-world outcome probability.

## Consequences

- The original 60-second report target is now an optimization target rather
  than a hard cutoff for frontier reasoning, by explicit owner direction on
  2026-07-21.
- A slower report remains a designed product state rather than a failure: the
  interview is safe, the user may leave, and the ready report remains attached
  to the session.
- Production acceptance records the actual judge and end-to-ready timings; it
  does not claim the original 60-second target when the measured run exceeds it.
