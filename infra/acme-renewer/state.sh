#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/acme-renewer/lib.sh
source "$SCRIPT_DIR/lib.sh"

restore_certbot_state() {
  local state_uri="$1"
  local state_root="$2"
  valid_gcs_object_uri "$state_uri" || die "invalid_state_gcs_uri"
  mkdir -p "$state_root"

  if ! gcloud storage ls "$state_uri" >/dev/null 2>&1; then
    mkdir -p "$state_root/config" "$state_root/work"
    log_event "state_absent"
    return
  fi

  local archive
  archive="$(mktemp)"
  if ! gcloud storage cp "$state_uri" "$archive" >/dev/null 2>&1; then
    rm -f "$archive"
    die "state_download_failed"
  fi
  if ! python3 "$SCRIPT_DIR/state_archive.py" restore "$archive" "$state_root"; then
    rm -f "$archive"
    die "state_restore_failed"
  fi
  rm -f "$archive"
  log_event "state_restored"
}

persist_certbot_state() {
  local state_uri="$1"
  local state_root="$2"
  valid_gcs_object_uri "$state_uri" || die "invalid_state_gcs_uri"

  local archive
  archive="$(mktemp)"
  if ! python3 "$SCRIPT_DIR/state_archive.py" pack "$state_root" "$archive"; then
    rm -f "$archive"
    die "state_pack_failed"
  fi
  if ! gcloud storage cp \
    --cache-control='no-store, max-age=0' \
    --content-type='application/gzip' \
    "$archive" \
    "$state_uri" >/dev/null 2>&1; then
    rm -f "$archive"
    die "state_upload_failed"
  fi
  rm -f "$archive"
  log_event "state_persisted"
}
