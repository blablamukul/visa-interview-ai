# syntax=docker/dockerfile:1.7

FROM ghcr.io/astral-sh/uv:0.10.0 AS uv

FROM python:3.12-slim-bookworm AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY --from=uv /uv /uvx /bin/
WORKDIR /app/backend

COPY backend/pyproject.toml backend/uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

COPY backend/ ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev
RUN .venv/bin/python scripts/fetch_turn_taking_models.py

FROM python:3.12-slim-bookworm AS runtime

ENV APP_ENV=production \
    HOME=/home/visavoice \
    PATH=/app/backend/.venv/bin:$PATH \
    PORT=8080 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SERVICE_ROLE=api

RUN apt-get update \
    && apt-get install --no-install-recommends --yes ca-certificates libgomp1 libsndfile1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 visavoice \
    && useradd --uid 10001 --gid 10001 --create-home --home-dir /home/visavoice visavoice

WORKDIR /app/backend
COPY --from=builder --chown=visavoice:visavoice /app/backend /app/backend
COPY --chown=visavoice:visavoice assets/ambience /app/assets/ambience
COPY --chown=visavoice:visavoice assets/mock-profiles /app/assets/mock-profiles
COPY --chmod=755 infra/docker/backend-entrypoint.sh /usr/local/bin/visavoice-backend
COPY --chmod=755 infra/docker/release-task.sh /usr/local/bin/visavoice-release-task

USER 10001:10001
EXPOSE 8080

ENTRYPOINT ["/usr/local/bin/visavoice-backend"]
