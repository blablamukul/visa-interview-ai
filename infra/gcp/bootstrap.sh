#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/gcp/common.sh
source "$SCRIPT_DIR/common.sh" "$@"

SKIP_LOAD_BALANCER=false
SKIP_BOOTSTRAP_SERVICES=false

usage() {
  cat <<'EOF'
Usage: infra/gcp/bootstrap.sh [--apply] [--config PATH] [--skip-load-balancer] [--skip-bootstrap-services]

Without --apply the script is read-only and prints planned mutations. With
--apply it creates or reconciles the M0 production foundation in the existing
visavoice-gcp-project project.
EOF
}

while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --apply)
      APPLY=true
      shift
      ;;
    --config)
      [[ "$#" -ge 2 ]] || die '--config requires a path'
      shift 2
      ;;
    --skip-load-balancer)
      SKIP_LOAD_BALANCER=true
      shift
      ;;
    --skip-bootstrap-services)
      SKIP_BOOTSTRAP_SERVICES=true
      shift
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

ensure_apis() {
  local apis=(
    apikeys.googleapis.com
    aiplatform.googleapis.com
    artifactregistry.googleapis.com
    cloudbuild.googleapis.com
    cloudresourcemanager.googleapis.com
    cloudscheduler.googleapis.com
    cloudtasks.googleapis.com
    compute.googleapis.com
    firebase.googleapis.com
    generativelanguage.googleapis.com
    iam.googleapis.com
    iamcredentials.googleapis.com
    identitytoolkit.googleapis.com
    logging.googleapis.com
    monitoring.googleapis.com
    redis.googleapis.com
    run.googleapis.com
    secretmanager.googleapis.com
    serviceusage.googleapis.com
    servicenetworking.googleapis.com
    sqladmin.googleapis.com
    sts.googleapis.com
    storage.googleapis.com
    texttospeech.googleapis.com
  )
  log 'Enabling required Google Cloud APIs.'
  local batch_size=20
  local offset=0
  while (( offset < ${#apis[@]} )); do
    run_mutation gcloud services enable \
      "${apis[@]:offset:batch_size}" \
      --project="$GCP_PROJECT_ID"
    ((offset += batch_size))
  done
}

ensure_gemini_api_key() {
  local display_name='VisaVoice Gemini runtime'
  local key_name
  key_name="$(gcloud services api-keys list \
    --project="$GCP_PROJECT_ID" \
    --filter="displayName='${display_name}'" \
    --format='value(name)' \
    --limit=1 2>/dev/null || true)"

  if [[ -z "$key_name" ]]; then
    if [[ "$APPLY" != "true" ]]; then
      log "Would create a Generative Language API-restricted key: $display_name"
      return
    fi
    gcloud services api-keys create \
      --project="$GCP_PROJECT_ID" \
      --display-name="$display_name" \
      --api-target=service=generativelanguage.googleapis.com \
      --format=none \
      --quiet >/dev/null 2>&1
    key_name="$(gcloud services api-keys list \
      --project="$GCP_PROJECT_ID" \
      --filter="displayName='${display_name}'" \
      --format='value(name)' \
      --limit=1)"
  fi
  [[ -n "$key_name" ]] || die 'Gemini runtime API key was not created.'

  if [[ "$APPLY" == "true" ]]; then
    gcloud services api-keys update "$key_name" \
      --project="$GCP_PROJECT_ID" \
      --api-target=service=generativelanguage.googleapis.com \
      --format=none \
      --quiet >/dev/null 2>&1
  else
    log "Would restrict API key $key_name to generativelanguage.googleapis.com."
  fi

  if ! enabled_secret_version google-api-key; then
    local key_string
    if [[ "$APPLY" != "true" ]]; then
      log 'Would store the Gemini runtime key in Secret Manager.'
      return
    fi
    key_string="$(gcloud services api-keys get-key-string "$key_name" \
      --project="$GCP_PROJECT_ID" \
      --format='value(keyString)')"
    [[ -n "$key_string" ]] || die 'Gemini runtime API key string was empty.'
    add_secret_version_if_missing google-api-key "$key_string"
    unset key_string
  fi
}

ensure_networking() {
  if resource_exists gcloud compute networks describe "$NETWORK_NAME" --project="$GCP_PROJECT_ID"; then
    local subnet_mode
    subnet_mode="$(gcloud compute networks describe "$NETWORK_NAME" \
      --project="$GCP_PROJECT_ID" \
      --format='value(x_gcloud_subnet_mode)')"
    [[ "$subnet_mode" == "CUSTOM" ]] || die "Network '$NETWORK_NAME' exists but is not custom mode."
  else
    run_mutation gcloud compute networks create "$NETWORK_NAME" \
      --project="$GCP_PROJECT_ID" \
      --subnet-mode=custom \
      --bgp-routing-mode=regional
  fi

  if resource_exists gcloud compute networks subnets describe "$APP_SUBNET_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    local existing_app_cidr
    existing_app_cidr="$(gcloud compute networks subnets describe "$APP_SUBNET_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --format='value(ipCidrRange)')"
    [[ "$existing_app_cidr" == "$APP_SUBNET_CIDR" ]] || \
      die "Subnet '$APP_SUBNET_NAME' uses $existing_app_cidr, expected $APP_SUBNET_CIDR."
  else
    run_mutation gcloud compute networks subnets create "$APP_SUBNET_NAME" \
      --project="$GCP_PROJECT_ID" \
      --network="$NETWORK_NAME" \
      --region="$GCP_REGION" \
      --range="$APP_SUBNET_CIDR" \
      --enable-private-ip-google-access
  fi

  if resource_exists gcloud compute networks subnets describe "$PROXY_SUBNET_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    local existing_proxy_cidr existing_proxy_purpose
    existing_proxy_cidr="$(gcloud compute networks subnets describe "$PROXY_SUBNET_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --format='value(ipCidrRange)')"
    existing_proxy_purpose="$(gcloud compute networks subnets describe "$PROXY_SUBNET_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --format='value(purpose)')"
    [[ "$existing_proxy_cidr" == "$PROXY_SUBNET_CIDR" ]] || \
      die "Proxy subnet '$PROXY_SUBNET_NAME' uses $existing_proxy_cidr, expected $PROXY_SUBNET_CIDR."
    [[ "$existing_proxy_purpose" == "REGIONAL_MANAGED_PROXY" ]] || \
      die "Subnet '$PROXY_SUBNET_NAME' is not a REGIONAL_MANAGED_PROXY subnet."
  else
    run_mutation gcloud compute networks subnets create "$PROXY_SUBNET_NAME" \
      --project="$GCP_PROJECT_ID" \
      --network="$NETWORK_NAME" \
      --region="$GCP_REGION" \
      --range="$PROXY_SUBNET_CIDR" \
      --purpose=REGIONAL_MANAGED_PROXY \
      --role=ACTIVE
  fi

  if ! resource_exists gcloud compute addresses describe "$PRIVATE_SERVICES_RANGE_NAME" \
    --project="$GCP_PROJECT_ID" --global; then
    run_mutation gcloud compute addresses create "$PRIVATE_SERVICES_RANGE_NAME" \
      --project="$GCP_PROJECT_ID" \
      --global \
      --purpose=VPC_PEERING \
      --prefix-length="$PRIVATE_SERVICES_PREFIX_LENGTH" \
      --network="$NETWORK_NAME"
  fi

  local peering
  peering="$(gcloud services vpc-peerings list \
    --project="$GCP_PROJECT_ID" \
    --network="$NETWORK_NAME" \
    --service=servicenetworking.googleapis.com \
    --format='value(peering)' 2>/dev/null || true)"
  if [[ -z "$peering" ]]; then
    run_mutation gcloud services vpc-peerings connect \
      --project="$GCP_PROJECT_ID" \
      --network="$NETWORK_NAME" \
      --service=servicenetworking.googleapis.com \
      --ranges="$PRIVATE_SERVICES_RANGE_NAME"
  else
    run_mutation gcloud services vpc-peerings update \
      --project="$GCP_PROJECT_ID" \
      --network="$NETWORK_NAME" \
      --service=servicenetworking.googleapis.com \
      --ranges="$PRIVATE_SERVICES_RANGE_NAME" \
      --force
  fi
}

