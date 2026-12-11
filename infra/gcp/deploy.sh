#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/gcp/common.sh
source "$SCRIPT_DIR/common.sh" "$@"

IMAGE_TAG="${IMAGE_TAG:-}"
BACKEND_IMAGE="${BACKEND_IMAGE:-}"
FRONTEND_IMAGE="${FRONTEND_IMAGE:-}"
HARNESS_IMAGE="${HARNESS_IMAGE:-}"
ACME_RENEWER_IMAGE="${ACME_RENEWER_IMAGE:-}"
SKIP_SMOKE=false

usage() {
  cat <<'EOF'
Usage: infra/gcp/deploy.sh [--apply] [--tag TAG] [--backend-image URI]
                           [--frontend-image URI] [--harness-image URI]
                           [--acme-renewer-image URI]
                           [--skip-smoke] [--config PATH]

Updates the release job, runs migration, registry sync, and the idempotent
deployed seed, then deploys in the mandatory order worker -> api -> realtime ->
frontend. The default mode is a read-only plan. Images must already exist in
Artifact Registry.
EOF
}

while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --apply)
      APPLY=true
      shift
      ;;
    --tag|--image-tag)
      [[ "$#" -ge 2 ]] || die "$1 requires a value"
      IMAGE_TAG="$2"
      shift 2
      ;;
    --backend-image)
      [[ "$#" -ge 2 ]] || die '--backend-image requires a value'
      BACKEND_IMAGE="$2"
      shift 2
      ;;
    --frontend-image)
      [[ "$#" -ge 2 ]] || die '--frontend-image requires a value'
      FRONTEND_IMAGE="$2"
      shift 2
      ;;
    --harness-image)
      [[ "$#" -ge 2 ]] || die '--harness-image requires a value'
      HARNESS_IMAGE="$2"
      shift 2
      ;;
    --acme-renewer-image)
      [[ "$#" -ge 2 ]] || die '--acme-renewer-image requires a value'
      ACME_RENEWER_IMAGE="$2"
      shift 2
      ;;
    --skip-smoke)
      SKIP_SMOKE=true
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

if [[ -n "$IMAGE_TAG" ]]; then
  : "${BACKEND_IMAGE:=${GAR_HOST}/${GCP_PROJECT_ID}/${ARTIFACT_REPOSITORY}/visavoice-backend:${IMAGE_TAG}}"
  : "${FRONTEND_IMAGE:=${GAR_HOST}/${GCP_PROJECT_ID}/${ARTIFACT_REPOSITORY}/visavoice-frontend:${IMAGE_TAG}}"
  : "${HARNESS_IMAGE:=${GAR_HOST}/${GCP_PROJECT_ID}/${ARTIFACT_REPOSITORY}/${VOICE_HARNESS_IMAGE_NAME}:${IMAGE_TAG}}"
  : "${ACME_RENEWER_IMAGE:=${GAR_HOST}/${GCP_PROJECT_ID}/${ARTIFACT_REPOSITORY}/${ACME_RENEWER_IMAGE_NAME}:${IMAGE_TAG}}"
fi
[[ -n "$BACKEND_IMAGE" ]] || die 'Provide --tag or --backend-image.'
[[ -n "$FRONTEND_IMAGE" ]] || die 'Provide --tag or --frontend-image.'
[[ -n "$HARNESS_IMAGE" ]] || die 'Provide --tag or --harness-image.'
if [[ "$TLS_MODE" == "acme-ip" ]]; then
  [[ -n "$ACME_RENEWER_IMAGE" ]] || die 'Provide --tag or --acme-renewer-image for TLS_MODE=acme-ip.'
  [[ -n "$ACME_EMAIL" ]] || die 'ACME_EMAIL is required for TLS_MODE=acme-ip.'
  [[ -n "$ACME_HOSTNAME" ]] || die 'ACME_HOSTNAME is required for TLS_MODE=acme-ip.'
fi

require_base_commands
assert_expected_project

if [[ -z "$PUBLIC_BASE_URL" && -f "$GCP_INFRA_DIR/.generated/outputs.env" ]]; then
  PUBLIC_BASE_URL="$(sed -n 's/^PROD_BASE_URL=//p' "$GCP_INFRA_DIR/.generated/outputs.env" | tail -1)"
