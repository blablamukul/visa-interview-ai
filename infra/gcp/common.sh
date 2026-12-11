#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

GCP_INFRA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$GCP_INFRA_DIR/../.." && pwd)"
export GCP_INFRA_DIR REPO_ROOT

_config_file="${VISAVOICE_CONFIG_FILE:-$GCP_INFRA_DIR/config.env}"
_previous_arg=""
for _arg in "$@"; do
  if [[ "$_previous_arg" == "--config" ]]; then
    _config_file="$_arg"
    break
  fi
  _previous_arg="$_arg"
done
unset _arg _previous_arg

if [[ -f "$_config_file" ]]; then
  # shellcheck disable=SC1090
  source "$_config_file"
fi
VISAVOICE_CONFIG_FILE="$_config_file"
export VISAVOICE_CONFIG_FILE
unset _config_file

: "${GCP_PROJECT_ID:=visavoice-gcp-project}"
: "${GCP_REGION:=asia-south1}"
: "${ENVIRONMENT:=prod}"
: "${RESOURCE_PREFIX:=visavoice}"

: "${GITHUB_REPOSITORY:=blablamukul/visa-interview-ai}"
: "${GITHUB_DEPLOY_BRANCH:=main}"
: "${GITHUB_DEPLOY_WORKFLOW:=deploy.yml}"

: "${NETWORK_NAME:=${RESOURCE_PREFIX}-vpc}"
: "${APP_SUBNET_NAME:=${RESOURCE_PREFIX}-app}"
: "${APP_SUBNET_CIDR:=10.30.0.0/24}"
: "${PROXY_SUBNET_NAME:=${RESOURCE_PREFIX}-proxy}"
: "${PROXY_SUBNET_CIDR:=10.30.1.0/24}"
: "${PRIVATE_SERVICES_RANGE_NAME:=${RESOURCE_PREFIX}-private-services}"
: "${PRIVATE_SERVICES_PREFIX_LENGTH:=16}"

: "${ARTIFACT_REPOSITORY:=${RESOURCE_PREFIX}}"
: "${SQL_INSTANCE_NAME:=${RESOURCE_PREFIX}-postgres}"
: "${SQL_DATABASE_NAME:=${RESOURCE_PREFIX}}"
: "${SQL_USER_NAME:=${RESOURCE_PREFIX}}"
: "${SQL_DATABASE_VERSION:=POSTGRES_16}"
: "${SQL_EDITION:=enterprise}"
: "${SQL_TIER:=db-custom-1-3840}"
: "${SQL_AVAILABILITY_TYPE:=ZONAL}"
: "${REDIS_INSTANCE_NAME:=${RESOURCE_PREFIX}-redis}"
: "${REDIS_VERSION:=redis_7_2}"
: "${REDIS_SIZE_GB:=1}"
: "${TASKS_QUEUE_NAME:=${RESOURCE_PREFIX}-worker}"

: "${USER_DOCS_BUCKET:=${GCP_PROJECT_ID}-user-docs}"
: "${SESSION_AUDIO_BUCKET:=${GCP_PROJECT_ID}-session-audio}"
: "${AMBIENCE_BUCKET:=${GCP_PROJECT_ID}-ambience-assets}"
: "${ACME_BUCKET:=${GCP_PROJECT_ID}-acme}"
: "${ACME_CHALLENGE_PREFIX:=http-01}"
: "${ACME_STATE_OBJECT:=acme/state/certbot.tar.gz}"