ensure_artifact_registry() {
  if resource_exists gcloud artifacts repositories describe "$ARTIFACT_REPOSITORY" \
    --project="$GCP_PROJECT_ID" --location="$GCP_REGION"; then
    return
  fi
  run_mutation gcloud artifacts repositories create "$ARTIFACT_REPOSITORY" \
    --project="$GCP_PROJECT_ID" \
    --location="$GCP_REGION" \
    --repository-format=docker \
    --description='VisaVoice production container images' \
    --immutable-tags
}

ensure_service_accounts() {
  local definitions=(
    "$FRONTEND_RUNTIME_SA_NAME|VisaVoice frontend runtime"
    "$API_RUNTIME_SA_NAME|VisaVoice API runtime"
    "$REALTIME_RUNTIME_SA_NAME|VisaVoice realtime runtime"
    "$WORKER_RUNTIME_SA_NAME|VisaVoice worker runtime"
    "$MIGRATOR_RUNTIME_SA_NAME|VisaVoice migration runtime"
    "$SEED_RUNTIME_SA_NAME|VisaVoice Firebase and specimen seed runtime"
    "$VOICE_HARNESS_RUNTIME_SA_NAME|VisaVoice deployed voice harness"
    "$TASKS_SERVICE_ACCOUNT_NAME|VisaVoice Cloud Tasks caller"
    "$DEPLOYER_SERVICE_ACCOUNT_NAME|VisaVoice GitHub deployer"
    "$ACME_RENEWER_SA_NAME|VisaVoice ACME certificate renewer"
    "$ACME_SCHEDULER_SA_NAME|VisaVoice ACME renewal scheduler"
  )
  local definition account_name display_name
  for definition in "${definitions[@]}"; do
    IFS='|' read -r account_name display_name <<<"$definition"
    if resource_exists gcloud iam service-accounts describe \
      "${account_name}@${GCP_PROJECT_ID}.iam.gserviceaccount.com" \
      --project="$GCP_PROJECT_ID"; then
      continue
    fi
    run_mutation gcloud iam service-accounts create "$account_name" \
      --project="$GCP_PROJECT_ID" \
      --display-name="$display_name"
  done
}

