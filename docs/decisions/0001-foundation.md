# 0001 - Foundation and monorepo shape

Date: 2026-07-17
Status: accepted

## Context

The PRD requires Talenoa's proven service topology to be ported into a new product while allowing the new repository to diverge. M0 must support a combined local process and four independently deployable Cloud Run services.

## Decision

- Use a monorepo with `frontend/`, `backend/`, `infra/`, `tools/`, `assets/`, and `docs/` at the root.
- Use Python 3.12, FastAPI, SQLAlchemy 2 async, Alembic, PostgreSQL 16, and Redis 7.4 for the backend.
- Keep one backend codebase with API, realtime, worker, and combined local app factories. Service entrypoints select only the routes and startup phases they need.
- Use Next.js App Router, React 19, TypeScript, and Tailwind CSS 4. PRD section 14 tokens and components override all framework defaults.
- Use reproducible idempotent `gcloud` scripts rather than Terraform for v1. This keeps the bootstrap close to Talenoa's operations model and makes each resource action directly inspectable in CI logs.
- Use GitHub Actions with Workload Identity Federation. No deploy-time service-account keys are stored in GitHub.

## Consequences

- Local development runs PostgreSQL and Redis in Docker on their standard ports while the application processes run directly for fast reloads.
- Production migrations run as a Cloud Run job before service rollout; application startup never mutates schema.
- Product-specific code can evolve independently without importing Talenoa.
