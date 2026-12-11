#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DOCKERFILE="$SCRIPT_DIR/backend.Dockerfile"
BACKEND_DOCKERIGNORE="$SCRIPT_DIR/backend.Dockerfile.dockerignore"
CONTAINER_SMOKE="$SCRIPT_DIR/container-smoke.sh"

assert_contains() {
  local path="$1"
  local value="$2"
  grep -Fq -- "$value" "$path" || {
    printf 'Missing backend container contract %q in %s\n' "$value" "$path" >&2
    exit 1
  }
}

assert_contains "$BACKEND_DOCKERFILE" \
  'COPY --chown=visavoice:visavoice assets/mock-profiles /app/assets/mock-profiles'
assert_contains "$BACKEND_DOCKERIGNORE" '!assets/mock-profiles'
assert_contains "$BACKEND_DOCKERIGNORE" '!assets/mock-profiles/**'
assert_contains "$CONTAINER_SMOKE" 'from backend.scripts.seed import load_m2_seed_bundle'
assert_contains "$CONTAINER_SMOKE" \
  'expected = (3, 5, 15)'
assert_contains "$CONTAINER_SMOKE" \
  'sys.exit(f"M2 seed bundle differs: expected {expected}, observed {observed}")'
assert_contains "$CONTAINER_SMOKE" "--env 'CASE_INTAKE_MODE=local'"
assert_contains "$CONTAINER_SMOKE" \
  "--env 'LOCAL_USER_DOCS_DIR=/tmp/visavoice-user-docs'"
assert_contains "$CONTAINER_SMOKE" \
  "--env 'GOOGLE_API_KEY=container-smoke-not-a-secret'"
assert_contains "$CONTAINER_SMOKE" \
  'role_smoke_env=("${cloud_tasks_smoke_env[@]}")'
assert_contains "$CONTAINER_SMOKE" \
  'role_smoke_env+=("${case_intake_smoke_env[@]}")'
assert_contains "$CONTAINER_SMOKE" \
  'release_task_smoke_env=('
assert_contains "$CONTAINER_SMOKE" \
  '"${release_task_smoke_env[@]}" \'
assert_contains "$CONTAINER_SMOKE" \
  "'/internal/tasks/interview-judge'"
assert_contains "$CONTAINER_SMOKE" \
  "'worker OpenAPI is missing the M3 judge task route'"
assert_contains "$CONTAINER_SMOKE" '"${role_smoke_env[@]}" \'

contract_line="$(grep -nF 'from backend.scripts.seed import load_m2_seed_bundle' \
  "$CONTAINER_SMOKE" | head -n 1 | cut -d: -f1)"
network_line="$(grep -nF 'docker network create "$network"' \
  "$CONTAINER_SMOKE" | head -n 1 | cut -d: -f1)"
[[ -n "$contract_line" && -n "$network_line" && "$contract_line" -lt "$network_line" ]] || {
  printf '%s\n' 'Backend seed-asset contract must fail before database containers start.' >&2
  exit 1
}

printf '%s\n' 'Backend image M2 seed-asset contract passed.'
