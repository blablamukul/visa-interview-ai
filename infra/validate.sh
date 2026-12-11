#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

mapfile_supported=false
if [[ -n "${BASH_VERSION:-}" ]] && (( BASH_VERSINFO[0] >= 4 )); then
  mapfile_supported=true
fi

if [[ "$mapfile_supported" == "true" ]]; then
  mapfile -d '' shell_files < <(find infra -type f -name '*.sh' -print0)
else
  shell_files=()
  while IFS= read -r -d '' path; do
    shell_files+=("$path")
  done < <(find infra -type f -name '*.sh' -print0)
fi

for path in "${shell_files[@]}"; do
  bash -n "$path"
done

if command -v shellcheck >/dev/null 2>&1; then
  shellcheck --severity=warning "${shell_files[@]}"
else
  printf '%s\n' 'shellcheck is not installed; bash syntax validation completed.' >&2
fi

if command -v actionlint >/dev/null 2>&1; then
  actionlint
elif command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  docker run --rm \
    --volume "$REPO_ROOT:/repo" \
    --workdir /repo \
    rhysd/actionlint:1.7.7
else
  ruby -e 'require "yaml"; ARGV.each { |path| YAML.load_file(path) }' .github/workflows/*.yml
  printf '%s\n' 'actionlint is unavailable; workflow YAML syntax was parsed with Ruby.' >&2
fi

bash infra/docker/test-backend-container-contract.sh
bash infra/docker/test-frontend-container-contract.sh
bash infra/gcp/test-firebase-auth-integration.sh
bash infra/gcp/test-firebase-runtime-integration.sh
bash infra/gcp/test-acme-integration.sh
bash infra/gcp/test-harness-integration.sh
bash infra/gcp/test-judgment-integration.sh
bash infra/gcp/test-load-balancer-integration.sh
bash infra/gcp/test-verify-mode-integration.sh

printf 'Validated %d infrastructure shell files and GitHub workflow syntax.\n' "${#shell_files[@]}"
