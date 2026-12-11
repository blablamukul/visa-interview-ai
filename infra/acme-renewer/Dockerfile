# syntax=docker/dockerfile:1.7

FROM gcr.io/google.com/cloudsdktool/google-cloud-cli:540.0.0-slim

ARG CERTBOT_VERSION=5.7.0

RUN apt-get update \
    && apt-get install --no-install-recommends --yes \
        ca-certificates \
        curl \
        openssl \
        python3-venv \
        tini \
    && python3 -m venv /opt/certbot \
    && /opt/certbot/bin/pip install --no-cache-dir "certbot==${CERTBOT_VERSION}" \
    && groupadd --gid 10002 acme \
    && useradd \
        --uid 10002 \
        --gid 10002 \
        --create-home \
        --home-dir /home/acme \
        acme \
    && mkdir -p /opt/visavoice-acme/bin /var/lib/visavoice-acme /var/log/visavoice-acme \
    && chown -R acme:acme /home/acme /var/lib/visavoice-acme /var/log/visavoice-acme \
    && rm -rf /var/lib/apt/lists/*

COPY --chmod=0555 infra/acme-renewer/*.sh infra/acme-renewer/*.py /opt/visavoice-acme/bin/

ENV PATH="/opt/certbot/bin:${PATH}" \
    HOME=/home/acme \
    ACME_DOMAIN=203-0-113-10.sslip.io \
    ACME_EXPECTED_LB_IP=203.0.113.10 \
    CERTBOT_CERT_NAME=visavoice-dns \
    CERTBOT_CONFIG_DIR=/var/lib/visavoice-acme/config \
    CERTBOT_WORK_DIR=/var/lib/visavoice-acme/work \
    CERTBOT_LOGS_DIR=/var/log/visavoice-acme \
    GCP_PROJECT_ID=visavoice-gcp-project \
    GCP_REGION=asia-south1 \
    LB_HTTPS_PROXY_NAME=visavoice-https-proxy \
    ACME_CERT_RESOURCE_PREFIX=visavoice-tls \
    ACME_LEGACY_CERT_NAMES=visavoice-provisional \
    ACME_LEGACY_CERT_PREFIXES=visavoice-ip \
    ACME_VERIFY_URL=https://203-0-113-10.sslip.io/api/healthz

USER 10002:10002

ENTRYPOINT ["/usr/bin/tini", "--", "/opt/visavoice-acme/bin/entrypoint.sh"]
