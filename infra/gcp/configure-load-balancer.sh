#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/gcp/common.sh
source "$SCRIPT_DIR/common.sh" "$@"

usage() {
  cat <<'EOF'
Usage: infra/gcp/configure-load-balancer.sh [--apply] [--config PATH]

Creates or reconciles the regional external HTTP/HTTPS Application Load
Balancer. TLS_MODE supports acme-ip, self-signed, self-managed, or off.
ACME mode preserves every certificate already attached to the HTTPS proxy.
EOF
}

while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --apply)
      APPLY=true
      shift
      ;;
    --config)
      [[ "$#" -ge 2 ]] || die '--config requires a path'
      shift 2
      ;;
    --help|-h)
      usage
      exit 0
      ;;
    *)
      die "Unknown argument: $1"
      ;;
  esac
done

FRONTEND_NEG_NAME="${FRONTEND_NEG_NAME:-${RESOURCE_PREFIX}-frontend-neg}"
API_NEG_NAME="${API_NEG_NAME:-${RESOURCE_PREFIX}-api-neg}"
REALTIME_NEG_NAME="${REALTIME_NEG_NAME:-${RESOURCE_PREFIX}-realtime-neg}"
FRONTEND_BACKEND_NAME="${FRONTEND_BACKEND_NAME:-${RESOURCE_PREFIX}-frontend-backend}"
API_BACKEND_NAME="${API_BACKEND_NAME:-${RESOURCE_PREFIX}-api-backend}"
REALTIME_BACKEND_NAME="${REALTIME_BACKEND_NAME:-${RESOURCE_PREFIX}-realtime-backend}"
HTTP_REDIRECT_URL_MAP_NAME="${HTTP_REDIRECT_URL_MAP_NAME:-${RESOURCE_PREFIX}-http-redirect-map}"

ensure_neg() {
  local neg_name="$1"
  local service_name="$2"
  if resource_exists gcloud compute network-endpoint-groups describe "$neg_name" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    local actual_service
    actual_service="$(gcloud compute network-endpoint-groups describe "$neg_name" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --format='value(cloudRun.service)')"
    [[ "$actual_service" == "$service_name" ]] || \
      die "NEG '$neg_name' points to '$actual_service', expected '$service_name'."
    return
  fi
  run_mutation gcloud compute network-endpoint-groups create "$neg_name" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --network-endpoint-type=serverless \
    --cloud-run-service="$service_name"
}

ensure_backend_service() {
  local backend_name="$1"
  local neg_name="$2"
  if resource_exists gcloud compute backend-services describe "$backend_name" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    run_mutation gcloud compute backend-services update "$backend_name" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --protocol=HTTP
  else
    run_mutation gcloud compute backend-services create "$backend_name" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --load-balancing-scheme=EXTERNAL_MANAGED \
      --protocol=HTTP
  fi

  local attached_groups
  attached_groups="$(gcloud compute backend-services describe "$backend_name" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --format='value(backends[].group)' 2>/dev/null || true)"
  if ! grep -Fq "/networkEndpointGroups/${neg_name}" <<<"$attached_groups"; then
    run_mutation gcloud compute backend-services add-backend "$backend_name" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --network-endpoint-group="$neg_name" \
      --network-endpoint-group-region="$GCP_REGION"
  fi
}

