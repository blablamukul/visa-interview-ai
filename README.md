# VisaVoice

A case-grounded realtime F1 visa interview simulator with local turn-taking, adversarial dynamic planning, transcript-linked judging, and an automated voice evaluation harness.

> **Project status:** Active independent project. Core milestones **M0–M3.5** are implemented and verified (case document intake, DS-160 rehearsal file, 850-question curated corpus, constrained dynamic planner with deterministic fallback, WebSocket realtime officer with Silero VAD + Smart Turn v3.2 ONNX, glass DSP audio pipeline, transcript-linked judge, automated voice harness, and 4-service GCP deployment). Milestones **M4–M6** (drill UI expansion, superadmin console, and final launch polish) are on the roadmap.

---

## Why this exists

Generic visa question banks do not test whether an applicant's spoken answers match their actual documents, financial sponsors, and prior statements. VisaVoice freezes a versioned case file from uploaded documents and DS-160 intake, generates a constrained interview plan grounded strictly in verified claims and unresolved conflicts, runs a bidirectional realtime voice interview with mid-sentence interruption handling, and evaluates every answer with findings linked directly to playable transcript utterances.

## Architecture

```mermaid
flowchart LR
    A[Applicant Browser] --> W[Next.js Web App] --> API[FastAPI API]
    API --> I[Case Intake & Claims] --> O[GCS Object Storage]
    I --> DB[(PostgreSQL)]
    API --> P[Dynamic Planner + Guardrails] --> DB
    W <--> R[Realtime Audio Service]
    P --> R
    R <--> VAD[Silero VAD + Smart Turn ONNX]
    R <--> V[Streaming Voice Model]
    R <--> X[(Redis)]
    R --> C[Split Audio Channels] --> Q[Task Queue & Worker] --> J[Transcript & Judge] --> DB
    DB --> W
```

### Key engineering details

- **Bounded planner authority:** Server code owns eligible claims, unresolved financial/timeline conflicts, prior-question exclusions, and consistency traps. The model varies probe wording and follow-up branching within a strict Pydantic schema; malformed, timed-out, or cross-case output falls back deterministically to a case-specific plan.
- **Local turn-taking & consulate audio:** Runs revision-pinned **Silero VAD** and **Smart Turn v3.2 ONNX** for natural endpointing and interruption recovery, plus low-latency glass-window DSP audio shaping and separate applicant/officer audio recording channels.
- **Automated voice evaluation harness (`tools/voice_harness/`):** Exercises recorded audio scenarios end-to-end through planning, WebSocket streaming, patience-budget interruptions, spectral checks, transcription, and judgment verification.
- **Engineering depth:** 46 Architecture Decision Records (`docs/decisions/`), 8 Alembic migrations, 4 independently runnable service roles (`frontend`, `api`, `realtime`, `worker`), plus pytest, Vitest, and Playwright coverage.

## Stack

| Layer | Technology |
|---|---|
| Web | Next.js, React, TypeScript |
| API & Worker | Python 3.12, FastAPI, async SQLAlchemy, Alembic, Pydantic |
| Realtime & Audio | WebSockets, Silero VAD, Smart Turn v3.2 ONNX Runtime, custom glass DSP |
| Data & State | PostgreSQL 16, Redis 7 |
| Cloud & Infra | Google Cloud Run (4 services), Cloud SQL, Memorystore, GCS, Secret Manager, GitHub Actions WIF |
| Verification | pytest, Vitest, Playwright, custom `tools/voice_harness/` |

## Repository layout

- `frontend/` — Next.js user and operator applications
- `backend/` — FastAPI API, realtime WebSocket server, background worker, and combined local entrypoint
- `tools/voice_harness/` — Automated end-to-end voice testing harness (audio replay, spectral checks, protocol & evidence assertions)
- `infra/` — Reproducible Docker, GitHub Actions, and GCP deployment scripts
- `assets/ambience/` — Consulate ambience audio assets
- `docs/` — Architecture notes, 46 ADRs (`docs/decisions/`), testing guide, and milestone verification ledger (`docs/progress.md`)

## Local bootstrap

Prerequisites: Docker, Python 3.12, `uv`, Node.js 20+, npm, and a configured GCP/Firebase project.

Detailed credential, Firebase client configuration, seed, and end-to-end instructions are in [`docs/testing.md`](docs/testing.md). Note that the frontend reads `frontend/.env.local`; the root `.env` is not loaded by Next.js.

```bash
cp .env.example .env
make setup
make configure-frontend-env
make infra-up
make migrate
```

`make setup` downloads and checksum-verifies the revision-pinned Silero VAD and Smart Turn v3.2 ONNX models required at backend startup.

Run the backend and frontend in separate terminals:

```bash
make dev-backend
make dev-frontend
```

The frontend runs on `http://localhost:3000` and the combined backend runs on `http://localhost:8000`.

## Verification

```bash
make test
make lint
```

## Documentation & License

- [Project Brief & Architecture Deep-Dive](docs/PROJECT_BRIEF.md)
- [Architecture Decision Records (46 ADRs)](docs/decisions/)
- [Testing & Local Setup Guide](docs/testing.md)
- [Milestone Verification Ledger](docs/progress.md)
- [GCP Deployment & ACME TLS](infra/README.md)

Licensed under the [MIT License](LICENSE).
