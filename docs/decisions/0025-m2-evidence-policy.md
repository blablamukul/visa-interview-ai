# 0025 - Persisted semantic evidence for the M2 exit gate

Date: 2026-07-18
Status: accepted
Milestone: M2 - Case and plan

## Context

Two different plan JSON fingerprints do not prove that applicants heard different case-specific
questions. Likewise, a trap object does not prove the officer asked a setup and a reframed probe.
Agents cannot judge audio by listening, and deterministic fallback planning alone does not prove
the configured provider path works.

## Decision

- Run all voice verification through the PRD section 7.9 harness. Agents do not listen to audio or
  claim naturalness, immersion, or latency feel.
- Treat persisted session rows, immutable plan context, officer transcripts, ordered turn/event
  sequences, recording references, and AI invocation rows as the M2 source of truth.
- Require Arjun and Priya sessions to contain distinct spoken officer questions semantically linked
  to their own selected plan and canonical case facts. Lexical difference or plan hashes alone are
  insufficient.
- Require Arjun's trap setup and probe to be ordered officer questions, separated by an intervening
  officer turn, linked to the first and final probe areas, framed from different angles, and bound
  to immutable ground-truth hashes containing both INR 3,800,000 and INR 4,000,000 claims.
- Exercise the conflict rather than merely mentioning it: the harness answers the setup with the
  self-reported INR 4,000,000 claim and the later probe with the document-backed INR 3,800,000
  claim. Same-amount or reversed answers do not satisfy the M2 trap gate.
- Validate every Arjun/Priya pair when a scenario repeats; do not accept only the final repetition.
- Require provider-backed planner invocation evidence for the milestone run. Deterministic fallback
  remains a reliability feature but cannot by itself satisfy the M2 provider gate. The same
  succeeded invocation row must identify `gemini` or `azure`, identify a non-placeholder model,
  and carry valid prompt, input, and output SHA-256 fingerprints.
- Apply the same gate locally and against the deployed GCP environment. Queue the deployed URL and
  listening checklist for the owner, then continue agent-verifiable work without inventing human
  sign-off.

## Consequences

- The M2 exit criterion measures what the officer actually asked, not merely what the planner
  intended.
- Trap evidence is reproducible from database and recording artifacts without subjective audio
  judgment.
- Provider outages remain survivable, but a fallback-only run is reported honestly as insufficient
  milestone evidence.
