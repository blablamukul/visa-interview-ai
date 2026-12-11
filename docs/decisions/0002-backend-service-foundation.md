# 0002 - Backend service foundation

Date: 2026-07-17
Status: accepted

## Context

M0 needs one local process for fast development and independently deployable API, realtime, and worker services. The PRD also requires Redis to be a hard production dependency and forbids migrations at application startup.

## Decision

- Port Talenoa's lazy-import factory topology: separate API, realtime, and worker factories plus a combined local factory, each with a tiny module entrypoint.
- Use FastAPI lifespan handlers instead of deprecated startup/shutdown decorators.
- Keep `/healthz` free of external I/O. Use `/readyz`, `/api/healthz`, and `/ws/healthz` for bounded PostgreSQL and Redis checks.
- Validate and ping Redis before production services accept traffic. Missing or unreachable Redis fails startup.
- Keep async SQLAlchemy engines and Redis clients process-local and close them during lifespan shutdown.
- Run Alembic only from developer commands and the deployment migration job. The initial M0 revision intentionally contains no product-domain tables so M1 and M2 schema work remains milestone-ordered.
- Lock Python dependencies with `uv` and use one non-root backend image selected by `APP_MODULE`.

## Consequences

- Each production service loads only its owned route graph.
- Readiness failures are observable without conflating them with process liveness.
- A deployment cannot silently serve against a missing Redis instance or an unapplied schema.

