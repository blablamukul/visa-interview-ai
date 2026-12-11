# 0042 - Dynamic planner diversity and grounding

Date: 2026-07-22
Status: accepted
Milestone: M3.5 - Dynamic planner and officer behavior

## Context

The earlier planner selected a deterministic set of bank entries from case archetypes. Different
personas could therefore receive byte-identical question sequences, prior-session questions were
loaded but did not constrain generation, and follow-up chains were stored without making the live
officer react to the applicant's answer. Phase C also needs current-era security screening and
corpus heuristics without exposing raw Reddit material.

The product must remain testable before the corpus import completes. Temporary security and corpus
fixtures therefore need the same consumer contract as the curated corpus so integration is a data
swap rather than another planner rewrite.

## Decision

- An interview plan is a set of ranked coverage goals, persona strategy, time budget, exclusions,
  answer-conditioned follow-up branches, server-owned trap directives, and matched corpus
  heuristics. It is not a verbatim runtime script.
- The active Gemini planner uses temperature `0.7` and fresh-composition instructions. Active
  officer and planner registry entries have no Azure or other paid third-party fallback; the
  project-wide billing boundary is Gemini/GCP only.
- Every normalized prior-session officer question is a hard exclusion. Provider output and
  deterministic fallback output are rejected when they repeat or closely paraphrase an excluded
  question.
- Deterministic fallback prefers the persona's normal opening bank, but cumulative same-case
  history may exhaust it. In that case the opener is selected from an unselected, non-security,
  prior-filtered corpus question that is also distinct from the current plan; fallback never
  weakens or clears history exclusions merely to obtain an opening.
- Near-duplicate detection combines normalized character-sequence similarity (`0.82`), token
  Jaccard similarity (`0.75`), and alias-folded semantic-token similarity (`0.75`). The deployed
  diversity gate compares primary questions from two same-case, different-persona plans and allows
  at most `0.25` near-duplicate overlap. Mandatory security screening and contingent follow-ups are
  excluded from that primary-question denominator.
- Persona differentiation is structured data: probe-area weights, pacing, and a one-or-two
  follow-up target. Provider output cannot remove or spoof the server-selected persona strategy.
- The two current-era security kinds are `past_harm_or_persecution` and
  `return_harm_or_persecution`, in that observed order. Return-conditional language takes
  precedence during classification so a prospective question is not collapsed into the past-harm
  family. Before corpus handoff completed, versioned stub entries provided multiple observed-style
  phrasings per kind so a second session could honor prior exclusions without dropping screening;
  production now carries the imported `0005_corpus` rows.
- Follow-up branches carry answer and exclusion signals. The live runtime selects a branch only
  after matching the current applicant answer and asks at least one contextual follow-up before
  advancing the topic.
- Only non-killed high- or medium-confidence corpus heuristics enter planner, officer, and judge
  context. End-user grounding is aggregate and tiered; raw source quotes, URLs, and tips remain
  internal.

## Consequences

- Same-case interviews can cover the same risk surface while differing materially in wording,
  order, and emphasis.
- A provider response cannot silently reintroduce a prior question, remove current-era security
  coverage, change persona weights, arm a trap, or invent corpus provenance.
- Long-lived acceptance accounts remain plannable after their static opener variants are exhausted;
  the regression includes one complete prior plan plus every static opening candidate.
- The similarity thresholds and overlap fraction are acceptance policy and must change through a
  new ADR rather than an unrecorded test adjustment.
- Corpus completion replaces stub rows and metadata without changing planner, runtime, or judge
  code.
- Corpus readback found the paired sequence in four current posts and eight active linked
  archetypes. The highest-weight observed pair asks whether the applicant is being harmed in the
  home country and whether they fear returning; intent-to-harm and weapons/explosives remain
  separate concepts and are not substitutes for this sequence.
- The local guarded Strict/Neutral closeout used one case and produced a plan near-duplicate
  fraction of 0.25, a spoken-question fraction of 0.0, 14 prior-question exclusions in the second
  plan, and distinct probe emphasis. These values are acceptance evidence for the swap-compatible
  planner contract. The real snapshot import completed at `0005_corpus`. Exact-SHA `m35-c`
  execution `visavoice-voice-harness-kgldw` was attempted once, but Smart Turn started officer
  audio before the first applicant fixture ended; real-corpus runtime consumption therefore remains
  deferred rather than being inferred from an unreachable assertion.