ensure_acme_custom_role() {
  local permissions
  permissions="compute.regionSslCertificates.create,compute.regionSslCertificates.delete,compute.regionSslCertificates.get,compute.regionSslCertificates.list,compute.regionTargetHttpsProxies.get,compute.regionTargetHttpsProxies.setSslCertificates,compute.regionTargetHttpsProxies.update,compute.regionUrlMaps.use"
  local role_args=(
    --project="$GCP_PROJECT_ID"
    --title='VisaVoice ACME certificate renewer'
    --description='Create and rotate regional SSL certificates on the VisaVoice HTTPS proxy'
    --permissions="$permissions"
    --stage=GA
  )
  if resource_exists gcloud iam roles describe "$ACME_RENEWER_ROLE_ID" \
    --project="$GCP_PROJECT_ID"; then
    run_mutation gcloud iam roles update "$ACME_RENEWER_ROLE_ID" "${role_args[@]}"
  else
    run_mutation gcloud iam roles create "$ACME_RENEWER_ROLE_ID" "${role_args[@]}"
  fi
}

ensure_deployment_verifier_custom_role() {
  local permissions
  permissions="iam.roles.get,iam.serviceAccounts.getIamPolicy,resourcemanager.projects.getIamPolicy,storage.buckets.getIamPolicy"
  local role_args=(
    --project="$GCP_PROJECT_ID"
    --title='VisaVoice deployment verifier'
    --description='Read only the custom-role and bucket-policy metadata required by deployment verification'
    --permissions="$permissions"
    --stage=GA
  )
  if resource_exists gcloud iam roles describe "$DEPLOYMENT_VERIFIER_ROLE_ID" \
    --project="$GCP_PROJECT_ID"; then
    run_mutation gcloud iam roles update "$DEPLOYMENT_VERIFIER_ROLE_ID" "${role_args[@]}"
  else
    run_mutation gcloud iam roles create "$DEPLOYMENT_VERIFIER_ROLE_ID" "${role_args[@]}"
  fi
}

