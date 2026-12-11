# AI Visa Interview Simulator

An application that lets student-visa applicants practise a realistic spoken interview based on their own documents, then shows where their answers need work.

**Role:** Founder and sole engineer · **Period:** 2026 · **Status:** Private beta · **Team:** solo

## The problem

Visa applicants often prepare by memorising generic question lists or paying for short human mock interviews. Neither approach reliably tests whether spoken answers agree with the applicant's documents, funding story and previous statements. The costly part is not access to more questions; it is finding contradictions and weak explanations before a consequential interview. This independent founder project gives applicants repeatable, case-specific practice and evidence-linked feedback without requiring a coach to review every attempt.

## What I built

- Built the product end to end, from document intake and authentication to the live interview, results experience and production deployment.
- Converted uploaded case documents and form answers into versioned claims, preserving source provenance and surfacing conflicts instead of silently choosing a value.
- Generated dynamic interview plans from case risks, prior-session history, officer persona and a curated 850-question corpus.
- Ran low-latency voice interviews over WebSockets with local turn detection, interruption handling, ambience, audio effects and explicit session state.
- Recorded separate applicant and officer audio channels and produced a canonical, replayable transcript after each session.
- Evaluated answers through a transcript-linked judge that binds findings to playable evidence and keeps the spoken outcome consistent with the written report.
- Built resumable intake, interview history, report, drill and corpus-administration interfaces, plus automated release and production verification paths.

## Architecture

```mermaid
flowchart LR
    A[Applicant browser] --> W[Web application] --> API[API service]
    API --> I[Case intake]
    I --> O[Object storage]
    I --> DB[(PostgreSQL)]
    API --> P[Dynamic planner] --> DB
    W <--> R[Realtime service]
    P --> R
    R <--> V[Streaming voice model]
    R <--> X[(Redis)]
    R --> C[Separate audio channels] --> Q[Task queue and worker] --> J[Transcript and judge] --> DB
    DB --> W
```

The applicant first uploads evidence and reviews extracted claims; the API stores documents separately from the relational case model. Starting an interview freezes a case-file version and asks the planner for a validated plan grounded only in eligible claims and corpus entries. The realtime service consumes that plan, coordinates local turn-taking with the streaming voice model, and persists events while keeping the two speakers' audio separate. Session completion enqueues background work only after the recordings and session state are durable. The worker creates the transcript of record, evaluates it, persists evidence-linked findings, and returns the completed report through the web application. These boundaries keep latency-sensitive audio isolated from document processing and slower post-session reasoning.

## The hardest problem

The difficult part was making each interview varied without allowing the model to rewrite the applicant's case. A naive design would place the complete case file and question bank in a realtime prompt and ask the model to improvise. That fails in subtle ways: conflicting document values can be collapsed into a convenient fiction, previous questions can reappear, invented facts can become traps, and the resulting behaviour is difficult to reproduce or audit.

I split planning authority between deterministic server code and constrained model output. The server selects eligible claims, unresolved conflicts, corpus heuristics, prior-question exclusions and persona strategy. The model may vary probe wording, ordering and follow-up branches, but its response must pass a strict schema and match the server-owned case, version and allowed references. Consistency traps and mandatory screening remain server-owned; invalid, timed-out or cross-case output falls back to a deterministic plan. The persisted record includes input and output hashes, registry versions, selected evidence and the exact rendered officer context, while a runtime tracker exposes only the current probe rather than the full case file.

I verified the boundary with adversarial and regression tests covering unresolved financial conflicts, forbidden question identifiers, unresolved placeholders, repeated prior questions, malformed provider output and provider failure. Tests assert that fallback remains case-specific, that model output cannot arm or alter a trap, and that different personas produce materially different plans without escaping the same evidence set. Verification spans service, persistence, realtime, browser and deployed voice-harness checks.

## Scale and outcomes

The private beta is grounded in an 850-question curated corpus. I do not yet treat beta activity as evidence of scale. Engineering evidence is stronger at this stage: the repository has eight database migrations, 46 architecture decision records and three independently runnable backend roles for API, realtime traffic and background work. The system also includes automated browser tests and a production-shaped voice harness that exercises recorded audio through planning, live conversation, transcription and judgment.

## Stack

| Layer | Technology | Why this choice |
|---|---|---|
| Web | Next.js, React, TypeScript | Shared product shell with typed client behaviour |
| API | FastAPI, Python | Async services with explicit validation boundaries |
| Realtime | WebSockets, streaming voice model | Bidirectional audio without request polling |
| Turn-taking | Silero VAD, Smart Turn, ONNX Runtime | Local control over speech boundaries and interruption |
| Data | PostgreSQL, SQLAlchemy, Alembic | Transactional versioning with inspectable migrations |
| Coordination | Redis | Ephemeral presence and cross-instance session signals |
| Contracts | Pydantic | Reject malformed model and API output at boundaries |
| Background work | Managed task queue, private worker | Idempotent post-session processing outside the audio path |
| Verification | pytest, Vitest, Playwright | Coverage across services, components and user journeys |

## What I would do differently

- Replace some shell-based infrastructure orchestration with declarative infrastructure once the topology stabilises; the current scripts are auditable but carry more bespoke release logic.
- Build a labelled evaluation set for planner and judge quality earlier, so behavioural changes can be compared systematically rather than relying mainly on scenario gates.
- Separate the corpus curation console from the applicant application as its operator workflows and release cadence become more distinct.