fi
lb_ip="$(gcloud compute addresses describe "$LB_IP_NAME" \
  --project="$GCP_PROJECT_ID" \
  --region="$GCP_REGION" \
  --format='value(address)' 2>/dev/null || true)"
if [[ -z "$PUBLIC_BASE_URL" && -n "$lb_ip" ]]; then
  if [[ "$TLS_MODE" == "acme-ip" ]]; then
    PUBLIC_BASE_URL="https://${ACME_HOSTNAME}"
  else
    PUBLIC_BASE_URL="http://${lb_ip}"
  fi
fi
[[ -n "$PUBLIC_BASE_URL" ]] || die 'Set PUBLIC_BASE_URL or bootstrap the load balancer first.'
if [[ "$TLS_MODE" == "acme-ip" ]]; then
  [[ "$lb_ip" == "$ACME_EXPECTED_LB_IP" ]] || \
    die "ACME fixed-address mode expected ${ACME_EXPECTED_LB_IP}, but the reserved address is ${lb_ip:-missing}."
  PUBLIC_BASE_URL="https://${ACME_HOSTNAME}"
fi

required_secrets=(
  database-url
  redis-url
  google-api-key
  azure-openai-endpoint
  azure-openai-api-key
  azure-openai-deployments
  admin-emails
  firebase-web-api-key
  visavoice-test-arjun-password
  visavoice-test-priya-password
  visavoice-test-rohit-password
  visavoice-test-fresh-password
  visavoice-test-superadmin-password
)
for required_secret in "${required_secrets[@]}"; do
  enabled_secret_version "$required_secret" || \
    die "Secret '$required_secret' has no enabled version. Provision required runtime secrets before deploying."
done

harness_fixture_contract="$(python3 - "$REPO_ROOT/assets/mock-profiles/manifest.json" \
  "$GCP_PROJECT_ID" <<'PY'
import json
import sys

manifest_path, expected_project = sys.argv[1:]
with open(manifest_path, encoding="utf-8") as source:
    accounts = json.load(source).get("authentication_fixtures", {}).get("accounts", [])

profiles = {
    account.get("profile_slug"): account
    for account in accounts
    if account.get("kind") == "profile"
}
values = []
for profile_slug in ("arjun-mehta", "priya-nair", "rohit-sharma"):
    account = profiles.get(profile_slug)
    if not account or not account.get("email"):
        raise SystemExit(f"Firebase fixture manifest is missing {profile_slug}")
    reference = account.get("password_secret_ref", "")
    prefix = f"projects/{expected_project}/secrets/"
    suffix = "/versions/latest"
    if not reference.startswith(prefix) or not reference.endswith(suffix):
        raise SystemExit(f"Firebase fixture secret reference is invalid for {profile_slug}")
    values.extend((account["email"], reference[len(prefix):-len(suffix)]))
print("\t".join(values))
PY
)"
IFS=$'\t' read -r HARNESS_ARJUN_EMAIL HARNESS_ARJUN_PASSWORD_SECRET \
  HARNESS_PRIYA_EMAIL HARNESS_PRIYA_PASSWORD_SECRET \
  HARNESS_ROHIT_EMAIL HARNESS_ROHIT_PASSWORD_SECRET <<<"$harness_fixture_contract"

