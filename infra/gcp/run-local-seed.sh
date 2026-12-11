#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/gcp/common.sh
source "$SCRIPT_DIR/common.sh" "$@"

usage() {
  cat <<'EOF'
Usage: infra/gcp/run-local-seed.sh [--apply] [--config PATH]

The default mode validates local ADC and Secret Manager prerequisites without
reading payloads. --apply injects the Gemini API key only into the child seed
process and runs the local idempotent seed. No credential value is printed.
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

require_command gcloud
require_command uv
assert_expected_project

required_secrets=(
  google-api-key
  visavoice-test-arjun-password
  visavoice-test-priya-password
  visavoice-test-rohit-password
  visavoice-test-fresh-password
  visavoice-test-superadmin-password
)
for secret_name in "${required_secrets[@]}"; do
  enabled_secret_version "$secret_name" || \
    die "Secret '$secret_name' has no enabled version. Apply the Firebase runtime bootstrap first."
done

if ! gcloud auth application-default print-access-token >/dev/null 2>&1; then
  die 'Local Application Default Credentials are unavailable. Run gcloud auth application-default login.'
fi

if [[ "$APPLY" != "true" ]]; then
  log 'Local seed prerequisites are ready. Re-run with --apply to execute it.'
  exit 0
fi

GOOGLE_API_KEY="$(gcloud secrets versions access latest \
  --project="$GCP_PROJECT_ID" \
  --secret=google-api-key)"
[[ -n "$GOOGLE_API_KEY" ]] || die 'The Gemini API key secret returned an empty value.'
export GOOGLE_API_KEY
export APP_ENV=local
export GCP_PROJECT_ID
export GOOGLE_CLOUD_PROJECT="$GCP_PROJECT_ID"
export GOOGLE_CLOUD_QUOTA_PROJECT="$GCP_PROJECT_ID"
export FIREBASE_PROJECT_ID="$GCP_PROJECT_ID"
export SEED_REQUIRE_EXTRACTION=true
export USER_DOCS_LOCAL_DIR="${USER_DOCS_LOCAL_DIR:-$REPO_ROOT/output/user-docs}"
cleanup() {
  unset GOOGLE_API_KEY
}
trap cleanup EXIT

(
  cd "$REPO_ROOT/backend"
  uv run python -m backend.scripts.seed --environment local
)
