#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/acme-renewer/lib.sh
source "$SCRIPT_DIR/lib.sh"

require_command gcloud
require_command curl
require_value CERTBOT_TOKEN
require_value CERTBOT_VALIDATION
require_value ACME_CHALLENGE_GCS_URI
require_value ACME_DOMAIN
require_value ACME_EXPECTED_LB_IP
require_value ACME_HTTP_CHALLENGE_BASE_URL

valid_acme_token "$CERTBOT_TOKEN" || die "invalid_challenge_token"
valid_key_authorization "$CERTBOT_TOKEN" "$CERTBOT_VALIDATION" || \
  die "invalid_key_authorization"
valid_gcs_prefix_uri "$ACME_CHALLENGE_GCS_URI" || die "invalid_challenge_gcs_uri"
valid_dns_name "$ACME_DOMAIN" || die "invalid_acme_domain"
[[ "$ACME_HTTP_CHALLENGE_BASE_URL" == "http://${ACME_DOMAIN}/"* ]] || \
  die "invalid_challenge_base_url"

challenge_root="${ACME_CHALLENGE_GCS_URI%/}"
challenge_url="${ACME_HTTP_CHALLENGE_BASE_URL%/}/${CERTBOT_TOKEN}"
object_uri="${challenge_root}/${CERTBOT_TOKEN}"
payload_file="$(mktemp)"

cleanup_local() {
  rm -f "$payload_file"
}
trap cleanup_local EXIT

printf '%s' "$CERTBOT_VALIDATION" >"$payload_file"
if ! gcloud storage cp \
  --cache-control='no-store, max-age=0' \
  --content-type='text/plain; charset=utf-8' \
  "$payload_file" \
  "$object_uri" >/dev/null 2>&1; then
  die "challenge_publish_failed"
fi

attempts="${ACME_PROBE_ATTEMPTS:-15}"
interval_seconds="${ACME_PROBE_INTERVAL_SECONDS:-2}"
for ((attempt = 1; attempt <= attempts; attempt += 1)); do
  body="$(curl \
    --fail \
    --silent \
    --show-error \
    --connect-timeout 3 \
    --max-time 8 \
    --resolve "${ACME_DOMAIN}:80:${ACME_EXPECTED_LB_IP}" \
    "$challenge_url" 2>/dev/null || true)"
  if [[ "$body" == "$CERTBOT_VALIDATION" ]]; then
    log_event "challenge_ready"
    exit 0
  fi
  sleep "$interval_seconds"
done

gcloud storage rm "$object_uri" >/dev/null 2>&1 || true
die "challenge_probe_failed"