secret_mappings_for() {
  local service_role="$1"
  local candidates=(
    'DATABASE_URL=database-url:latest'
    'REDIS_URL=redis-url:latest'
  )
  case "$service_role" in
    api)
      candidates+=(
        'GOOGLE_API_KEY=google-api-key:latest'
        'AZURE_OPENAI_ENDPOINT=azure-openai-endpoint:latest'
        'AZURE_OPENAI_API_KEY=azure-openai-api-key:latest'
        'AZURE_OPENAI_DEPLOYMENTS=azure-openai-deployments:latest'
        'ADMIN_EMAILS=admin-emails:latest'
      )
      ;;
    realtime)
      candidates+=(
        'GOOGLE_API_KEY=google-api-key:latest'
        'AZURE_OPENAI_ENDPOINT=azure-openai-endpoint:latest'
        'AZURE_OPENAI_API_KEY=azure-openai-api-key:latest'
        'AZURE_OPENAI_DEPLOYMENTS=azure-openai-deployments:latest'
      )
      ;;
    worker)
      candidates+=(
        'GOOGLE_API_KEY=google-api-key:latest'
        'AZURE_OPENAI_ENDPOINT=azure-openai-endpoint:latest'
        'AZURE_OPENAI_API_KEY=azure-openai-api-key:latest'
        'AZURE_OPENAI_DEPLOYMENTS=azure-openai-deployments:latest'
      )
      ;;
    migrator)
      candidates=('DATABASE_URL=database-url:latest')
      ;;
    seed)
      candidates=(
        'DATABASE_URL=database-url:latest'
        'GOOGLE_API_KEY=google-api-key:latest'
      )
      ;;
    harness)
      candidates+=(
        "VISAVOICE_TEST_PASSWORD=${HARNESS_ARJUN_PASSWORD_SECRET}:latest"
        "VISAVOICE_PRIYA_TEST_PASSWORD=${HARNESS_PRIYA_PASSWORD_SECRET}:latest"
        "VISAVOICE_ROHIT_TEST_PASSWORD=${HARNESS_ROHIT_PASSWORD_SECRET}:latest"
        'FIREBASE_WEB_API_KEY=firebase-web-api-key:latest'
      )
      ;;
    *)
      die "Unknown secret mapping role: $service_role"
      ;;
  esac

  local enabled=()
  local mapping secret_ref secret_name
  for mapping in "${candidates[@]}"; do
    secret_ref="${mapping#*=}"
    secret_name="${secret_ref%%:*}"
    if enabled_secret_version "$secret_name"; then
      enabled+=("$mapping")
    fi
  done
  local joined
  joined="$(IFS=,; printf '%s' "${enabled[*]}")"
  printf '%s' "$joined"
}

deploy_worker() {
  local worker_url="$1"
  local secrets worker_env
  secrets="$(secret_mappings_for worker)"
  worker_env="^|^APP_ENV=production|SERVICE_ROLE=worker|GCP_PROJECT_ID=${GCP_PROJECT_ID}|GCP_LOCATION=${GCP_REGION}|USER_DOCS_BUCKET=${USER_DOCS_BUCKET}|SESSION_AUDIO_BUCKET=${SESSION_AUDIO_BUCKET}|AMBIENCE_BUCKET=${AMBIENCE_BUCKET}|CLOUD_TASKS_LOCATION=${GCP_REGION}|CLOUD_TASKS_QUEUE=${TASKS_QUEUE_NAME}|CLOUD_TASKS_SERVICE_ACCOUNT_EMAIL=${TASKS_SERVICE_ACCOUNT}|WORKER_OIDC_AUDIENCE=${worker_url}|PUBLIC_URL=${PUBLIC_BASE_URL}"
  run_mutation gcloud run deploy "$WORKER_SERVICE_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --image="$BACKEND_IMAGE" \
    --service-account="$WORKER_RUNTIME_SA" \
    --port=8080 \
    --cpu=1 \
    --memory=1Gi \
    --concurrency=10 \
    --timeout=900 \
    --min-instances="$WORKER_MIN_INSTANCES" \
    --max-instances="$WORKER_MAX_INSTANCES" \
    --no-cpu-throttling \
    --ingress=internal \
    --no-allow-unauthenticated \
    --invoker-iam-check \
    --execution-environment=gen2 \
    --network="$NETWORK_NAME" \
    --subnet="$APP_SUBNET_NAME" \
    --vpc-egress=private-ranges-only \
    --set-env-vars="$worker_env" \
    --set-secrets="$secrets" \
    --quiet
  run_mutation gcloud run services add-iam-policy-binding "$WORKER_SERVICE_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --member="serviceAccount:${TASKS_SERVICE_ACCOUNT}" \
    --role=roles/run.invoker \
    --condition=None \
      --quiet
}

verify_worker_invoker_policy() {
  local service_file policy_file
  service_file="$(mktemp)"
  policy_file="$(mktemp)"
  gcloud run services describe "$WORKER_SERVICE_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --format=json >"$service_file"
  gcloud run services get-iam-policy "$WORKER_SERVICE_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --format=json >"$policy_file"
  python3 - "$service_file" "$policy_file" "$TASKS_SERVICE_ACCOUNT" <<'PY'
import json
import sys

service_path, policy_path, tasks_service_account = sys.argv[1:]
with open(service_path, encoding="utf-8") as source:
    service = json.load(source)
with open(policy_path, encoding="utf-8") as source:
    policy = json.load(source)

annotations = service.get("metadata", {}).get("annotations", {}) or {}
if annotations.get("run.googleapis.com/invoker-iam-disabled", "false") == "true":
    raise SystemExit("Worker Cloud Run invoker IAM enforcement is disabled")

expected = {f"serviceAccount:{tasks_service_account}"}
observed = set()
for binding in policy.get("bindings", []):
    if binding.get("role") == "roles/run.invoker":
        observed.update(binding.get("members", []))
if observed != expected:
    raise SystemExit(
        f"Worker invokers differ: expected {sorted(expected)}, observed {sorted(observed)}"
    )
PY
  rm -f "$service_file" "$policy_file"
}