: "${FRONTEND_SERVICE_NAME:=${RESOURCE_PREFIX}-frontend}"
: "${API_SERVICE_NAME:=${RESOURCE_PREFIX}-api}"
: "${REALTIME_SERVICE_NAME:=${RESOURCE_PREFIX}-realtime}"
: "${WORKER_SERVICE_NAME:=${RESOURCE_PREFIX}-worker}"
: "${MIGRATION_JOB_NAME:=${RESOURCE_PREFIX}-migrate}"
: "${SEED_JOB_NAME:=${RESOURCE_PREFIX}-seed}"
: "${VOICE_HARNESS_JOB_NAME:=${RESOURCE_PREFIX}-voice-harness}"
: "${VOICE_HARNESS_IMAGE_NAME:=${RESOURCE_PREFIX}-voice-harness}"
: "${ACME_RENEWER_JOB_NAME:=${RESOURCE_PREFIX}-cert-renewer}"
: "${ACME_SCHEDULER_JOB_NAME:=${RESOURCE_PREFIX}-cert-renewer-12h}"
: "${ACME_RENEWER_IMAGE_NAME:=${RESOURCE_PREFIX}-acme-renewer}"

: "${FRONTEND_RUNTIME_SA_NAME:=${RESOURCE_PREFIX}-runtime}"
: "${API_RUNTIME_SA_NAME:=${RESOURCE_PREFIX}-runtime}"
: "${REALTIME_RUNTIME_SA_NAME:=${RESOURCE_PREFIX}-runtime}"
: "${WORKER_RUNTIME_SA_NAME:=${RESOURCE_PREFIX}-runtime}"
: "${MIGRATOR_RUNTIME_SA_NAME:=${RESOURCE_PREFIX}-runtime}"
: "${SEED_RUNTIME_SA_NAME:=${RESOURCE_PREFIX}-seed}"
: "${VOICE_HARNESS_RUNTIME_SA_NAME:=${RESOURCE_PREFIX}-voice-harness}"
: "${TASKS_SERVICE_ACCOUNT_NAME:=${RESOURCE_PREFIX}-runtime}"
: "${DEPLOYER_SERVICE_ACCOUNT_NAME:=visa-github-deployer}"
: "${ACME_RENEWER_SA_NAME:=${RESOURCE_PREFIX}-acme-renewer}"
: "${ACME_SCHEDULER_SA_NAME:=${RESOURCE_PREFIX}-acme-scheduler}"
: "${ACME_RENEWER_ROLE_ID:=visavoiceAcmeRenewer}"
: "${DEPLOYMENT_VERIFIER_ROLE_ID:=visavoiceDeploymentVerifier}"

: "${WIF_POOL_NAME:=github-pool}"
: "${WIF_PROVIDER_NAME:=github-provider}"

: "${FRONTEND_MIN_INSTANCES:=0}"
: "${FRONTEND_MAX_INSTANCES:=3}"
: "${API_MIN_INSTANCES:=0}"
: "${API_MAX_INSTANCES:=3}"
: "${WORKER_MIN_INSTANCES:=1}"
: "${WORKER_MAX_INSTANCES:=3}"
: "${REALTIME_MIN_INSTANCES:=1}"
: "${REALTIME_MAX_INSTANCES:=3}"

: "${BOOTSTRAP_SERVICE_IMAGE:=us-docker.pkg.dev/cloudrun/container/hello}"
: "${BOOTSTRAP_JOB_IMAGE:=docker.io/library/python:3.12-slim}"

: "${LB_IP_NAME:=${RESOURCE_PREFIX}-lb-ip}"
: "${LB_URL_MAP_NAME:=${RESOURCE_PREFIX}-url-map}"
: "${LB_HTTP_PROXY_NAME:=${RESOURCE_PREFIX}-http-proxy}"
: "${LB_HTTPS_PROXY_NAME:=${RESOURCE_PREFIX}-https-proxy}"
: "${LB_HTTP_FORWARDING_RULE_NAME:=${RESOURCE_PREFIX}-http}"
: "${LB_HTTPS_FORWARDING_RULE_NAME:=${RESOURCE_PREFIX}-https}"
: "${TLS_MODE:=self-signed}"
: "${LB_HOSTNAME:=}"
: "${TLS_CERT_FILE:=}"
: "${TLS_KEY_FILE:=}"
: "${TLS_CERT_RESOURCE_NAME:=${RESOURCE_PREFIX}-provisional}"
: "${HTTP_REDIRECT:=false}"
: "${PUBLIC_BASE_URL:=}"
: "${FIREBASE_WEB_APP_DISPLAY_NAME:=VisaVoice Web}"
: "${FIREBASE_WEB_CONFIG_FILE:=}"
: "${ACME_EMAIL:=}"
: "${ACME_EXPECTED_LB_IP:=203.0.113.10}"
: "${ACME_HOSTNAME:=203-0-113-10.sslip.io}"
: "${ACME_CERT_RESOURCE_PREFIX:=${RESOURCE_PREFIX}-tls}"
: "${ACME_RENEWAL_SCHEDULE:=0 */12 * * *}"
: "${ACME_RENEWAL_TIME_ZONE:=Etc/UTC}"

