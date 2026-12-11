#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/gcp/common.sh
source "$SCRIPT_DIR/common.sh" "$@"

SECRET_NAME=''
VALUE_FILE=''

usage() {
  cat <<'EOF'
Usage: infra/gcp/set-secret.sh --secret NAME [--value-file PATH] [--apply] [--config PATH]

Adds a new Secret Manager version without putting values in shell history.
When --value-file is omitted, the value is read from standard input.
EOF
}

while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --secret)
      [[ "$#" -ge 2 ]] || die '--secret requires a name'
      SECRET_NAME="$2"
      shift 2
      ;;
    --value-file)
      [[ "$#" -ge 2 ]] || die '--value-file requires a path'
      VALUE_FILE="$2"
      shift 2
      ;;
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

[[ -n "$SECRET_NAME" ]] || die '--secret is required.'
case "$SECRET_NAME" in
  google-api-key|azure-openai-endpoint|azure-openai-api-key|azure-openai-deployments|firebase-admin-credentials|admin-emails)
    ;;
  *)
    die "Secret '$SECRET_NAME' is not an operator-managed placeholder secret."
    ;;
esac

require_command gcloud
assert_expected_project
ensure_secret_container "$SECRET_NAME"

if [[ "$APPLY" != "true" ]]; then
  print_command gcloud secrets versions add "$SECRET_NAME" --project="$GCP_PROJECT_ID" --data-file=-
  exit 0
fi

if [[ -n "$VALUE_FILE" ]]; then
  [[ -f "$VALUE_FILE" ]] || die "Secret value file not found: $VALUE_FILE"
  gcloud secrets versions add "$SECRET_NAME" \
    --project="$GCP_PROJECT_ID" \
    --data-file="$VALUE_FILE"
else
  [[ ! -t 0 ]] || die 'Pipe the secret value on standard input or use --value-file.'
  gcloud secrets versions add "$SECRET_NAME" \
    --project="$GCP_PROJECT_ID" \
    --data-file=-
fi

log "Added an enabled version to $SECRET_NAME."