deploy_api() {
  local worker_url="$1"
  local secrets api_env
  secrets="$(secret_mappings_for api)"
  api_env="^|^APP_ENV=production|SERVICE_ROLE=api|GCP_PROJECT_ID=${GCP_PROJECT_ID}|GCP_LOCATION=${GCP_REGION}|USER_DOCS_BUCKET=${USER_DOCS_BUCKET}|SESSION_AUDIO_BUCKET=${SESSION_AUDIO_BUCKET}|AMBIENCE_BUCKET=${AMBIENCE_BUCKET}|CLOUD_TASKS_LOCATION=${GCP_REGION}|CLOUD_TASKS_QUEUE=${TASKS_QUEUE_NAME}|CLOUD_TASKS_SERVICE_ACCOUNT_EMAIL=${TASKS_SERVICE_ACCOUNT}|WORKER_BASE_URL=${worker_url}|WORKER_OIDC_AUDIENCE=${worker_url}|PUBLIC_URL=${PUBLIC_BASE_URL}"
  if [[ "$TLS_MODE" == "acme-ip" ]]; then
    api_env+="|ACME_CHALLENGE_BUCKET=${ACME_BUCKET}|ACME_CHALLENGE_PREFIX=${ACME_CHALLENGE_PREFIX}"
  fi
  run_mutation gcloud run deploy "$API_SERVICE_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --image="$BACKEND_IMAGE" \
    --service-account="$API_RUNTIME_SA" \
    --port=8080 \
    --cpu=1 \
    --memory=1Gi \
    --concurrency=40 \
    --timeout=300 \
    --min-instances="$API_MIN_INSTANCES" \
    --max-instances="$API_MAX_INSTANCES" \
    --no-cpu-throttling \
    --ingress=internal-and-cloud-load-balancing \
    --no-invoker-iam-check \
    --execution-environment=gen2 \
    --network="$NETWORK_NAME" \
    --subnet="$APP_SUBNET_NAME" \
    --vpc-egress=private-ranges-only \
    --set-env-vars="$api_env" \
    --set-secrets="$secrets" \
    --quiet
}

deploy_realtime() {
  local worker_url="$1"
  local secrets realtime_env
  secrets="$(secret_mappings_for realtime)"
  realtime_env="^|^APP_ENV=production|SERVICE_ROLE=realtime|GCP_PROJECT_ID=${GCP_PROJECT_ID}|GCP_LOCATION=${GCP_REGION}|SESSION_AUDIO_BUCKET=${SESSION_AUDIO_BUCKET}|AMBIENCE_BUCKET=${AMBIENCE_BUCKET}|CLOUD_TASKS_LOCATION=${GCP_REGION}|CLOUD_TASKS_QUEUE=${TASKS_QUEUE_NAME}|CLOUD_TASKS_SERVICE_ACCOUNT_EMAIL=${TASKS_SERVICE_ACCOUNT}|WORKER_BASE_URL=${worker_url}|WORKER_OIDC_AUDIENCE=${worker_url}|PUBLIC_URL=${PUBLIC_BASE_URL}|TURN_TAKING_PRELOAD_MODELS=true"
  run_mutation gcloud run deploy "$REALTIME_SERVICE_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --image="$BACKEND_IMAGE" \
    --service-account="$REALTIME_RUNTIME_SA" \
    --port=8080 \
    --cpu=2 \
    --memory=2Gi \
    --concurrency=5 \
    --timeout=3600 \
    --min-instances="$REALTIME_MIN_INSTANCES" \
    --max-instances="$REALTIME_MAX_INSTANCES" \
    --no-cpu-throttling \
    --session-affinity \
    --ingress=internal-and-cloud-load-balancing \
    --no-invoker-iam-check \
    --execution-environment=gen2 \
    --network="$NETWORK_NAME" \
    --subnet="$APP_SUBNET_NAME" \
    --vpc-egress=private-ranges-only \
    --set-env-vars="$realtime_env" \
    --set-secrets="$secrets" \
    --quiet
}