ensure_runtime_iam() {
  local runtime_accounts=(
    "$FRONTEND_RUNTIME_SA"
    "$API_RUNTIME_SA"
    "$REALTIME_RUNTIME_SA"
    "$WORKER_RUNTIME_SA"
    "$MIGRATOR_RUNTIME_SA"
    "$SEED_RUNTIME_SA"
    "$VOICE_HARNESS_RUNTIME_SA"
  )
  local account number tasks_service_agent
  number="$(project_number)"
  tasks_service_agent="service-${number}@gcp-sa-cloudtasks.iam.gserviceaccount.com"
  for account in "${runtime_accounts[@]}"; do
    ensure_project_iam_binding "serviceAccount:${account}" roles/logging.logWriter
    ensure_project_iam_binding "serviceAccount:${account}" roles/monitoring.metricWriter
    ensure_project_iam_binding "serviceAccount:${account}" roles/cloudtrace.agent
  done

  for account in "$API_RUNTIME_SA" "$REALTIME_RUNTIME_SA" "$WORKER_RUNTIME_SA" \
    "$MIGRATOR_RUNTIME_SA" "$SEED_RUNTIME_SA"; do
    ensure_project_iam_binding "serviceAccount:${account}" roles/cloudsql.client
  done
  ensure_project_iam_binding "serviceAccount:${VOICE_HARNESS_RUNTIME_SA}" roles/cloudsql.client
  for account in "$API_RUNTIME_SA" "$REALTIME_RUNTIME_SA" "$WORKER_RUNTIME_SA"; do
    ensure_project_iam_binding "serviceAccount:${account}" roles/aiplatform.user
  done
  for account in "$API_RUNTIME_SA" "$REALTIME_RUNTIME_SA"; do
    ensure_project_iam_binding "serviceAccount:${account}" roles/cloudtasks.enqueuer
  done
  ensure_service_account_user_binding \
    "$TASKS_SERVICE_ACCOUNT" "serviceAccount:${API_RUNTIME_SA}"
  ensure_service_account_user_binding \
    "$TASKS_SERVICE_ACCOUNT" "serviceAccount:${REALTIME_RUNTIME_SA}"
  ensure_service_account_role_binding \
    "$TASKS_SERVICE_ACCOUNT" \
    "serviceAccount:${tasks_service_agent}" \
    roles/iam.serviceAccountTokenCreator
  ensure_service_account_role_binding \
    "$API_RUNTIME_SA" \
    "serviceAccount:${API_RUNTIME_SA}" \
    roles/iam.serviceAccountTokenCreator
  ensure_project_iam_binding "serviceAccount:${ACME_RENEWER_SA}" roles/logging.logWriter
  ensure_project_iam_binding "serviceAccount:${ACME_RENEWER_SA}" roles/monitoring.metricWriter
  ensure_project_iam_binding \
    "serviceAccount:${ACME_RENEWER_SA}" \
    "projects/${GCP_PROJECT_ID}/roles/${ACME_RENEWER_ROLE_ID}"

  ensure_project_iam_binding "serviceAccount:${DEPLOYER_SERVICE_ACCOUNT}" roles/artifactregistry.writer
  ensure_project_iam_binding "serviceAccount:${DEPLOYER_SERVICE_ACCOUNT}" roles/cloudscheduler.admin
  ensure_project_iam_binding "serviceAccount:${DEPLOYER_SERVICE_ACCOUNT}" roles/run.admin
  ensure_project_iam_binding \
    "serviceAccount:${DEPLOYER_SERVICE_ACCOUNT}" \
    "projects/${GCP_PROJECT_ID}/roles/${DEPLOYMENT_VERIFIER_ROLE_ID}"
  remove_project_iam_binding_if_present \
    "serviceAccount:${DEPLOYER_SERVICE_ACCOUNT}" roles/iam.roleViewer
  ensure_project_iam_binding "serviceAccount:${DEPLOYER_SERVICE_ACCOUNT}" roles/secretmanager.viewer
  ensure_project_iam_binding "serviceAccount:${DEPLOYER_SERVICE_ACCOUNT}" roles/serviceusage.serviceUsageConsumer
  ensure_project_iam_binding "serviceAccount:${DEPLOYER_SERVICE_ACCOUNT}" roles/serviceusage.serviceUsageViewer
  ensure_project_iam_binding "serviceAccount:${DEPLOYER_SERVICE_ACCOUNT}" roles/compute.viewer
  ensure_project_iam_binding "serviceAccount:${DEPLOYER_SERVICE_ACCOUNT}" roles/cloudsql.viewer
  ensure_project_iam_binding "serviceAccount:${DEPLOYER_SERVICE_ACCOUNT}" roles/redis.viewer
  ensure_project_iam_binding "serviceAccount:${DEPLOYER_SERVICE_ACCOUNT}" roles/cloudtasks.viewer
  remove_project_iam_binding_if_present \
    "serviceAccount:${DEPLOYER_SERVICE_ACCOUNT}" roles/storage.viewer

  for account in "${runtime_accounts[@]}" "$TASKS_SERVICE_ACCOUNT"; do
    ensure_service_account_user_binding "$account" "serviceAccount:${DEPLOYER_SERVICE_ACCOUNT}"
  done
  for account in "$ACME_RENEWER_SA" "$ACME_SCHEDULER_SA"; do
    ensure_service_account_user_binding "$account" "serviceAccount:${DEPLOYER_SERVICE_ACCOUNT}"
  done
}

ensure_buckets() {
  local buckets=("$USER_DOCS_BUCKET" "$SESSION_AUDIO_BUCKET" "$AMBIENCE_BUCKET" "$ACME_BUCKET")
  local bucket
  for bucket in "${buckets[@]}"; do
    if ! resource_exists gcloud storage buckets describe "gs://${bucket}" --project="$GCP_PROJECT_ID"; then
      run_mutation gcloud storage buckets create "gs://${bucket}" \
        --project="$GCP_PROJECT_ID" \
        --location="$GCP_REGION" \
        --default-storage-class=STANDARD \
        --uniform-bucket-level-access \
        --public-access-prevention \
        --soft-delete-duration=0s
    else
      run_mutation gcloud storage buckets update "gs://${bucket}" \
        --project="$GCP_PROJECT_ID" \
        --uniform-bucket-level-access \
        --public-access-prevention \
        --soft-delete-duration=0s
    fi
    run_mutation gcloud storage buckets update "gs://${bucket}" \
      --project="$GCP_PROJECT_ID" \
      --update-labels="app=visavoice,environment=${ENVIRONMENT}"
  done

  ensure_bucket_binding "$USER_DOCS_BUCKET" "$API_RUNTIME_SA" roles/storage.objectAdmin
  if [[ "$WORKER_RUNTIME_SA" == "$API_RUNTIME_SA" ]]; then
    ensure_bucket_binding "$USER_DOCS_BUCKET" "$WORKER_RUNTIME_SA" roles/storage.objectAdmin
  else
    remove_unconditional_bucket_binding_if_present \
      "$USER_DOCS_BUCKET" "$WORKER_RUNTIME_SA" roles/storage.objectAdmin
    ensure_bucket_binding "$USER_DOCS_BUCKET" "$WORKER_RUNTIME_SA" roles/storage.objectViewer
  fi
  ensure_bucket_binding "$SESSION_AUDIO_BUCKET" "$REALTIME_RUNTIME_SA" roles/storage.objectAdmin
  ensure_bucket_binding "$SESSION_AUDIO_BUCKET" "$WORKER_RUNTIME_SA" roles/storage.objectAdmin
  ensure_bucket_binding "$SESSION_AUDIO_BUCKET" "$API_RUNTIME_SA" roles/storage.objectViewer
  ensure_bucket_binding "$SESSION_AUDIO_BUCKET" "$VOICE_HARNESS_RUNTIME_SA" roles/storage.objectViewer
  ensure_bucket_binding "$AMBIENCE_BUCKET" "$REALTIME_RUNTIME_SA" roles/storage.objectViewer
  ensure_bucket_binding "$AMBIENCE_BUCKET" "$WORKER_RUNTIME_SA" roles/storage.objectAdmin
  ensure_bucket_binding "$ACME_BUCKET" "$ACME_RENEWER_SA" roles/storage.objectAdmin
  remove_unconditional_bucket_binding_if_present \
    "$ACME_BUCKET" "$API_RUNTIME_SA" roles/storage.objectViewer
  ensure_bucket_conditional_binding \
    "$ACME_BUCKET" \
    "$API_RUNTIME_SA" \
    roles/storage.objectViewer \
    visavoice-acme-http01 \
    "resource.name.startsWith(\"projects/_/buckets/${ACME_BUCKET}/objects/${ACME_CHALLENGE_PREFIX}/\")" \
    'Read only HTTP-01 challenge objects'
  for bucket in "${buckets[@]}"; do
    ensure_bucket_binding "$bucket" "$DEPLOYER_SERVICE_ACCOUNT" roles/storage.bucketViewer
  done
}

