#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/acme-renewer/lib.sh
source "$SCRIPT_DIR/lib.sh"

require_command gcloud
require_value CERTBOT_TOKEN
require_value ACME_CHALLENGE_GCS_URI

valid_acme_token "$CERTBOT_TOKEN" || die "invalid_challenge_token"
valid_gcs_prefix_uri "$ACME_CHALLENGE_GCS_URI" || die "invalid_challenge_gcs_uri"

object_uri="${ACME_CHALLENGE_GCS_URI%/}/${CERTBOT_TOKEN}"
if ! gcloud storage ls "$object_uri" >/dev/null 2>&1; then
  log_event "challenge_already_absent"
  exit 0
fi

for attempt in 1 2 3; do
  if gcloud storage rm "$object_uri" >/dev/null 2>&1; then
    log_event "challenge_removed"
    exit 0
  fi
  sleep "$attempt"
done

die "challenge_cleanup_failed"