import_route_map() {
  local frontend_url api_url realtime_url map_file
  frontend_url="https://www.googleapis.com/compute/v1/projects/${GCP_PROJECT_ID}/regions/${GCP_REGION}/backendServices/${FRONTEND_BACKEND_NAME}"
  api_url="https://www.googleapis.com/compute/v1/projects/${GCP_PROJECT_ID}/regions/${GCP_REGION}/backendServices/${API_BACKEND_NAME}"
  realtime_url="https://www.googleapis.com/compute/v1/projects/${GCP_PROJECT_ID}/regions/${GCP_REGION}/backendServices/${REALTIME_BACKEND_NAME}"
  map_file="$(mktemp)"
  trap 'rm -f "$map_file"' RETURN
  cat >"$map_file" <<EOF
name: ${LB_URL_MAP_NAME}
description: VisaVoice same-origin regional routes
defaultService: ${frontend_url}
hostRules:
- hosts:
  - '*'
  pathMatcher: visavoice-routes
pathMatchers:
- name: visavoice-routes
  defaultService: ${frontend_url}
  pathRules:
  - paths:
    - /.well-known/acme-challenge
    - /.well-known/acme-challenge/*
    service: ${api_url}
  - paths:
    - /api
    - /api/*
    service: ${api_url}
  - paths:
    - /ws
    - /ws/*
    service: ${realtime_url}
  - paths:
    - /app
    - /app/*
    - /admin
    - /admin/*
    service: ${frontend_url}
EOF
  if resource_exists gcloud compute url-maps describe "$LB_URL_MAP_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    gcloud compute url-maps validate \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --source="$map_file" \
      --quiet >/dev/null
  else
    log 'URL-map schema validation is deferred until its first import creates the map.'
  fi
  run_mutation gcloud compute url-maps import "$LB_URL_MAP_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --source="$map_file" \
    --quiet
  rm -f "$map_file"
  trap - RETURN
}

import_redirect_map() {
  local api_url map_file validation_file
  api_url="https://www.googleapis.com/compute/v1/projects/${GCP_PROJECT_ID}/regions/${GCP_REGION}/backendServices/${API_BACKEND_NAME}"
  map_file="$(mktemp)"
  trap 'rm -f "$map_file"' RETURN
  cat >"$map_file" <<EOF
name: ${HTTP_REDIRECT_URL_MAP_NAME}
description: VisaVoice ACME pass-through and HTTP to HTTPS redirect
defaultUrlRedirect:
  httpsRedirect: true
  redirectResponseCode: MOVED_PERMANENTLY_DEFAULT
  stripQuery: false
hostRules:
- hosts:
  - '*'
  pathMatcher: visavoice-http-routes
pathMatchers:
- name: visavoice-http-routes
  defaultUrlRedirect:
    httpsRedirect: true
    redirectResponseCode: MOVED_PERMANENTLY_DEFAULT
    stripQuery: false
  pathRules:
  - paths:
    - /.well-known/acme-challenge
    - /.well-known/acme-challenge/*
    service: ${api_url}
EOF
  if resource_exists gcloud compute url-maps describe "$HTTP_REDIRECT_URL_MAP_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    gcloud compute url-maps validate \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --source="$map_file" \
      --quiet >/dev/null
  elif resource_exists gcloud compute url-maps describe "$LB_URL_MAP_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    validation_file="$(mktemp)"
    sed "s/^name: .*/name: ${LB_URL_MAP_NAME}/" "$map_file" >"$validation_file"
    gcloud compute url-maps validate \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --source="$validation_file" \
      --quiet >/dev/null
    rm -f "$validation_file"
  else
    log 'Redirect-map schema validation is deferred until its first import creates the map.'
  fi
  run_mutation gcloud compute url-maps import "$HTTP_REDIRECT_URL_MAP_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --source="$map_file" \
    --quiet
  rm -f "$map_file"
  trap - RETURN
}

ensure_http_proxy() {
  local http_map="$LB_URL_MAP_NAME"
  if [[ "$HTTP_REDIRECT" == "true" ]]; then
    import_redirect_map
    http_map="$HTTP_REDIRECT_URL_MAP_NAME"
  fi
  if resource_exists gcloud compute target-http-proxies describe "$LB_HTTP_PROXY_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    run_mutation gcloud compute target-http-proxies update "$LB_HTTP_PROXY_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --url-map="$http_map" \
      --url-map-region="$GCP_REGION"
  else
    run_mutation gcloud compute target-http-proxies create "$LB_HTTP_PROXY_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --url-map="$http_map" \
      --url-map-region="$GCP_REGION"
  fi
}