ensure_secrets() {
  local secrets=(
    database-url
    database-password
    redis-url
    google-api-key
    azure-openai-endpoint
    azure-openai-api-key
    azure-openai-deployments
    admin-emails
  )
  local secret_name
  for secret_name in "${secrets[@]}"; do
    ensure_secret_container "$secret_name"
  done

  for secret_name in database-url redis-url google-api-key azure-openai-endpoint \
    azure-openai-api-key azure-openai-deployments admin-emails; do
    ensure_secret_accessor_binding "$secret_name" "$API_RUNTIME_SA"
  done
  for secret_name in database-url redis-url google-api-key azure-openai-endpoint \
    azure-openai-api-key azure-openai-deployments; do
    ensure_secret_accessor_binding "$secret_name" "$REALTIME_RUNTIME_SA"
  done
  for secret_name in database-url redis-url google-api-key azure-openai-endpoint \
    azure-openai-api-key azure-openai-deployments; do
    ensure_secret_accessor_binding "$secret_name" "$WORKER_RUNTIME_SA"
  done
  ensure_secret_accessor_binding database-url "$MIGRATOR_RUNTIME_SA"
  ensure_secret_accessor_binding database-url "$VOICE_HARNESS_RUNTIME_SA"
  ensure_secret_accessor_binding redis-url "$VOICE_HARNESS_RUNTIME_SA"
}

ensure_cloud_sql() {
  if ! resource_exists gcloud sql instances describe "$SQL_INSTANCE_NAME" --project="$GCP_PROJECT_ID"; then
    run_mutation gcloud sql instances create "$SQL_INSTANCE_NAME" \
      --project="$GCP_PROJECT_ID" \
      --database-version="$SQL_DATABASE_VERSION" \
      --edition="$SQL_EDITION" \
      --tier="$SQL_TIER" \
      --region="$GCP_REGION" \
      --availability-type="$SQL_AVAILABILITY_TYPE" \
      --network="projects/${GCP_PROJECT_ID}/global/networks/${NETWORK_NAME}" \
      --no-assign-ip \
      --storage-type=SSD \
      --storage-size=20 \
      --storage-auto-increase \
      --backup-start-time=18:30 \
      --enable-point-in-time-recovery \
      --maintenance-window-day=SUN \
      --maintenance-window-hour=19 \
      --deletion-protection
  fi

  if [[ "$APPLY" != "true" ]] && ! resource_exists gcloud sql instances describe "$SQL_INSTANCE_NAME" --project="$GCP_PROJECT_ID"; then
    log 'Cloud SQL follow-up database, user, and DATABASE_URL secret will be created after the planned instance exists.'
    return
  fi

  if ! resource_exists gcloud sql databases describe "$SQL_DATABASE_NAME" \
    --project="$GCP_PROJECT_ID" --instance="$SQL_INSTANCE_NAME"; then
    run_mutation gcloud sql databases create "$SQL_DATABASE_NAME" \
      --project="$GCP_PROJECT_ID" \
      --instance="$SQL_INSTANCE_NAME" \
      --charset=UTF8
  fi

  local user_exists=false
  if gcloud sql users list \
    --project="$GCP_PROJECT_ID" \
    --instance="$SQL_INSTANCE_NAME" \
    --filter="name=${SQL_USER_NAME}" \
    --format='value(name)' | grep -Fxq "$SQL_USER_NAME"; then
    user_exists=true
  fi

  local db_password="${DB_PASSWORD:-}"
  if [[ "$user_exists" == "true" ]] && enabled_secret_version database-url && \
    ! enabled_secret_version database-password && [[ -z "$db_password" ]] && \
    [[ "${ROTATE_DB_PASSWORD:-false}" != "true" ]]; then
    log 'Existing SQL user and DATABASE_URL are intact; database-password remains an unversioned recovery container.'
    return
  fi
  if enabled_secret_version database-password; then
    if [[ -z "$db_password" ]] && { [[ "$user_exists" == "false" ]] || ! enabled_secret_version database-url; }; then
      db_password="$(gcloud secrets versions access latest \
        --project="$GCP_PROJECT_ID" \
        --secret=database-password)"
    fi
  elif [[ -z "$db_password" ]]; then
    if [[ "$user_exists" == "true" ]]; then
      die 'The SQL user exists but database-password has no enabled version. Set DB_PASSWORD to reconcile it safely.'
    fi
    db_password="$(openssl rand -hex 24)"
  fi

  if [[ "$user_exists" == "false" ]]; then
    run_mutation gcloud sql users create "$SQL_USER_NAME" \
      --project="$GCP_PROJECT_ID" \
      --instance="$SQL_INSTANCE_NAME" \
      --password="$db_password"
  elif [[ "${ROTATE_DB_PASSWORD:-false}" == "true" ]]; then
    [[ -n "$db_password" ]] || die 'ROTATE_DB_PASSWORD=true requires DB_PASSWORD.'
    run_mutation gcloud sql users set-password "$SQL_USER_NAME" \
      --project="$GCP_PROJECT_ID" \
      --instance="$SQL_INSTANCE_NAME" \
      --password="$db_password"
  fi

  if [[ -n "$db_password" ]]; then
    add_secret_version_if_missing database-password "$db_password"
  fi

  if ! enabled_secret_version database-url; then
    [[ -n "$db_password" ]] || die 'Cannot construct DATABASE_URL without the database password.'
    local private_ip encoded_password database_url
    private_ip="$(gcloud sql instances describe "$SQL_INSTANCE_NAME" \
      --project="$GCP_PROJECT_ID" \
      --format='value(ipAddresses[0].ipAddress)')"
    [[ -n "$private_ip" ]] || die 'Cloud SQL did not report a private IP address.'
    encoded_password="$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$db_password")"
    database_url="postgresql+asyncpg://${SQL_USER_NAME}:${encoded_password}@${private_ip}:5432/${SQL_DATABASE_NAME}"
    add_secret_version_if_missing database-url "$database_url"
  fi
}