FRONTEND_RUNTIME_SA="${FRONTEND_RUNTIME_SA_NAME}@${GCP_PROJECT_ID}.iam.gserviceaccount.com"
API_RUNTIME_SA="${API_RUNTIME_SA_NAME}@${GCP_PROJECT_ID}.iam.gserviceaccount.com"
REALTIME_RUNTIME_SA="${REALTIME_RUNTIME_SA_NAME}@${GCP_PROJECT_ID}.iam.gserviceaccount.com"
WORKER_RUNTIME_SA="${WORKER_RUNTIME_SA_NAME}@${GCP_PROJECT_ID}.iam.gserviceaccount.com"
MIGRATOR_RUNTIME_SA="${MIGRATOR_RUNTIME_SA_NAME}@${GCP_PROJECT_ID}.iam.gserviceaccount.com"
SEED_RUNTIME_SA="${SEED_RUNTIME_SA_NAME}@${GCP_PROJECT_ID}.iam.gserviceaccount.com"
VOICE_HARNESS_RUNTIME_SA="${VOICE_HARNESS_RUNTIME_SA_NAME}@${GCP_PROJECT_ID}.iam.gserviceaccount.com"
TASKS_SERVICE_ACCOUNT="${TASKS_SERVICE_ACCOUNT_NAME}@${GCP_PROJECT_ID}.iam.gserviceaccount.com"
DEPLOYER_SERVICE_ACCOUNT="${DEPLOYER_SERVICE_ACCOUNT_NAME}@${GCP_PROJECT_ID}.iam.gserviceaccount.com"
ACME_RENEWER_SA="${ACME_RENEWER_SA_NAME}@${GCP_PROJECT_ID}.iam.gserviceaccount.com"
ACME_SCHEDULER_SA="${ACME_SCHEDULER_SA_NAME}@${GCP_PROJECT_ID}.iam.gserviceaccount.com"
GAR_HOST="${GCP_REGION}-docker.pkg.dev"
export FRONTEND_RUNTIME_SA API_RUNTIME_SA REALTIME_RUNTIME_SA WORKER_RUNTIME_SA
export MIGRATOR_RUNTIME_SA SEED_RUNTIME_SA TASKS_SERVICE_ACCOUNT DEPLOYER_SERVICE_ACCOUNT GAR_HOST
export VOICE_HARNESS_RUNTIME_SA
export ACME_RENEWER_SA ACME_SCHEDULER_SA

APPLY=false

log() {
  printf '[visavoice-infra] %s\n' "$*" >&2
}

die() {
  log "ERROR: $*"
  exit 1
}

print_command() {
  printf '[visavoice-infra] PLAN:' >&2
  printf ' %q' "$@" >&2
  printf '\n' >&2
}

run_mutation() {
  if [[ "$APPLY" == "true" ]]; then
    "$@"
  else
    print_command "$@"
  fi
}

run_mutation_with_input() {
  local input_value="$1"
  shift
  if [[ "$APPLY" == "true" ]]; then
    printf '%s' "$input_value" | "$@"
  else
    print_command "$@"
  fi
}

command_exists() {
  command -v "$1" >/dev/null 2>&1
}