ensure_tls_certificate() {
  local lb_ip="$1"
  if [[ "$TLS_MODE" == "off" ]]; then
    return
  fi
  if [[ "$TLS_MODE" == "acme-ip" ]] && \
    resource_exists gcloud compute target-https-proxies describe "$LB_HTTPS_PROXY_NAME" \
      --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    local attached_certificates
    attached_certificates="$(gcloud compute target-https-proxies describe "$LB_HTTPS_PROXY_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --format='value(sslCertificates)' 2>/dev/null || true)"
    if [[ -n "$attached_certificates" ]]; then
      log 'ACME mode is preserving the certificate set already attached to the HTTPS proxy.'
      return
    fi
  fi
  if resource_exists gcloud compute ssl-certificates describe "$TLS_CERT_RESOURCE_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    log "Regional SSL certificate exists: $TLS_CERT_RESOURCE_NAME"
    return
  fi

  local cert_file="$TLS_CERT_FILE"
  local key_file="$TLS_KEY_FILE"
  if [[ "$TLS_MODE" == "self-signed" || "$TLS_MODE" == "acme-ip" ]]; then
    cert_file="$GCP_INFRA_DIR/.generated/tls/provisional.crt"
    key_file="$GCP_INFRA_DIR/.generated/tls/provisional.key"
    if [[ "$APPLY" == "true" && ! -f "$cert_file" ]]; then
      mkdir -p "$(dirname "$cert_file")"
      local common_name subject_alt_name
      common_name="${LB_HOSTNAME:-$lb_ip}"
      subject_alt_name="IP:${lb_ip}"
      if [[ -n "$LB_HOSTNAME" ]]; then
        subject_alt_name="DNS:${LB_HOSTNAME},IP:${lb_ip}"
      fi
      openssl req -x509 -newkey rsa:2048 -sha256 -nodes -days 30 \
        -subj "/CN=${common_name}" \
        -addext "subjectAltName=${subject_alt_name}" \
        -keyout "$key_file" \
        -out "$cert_file" >/dev/null 2>&1
      chmod 600 "$key_file"
      log "Generated a 30-day self-signed certificate for ${common_name}. It is not browser-trusted."
    elif [[ "$APPLY" != "true" ]]; then
      print_command openssl req -x509 -newkey rsa:2048 -sha256 -nodes -days 30 \
        -subj "/CN=${LB_HOSTNAME:-$lb_ip}" -keyout "$key_file" -out "$cert_file"
    fi
  elif [[ "$TLS_MODE" == "self-managed" ]]; then
    [[ -n "$LB_HOSTNAME" ]] || die 'TLS_MODE=self-managed requires LB_HOSTNAME.'
    [[ -f "$cert_file" ]] || die "TLS certificate file not found: $cert_file"
    [[ -f "$key_file" ]] || die "TLS private key file not found: $key_file"
  else
    die "TLS_MODE must be acme-ip, self-signed, self-managed, or off; received '$TLS_MODE'."
  fi

  run_mutation gcloud compute ssl-certificates create "$TLS_CERT_RESOURCE_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --certificate="$cert_file" \
    --private-key="$key_file" \
    --description="VisaVoice ${TLS_MODE} regional certificate"
}

ensure_https_proxy() {
  if [[ "$TLS_MODE" == "off" ]]; then
    return
  fi
  if resource_exists gcloud compute target-https-proxies describe "$LB_HTTPS_PROXY_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    if [[ "$TLS_MODE" == "acme-ip" ]]; then
      local attached_certificates
      attached_certificates="$(gcloud compute target-https-proxies describe "$LB_HTTPS_PROXY_NAME" \
        --project="$GCP_PROJECT_ID" \
        --region="$GCP_REGION" \
        --format='value(sslCertificates)' 2>/dev/null || true)"
      local acme_proxy_args=(
        --project="$GCP_PROJECT_ID"
        --region="$GCP_REGION"
        --url-map="$LB_URL_MAP_NAME"
        --url-map-region="$GCP_REGION"
      )
      if [[ -z "$attached_certificates" ]]; then
        acme_proxy_args+=(
          --ssl-certificates="$TLS_CERT_RESOURCE_NAME"
          --ssl-certificates-region="$GCP_REGION"
        )
      fi
      run_mutation gcloud compute target-https-proxies update \
        "$LB_HTTPS_PROXY_NAME" "${acme_proxy_args[@]}"
    else
      run_mutation gcloud compute target-https-proxies update "$LB_HTTPS_PROXY_NAME" \
        --project="$GCP_PROJECT_ID" \
        --region="$GCP_REGION" \
        --url-map="$LB_URL_MAP_NAME" \
        --url-map-region="$GCP_REGION" \
        --ssl-certificates="$TLS_CERT_RESOURCE_NAME" \
        --ssl-certificates-region="$GCP_REGION"
    fi
  else
    run_mutation gcloud compute target-https-proxies create "$LB_HTTPS_PROXY_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --url-map="$LB_URL_MAP_NAME" \
      --url-map-region="$GCP_REGION" \
      --ssl-certificates="$TLS_CERT_RESOURCE_NAME" \
      --ssl-certificates-region="$GCP_REGION"
  fi
}