ensure_redis() {
  if ! resource_exists gcloud redis instances describe "$REDIS_INSTANCE_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    run_mutation gcloud redis instances create "$REDIS_INSTANCE_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --tier=basic \
      --size="$REDIS_SIZE_GB" \
      --redis-version="$REDIS_VERSION" \
      --network="$NETWORK_NAME" \
      --connect-mode=private-service-access \
      --reserved-ip-range="$PRIVATE_SERVICES_RANGE_NAME" \
      --enable-auth \
      --display-name='VisaVoice production Redis'
  fi

  if [[ "$APPLY" != "true" ]] && ! resource_exists gcloud redis instances describe "$REDIS_INSTANCE_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    log 'REDIS_URL secret will be populated after the planned Redis instance exists.'
    return
  fi

  if ! enabled_secret_version redis-url; then
    local redis_host redis_port redis_auth encoded_auth
    redis_host="$(gcloud redis instances describe "$REDIS_INSTANCE_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --format='value(host)')"
    redis_port="$(gcloud redis instances describe "$REDIS_INSTANCE_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --format='value(port)')"
    redis_auth="$(gcloud redis instances get-auth-string "$REDIS_INSTANCE_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --format='value(authString)')"
    [[ -n "$redis_host" && -n "$redis_port" && -n "$redis_auth" ]] || \
      die 'Redis did not report a host, port, and AUTH string.'
    encoded_auth="$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$redis_auth")"
    add_secret_version_if_missing redis-url "redis://:${encoded_auth}@${redis_host}:${redis_port}/0"
  fi
}

ensure_cloud_tasks_queue() {
  local queue_args=(
    --project="$GCP_PROJECT_ID"
    --location="$GCP_REGION"
    --max-attempts=20
    --max-retry-duration=3600s
    --min-backoff=5s
    --max-backoff=300s
    --max-doublings=5
    --max-dispatches-per-second=10
    --max-concurrent-dispatches=10
  )
  if resource_exists gcloud tasks queues describe "$TASKS_QUEUE_NAME" \
    --project="$GCP_PROJECT_ID" --location="$GCP_REGION"; then
    run_mutation gcloud tasks queues update "$TASKS_QUEUE_NAME" "${queue_args[@]}"
  else
    run_mutation gcloud tasks queues create "$TASKS_QUEUE_NAME" "${queue_args[@]}"
  fi
}

