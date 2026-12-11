# Generic image for API, realtime, worker, and the combined local service.
# Build from the repository root and select the process with APP_MODULE.

FROM ghcr.io/astral-sh/uv:0.10.0 AS uv

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    APP_MODULE=backend.app.local_main:app

COPY --from=uv /uv /uvx /bin/

WORKDIR /app/backend

COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY backend/backend ./backend
COPY backend/scripts ./scripts
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./alembic.ini
RUN .venv/bin/python scripts/fetch_turn_taking_models.py
RUN uv sync --frozen --no-dev

RUN addgroup --system app && adduser --system --ingroup app app \
    && chown -R app:app /app/backend

ENV PATH="/app/backend/.venv/bin:${PATH}"

USER app

EXPOSE 8000

CMD ["sh", "-c", "exec uvicorn ${APP_MODULE} --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
