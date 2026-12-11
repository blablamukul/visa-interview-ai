#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
DEPLOY_SCRIPT="$SCRIPT_DIR/deploy.sh"
VERIFY_SCRIPT="$SCRIPT_DIR/verify.sh"
BOOTSTRAP_SCRIPT="$SCRIPT_DIR/bootstrap.sh"
COMMON_SCRIPT="$SCRIPT_DIR/common.sh"
CONFIG_EXAMPLE="$SCRIPT_DIR/config.example.env"
CONTAINER_SMOKE="$REPO_ROOT/infra/docker/container-smoke.sh"
WORKFLOW="$REPO_ROOT/.github/workflows/deploy.yml"

assert_contains() {
  local path="$1"
  local value="$2"
  grep -Fq -- "$value" "$path" || {
    printf 'Missing M3 judgment infrastructure contract %q in %s\n' "$value" "$path" >&2
    exit 1
  }
}

deploy_required_secrets="$(awk \
  '/^required_secrets=\($/,/^\)$/' "$DEPLOY_SCRIPT")"
verify_required_versions="$(awk \
  '/^required_secret_version_names=\($/,/^\)$/' "$VERIFY_SCRIPT")"
for secret_name in azure-openai-endpoint azure-openai-api-key azure-openai-deployments; do
  grep -Fxq "  ${secret_name}" <<<"$deploy_required_secrets" || {
    printf 'Deploy does not require an enabled %s version.\n' "$secret_name" >&2
    exit 1
  }
  grep -Fxq "  ${secret_name}" <<<"$verify_required_versions" || {
    printf 'Verification does not require an enabled %s version.\n' "$secret_name" >&2
    exit 1
  }
done

assert_contains "$DEPLOY_SCRIPT" \
  'realtime_env="^|^APP_ENV=production|SERVICE_ROLE=realtime'
assert_contains "$DEPLOY_SCRIPT" \
  '|WORKER_OIDC_AUDIENCE=${worker_url}|PUBLIC_URL=${PUBLIC_BASE_URL}'
assert_contains "$BOOTSTRAP_SCRIPT" \
  '"$TASKS_SERVICE_ACCOUNT" "serviceAccount:${REALTIME_RUNTIME_SA}"'
assert_contains "$BOOTSTRAP_SCRIPT" '--max-attempts=20'
assert_contains "$BOOTSTRAP_SCRIPT" '--max-retry-duration=3600s'
assert_contains "$BOOTSTRAP_SCRIPT" '--max-backoff=300s'
assert_contains "$COMMON_SCRIPT" ': "${WORKER_MIN_INSTANCES:=1}"'
assert_contains "$CONFIG_EXAMPLE" 'WORKER_MIN_INSTANCES=1'
assert_contains "$BOOTSTRAP_SCRIPT" '--min-instances="$WORKER_MIN_INSTANCES"'
assert_contains "$DEPLOY_SCRIPT" '--min-instances="$WORKER_MIN_INSTANCES"'

assert_contains "$VERIFY_SCRIPT" '"m3_judgment_runtime_status"'
assert_contains "$VERIFY_SCRIPT" '"/internal/tasks/interview-judge"'
assert_contains "$VERIFY_SCRIPT" '"AZURE_OPENAI_ENDPOINT", "azure-openai-endpoint"'
assert_contains "$VERIFY_SCRIPT" '"AZURE_OPENAI_API_KEY", "azure-openai-api-key"'
assert_contains "$VERIFY_SCRIPT" '"AZURE_OPENAI_DEPLOYMENTS", "azure-openai-deployments"'
assert_contains "$VERIFY_SCRIPT" '"WORKER_OIDC_AUDIENCE", worker_url'
assert_contains "$VERIFY_SCRIPT" '"WORKER_BASE_URL", worker_url'
assert_contains "$VERIFY_SCRIPT" 'realtime-service.json'
assert_contains "$VERIFY_SCRIPT" 'WORKER_MIN_INSTANCES_REQUIRED=1'
assert_contains "$VERIFY_SCRIPT" 'verify_worker_min_instances()'
assert_contains "$VERIFY_SCRIPT" 'autoscaling.knative.dev/minScale'
assert_contains "$VERIFY_SCRIPT" '"worker_min_instances": int(required_worker_min_instances)'

verify_min_scale_function="$(awk \
  '/^verify_worker_min_instances\(\) \{$/,/^\}$/' "$VERIFY_SCRIPT")"
[[ -n "$verify_min_scale_function" ]] || {
  printf '%s\n' 'Could not load worker minScale verification function.' >&2
  exit 1
}
eval "$verify_min_scale_function"
export GCP_PROJECT_ID=visavoice-gcp-project
export GCP_REGION=asia-south1
export WORKER_SERVICE_NAME=visavoice-worker
FAKE_WORKER_MIN_SCALE=1
gcloud() {
  printf '{"spec":{"template":{"metadata":{"annotations":{"autoscaling.knative.dev/minScale":"%s"}}}}}\n' \
    "$FAKE_WORKER_MIN_SCALE"
}
die() {
  printf '%s\n' "$*" >&2
  return 1
}
verify_worker_min_instances 1
if (FAKE_WORKER_MIN_SCALE=0 verify_worker_min_instances 1) >/dev/null 2>&1; then
  printf '%s\n' 'Postdeploy verification accepted worker minScale=0.' >&2
  exit 1
fi

assert_contains "$CONTAINER_SMOKE" '/internal/tasks/interview-judge'
assert_contains "$CONTAINER_SMOKE" 'worker OpenAPI is missing the M3 judge task route'
assert_contains "$WORKFLOW" 'infra/gcp/.generated/m3-judgment-runtime-status.json'

printf '%s\n' 'M3 judgment infrastructure contract passed.'
