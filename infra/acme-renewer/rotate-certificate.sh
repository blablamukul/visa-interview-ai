#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/acme-renewer/lib.sh
source "$SCRIPT_DIR/lib.sh"

lineage="${1:-}"
[[ -n "$lineage" ]] || die "missing_lineage"
cert_file="$lineage/cert.pem"
fullchain_file="$lineage/fullchain.pem"
private_key_file="$lineage/privkey.pem"
[[ -r "$cert_file" && -r "$fullchain_file" && -r "$private_key_file" ]] || \
  die "incomplete_lineage"

require_command curl
require_command gcloud
require_command openssl
require_command python3
require_value GCP_PROJECT_ID
require_value GCP_REGION
require_value LB_HTTPS_PROXY_NAME
require_value ACME_DOMAIN
require_value ACME_EXPECTED_LB_IP
require_value ACME_CERT_RESOURCE_PREFIX
require_value ACME_VERIFY_URL

valid_resource_name "$LB_HTTPS_PROXY_NAME" || die "invalid_proxy_name"
valid_resource_name "$ACME_CERT_RESOURCE_PREFIX" || die "invalid_certificate_prefix"
valid_dns_name "$ACME_DOMAIN" || die "invalid_acme_domain"
[[ "$ACME_VERIFY_URL" == "https://${ACME_DOMAIN}/"* ]] || die "invalid_verify_url"

openssl x509 -checkend 86400 -noout -in "$cert_file" >/dev/null 2>&1 || \
  die "certificate_expires_too_soon"
openssl x509 -in "$cert_file" -noout -checkhost "$ACME_DOMAIN" >/dev/null 2>&1 || \
  die "certificate_hostname_mismatch"

certificate_public_key="$({
  openssl x509 -in "$cert_file" -pubkey -noout | \
    openssl pkey -pubin -outform DER 2>/dev/null | openssl sha256
} 2>/dev/null)"
private_public_key="$({
  openssl pkey -in "$private_key_file" -pubout -outform DER 2>/dev/null | openssl sha256
} 2>/dev/null)"
[[ -n "$certificate_public_key" && "$certificate_public_key" == "$private_public_key" ]] || \
  die "certificate_key_mismatch"

fingerprint="$(openssl x509 -in "$cert_file" -outform DER | openssl sha256 | awk '{print $2}')"
fingerprint="${fingerprint,,}"
new_certificate_name="${ACME_CERT_RESOURCE_PREFIX}-${fingerprint:0:16}"
valid_resource_name "$new_certificate_name" || die "invalid_generated_certificate_name"

proxy_file="$(mktemp)"
cleanup_local() {
  rm -f "$proxy_file"
  if [[ -n "${resource_certificate_file:-}" ]]; then
    rm -f "$resource_certificate_file"
  fi
}
trap cleanup_local EXIT

if ! gcloud compute target-https-proxies describe "$LB_HTTPS_PROXY_NAME" \
  --project="$GCP_PROJECT_ID" \
  --region="$GCP_REGION" \
  --format=json >"$proxy_file" 2>/dev/null; then
  die "proxy_read_failed"
fi

existing_certificates=()
while IFS= read -r certificate_url; do
  [[ -n "$certificate_url" ]] || continue
  certificate_name="${certificate_url##*/}"
  valid_resource_name "$certificate_name" || die "invalid_attached_certificate_name"
  existing_certificates+=("$certificate_name")
done < <(python3 - "$proxy_file" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    document = json.load(source)
for item in document.get("sslCertificates", []):
    print(item)
PY
)

