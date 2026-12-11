# 0023 - Server-owned case derivations and planner archetypes

Date: 2026-07-18
Status: accepted
Milestone: M2 - Case and plan

## Context

The case file accepts document evidence and free-text applicant answers, but planner triggers need
stable normalized facts. Some fields, especially university ranking tier, are derived product
metadata and must not become applicant-authored claims. Sentinel answers such as `none`, `[]`, or
`0` must also not create false risk flags.

## Decision

- Keep raw extracted and user-entered facts as append-only claims. Normalize only the planner view;
  never rewrite the original claim text or collapse Arjun's INR 3,800,000 document claim and INR
  4,000,000 user claim.
- Derive `admission.ranking_tier` on the server whenever the university is extracted, entered,
  changed, or cleared. Direct API set or clear operations for the ranking field are ignored. A
  university clear resolves the prior tier to the system-derived `unclassified` value.
- Normalize free-text finance, scholarship, sponsor, family, refusal, and work answers into the
  structured paths used by question-bank triggers. Amount parsing supports Indian and U.S.
  notation while preserving currency and display text.
- Derive archetypes from normalized active facts. Empty values and explicit negative sentinels do
  not activate risks. Funding archetypes distinguish loan, savings/self-funding, sponsor,
  scholarship, and multiple-source cases.
- Keep deterministic archetype and eligible-question selection on the server. The model may rank
  or phrase a plan only within the server-authorized question set.

## Consequences

- Applicant edits cannot promote or demote a university by writing a ranking label.
- Manually entered cases drive the same finance, sponsor, family, refusal, and work probes as
  document-extracted cases.
- Planner selection stays explainable and reproducible, including the planted unresolved Arjun
  loan conflict.