ensure_wif() {
  if ! resource_exists gcloud iam workload-identity-pools describe "$WIF_POOL_NAME" \
    --project="$GCP_PROJECT_ID" --location=global; then
    run_mutation gcloud iam workload-identity-pools create "$WIF_POOL_NAME" \
      --project="$GCP_PROJECT_ID" \
      --location=global \
      --display-name='VisaVoice GitHub Actions'
  fi

  local attribute_mapping attribute_condition
  attribute_mapping='google.subject=assertion.sub,attribute.actor=assertion.actor,attribute.repository=assertion.repository,attribute.ref=assertion.ref,attribute.workflow_ref=assertion.workflow_ref'
  attribute_condition="assertion.repository == '${GITHUB_REPOSITORY}' && assertion.ref == 'refs/heads/${GITHUB_DEPLOY_BRANCH}' && assertion.workflow_ref.startsWith('${GITHUB_REPOSITORY}/.github/workflows/${GITHUB_DEPLOY_WORKFLOW}@')"

  if resource_exists gcloud iam workload-identity-pools providers describe "$WIF_PROVIDER_NAME" \
    --project="$GCP_PROJECT_ID" --location=global --workload-identity-pool="$WIF_POOL_NAME"; then
    run_mutation gcloud iam workload-identity-pools providers update-oidc "$WIF_PROVIDER_NAME" \
      --project="$GCP_PROJECT_ID" \
      --location=global \
      --workload-identity-pool="$WIF_POOL_NAME" \
      --issuer-uri=https://token.actions.githubusercontent.com \
      --attribute-mapping="$attribute_mapping" \
      --attribute-condition="$attribute_condition"
  else
    run_mutation gcloud iam workload-identity-pools providers create-oidc "$WIF_PROVIDER_NAME" \
      --project="$GCP_PROJECT_ID" \
      --location=global \
      --workload-identity-pool="$WIF_POOL_NAME" \
      --display-name='VisaVoice GitHub provider' \
      --issuer-uri=https://token.actions.githubusercontent.com \
      --attribute-mapping="$attribute_mapping" \
      --attribute-condition="$attribute_condition"
  fi

  local number principal
  number="$(project_number)"
  principal="principalSet://iam.googleapis.com/projects/${number}/locations/global/workloadIdentityPools/${WIF_POOL_NAME}/attribute.repository/${GITHUB_REPOSITORY}"
  run_mutation gcloud iam service-accounts add-iam-policy-binding "$DEPLOYER_SERVICE_ACCOUNT" \
    --project="$GCP_PROJECT_ID" \
    --member="$principal" \
    --role=roles/iam.workloadIdentityUser \
    --condition=None \
    --quiet
}

ensure_bootstrap_services() {
  local common_public_args=(
    --project="$GCP_PROJECT_ID"
    --region="$GCP_REGION"
    --image="$BOOTSTRAP_SERVICE_IMAGE"
    --port=8080
    --cpu=1
    --memory=512Mi
    --concurrency=40
    --timeout=300
    --min-instances=0
    --max-instances=2
    --ingress=internal-and-cloud-load-balancing
    --no-invoker-iam-check
    --execution-environment=gen2
    --quiet
  )

  if ! resource_exists gcloud run services describe "$FRONTEND_SERVICE_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    run_mutation gcloud run deploy "$FRONTEND_SERVICE_NAME" \
      "${common_public_args[@]}" \
      --service-account="$FRONTEND_RUNTIME_SA"
  fi
  if ! resource_exists gcloud run services describe "$API_SERVICE_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    run_mutation gcloud run deploy "$API_SERVICE_NAME" \
      "${common_public_args[@]}" \
      --service-account="$API_RUNTIME_SA" \
      --network="$NETWORK_NAME" \
      --subnet="$APP_SUBNET_NAME" \
      --vpc-egress=private-ranges-only
  fi
  if ! resource_exists gcloud run services describe "$REALTIME_SERVICE_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    run_mutation gcloud run deploy "$REALTIME_SERVICE_NAME" \
      "${common_public_args[@]}" \
      --service-account="$REALTIME_RUNTIME_SA" \
      --network="$NETWORK_NAME" \
      --subnet="$APP_SUBNET_NAME" \
      --vpc-egress=private-ranges-only
  fi
  if ! resource_exists gcloud run services describe "$WORKER_SERVICE_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    run_mutation gcloud run deploy "$WORKER_SERVICE_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --image="$BOOTSTRAP_SERVICE_IMAGE" \
      --service-account="$WORKER_RUNTIME_SA" \
      --port=8080 \
      --cpu=1 \
      --memory=512Mi \
      --concurrency=10 \
      --timeout=900 \
      --min-instances="$WORKER_MIN_INSTANCES" \
      --max-instances=2 \
      --ingress=internal \
      --no-allow-unauthenticated \
      --execution-environment=gen2 \
      --network="$NETWORK_NAME" \
      --subnet="$APP_SUBNET_NAME" \
      --vpc-egress=private-ranges-only \
      --quiet
  fi

  if resource_exists gcloud run services describe "$WORKER_SERVICE_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION" || [[ "$APPLY" != "true" ]]; then
    run_mutation gcloud run services add-iam-policy-binding "$WORKER_SERVICE_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --member="serviceAccount:${TASKS_SERVICE_ACCOUNT}" \
      --role=roles/run.invoker \
      --condition=None \
      --quiet
  fi

  if ! resource_exists gcloud run jobs describe "$MIGRATION_JOB_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    run_mutation gcloud run jobs create "$MIGRATION_JOB_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --image="$BOOTSTRAP_JOB_IMAGE" \
      --service-account="$MIGRATOR_RUNTIME_SA" \
      --network="$NETWORK_NAME" \
      --subnet="$APP_SUBNET_NAME" \
      --vpc-egress=private-ranges-only \
      --task-timeout=600 \
      --max-retries=0 \
      --cpu=1 \
      --memory=512Mi \
      --command=python \
      --args=-c,"print('VisaVoice migration job foundation is ready')" \
      --quiet
  fi

  if ! resource_exists gcloud run jobs describe "$SEED_JOB_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
    run_mutation gcloud run jobs create "$SEED_JOB_NAME" \
      --project="$GCP_PROJECT_ID" \
      --region="$GCP_REGION" \
      --image="$BOOTSTRAP_JOB_IMAGE" \
      --service-account="$SEED_RUNTIME_SA" \
      --network="$NETWORK_NAME" \
      --subnet="$APP_SUBNET_NAME" \
      --vpc-egress=private-ranges-only \
      --task-timeout=1200 \
      --max-retries=0 \
      --cpu=1 \
      --memory=1Gi \
      --command=python \
      --args=-c,"print('VisaVoice seed job foundation is ready')" \
      --quiet
  fi
}