require_command() {
  command_exists "$1" || die "Required command is not installed: $1"
}

require_base_commands() {
  require_command gcloud
  require_command python3
  require_command openssl
  require_command curl
}

resource_exists() {
  "$@" >/dev/null 2>&1
}

project_number() {
  gcloud projects describe "$GCP_PROJECT_ID" \
    --project="$GCP_PROJECT_ID" \
    --format='value(projectNumber)'
}

assert_expected_project() {
  [[ "$GCP_PROJECT_ID" == "visavoice-gcp-project" ]] || {
    [[ "${ALLOW_NON_PRODUCTION_PROJECT:-false}" == "true" ]] || \
      die "Refusing project '$GCP_PROJECT_ID'. Set ALLOW_NON_PRODUCTION_PROJECT=true for an intentional override."
  }
  resource_exists gcloud projects describe "$GCP_PROJECT_ID" --project="$GCP_PROJECT_ID" || \
    die "Project '$GCP_PROJECT_ID' is not visible to the active gcloud identity."
}

enabled_secret_version() {
  local secret_name="$1"
  local version
  version="$(gcloud secrets versions list "$secret_name" \
    --project="$GCP_PROJECT_ID" \
    --filter='state=ENABLED' \
    --format='value(name)' \
    --limit=1 2>/dev/null || true)"
  [[ -n "$version" ]]
}

ensure_secret_container() {
  local secret_name="$1"
  if resource_exists gcloud secrets describe "$secret_name" --project="$GCP_PROJECT_ID"; then
    log "Secret container exists: $secret_name"
    return
  fi
  run_mutation gcloud secrets create "$secret_name" \
    --project="$GCP_PROJECT_ID" \
    --replication-policy=automatic \
    --labels="app=visavoice,environment=${ENVIRONMENT}"
}

add_secret_version_if_missing() {
  local secret_name="$1"
  local secret_value="$2"
  if enabled_secret_version "$secret_name"; then
    log "Enabled secret version exists: $secret_name"
    return
  fi
  run_mutation_with_input "$secret_value" gcloud secrets versions add "$secret_name" \
    --project="$GCP_PROJECT_ID" \
    --data-file=-
}

ensure_project_iam_binding() {
  local member="$1"
  local role="$2"
  local existing
  existing="$(gcloud projects get-iam-policy "$GCP_PROJECT_ID" \
    --project="$GCP_PROJECT_ID" \
    --flatten='bindings[].members' \
    --filter="bindings.role:${role} AND bindings.members:${member}" \
    --format='value(bindings.role)' 2>/dev/null || true)"
  if [[ "$existing" == "$role" ]]; then
    return
  fi
  run_mutation gcloud projects add-iam-policy-binding "$GCP_PROJECT_ID" \
    --project="$GCP_PROJECT_ID" \
    --member="$member" \
    --role="$role" \
    --condition=None \
    --quiet
}

remove_project_iam_binding_if_present() {
  local member="$1"
  local role="$2"
  local existing
  existing="$(gcloud projects get-iam-policy "$GCP_PROJECT_ID" \
    --project="$GCP_PROJECT_ID" \
    --flatten='bindings[].members' \
    --filter="bindings.role:${role} AND bindings.members:${member}" \
    --format='value(bindings.role)' 2>/dev/null || true)"
  if [[ "$existing" != "$role" ]]; then
    return
  fi
  run_mutation gcloud projects remove-iam-policy-binding "$GCP_PROJECT_ID" \
    --project="$GCP_PROJECT_ID" \
    --member="$member" \
    --role="$role" \
    --condition=None \
    --quiet
}

ensure_service_account_role_binding() {
  local service_account="$1"
  local member="$2"
  local role="$3"
  run_mutation gcloud iam service-accounts add-iam-policy-binding "$service_account" \
    --project="$GCP_PROJECT_ID" \
    --member="$member" \
    --role="$role" \
    --condition=None \
    --quiet
}

