FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN pip install --no-cache-dir \
    "google-genai>=1.56,<2" \
    "websockets>=15,<17"

RUN addgroup --system probe && adduser --system --ingroup probe probe

WORKDIR /app
COPY tools/provider_latency_probe.py /app/provider_latency_probe.py

USER probe

ENTRYPOINT ["python", "/app/provider_latency_probe.py"]
