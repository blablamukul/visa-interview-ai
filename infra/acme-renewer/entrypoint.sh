#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/acme-renewer/lib.sh
source "$SCRIPT_DIR/lib.sh"
# shellcheck source=infra/acme-renewer/state.sh
source "$SCRIPT_DIR/state.sh"

: "${ACME_DOMAIN:=203-0-113-10.sslip.io}"
: "${ACME_EXPECTED_LB_IP:=203.0.113.10}"
: "${ACME_SERVER:=https://acme-v02.api.letsencrypt.org/directory}"
: "${CERTBOT_CERT_NAME:=visavoice-dns}"
: "${CERTBOT_CONFIG_DIR:=/var/lib/visavoice-acme/config}"
: "${CERTBOT_WORK_DIR:=/var/lib/visavoice-acme/work}"
: "${CERTBOT_LOGS_DIR:=/var/log/visavoice-acme}"
: "${ACME_HTTP_CHALLENGE_BASE_URL:=http://${ACME_DOMAIN}/.well-known/acme-challenge}"

require_command certbot
require_command gcloud
require_command python3
require_value ACME_EMAIL
require_value ACME_DOMAIN
require_value ACME_STATE_GCS_URI
require_value ACME_CHALLENGE_GCS_URI
require_value GCP_PROJECT_ID
require_value GCP_REGION
require_value LB_HTTPS_PROXY_NAME
require_value ACME_CERT_RESOURCE_PREFIX
require_value ACME_VERIFY_URL

valid_dns_name "$ACME_DOMAIN" || die "invalid_acme_domain"
[[ "$ACME_DOMAIN" == "203-0-113-10.sslip.io" ]] || die "unexpected_acme_domain"
[[ "$ACME_EXPECTED_LB_IP" == "203.0.113.10" ]] || die "unexpected_lb_ip"
valid_resource_name "$CERTBOT_CERT_NAME" || die "invalid_certbot_certificate_name"
valid_gcs_object_uri "$ACME_STATE_GCS_URI" || die "invalid_state_gcs_uri"
valid_gcs_prefix_uri "$ACME_CHALLENGE_GCS_URI" || die "invalid_challenge_gcs_uri"
[[ "$ACME_HTTP_CHALLENGE_BASE_URL" == "http://${ACME_DOMAIN}/"* ]] || \
  die "invalid_challenge_base_url"

if ! python3 - "$ACME_DOMAIN" "$ACME_EXPECTED_LB_IP" <<'PY'
import socket
import sys

hostname, expected_ip = sys.argv[1:]
observed = {item[4][0] for item in socket.getaddrinfo(hostname, 80, type=socket.SOCK_STREAM)}
if observed != {expected_ip}:
    raise SystemExit(f"ACME hostname resolved to {sorted(observed)}, expected only {expected_ip}")
PY
then
  die "acme_domain_ip_mismatch"
fi

state_root="$(dirname "$CERTBOT_CONFIG_DIR")"
[[ "$(dirname "$CERTBOT_WORK_DIR")" == "$state_root" ]] || die "inconsistent_state_directories"
mkdir -p "$state_root" "$CERTBOT_LOGS_DIR"
restore_certbot_state "$ACME_STATE_GCS_URI" "$state_root"
mkdir -p "$CERTBOT_CONFIG_DIR" "$CERTBOT_WORK_DIR" "$CERTBOT_LOGS_DIR"

export ACME_CHALLENGE_GCS_URI ACME_DOMAIN ACME_EXPECTED_LB_IP ACME_HTTP_CHALLENGE_BASE_URL

certbot_args=(
  certonly
  --manual
  --preferred-challenges http
  --manual-auth-hook "$SCRIPT_DIR/auth-hook.sh"
  --manual-cleanup-hook "$SCRIPT_DIR/cleanup-hook.sh"
  --non-interactive
  --agree-tos
  --email "$ACME_EMAIL"
  --server "$ACME_SERVER"
  --domain "$ACME_DOMAIN"
  --cert-name "$CERTBOT_CERT_NAME"
  --config-dir "$CERTBOT_CONFIG_DIR"
  --work-dir "$CERTBOT_WORK_DIR"
  --logs-dir "$CERTBOT_LOGS_DIR"
  --key-type rsa
  --rsa-key-size 2048
  --quiet
)
if is_true "${ACME_FORCE_RENEWAL:-false}"; then
  certbot_args+=(--force-renewal)
fi

certbot_status=0
certbot "${certbot_args[@]}" || certbot_status=$?

rotation_status=0
lineage="$CERTBOT_CONFIG_DIR/live/$CERTBOT_CERT_NAME"
if [[ "$certbot_status" -eq 0 ]]; then
  "$SCRIPT_DIR/rotate-certificate.sh" "$lineage" || rotation_status=$?
fi

state_status=0
persist_certbot_state "$ACME_STATE_GCS_URI" "$state_root" || state_status=$?

if [[ "$certbot_status" -ne 0 ]]; then
  die "certbot_failed"
fi
if [[ "$rotation_status" -ne 0 ]]; then
  die "certificate_rotation_failed"
fi
if [[ "$state_status" -ne 0 ]]; then
  die "state_persistence_failed"
fi

log_event "renewal_complete"
