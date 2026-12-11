#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

assert_contains() {
  local path="$1"
  local value="$2"
  grep -Fq -- "$value" "$path" || {
    printf 'Missing load-balancer timeout contract %q in %s\n' "$value" "$path" >&2
    exit 1
  }
}

assert_not_contains() {
  local path="$1"
  local value="$2"
  if grep -Fq -- "$value" "$path"; then
    printf 'Unsupported load-balancer timeout contract %q found in %s\n' "$value" "$path" >&2
    exit 1
  fi
}

configure_script="$SCRIPT_DIR/configure-load-balancer.sh"
deploy_script="$SCRIPT_DIR/deploy.sh"
verify_script="$SCRIPT_DIR/verify.sh"

assert_not_contains "$configure_script" '--timeout='

work_dir="$(mktemp -d)"
cleanup() {
  rm -rf "$work_dir"
}
trap cleanup EXIT

fake_bin="$work_dir/bin"
mkdir -p "$fake_bin"
cat >"$fake_bin/gcloud" <<'EOF'
#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

has_arg() {
  local expected="$1"
  shift
  local arg
  for arg in "$@"; do
    [[ "$arg" == "$expected" ]] && return 0
  done
  return 1
}

printf '%q ' "$@" >>"$GCLOUD_LOG"
printf '\n' >>"$GCLOUD_LOG"

if [[ "${1:-}" == "projects" && "${2:-}" == "describe" ]]; then
  exit 0
fi

if [[ "${1:-}" == "compute" && "${2:-}" == "addresses" && \
  "${3:-}" == "describe" ]]; then
  if has_arg '--format=value(address)' "$@"; then
    printf '%s\n' '203.0.113.10'
    exit 0
  fi
  exit 1
fi

if [[ "${1:-}" == "compute" && "${2:-}" == "backend-services" && \
  "${3:-}" == "describe" ]]; then
  if has_arg '--format=value(backends[].group)' "$@"; then
    exit 0
  fi
  [[ "${FAKE_BACKEND_EXISTS:-false}" == "true" ]]
  exit
fi

exit 1
EOF
chmod +x "$fake_bin/gcloud"

config_file="$work_dir/config.env"
cat >"$config_file" <<'EOF'
GCP_PROJECT_ID=visavoice-gcp-project
GCP_REGION=asia-south1
RESOURCE_PREFIX=visavoice
TLS_MODE=off
EOF

for backend_exists in false true; do
  plan_file="$work_dir/configure-${backend_exists}.log"
  gcloud_log="$work_dir/gcloud-${backend_exists}.log"
  : >"$gcloud_log"
  PATH="$fake_bin:$PATH" \
    GCLOUD_LOG="$gcloud_log" \
    FAKE_BACKEND_EXISTS="$backend_exists" \
    VISAVOICE_CONFIG_FILE="$config_file" \
    bash "$configure_script" >"$plan_file" 2>&1

  if [[ "$backend_exists" == "true" ]]; then
    expected_action=update
  else
    expected_action=create
  fi
  backend_plan_count="$(grep -c \
    "PLAN: gcloud compute backend-services ${expected_action}" "$plan_file")"
  [[ "$backend_plan_count" == "3" ]] || {
    printf 'Expected three backend-service %s plans, found %s\n' \
      "$expected_action" "$backend_plan_count" >&2
    exit 1
  }
  if grep "PLAN: gcloud compute backend-services ${expected_action}" "$plan_file" | \
    grep -Fq -- '--timeout'; then
    printf 'Serverless NEG backend-service %s plan included unsupported --timeout\n' \
      "$expected_action" >&2
    exit 1
  fi
done

assert_contains "$deploy_script" '--timeout=3600'
assert_contains "$verify_script" 'REALTIME_SERVICE_TIMEOUT_SECONDS=3600'
assert_contains "$verify_script" 'verify_realtime_service_timeout()'
assert_contains "$verify_script" "--format='value(spec.template.spec.timeoutSeconds)'"
assert_contains "$verify_script" \
  'verify_realtime_service_timeout "$REALTIME_SERVICE_TIMEOUT_SECONDS"'

verify_function="$(awk \
  '/^verify_realtime_service_timeout\(\) \{$/,/^\}$/ { print }' \
  "$verify_script")"
[[ -n "$verify_function" ]] || {
  printf '%s\n' 'Could not load verify_realtime_service_timeout for contract test.' >&2
  exit 1
}
eval "$verify_function"

export REALTIME_SERVICE_NAME=visavoice-realtime
export GCP_PROJECT_ID=visavoice-gcp-project
export GCP_REGION=asia-south1
VERIFY_GCLOUD_LOG="$work_dir/verify-gcloud.log"
: >"$VERIFY_GCLOUD_LOG"
gcloud() {
  printf '%s\n' "$*" >>"$VERIFY_GCLOUD_LOG"
  printf '%s\n' "$FAKE_TIMEOUT_SECONDS"
}
die() {
  printf '%s\n' "$*" >&2
  exit 1
}

FAKE_TIMEOUT_SECONDS=3600 verify_realtime_service_timeout 3600
assert_contains "$VERIFY_GCLOUD_LOG" \
  '--format=value(spec.template.spec.timeoutSeconds)'
if (FAKE_TIMEOUT_SECONDS=30 verify_realtime_service_timeout 3600) \
  >/dev/null 2>&1; then
  printf '%s\n' 'Realtime service timeout verification accepted drift.' >&2
  exit 1
fi

assert_contains "$REPO_ROOT/infra/validate.sh" \
  'bash infra/gcp/test-load-balancer-integration.sh'

printf '%s\n' 'Regional serverless realtime timeout contract passed.'
