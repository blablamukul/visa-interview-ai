#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

if [[ "$#" -lt 1 ]]; then
  printf 'Usage: %s BASE_URL [CURL_ARGUMENT ...]\n' "$0" >&2
  exit 64
fi

base_url="${1%/}"
shift

response_file="$(mktemp)"
cleanup() {
  rm -f "$response_file"
}
trap cleanup EXIT

curl \
  --fail \
  --silent \
  --show-error \
  --location \
  --connect-timeout 10 \
  --max-time 30 \
  "$@" \
  "${base_url}/login?next=%2Fapp" >"$response_file"

require_login_markup() {
  local pattern="$1"
  local label="$2"
  if ! grep -Fq -- "$pattern" "$response_file"; then
    printf 'Frontend login smoke is missing %s at %s/login.\n' "$label" "$base_url" >&2
    exit 1
  fi
}

require_login_markup '<html' 'the root HTML document'
require_login_markup 'rel="stylesheet"' 'the compiled stylesheet'
require_login_markup '>Sign in<' 'the sign-in heading'
require_login_markup 'Continue with Google' 'the Google sign-in control'

if grep -Fq -- 'Checking your account' "$response_file"; then
  printf 'Frontend login smoke received the protected-route loading shell at %s/login.\n' \
    "$base_url" >&2
  exit 1
fi

printf 'Frontend login document passed at %s/login.\n' "$base_url"