if ((${#existing_certificates[@]} == 0)) && \
  ! is_true "${ACME_ALLOW_NO_ROLLBACK_CERTIFICATE:-false}"; then
  die "no_rollback_certificate"
fi

certificate_created=false
if gcloud compute ssl-certificates describe "$new_certificate_name" \
  --project="$GCP_PROJECT_ID" \
  --region="$GCP_REGION" >/dev/null 2>&1; then
  resource_certificate_file="$(mktemp)"
  if ! gcloud compute ssl-certificates describe "$new_certificate_name" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --format='value(certificate)' >"$resource_certificate_file" 2>/dev/null; then
    die "certificate_resource_read_failed"
  fi
  resource_fingerprint="$(openssl x509 -in "$resource_certificate_file" -outform DER 2>/dev/null | \
    openssl sha256 | awk '{print $2}')"
  [[ "${resource_fingerprint,,}" == "$fingerprint" ]] || die "certificate_resource_collision"
else
  if ! gcloud compute ssl-certificates create "$new_certificate_name" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --certificate="$fullchain_file" \
    --private-key="$private_key_file" \
    --description='VisaVoice ACME DNS certificate' >/dev/null 2>&1; then
    die "certificate_resource_create_failed"
  fi
  certificate_created=true
fi

legacy_names=",${ACME_LEGACY_CERT_NAMES:-visavoice-provisional},"
legacy_prefixes="${ACME_LEGACY_CERT_PREFIXES:-visavoice-ip}"
preserved_certificates=()
old_managed_certificates=()
for certificate_name in "${existing_certificates[@]}"; do
  [[ "$certificate_name" == "$new_certificate_name" ]] && continue
  legacy_prefix_match=false
  IFS=',' read -r -a legacy_prefix_list <<<"$legacy_prefixes"
  for legacy_prefix in "${legacy_prefix_list[@]}"; do
    if [[ -n "$legacy_prefix" && "$certificate_name" == "${legacy_prefix}-"* ]]; then
      legacy_prefix_match=true
      break
    fi
  done
  if [[ "$certificate_name" == "${ACME_CERT_RESOURCE_PREFIX}-"* || \
    "$legacy_names" == *",${certificate_name},"* || "$legacy_prefix_match" == "true" ]]; then
    old_managed_certificates+=("$certificate_name")
  else
    preserved_certificates+=("$certificate_name")
  fi
done

# GCP can choose either certificate when two RSA leaves match the same SNI name.
# Detach the old managed leaf atomically while retaining it as the rollback target.
attached_certificates=("$new_certificate_name" "${preserved_certificates[@]}")

update_proxy_certificates() {
  local certificate_list="$1"
  if gcloud compute target-https-proxies update "$LB_HTTPS_PROXY_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --ssl-certificates="$certificate_list" \
    --ssl-certificates-region="$GCP_REGION" >/dev/null 2>&1; then
    return 0
  fi

  # The regional PATCH can commit successfully before gcloud returns a
  # transient non-zero status. Treat the desired proxy state as authoritative
  # so cleanup never tries to delete a certificate that is already attached.
  local attempts="${ACME_PROXY_POSTCONDITION_ATTEMPTS:-10}"
  local interval_seconds="${ACME_PROXY_POSTCONDITION_INTERVAL_SECONDS:-1}"
  local attempt current_file
  current_file="$(mktemp)"
  for ((attempt = 1; attempt <= attempts; attempt += 1)); do
    if gcloud compute target-https-proxies describe "$LB_HTTPS_PROXY_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --format=json >"$current_file" 2>/dev/null && \
      python3 - "$current_file" "$certificate_list" <<'PY'
import json
import sys

path, expected_csv = sys.argv[1:]
with open(path, encoding="utf-8") as source:
    document = json.load(source)
observed = sorted(item.rsplit("/", 1)[-1] for item in document.get("sslCertificates", []))
expected = sorted(item for item in expected_csv.split(",") if item)
raise SystemExit(0 if observed == expected else 1)
PY
    then
      rm -f "$current_file"
      log_event "proxy_update_postcondition_confirmed"
      return 0
    fi
    sleep "$interval_seconds"
  done
  rm -f "$current_file"
  return 1
}

rollback() {
  if ((${#existing_certificates[@]} > 0)); then
    update_proxy_certificates "$(join_by_comma "${existing_certificates[@]}")" || true
    log_event "rotation_rolled_back"
  fi
  if [[ "$certificate_created" == "true" ]]; then
    gcloud compute ssl-certificates delete "$new_certificate_name" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --quiet >/dev/null 2>&1 || true
  fi
}

verify_served_certificate() {
  local served_fingerprint
  curl \
    --fail \
    --silent \
    --show-error \
    --connect-timeout 5 \
    --max-time 15 \
    --resolve "${ACME_DOMAIN}:443:${ACME_EXPECTED_LB_IP}" \
    "$ACME_VERIFY_URL" >/dev/null 2>&1 || return 1
  served_fingerprint="$({
    openssl s_client \
      -connect "${ACME_EXPECTED_LB_IP}:443" \
      -servername "$ACME_DOMAIN" \
      -verify_hostname "$ACME_DOMAIN" \
      -verify_return_error \
      -CApath /etc/ssl/certs </dev/null 2>/dev/null | \
      openssl x509 -outform DER 2>/dev/null | openssl sha256 | awk '{print $2}'
  } 2>/dev/null)" || return 1
  [[ "${served_fingerprint,,}" == "$fingerprint" ]]
}

wait_for_certificate() {
  local attempts="${ACME_VERIFY_ATTEMPTS:-30}"
  local interval_seconds="${ACME_VERIFY_INTERVAL_SECONDS:-10}"
  local attempt
  for ((attempt = 1; attempt <= attempts; attempt += 1)); do
    if verify_served_certificate; then
      return 0
    fi
    sleep "$interval_seconds"
  done
  return 1
}

if ! update_proxy_certificates "$(join_by_comma "${attached_certificates[@]}")"; then
  if [[ "$certificate_created" == "true" ]]; then
    gcloud compute ssl-certificates delete "$new_certificate_name" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --quiet >/dev/null 2>&1 || true
  fi
  die "proxy_attach_failed"
fi

if ! wait_for_certificate; then
  rollback
  die "trusted_certificate_verification_failed"
fi

for certificate_name in "${old_managed_certificates[@]}"; do
  gcloud compute ssl-certificates delete "$certificate_name" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --quiet >/dev/null 2>&1 || log_event "old_certificate_cleanup_deferred"
done

log_event "rotation_complete"
