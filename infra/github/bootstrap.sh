#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/gcp/common.sh
source "$SCRIPT_DIR/../gcp/common.sh" "$@"

usage() {
  cat <<'EOF'
Usage: infra/github/bootstrap.sh [--apply] [--config PATH]

Creates or reconciles the private GitHub repository, production environment,
and non-secret Actions variables emitted by the GCP bootstrap. No cloud or
model credential is stored in GitHub; deployments authenticate through WIF.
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

require_command gh
require_command git
require_command gcloud
gh auth status >/dev/null
assert_expected_project

if ! gh repo view "$GITHUB_REPOSITORY" --json nameWithOwner >/dev/null 2>&1; then
  run_mutation gh repo create "$GITHUB_REPOSITORY" \
    --private \
    --source="$REPO_ROOT" \
    --remote=origin \
    --description='VisaVoice F1 visa interview simulator'
else
  visibility="$(gh repo view "$GITHUB_REPOSITORY" --json visibility --jq .visibility)"
  if [[ "$visibility" != "PRIVATE" ]]; then
    run_mutation gh repo edit "$GITHUB_REPOSITORY" \
      --visibility=private \
      --accept-visibility-change-consequences
  fi
  if ! git -C "$REPO_ROOT" remote get-url origin >/dev/null 2>&1; then
    run_mutation git -C "$REPO_ROOT" remote add origin "git@github.com:${GITHUB_REPOSITORY}.git"
  fi
fi

production_environment="repos/${GITHUB_REPOSITORY}/environments/production"
if gh api "$production_environment" >/dev/null 2>&1; then
  log 'GitHub production environment already exists.'
elif [[ "$APPLY" == "true" ]]; then
  printf '%s' '{}' | gh api \
    --method PUT \
    "$production_environment" \
    --input - >/dev/null
else
  log 'Would create the GitHub production environment without plan-gated protection rules.'
fi

number="$(project_number)"
provider_resource="projects/${number}/locations/global/workloadIdentityPools/${WIF_POOL_NAME}/providers/${WIF_PROVIDER_NAME}"
prod_base_url="$PUBLIC_BASE_URL"
tls_insecure=false
if [[ -f "$GCP_INFRA_DIR/.generated/outputs.env" ]]; then
  [[ -n "$prod_base_url" ]] || prod_base_url="$(sed -n 's/^PROD_BASE_URL=//p' "$GCP_INFRA_DIR/.generated/outputs.env" | tail -1)"
  generated_tls="$(sed -n 's/^TLS_INSECURE=//p' "$GCP_INFRA_DIR/.generated/outputs.env" | tail -1)"
  [[ -n "$generated_tls" ]] && tls_insecure="$generated_tls"
fi
[[ -n "$prod_base_url" ]] || die 'GCP bootstrap outputs do not include PROD_BASE_URL.'

set_repo_variable() {
  local name="$1"
  local value="$2"
  run_mutation gh variable set "$name" \
    --repo="$GITHUB_REPOSITORY" \
    --body="$value"
}

set_repo_variable GCP_PROJECT_ID "$GCP_PROJECT_ID"
set_repo_variable GCP_REGION "$GCP_REGION"
set_repo_variable GCP_WORKLOAD_IDENTITY_PROVIDER "$provider_resource"
set_repo_variable GCP_DEPLOYER_SERVICE_ACCOUNT "$DEPLOYER_SERVICE_ACCOUNT"
set_repo_variable PROD_BASE_URL "$prod_base_url"
set_repo_variable TLS_MODE "$TLS_MODE"
set_repo_variable TLS_INSECURE "$tls_insecure"

log "GitHub repository foundation reconciled: ${GITHUB_REPOSITORY} (private)"
log 'Production deploy authentication uses repository- and workflow-restricted Workload Identity Federation.'