deploy_frontend() {
  local frontend_env
  frontend_env="^|^NODE_ENV=production|API_INTERNAL_BASE_URL=${PUBLIC_BASE_URL}|NEXT_PUBLIC_API_URL=|NEXT_PUBLIC_WS_URL="
  run_mutation gcloud run deploy "$FRONTEND_SERVICE_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --image="$FRONTEND_IMAGE" \
    --service-account="$FRONTEND_RUNTIME_SA" \
    --port=8080 \
    --cpu=1 \
    --memory=512Mi \
    --concurrency=40 \
    --timeout=300 \
    --min-instances="$FRONTEND_MIN_INSTANCES" \
    --max-instances="$FRONTEND_MAX_INSTANCES" \
    --ingress=internal-and-cloud-load-balancing \
    --no-invoker-iam-check \
    --execution-environment=gen2 \
    --set-env-vars="$frontend_env" \
    --quiet
}

deploy_voice_harness_job() {
  local secrets harness_env
  secrets="$(secret_mappings_for harness)"
  harness_env="^|^APP_ENV=production|PUBLIC_BASE_URL=${PUBLIC_BASE_URL}|SESSION_AUDIO_BUCKET=${SESSION_AUDIO_BUCKET}|VISAVOICE_TEST_EMAIL=${HARNESS_ARJUN_EMAIL}|VISAVOICE_PRIYA_TEST_EMAIL=${HARNESS_PRIYA_EMAIL}|VISAVOICE_ROHIT_TEST_EMAIL=${HARNESS_ROHIT_EMAIL}"
  local job_args=(
    --project="$GCP_PROJECT_ID"
    --region="$GCP_REGION"
    --image="$HARNESS_IMAGE"
    --service-account="$VOICE_HARNESS_RUNTIME_SA"
    --tasks=1
    --parallelism=1
    --task-timeout=10800
    --max-retries=0
    --cpu=1
    --memory=1Gi
    --execution-environment=gen2
    --network="$NETWORK_NAME"
    --subnet="$APP_SUBNET_NAME"
    --vpc-egress=private-ranges-only
    --set-cloudsql-instances="${GCP_PROJECT_ID}:${GCP_REGION}:${SQL_INSTANCE_NAME}"
    --set-env-vars="$harness_env"
    --set-secrets="$secrets"
    --command=python
    '--args=-m,tools.deployed_voice_harness'
    --quiet
  )
  if resource_exists gcloud run jobs describe "$VOICE_HARNESS_JOB_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    run_mutation gcloud run jobs update "$VOICE_HARNESS_JOB_NAME" "${job_args[@]}"
  else
    run_mutation gcloud run jobs create "$VOICE_HARNESS_JOB_NAME" "${job_args[@]}"
  fi
}