ensure_service_account_user_binding() {
  ensure_service_account_role_binding "$1" "$2" roles/iam.serviceAccountUser
}

ensure_secret_accessor_binding() {
  local secret_name="$1"
  local service_account="$2"
  run_mutation gcloud secrets add-iam-policy-binding "$secret_name" \
    --project="$GCP_PROJECT_ID" \
    --member="serviceAccount:${service_account}" \
    --role=roles/secretmanager.secretAccessor \
    --condition=None \
    --quiet
}

remove_secret_accessor_binding_if_present() {
  local secret_name="$1"
  local service_account="$2"
  local member="serviceAccount:${service_account}"
  local existing
  existing="$(gcloud secrets get-iam-policy "$secret_name" \
    --project="$GCP_PROJECT_ID" \
    --flatten='bindings[].members' \
    --filter="bindings.role:roles/secretmanager.secretAccessor AND bindings.members:${member}" \
    --format='value(bindings.role)' 2>/dev/null || true)"
  if [[ "$existing" != "roles/secretmanager.secretAccessor" ]]; then
    return
  fi
  run_mutation gcloud secrets remove-iam-policy-binding "$secret_name" \
    --project="$GCP_PROJECT_ID" \
    --member="$member" \
    --role=roles/secretmanager.secretAccessor \
    --condition=None \
    --quiet
}

ensure_bucket_binding() {
  local bucket_name="$1"
  local service_account="$2"
  local role="$3"
  run_mutation gcloud storage buckets add-iam-policy-binding "gs://${bucket_name}" \
    --project="$GCP_PROJECT_ID" \
    --member="serviceAccount:${service_account}" \
    --role="$role" \
    --condition=None \
    --quiet
}

ensure_bucket_conditional_binding() {
  local bucket_name="$1"
  local service_account="$2"
  local role="$3"
  local title="$4"
  local expression="$5"
  local description="$6"
  run_mutation gcloud storage buckets add-iam-policy-binding "gs://${bucket_name}" \
    --project="$GCP_PROJECT_ID" \
    --member="serviceAccount:${service_account}" \
    --role="$role" \
    --condition="^:^title=${title}:expression=${expression}:description=${description}" \
    --quiet
}

remove_unconditional_bucket_binding_if_present() {
  local bucket_name="$1"
  local service_account="$2"
  local role="$3"
  local member="serviceAccount:${service_account}"
  local policy_file
  if ! resource_exists gcloud storage buckets describe "gs://${bucket_name}" \
    --project="$GCP_PROJECT_ID"; then
    return
  fi

  policy_file="$(mktemp)"
  gcloud storage buckets get-iam-policy "gs://${bucket_name}" \
    --project="$GCP_PROJECT_ID" \
    --format=json >"$policy_file"
  if python3 - "$policy_file" "$member" "$role" <<'PY'
import json
import sys

path, member, role = sys.argv[1:]
with open(path, encoding="utf-8") as source:
    policy = json.load(source)
found = any(
    binding.get("role") == role
    and member in binding.get("members", [])
    and not binding.get("condition")
    for binding in policy.get("bindings", [])
)
raise SystemExit(0 if found else 1)
PY
  then
    run_mutation gcloud storage buckets remove-iam-policy-binding "gs://${bucket_name}" \
      --project="$GCP_PROJECT_ID" \
      --member="$member" \
      --role="$role" \
      --condition=None \
      --quiet
  fi
  rm -f "$policy_file"
}

normalize_bool() {
  local value
  value="$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')"
  case "$value" in
    1|true|yes|on) printf 'true\n' ;;
    0|false|no|off) printf 'false\n' ;;
    *) die "Invalid boolean value: $1" ;;
  esac
}

write_output_file() {
  local path="$1"
  shift
  if [[ "$APPLY" != "true" ]]; then
    return
  fi
  mkdir -p "$(dirname "$path")"
  printf '%s\n' "$@" >"$path"
  chmod 600 "$path"
}
