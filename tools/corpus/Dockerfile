FROM ghcr.io/astral-sh/uv:0.10.0 AS uv

FROM python:3.12-slim-bookworm

ENV HOME=/home/visavoice \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONPATH=/app

COPY --from=uv /uv /uvx /bin/

WORKDIR /app/backend

COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY backend/backend ./backend
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./alembic.ini
COPY tools /app/tools
RUN uv sync --frozen --no-dev

RUN groupadd --gid 10001 visavoice \
    && useradd --uid 10001 --gid 10001 --create-home --home-dir /home/visavoice visavoice \
    && chown -R visavoice:visavoice /app

ENV PATH="/app/backend/.venv/bin:${PATH}"

USER 10001:10001

ENTRYPOINT ["python", "-m", "tools.corpus"]