ensure_forwarding_rules() {
  if ! resource_exists gcloud compute forwarding-rules describe "$LB_HTTP_FORWARDING_RULE_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    run_mutation gcloud compute forwarding-rules create "$LB_HTTP_FORWARDING_RULE_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --load-balancing-scheme=EXTERNAL_MANAGED \
      --network="$NETWORK_NAME" \
      --network-tier=PREMIUM \
      --address="$LB_IP_NAME" \
      --target-http-proxy="$LB_HTTP_PROXY_NAME" \
      --target-http-proxy-region="$GCP_REGION" \
      --ports=80
  fi
  if [[ "$TLS_MODE" != "off" ]] && ! resource_exists gcloud compute forwarding-rules describe "$LB_HTTPS_FORWARDING_RULE_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    run_mutation gcloud compute forwarding-rules create "$LB_HTTPS_FORWARDING_RULE_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --load-balancing-scheme=EXTERNAL_MANAGED \
      --network="$NETWORK_NAME" \
      --network-tier=PREMIUM \
      --address="$LB_IP_NAME" \
      --target-https-proxy="$LB_HTTPS_PROXY_NAME" \
      --target-https-proxy-region="$GCP_REGION" \
      --ports=443
  fi
}

main() {
  require_base_commands
  assert_expected_project
  HTTP_REDIRECT="$(normalize_bool "$HTTP_REDIRECT")"
  if [[ "$HTTP_REDIRECT" == "true" && "$TLS_MODE" == "off" ]]; then
    die 'HTTP_REDIRECT=true cannot be used when TLS_MODE=off.'
  fi
  if [[ "$HTTP_REDIRECT" == "true" && "$TLS_MODE" == "self-signed" && \
    "${ALLOW_UNTRUSTED_HTTP_REDIRECT:-false}" != "true" ]]; then
    die 'Refusing to redirect all HTTP traffic to untrusted self-signed HTTPS. Keep HTTP_REDIRECT=false or set ALLOW_UNTRUSTED_HTTP_REDIRECT=true intentionally.'
  fi

  if ! resource_exists gcloud compute addresses describe "$LB_IP_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    run_mutation gcloud compute addresses create "$LB_IP_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --network-tier=PREMIUM
  fi

  local lb_ip
  lb_ip="$(gcloud compute addresses describe "$LB_IP_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --format='value(address)' 2>/dev/null || true)"
  if [[ -z "$lb_ip" ]]; then
    if [[ "$APPLY" == "true" ]]; then
      die 'The reserved load-balancer address did not return an IP.'
    fi
    lb_ip='0.0.0.0'
  fi
  if [[ "$TLS_MODE" == "acme-ip" && "$lb_ip" != "$ACME_EXPECTED_LB_IP" ]]; then
    die "ACME fixed-address mode expected ${ACME_EXPECTED_LB_IP}, but the reserved address is ${lb_ip}."
  fi

  ensure_neg "$FRONTEND_NEG_NAME" "$FRONTEND_SERVICE_NAME"
  ensure_neg "$API_NEG_NAME" "$API_SERVICE_NAME"
  ensure_neg "$REALTIME_NEG_NAME" "$REALTIME_SERVICE_NAME"
  ensure_backend_service "$FRONTEND_BACKEND_NAME" "$FRONTEND_NEG_NAME"
  ensure_backend_service "$API_BACKEND_NAME" "$API_NEG_NAME"
  ensure_backend_service "$REALTIME_BACKEND_NAME" "$REALTIME_NEG_NAME"
  import_route_map
  ensure_http_proxy
  ensure_tls_certificate "$lb_ip"
  ensure_https_proxy
  ensure_forwarding_rules

  log "Regional load balancer IP: $lb_ip"
  log "HTTP entrypoint: http://${lb_ip}"
  if [[ "$TLS_MODE" == "self-signed" ]]; then
    log "Provisional HTTPS entrypoint: https://${LB_HOSTNAME:-$lb_ip} (self-signed; use only for transport-path verification)"
  elif [[ "$TLS_MODE" == "self-managed" ]]; then
    log "HTTPS entrypoint: https://${LB_HOSTNAME}"
  elif [[ "$TLS_MODE" == "acme-ip" ]]; then
    log "ACME HTTPS entrypoint: https://${ACME_HOSTNAME} (fixed IP ${lb_ip}; certificate attachment preserved for renewal)"
  fi
}

main