write_outputs() {
  local number provider_resource lb_ip public_url tls_insecure
  number="$(project_number)"
  provider_resource="projects/${number}/locations/global/workloadIdentityPools/${WIF_POOL_NAME}/providers/${WIF_PROVIDER_NAME}"
  lb_ip="$(gcloud compute addresses describe "$LB_IP_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --format='value(address)' 2>/dev/null || true)"
  public_url="$PUBLIC_BASE_URL"
  if [[ -z "$public_url" && -n "$lb_ip" ]]; then
    if [[ "$TLS_MODE" == "acme-ip" ]]; then
      public_url="https://${ACME_HOSTNAME}"
    elif [[ "$TLS_MODE" == "self-managed" && -n "$LB_HOSTNAME" ]]; then
      public_url="https://${LB_HOSTNAME}"
    else
      public_url="http://${lb_ip}"
    fi
  fi
  tls_insecure=false
  if [[ "$TLS_MODE" == "self-signed" ]]; then
    tls_insecure=true
  fi
  write_output_file "$GCP_INFRA_DIR/.generated/outputs.env" \
    "GCP_PROJECT_ID=${GCP_PROJECT_ID}" \
    "GCP_REGION=${GCP_REGION}" \
    "GCP_WORKLOAD_IDENTITY_PROVIDER=${provider_resource}" \
    "GCP_DEPLOYER_SERVICE_ACCOUNT=${DEPLOYER_SERVICE_ACCOUNT}" \
    "LB_IP=${lb_ip}" \
    "PROD_BASE_URL=${public_url}" \
    "TLS_INSECURE=${tls_insecure}"
  if [[ "$APPLY" == "true" ]]; then
    log "Bootstrap outputs written to $GCP_INFRA_DIR/.generated/outputs.env"
    cat "$GCP_INFRA_DIR/.generated/outputs.env"
  fi
}

configure_firebase() {
  local firebase_args=(--plan --config "$VISAVOICE_CONFIG_FILE")
  if [[ "$APPLY" == "true" ]]; then
    firebase_args=(--apply --config "$VISAVOICE_CONFIG_FILE")
  fi
  "$SCRIPT_DIR/configure-firebase-auth.sh" "${firebase_args[@]}"
  "$SCRIPT_DIR/configure-firebase-runtime.sh" "${firebase_args[@]}"
}

main() {
  require_base_commands
  assert_expected_project
  HTTP_REDIRECT="$(normalize_bool "$HTTP_REDIRECT")"

  if [[ "$APPLY" == "true" ]]; then
    log "Applying M0 infrastructure to $GCP_PROJECT_ID in $GCP_REGION."
  else
    log 'Read-only plan mode. Re-run with --apply to make the printed mutations.'
  fi

  ensure_apis
  ensure_networking
  ensure_artifact_registry
  ensure_service_accounts
  ensure_acme_custom_role
  ensure_deployment_verifier_custom_role
  ensure_runtime_iam
  ensure_buckets
  ensure_secrets
  ensure_gemini_api_key
  ensure_cloud_sql
  ensure_redis
  ensure_cloud_tasks_queue
  ensure_wif
  configure_firebase

  if [[ "$SKIP_BOOTSTRAP_SERVICES" != "true" ]]; then
    ensure_bootstrap_services
  fi

  if [[ "$SKIP_LOAD_BALANCER" != "true" ]]; then
    lb_args=(--config "$VISAVOICE_CONFIG_FILE")
    if [[ "$APPLY" == "true" ]]; then
      lb_args+=(--apply)
    fi
    "$SCRIPT_DIR/configure-load-balancer.sh" "${lb_args[@]}"
  fi

  write_outputs
  log 'M0 infrastructure reconciliation completed.'
}

main
