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

FROM python:3.12-slim-bookworm AS runtime

ENV APP_ENV=production \
    HOME=/home/visavoice \
    PATH=/app/backend/.venv/bin:$PATH \
    PYTHONPATH=/app:/app/backend \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install --no-install-recommends --yes ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 visavoice \
    && useradd --uid 10001 --gid 10001 --create-home --home-dir /home/visavoice visavoice

WORKDIR /app
COPY --from=builder --chown=visavoice:visavoice /app/backend/.venv /app/backend/.venv
COPY --chown=visavoice:visavoice backend/backend/__init__.py /app/backend/backend/__init__.py
COPY --chown=visavoice:visavoice \
    backend/backend/app/__init__.py \
    backend/backend/app/audio_config.py \
    /app/backend/backend/app/
COPY --chown=visavoice:visavoice \
    backend/backend/app/realtime/__init__.py \
    backend/backend/app/realtime/glass_dsp.py \
    /app/backend/backend/app/realtime/
RUN mkdir -p /app/backend/backend/app/judge /app/backend/backend/app/planner \
    && touch /app/backend/backend/app/planner/__init__.py \
    && chown -R visavoice:visavoice /app/backend/backend/app/planner
COPY --chown=visavoice:visavoice \
    backend/backend/app/judge/__init__.py \
    backend/backend/app/judge/corpus_matching.py \
    /app/backend/backend/app/judge/
COPY --chown=visavoice:visavoice \
    backend/backend/app/planner/schemas.py \
    /app/backend/backend/app/planner/schemas.py
COPY --chown=visavoice:visavoice tools /app/tools
COPY --chown=visavoice:visavoice assets/test-audio /app/assets/test-audio

USER 10001:10001

ENTRYPOINT ["python", "-m", "tools.deployed_voice_harness"]
