#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ "$#" -ne 2 ]]; then
  printf 'Usage: %s BACKEND_IMAGE FRONTEND_IMAGE\n' "$0" >&2
  exit 64
fi

backend_image="$1"
frontend_image="$2"

docker run --rm \
  --entrypoint python \
  "$backend_image" \
  -c 'import sys; from backend.scripts.seed import load_m2_seed_bundle; bundle = load_m2_seed_bundle(); document_count = sum(len(profile.manifest["documents"]) for profile in bundle.profiles); observed = (len(bundle.profiles), len(bundle.accounts), document_count); expected = (3, 5, 15); sys.exit(f"M2 seed bundle differs: expected {expected}, observed {observed}") if observed != expected else None'

suffix="${GITHUB_RUN_ID:-local}-$$"
network="visavoice-ci-${suffix}"
postgres_name="visavoice-postgres-${suffix}"
redis_name="visavoice-redis-${suffix}"
service_name=""

cleanup() {
  if [[ -n "$service_name" ]]; then
    docker rm --force "$service_name" >/dev/null 2>&1 || true
  fi
  docker rm --force "$postgres_name" "$redis_name" >/dev/null 2>&1 || true
  docker network rm "$network" >/dev/null 2>&1 || true
}
trap cleanup EXIT

wait_for_container_health() {
  local container_name="$1"
  local deadline=$((SECONDS + 90))
  local state
  while (( SECONDS < deadline )); do
    state="$(docker inspect --format='{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$container_name")"
    if [[ "$state" == "healthy" ]]; then
      return
    fi
    if [[ "$state" == "unhealthy" || "$state" == "exited" || "$state" == "dead" ]]; then
      docker logs "$container_name" >&2
      return 1
    fi
    sleep 2
  done
  docker logs "$container_name" >&2
  return 1
}

wait_for_http() {
  local url="$1"
  local container_name="$2"
  local deadline=$((SECONDS + 90))
  while (( SECONDS < deadline )); do
    if curl --fail --silent --show-error "$url" >/dev/null 2>&1; then
      return
    fi
    if [[ "$(docker inspect --format='{{.State.Running}}' "$container_name" 2>/dev/null || true)" != "true" ]]; then
      docker logs "$container_name" >&2
      return 1
    fi
    sleep 2
  done
  docker logs "$container_name" >&2
  return 1
}

assert_openapi_path() {
  local url="$1"
  local route="$2"
  local failure_message="$3"
  curl --fail --silent --show-error "$url" | python3 -c '
import json
import sys

route = sys.argv[1]
message = sys.argv[2]
document = json.load(sys.stdin)
operations = document.get("paths", {}).get(route, {})
if "post" not in operations:
    raise SystemExit(message)
' "$route" "$failure_message"
}

docker network create "$network" >/dev/null
docker run --detach \
  --name "$postgres_name" \
  --network "$network" \
  --network-alias postgres \
  --env POSTGRES_DB=visavoice \
  --env POSTGRES_USER=visavoice \
  --env POSTGRES_PASSWORD=visavoice \
  --health-cmd='pg_isready -U visavoice -d visavoice' \
  --health-interval=2s \
  --health-timeout=2s \
  --health-retries=30 \
  postgres:16-alpine >/dev/null
docker run --detach \
  --name "$redis_name" \
  --network "$network" \
  --network-alias redis \
  --health-cmd='redis-cli ping' \
  --health-interval=2s \
  --health-timeout=2s \
  --health-retries=30 \
  redis:7.4-alpine >/dev/null

wait_for_container_health "$postgres_name"
wait_for_container_health "$redis_name"

database_url='postgresql+asyncpg://visavoice:visavoice@postgres:5432/visavoice'
redis_url='redis://redis:6379/0'
# The release image defaults to production, where case intake correctly requires
# GCS ADC. Container smoke has no cloud identity, so isolate only case-document
# storage/extraction behind the existing local adapter while retaining production
# startup and dependency-readiness behavior for the service process itself.
case_intake_smoke_env=(
  --env 'CASE_INTAKE_MODE=local'
  --env 'LOCAL_USER_DOCS_DIR=/tmp/visavoice-user-docs'
  --env 'GOOGLE_API_KEY=container-smoke-not-a-secret'
)
cloud_tasks_smoke_env=(
  --env 'CLOUD_TASKS_LOCATION=asia-south1'
  --env 'CLOUD_TASKS_QUEUE=visavoice-worker'
  --env 'CLOUD_TASKS_SERVICE_ACCOUNT_EMAIL=smoke-tasks@visavoice-gcp-project.iam.gserviceaccount.com'
  --env 'WORKER_BASE_URL=https://worker.example.invalid'
  --env 'WORKER_OIDC_AUDIENCE=https://worker.example.invalid'
)
release_task_smoke_env=(
  "${case_intake_smoke_env[@]}"
  "${cloud_tasks_smoke_env[@]}"
)

docker run --rm \
  --network "$network" \
  --entrypoint /usr/local/bin/visavoice-release-task \
  --env "DATABASE_URL=$database_url" \
  --env "REDIS_URL=$redis_url" \
  "${release_task_smoke_env[@]}" \
  "$backend_image" smoke
docker run --rm \
  --network "$network" \
  --entrypoint /usr/local/bin/visavoice-release-task \
  --env "DATABASE_URL=$database_url" \
  --env "REDIS_URL=$redis_url" \
  "$backend_image" migrate
docker run --rm \
  --network "$network" \
  --entrypoint /usr/local/bin/visavoice-release-task \
  --env "DATABASE_URL=$database_url" \
  --env "REDIS_URL=$redis_url" \
  "$backend_image" registry-sync

for role in api realtime worker; do
  role_smoke_env=("${cloud_tasks_smoke_env[@]}")
  if [[ "$role" == "api" || "$role" == "worker" ]]; then
    role_smoke_env+=("${case_intake_smoke_env[@]}")
  fi
  service_name="visavoice-${role}-${suffix}"
  docker run --detach \
    --name "$service_name" \
    --network "$network" \
    --publish 127.0.0.1:18080:8080 \
    --env "SERVICE_ROLE=$role" \
    --env "DATABASE_URL=$database_url" \
    --env "REDIS_URL=$redis_url" \
    "${role_smoke_env[@]}" \
    "$backend_image" >/dev/null
  wait_for_http 'http://127.0.0.1:18080/healthz' "$service_name"
  case "$role" in
    api) wait_for_http 'http://127.0.0.1:18080/api/healthz' "$service_name" ;;
    realtime) wait_for_http 'http://127.0.0.1:18080/ws/healthz' "$service_name" ;;
    worker)
      assert_openapi_path \
        'http://127.0.0.1:18080/openapi.json' \
        '/internal/tasks/interview-judge' \
        'worker OpenAPI is missing the M3 judge task route'
      ;;
  esac
  docker rm --force "$service_name" >/dev/null
  service_name=""
done

service_name="visavoice-frontend-${suffix}"
docker run --detach \
  --name "$service_name" \
  --network "$network" \
  --publish 127.0.0.1:18080:8080 \
  "$frontend_image" >/dev/null
if ! wait_for_http 'http://127.0.0.1:18080/healthz' "$service_name"; then
  wait_for_http 'http://127.0.0.1:18080/' "$service_name"
fi
bash "$SCRIPT_DIR/assert-frontend-login.sh" 'http://127.0.0.1:18080'

printf '%s\n' 'All linux/amd64 container smoke checks passed.'
