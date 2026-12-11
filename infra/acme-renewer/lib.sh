#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

log_event() {
  printf '[visavoice-acme] event=%s\n' "$1" >&2
}

die() {
  log_event "$1"
  exit 1
}

require_command() {
  command -v "$1" >/dev/null 2>&1 || die "missing_command"
}

require_value() {
  local name="$1"
  [[ -n "${!name:-}" ]] || die "missing_configuration"
}

is_true() {
  case "${1,,}" in
    1|true|yes|on) return 0 ;;
    *) return 1 ;;
  esac
}

valid_acme_token() {
  [[ "$1" =~ ^[A-Za-z0-9_-]{22,128}$ ]]
}

valid_key_authorization() {
  local token="$1"
  local validation="$2"
  [[ "$validation" =~ ^${token}\.[A-Za-z0-9_-]{43}$ ]]
}

valid_gcs_object_uri() {
  local uri="$1"
  local remainder path
  [[ "$uri" =~ ^gs://[a-z0-9][a-z0-9._-]{1,221}[a-z0-9]/[A-Za-z0-9._/-]+$ ]] || return 1
  remainder="${uri#gs://}"
  path="${remainder#*/}"
  [[ "$path" != *"//"* && "$path" != *".."* && "$path" != */ ]]
}

valid_gcs_prefix_uri() {
  local uri="${1%/}"
  valid_gcs_object_uri "${uri}/placeholder"
}

valid_resource_name() {
  [[ "$1" =~ ^[a-z]([-a-z0-9]{0,61}[a-z0-9])?$ ]]
}

valid_dns_name() {
  local name="$1"
  local label
  local -a labels=()
  [[ ${#name} -le 253 && "$name" =~ ^[a-z0-9.-]+$ && "$name" != .* && "$name" != *. ]] || \
    return 1
  IFS='.' read -r -a labels <<<"$name"
  for label in "${labels[@]}"; do
    [[ ${#label} -ge 1 && ${#label} -le 63 ]] || return 1
    [[ "$label" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] || return 1
  done
}

join_by_comma() {
  local IFS=,
  printf '%s' "$*"
}