deploy_acme_renewer() {
  local address="$1"
  local acme_env scheduler_uri
  acme_env="^|^ACME_EMAIL=${ACME_EMAIL}|ACME_STATE_GCS_URI=gs://${ACME_BUCKET}/${ACME_STATE_OBJECT}|ACME_CHALLENGE_GCS_URI=gs://${ACME_BUCKET}/${ACME_CHALLENGE_PREFIX}|ACME_HTTP_CHALLENGE_BASE_URL=http://${ACME_HOSTNAME}/.well-known/acme-challenge|ACME_DOMAIN=${ACME_HOSTNAME}|ACME_HOSTNAME=${ACME_HOSTNAME}|ACME_IP_ADDRESS=${address}|ACME_EXPECTED_LB_IP=${ACME_EXPECTED_LB_IP}|ACME_CERT_RESOURCE_PREFIX=${ACME_CERT_RESOURCE_PREFIX}|ACME_LEGACY_CERT_NAMES=${TLS_CERT_RESOURCE_NAME}|ACME_LEGACY_CERT_PREFIXES=visavoice-ip|ACME_VERIFY_URL=https://${ACME_HOSTNAME}/api/healthz|GCP_PROJECT_ID=${GCP_PROJECT_ID}|GCP_REGION=${GCP_REGION}|LB_HTTPS_PROXY_NAME=${LB_HTTPS_PROXY_NAME}"
  local job_args=(
    --project="$GCP_PROJECT_ID"
    --region="$GCP_REGION"
    --image="$ACME_RENEWER_IMAGE"
    --service-account="$ACME_RENEWER_SA"
    --task-timeout=1200
    --max-retries=1
    --cpu=1
    --memory=512Mi
    --execution-environment=gen2
    --set-env-vars="$acme_env"
    --quiet
  )
  if resource_exists gcloud run jobs describe "$ACME_RENEWER_JOB_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    run_mutation gcloud run jobs update "$ACME_RENEWER_JOB_NAME" "${job_args[@]}"
  else
    run_mutation gcloud run jobs create "$ACME_RENEWER_JOB_NAME" "${job_args[@]}"
  fi

  run_mutation gcloud run jobs add-iam-policy-binding "$ACME_RENEWER_JOB_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --member="serviceAccount:${ACME_SCHEDULER_SA}" \
    --role=roles/run.invoker \
    --quiet

  run_mutation gcloud run jobs execute "$ACME_RENEWER_JOB_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --wait

  scheduler_uri="https://run.googleapis.com/v2/projects/${GCP_PROJECT_ID}/locations/${GCP_REGION}/jobs/${ACME_RENEWER_JOB_NAME}:run"
  local scheduler_args=(
    --project="$GCP_PROJECT_ID"
    --location="$GCP_REGION"
    --schedule="$ACME_RENEWAL_SCHEDULE"
    --time-zone="$ACME_RENEWAL_TIME_ZONE"
    --uri="$scheduler_uri"
    --http-method=POST
    --oauth-service-account-email="$ACME_SCHEDULER_SA"
    --oauth-token-scope=https://www.googleapis.com/auth/cloud-platform
    --message-body='{}'
    --attempt-deadline=1800s
    --quiet
  )
  if resource_exists gcloud scheduler jobs describe "$ACME_SCHEDULER_JOB_NAME" \
    --project="$GCP_PROJECT_ID" --location="$GCP_REGION"; then
    run_mutation gcloud scheduler jobs update http \
      "$ACME_SCHEDULER_JOB_NAME" "${scheduler_args[@]}"
  else
    run_mutation gcloud scheduler jobs create http \
      "$ACME_SCHEDULER_JOB_NAME" "${scheduler_args[@]}"
  fi
}

execute_release_task() {
  local job_name="$1"
  local task="$2"
  local command=(
    gcloud run jobs execute "$job_name"
    --project="$GCP_PROJECT_ID"
    --region="$GCP_REGION"
    --args="$task"
    --wait
  )

  if [[ "$APPLY" != "true" ]]; then
    print_command "${command[@]}"
    return
  fi

  log "Running release task: $task"
  if ! "${command[@]}"; then
    die "Release task '$task' failed; service deployment was not started."
  fi
}

log "Release images: backend=$BACKEND_IMAGE frontend=$FRONTEND_IMAGE harness=$HARNESS_IMAGE"
if [[ "$TLS_MODE" == "acme-ip" ]]; then
  log "ACME renewer image: $ACME_RENEWER_IMAGE"
fi
if [[ "$APPLY" != "true" ]]; then
  log 'Read-only deployment plan. Re-run with --apply to deploy.'
fi

migrator_secrets="$(secret_mappings_for migrator)"
migrator_job_args=(
  --project="$GCP_PROJECT_ID"
  --region="$GCP_REGION"
  --image="$BACKEND_IMAGE"
  --service-account="$MIGRATOR_RUNTIME_SA"
  --network="$NETWORK_NAME"
  --subnet="$APP_SUBNET_NAME"
  --vpc-egress=private-ranges-only
  --task-timeout=600
  --max-retries=0
  --cpu=1
  --memory=512Mi
  '--set-env-vars=APP_ENV=production'
  --set-secrets="$migrator_secrets"
  --command=/usr/local/bin/visavoice-release-task
  --args=migrate
  --quiet
)
if resource_exists gcloud run jobs describe "$MIGRATION_JOB_NAME" \
  --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
  run_mutation gcloud run jobs update "$MIGRATION_JOB_NAME" "${migrator_job_args[@]}"
