#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/gcp/common.sh
source "$SCRIPT_DIR/common.sh" "$@"

BASE_URL="${BASE_URL:-}"
INSECURE=false

usage() {
  cat <<'EOF'
Usage: infra/gcp/smoke-test.sh [--base-url URL] [--insecure] [--config PATH]

Checks Cloud Run readiness and the frontend, API, and realtime routes through
the regional load balancer. --insecure is only for the documented provisional
self-signed certificate.
EOF
}

while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --base-url)
      [[ "$#" -ge 2 ]] || die '--base-url requires a URL'
      BASE_URL="${2%/}"
      shift 2
      ;;
    --insecure)
      INSECURE=true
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

require_command gcloud
require_command curl
require_command python3
assert_expected_project

if [[ -z "$BASE_URL" && -f "$GCP_INFRA_DIR/.generated/outputs.env" ]]; then
  BASE_URL="$(sed -n 's/^PROD_BASE_URL=//p' "$GCP_INFRA_DIR/.generated/outputs.env" | tail -1)"
fi
lb_ip="$(gcloud compute addresses describe "$LB_IP_NAME" \
  --project="$GCP_PROJECT_ID" \
  --region="$GCP_REGION" \
  --format='value(address)' 2>/dev/null || true)"
if [[ -z "$BASE_URL" && -n "$lb_ip" ]]; then
  BASE_URL="http://${lb_ip}"
fi
[[ "$BASE_URL" =~ ^https?:// ]] || die "A valid HTTP(S) base URL is required; received '$BASE_URL'."

service_ready() {
  local service_name="$1"
  local ready
  ready="$(gcloud run services describe "$service_name" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --format=json | python3 -c '
import json, sys
data = json.load(sys.stdin)
print(next((item.get("status", "") for item in data.get("status", {}).get("conditions", []) if item.get("type") == "Ready"), ""))
')"
  [[ "$ready" == "True" ]] || die "Cloud Run service '$service_name' is not Ready; status=$ready"
  log "Cloud Run Ready: $service_name"
}

for service_name in "$WORKER_SERVICE_NAME" "$API_SERVICE_NAME" "$REALTIME_SERVICE_NAME" "$FRONTEND_SERVICE_NAME"; do
  service_ready "$service_name"
done

curl_args=(
  --fail
  --silent
  --show-error
  --location
  --connect-timeout 10
  --max-time 30
)
if [[ "$INSECURE" == "true" ]]; then
  curl_args+=(--insecure)
fi

base_host="${BASE_URL#*://}"
base_host="${base_host%%/*}"
base_host="${base_host%%:*}"
if [[ -n "$lb_ip" && "$base_host" != "$lb_ip" ]]; then
  if [[ "$BASE_URL" == https://* ]]; then
    curl_args+=(--resolve "${base_host}:443:${lb_ip}")
  else
    curl_args+=(--resolve "${base_host}:80:${lb_ip}")
  fi
fi

check_route() {
  local path="$1"
  local label="$2"
  local deadline=$((SECONDS + 300))
  local status=''
  while (( SECONDS < deadline )); do
    status="$(curl "${curl_args[@]}" --output /dev/null --write-out '%{http_code}' "${BASE_URL}${path}" 2>/dev/null || true)"
    if [[ "$status" =~ ^2[0-9][0-9]$ ]]; then
      log "Load balancer route healthy: $label ${path} ($status)"
      return
    fi
    sleep 5
  done
  die "Load balancer route '$label' at ${BASE_URL}${path} did not become healthy; last status=$status"
}

check_route / frontend
check_route /api/healthz api
check_route /ws/healthz realtime
bash "$SCRIPT_DIR/../docker/assert-frontend-login.sh" "$BASE_URL" "${curl_args[@]}"

log "Deployed M0 skeleton is reachable through ${BASE_URL}."