else
  run_mutation gcloud run jobs create "$MIGRATION_JOB_NAME" "${migrator_job_args[@]}"
fi

seed_secrets="$(secret_mappings_for seed)"
seed_env="^|^APP_ENV=production|SEED_ENV=deployed|SEED_REQUIRE_EXTRACTION=true|GCP_PROJECT_ID=${GCP_PROJECT_ID}|GCP_LOCATION=${GCP_REGION}|FIREBASE_PROJECT_ID=${GCP_PROJECT_ID}|USER_DOCS_BUCKET=${USER_DOCS_BUCKET}"
seed_job_args=(
  --project="$GCP_PROJECT_ID"
  --region="$GCP_REGION"
  --image="$BACKEND_IMAGE"
  --service-account="$SEED_RUNTIME_SA"
  --network="$NETWORK_NAME"
  --subnet="$APP_SUBNET_NAME"
  --vpc-egress=private-ranges-only
  --task-timeout=3600
  --max-retries=0
  --cpu=1
  --memory=1Gi
  --execution-environment=gen2
  --set-env-vars="$seed_env"
  --set-secrets="$seed_secrets"
  --command=/usr/local/bin/visavoice-release-task
  --args=seed
  --quiet
)
if resource_exists gcloud run jobs describe "$SEED_JOB_NAME" \
  --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
  run_mutation gcloud run jobs update "$SEED_JOB_NAME" "${seed_job_args[@]}"
else
  run_mutation gcloud run jobs create "$SEED_JOB_NAME" "${seed_job_args[@]}"
fi

execute_release_task "$MIGRATION_JOB_NAME" migrate
execute_release_task "$MIGRATION_JOB_NAME" registry-sync
execute_release_task "$SEED_JOB_NAME" seed

worker_url="$(gcloud run services describe "$WORKER_SERVICE_NAME" \
  --project="$GCP_PROJECT_ID" \
  --region="$GCP_REGION" \
  --format='value(status.url)' 2>/dev/null || true)"
if [[ -z "$worker_url" ]]; then
  if [[ "$APPLY" == "true" ]]; then
    die 'The bootstrap worker service does not have a stable Cloud Run URL.'
  fi
  worker_url="https://${WORKER_SERVICE_NAME}-planned.run.app"
fi
deploy_worker "$worker_url"
if [[ "$APPLY" == "true" ]]; then
  verify_worker_invoker_policy
fi
deploy_api "$worker_url"
deploy_realtime "$worker_url"
deploy_frontend
deploy_voice_harness_job
if [[ "$TLS_MODE" == "acme-ip" ]]; then
  deploy_acme_renewer "$lb_ip"
fi

if [[ "$APPLY" == "true" ]]; then
  mkdir -p "$GCP_INFRA_DIR/.generated"
  readback_dir="$(mktemp -d)"
  for service_name in "$WORKER_SERVICE_NAME" "$API_SERVICE_NAME" "$REALTIME_SERVICE_NAME" "$FRONTEND_SERVICE_NAME"; do
    gcloud run services describe "$service_name" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --format=json >"${readback_dir}/${service_name}.json"
  done
  gcloud run jobs describe "$VOICE_HARNESS_JOB_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --format=json >"$GCP_INFRA_DIR/.generated/harness-job-readback.json"
  gcloud run jobs describe "$SEED_JOB_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --format=json >"$GCP_INFRA_DIR/.generated/seed-job-readback.json"
  python3 - "$readback_dir" "$GCP_INFRA_DIR/.generated/deploy-readback.json" <<'PY'
import json
import pathlib
import sys

source = pathlib.Path(sys.argv[1])
destination = pathlib.Path(sys.argv[2])
payload = [json.loads(path.read_text()) for path in sorted(source.glob("*.json"))]
destination.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
PY
  rm -rf "$readback_dir"
fi

if [[ "$APPLY" == "true" && "$SKIP_SMOKE" != "true" ]]; then
  smoke_args=(--base-url "$PUBLIC_BASE_URL")
  if [[ "$TLS_MODE" == "self-signed" ]]; then
    smoke_args+=(--insecure)
  fi
  "$SCRIPT_DIR/smoke-test.sh" "${smoke_args[@]}"
fi

log 'Deployment completed in order: migration, registry sync, seed, worker, api, realtime, frontend, voice harness job, certificate renewal.'
