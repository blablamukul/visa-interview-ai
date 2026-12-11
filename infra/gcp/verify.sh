#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/gcp/common.sh
source "$SCRIPT_DIR/common.sh" "$@"

RUN_SMOKE=true
VERIFY_ACME=true
VERIFY_HARNESS=true
VERIFY_MODE=postdeploy
REALTIME_SERVICE_TIMEOUT_SECONDS=3600
WORKER_MIN_INSTANCES_REQUIRED=1

while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --no-smoke)
      RUN_SMOKE=false
      shift
      ;;
    --skip-acme)
      VERIFY_ACME=false
      shift
      ;;
    --skip-harness)
      VERIFY_HARNESS=false
      shift
      ;;
    --predeploy)
      VERIFY_MODE=predeploy
      shift
      ;;
    --config)
      [[ "$#" -ge 2 ]] || die '--config requires a path'
      shift 2
      ;;
    --help|-h)
      printf 'Usage: infra/gcp/verify.sh [--predeploy] [--no-smoke] [--skip-acme] [--skip-harness] [--config PATH]\n'
      exit 0
      ;;
    *)
      die "Unknown argument: $1"
      ;;
  esac
done

if [[ "$VERIFY_MODE" == "predeploy" ]]; then
  RUN_SMOKE=false
  VERIFY_ACME=false
  VERIFY_HARNESS=false
fi

require_base_commands
assert_expected_project

required_apis=(
  apikeys.googleapis.com
  artifactregistry.googleapis.com
  cloudscheduler.googleapis.com
  cloudtasks.googleapis.com
  compute.googleapis.com
  firebase.googleapis.com
  generativelanguage.googleapis.com
  iamcredentials.googleapis.com
  identitytoolkit.googleapis.com
  redis.googleapis.com
  run.googleapis.com
  secretmanager.googleapis.com
  servicenetworking.googleapis.com
  sqladmin.googleapis.com
)
for api in "${required_apis[@]}"; do
  state="$(gcloud services list \
    --project="$GCP_PROJECT_ID" \
    --enabled \
    --filter="name:${api}" \
    --format='value(state)')"
  [[ "$state" == "ENABLED" ]] || die "Required API is not enabled: $api"
done

gcloud compute networks describe "$NETWORK_NAME" --project="$GCP_PROJECT_ID" >/dev/null
gcloud compute networks subnets describe "$APP_SUBNET_NAME" --project="$GCP_PROJECT_ID" --region="$GCP_REGION" >/dev/null
gcloud compute networks subnets describe "$PROXY_SUBNET_NAME" --project="$GCP_PROJECT_ID" --region="$GCP_REGION" >/dev/null
gcloud sql instances describe "$SQL_INSTANCE_NAME" --project="$GCP_PROJECT_ID" >/dev/null
gcloud redis instances describe "$REDIS_INSTANCE_NAME" --project="$GCP_PROJECT_ID" --region="$GCP_REGION" >/dev/null
gcloud artifacts repositories describe "$ARTIFACT_REPOSITORY" --project="$GCP_PROJECT_ID" --location="$GCP_REGION" >/dev/null
gcloud tasks queues describe "$TASKS_QUEUE_NAME" --project="$GCP_PROJECT_ID" --location="$GCP_REGION" >/dev/null
for bucket in "$USER_DOCS_BUCKET" "$SESSION_AUDIO_BUCKET" "$AMBIENCE_BUCKET" "$ACME_BUCKET"; do
  gcloud storage buckets describe "gs://${bucket}" --project="$GCP_PROJECT_ID" >/dev/null
done
required_secret_names=(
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
for secret_name in "${required_secret_names[@]}"; do
  gcloud secrets describe "$secret_name" --project="$GCP_PROJECT_ID" >/dev/null
done
# M3 makes Azure the primary judge provider, so all three Azure configuration
# secrets must be deployable before a release can start.
required_secret_version_names=(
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
for secret_name in "${required_secret_version_names[@]}"; do
  enabled_secret_version "$secret_name" || \
    die "Required runtime secret has no enabled version: $secret_name"
done
for service_name in "$FRONTEND_SERVICE_NAME" "$API_SERVICE_NAME" "$REALTIME_SERVICE_NAME" "$WORKER_SERVICE_NAME"; do
  gcloud run services describe "$service_name" --project="$GCP_PROJECT_ID" --region="$GCP_REGION" >/dev/null
done
gcloud run jobs describe "$MIGRATION_JOB_NAME" --project="$GCP_PROJECT_ID" --region="$GCP_REGION" >/dev/null
gcloud run jobs describe "$SEED_JOB_NAME" --project="$GCP_PROJECT_ID" --region="$GCP_REGION" >/dev/null
gcloud compute url-maps describe "$LB_URL_MAP_NAME" --project="$GCP_PROJECT_ID" --region="$GCP_REGION" >/dev/null
gcloud compute forwarding-rules describe "$LB_HTTP_FORWARDING_RULE_NAME" --project="$GCP_PROJECT_ID" --region="$GCP_REGION" >/dev/null
if [[ "$TLS_MODE" != "off" ]]; then
  gcloud compute forwarding-rules describe "$LB_HTTPS_FORWARDING_RULE_NAME" --project="$GCP_PROJECT_ID" --region="$GCP_REGION" >/dev/null
fi

verify_firebase_runtime() {
  local work_dir secret_name status_file judgment_status_file project_id_number tasks_service_agent
  work_dir="$(mktemp -d)"
  trap 'rm -rf "${work_dir:-}"' RETURN

  gcloud projects get-iam-policy "$GCP_PROJECT_ID" \
    --project="$GCP_PROJECT_ID" --format=json >"$work_dir/project-iam.json"
  gcloud iam service-accounts get-iam-policy "$API_RUNTIME_SA" \
    --project="$GCP_PROJECT_ID" --format=json >"$work_dir/api-sa-iam.json"
  gcloud iam service-accounts get-iam-policy "$TASKS_SERVICE_ACCOUNT" \
    --project="$GCP_PROJECT_ID" --format=json >"$work_dir/tasks-sa-iam.json"
  gcloud iam service-accounts get-iam-policy "$SEED_RUNTIME_SA" \
    --project="$GCP_PROJECT_ID" --format=json >"$work_dir/seed-sa-iam.json"
  for secret_name in database-url google-api-key azure-openai-endpoint \
    azure-openai-api-key azure-openai-deployments admin-emails firebase-web-api-key \
    visavoice-test-arjun-password visavoice-test-priya-password \
    visavoice-test-rohit-password visavoice-test-fresh-password \
    visavoice-test-superadmin-password; do
    gcloud secrets get-iam-policy "$secret_name" \
      --project="$GCP_PROJECT_ID" --format=json >"$work_dir/secret-${secret_name}.json"
  done
  if resource_exists gcloud secrets describe firebase-admin-credentials \
    --project="$GCP_PROJECT_ID"; then
    gcloud secrets get-iam-policy firebase-admin-credentials \
      --project="$GCP_PROJECT_ID" --format=json >"$work_dir/legacy-firebase-secret.json"
  fi
  gcloud storage buckets get-iam-policy "gs://${USER_DOCS_BUCKET}" \
    --project="$GCP_PROJECT_ID" --format=json >"$work_dir/user-docs-iam.json"
  gcloud run services get-iam-policy "$WORKER_SERVICE_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION" \
    --format=json >"$work_dir/worker-iam.json"
  if [[ "$VERIFY_MODE" == "postdeploy" ]]; then
    gcloud run jobs describe "$SEED_JOB_NAME" \
      --project="$GCP_PROJECT_ID" --region="$GCP_REGION" \
      --format=json >"$work_dir/seed-job.json"
    gcloud run services describe "$WORKER_SERVICE_NAME" \
      --project="$GCP_PROJECT_ID" --region="$GCP_REGION" \
      --format=json >"$work_dir/worker-service.json"
    gcloud run services describe "$API_SERVICE_NAME" \
      --project="$GCP_PROJECT_ID" --region="$GCP_REGION" \
      --format=json >"$work_dir/api-service.json"
    gcloud run services describe "$REALTIME_SERVICE_NAME" \
      --project="$GCP_PROJECT_ID" --region="$GCP_REGION" \
      --format=json >"$work_dir/realtime-service.json"
  fi

  status_file="$GCP_INFRA_DIR/.generated/firebase-runtime-status.json"
  judgment_status_file="$GCP_INFRA_DIR/.generated/m3-judgment-runtime-status.json"
  if [[ "$VERIFY_MODE" == "postdeploy" ]]; then
    mkdir -p "$(dirname "$status_file")"
  fi
  project_id_number="$(project_number)"
  tasks_service_agent="service-${project_id_number}@gcp-sa-cloudtasks.iam.gserviceaccount.com"
  python3 - "$work_dir" "$status_file" "$judgment_status_file" "$VERIFY_MODE" "$FRONTEND_RUNTIME_SA" "$API_RUNTIME_SA" "$REALTIME_RUNTIME_SA" \
    "$WORKER_RUNTIME_SA" "$MIGRATOR_RUNTIME_SA" "$VOICE_HARNESS_RUNTIME_SA" \
    "$TASKS_SERVICE_ACCOUNT" "$DEPLOYER_SERVICE_ACCOUNT" "$SEED_RUNTIME_SA" \
    "$tasks_service_agent" "$USER_DOCS_BUCKET" "$GCP_PROJECT_ID" "$GCP_REGION" \
    "$TASKS_QUEUE_NAME" "$WORKER_MIN_INSTANCES_REQUIRED" <<'PY'
import json
import pathlib
import sys

(
    work_dir,
    output_path,
    judgment_output_path,
    verify_mode,
    frontend_sa,
    api_sa,
    realtime_sa,
    worker_sa,
    migrator_sa,
    harness_sa,
    tasks_sa,
    deployer_sa,
    seed_sa,
    tasks_service_agent,
    user_docs_bucket,
    project_id,
    region,
    tasks_queue,
    required_worker_min_instances,
) = sys.argv[1:]
root = pathlib.Path(work_dir)


def load(name: str) -> dict:
    return json.loads((root / name).read_text(encoding="utf-8"))


def members_for(policy: dict, role: str) -> set[str]:
    return {
        member
        for binding in policy.get("bindings", [])
        if binding.get("role") == role
        for member in binding.get("members", [])
    }


project_policy = load("project-iam.json")
runtime_members = {
    f"serviceAccount:{account}"
    for account in (
        frontend_sa,
        api_sa,
        realtime_sa,
        worker_sa,
        migrator_sa,
        harness_sa,
        tasks_sa,
        deployer_sa,
    )
}
viewer_members = members_for(project_policy, "roles/firebaseauth.viewer")
if not {f"serviceAccount:{api_sa}", f"serviceAccount:{realtime_sa}"}.issubset(viewer_members):
    raise SystemExit("API/realtime Firebase Authentication viewer role is incomplete")
admin_members = members_for(project_policy, "roles/firebaseauth.admin")
if f"serviceAccount:{seed_sa}" not in admin_members:
    raise SystemExit("Dedicated seed service account lacks Firebase Authentication admin")
if admin_members & runtime_members:
    raise SystemExit("A non-seed runtime identity has Firebase Authentication admin")
if members_for(project_policy, "roles/secretmanager.secretAccessor") & (
    runtime_members | {f"serviceAccount:{seed_sa}"}
):
    raise SystemExit("A runtime identity retains project-wide Secret Manager access")

api_policy = load("api-sa-iam.json")
if f"serviceAccount:{api_sa}" not in members_for(
    api_policy, "roles/iam.serviceAccountTokenCreator"
):
    raise SystemExit("API runtime cannot sign user-document preview URLs keylessly")
tasks_policy = load("tasks-sa-iam.json")
oidc_attachers = members_for(tasks_policy, "roles/iam.serviceAccountUser")
required_attachers = {
    f"serviceAccount:{api_sa}",
    f"serviceAccount:{realtime_sa}",
}
if not required_attachers.issubset(oidc_attachers):
    raise SystemExit("API/realtime runtimes cannot attach the Cloud Tasks OIDC identity")
if f"serviceAccount:{tasks_service_agent}" not in members_for(
    tasks_policy, "roles/iam.serviceAccountTokenCreator"
):
    raise SystemExit("Cloud Tasks service agent cannot mint worker OIDC tokens")
seed_policy = load("seed-sa-iam.json")
if f"serviceAccount:{deployer_sa}" not in members_for(
    seed_policy, "roles/iam.serviceAccountUser"
):
    raise SystemExit("Deployer cannot update the dedicated seed job identity")

seed_member = f"serviceAccount:{seed_sa}"
seed_secret_names = (
    "database-url",
    "google-api-key",
    "visavoice-test-arjun-password",
    "visavoice-test-priya-password",
    "visavoice-test-rohit-password",
    "visavoice-test-fresh-password",
    "visavoice-test-superadmin-password",
)
for name in seed_secret_names:
    policy = load(f"secret-{name}.json")
    if seed_member not in members_for(policy, "roles/secretmanager.secretAccessor"):
        raise SystemExit(f"Seed service account cannot access required secret container: {name}")

harness_member = f"serviceAccount:{harness_sa}"
for name in (
    "firebase-web-api-key",
    "visavoice-test-arjun-password",
    "visavoice-test-priya-password",
    "visavoice-test-rohit-password",
):
    if harness_member not in members_for(
        load(f"secret-{name}.json"), "roles/secretmanager.secretAccessor"
    ):
        raise SystemExit(f"Voice harness cannot access required Firebase secret: {name}")
for name in (
    "visavoice-test-fresh-password",
    "visavoice-test-superadmin-password",
):
    if harness_member in members_for(
        load(f"secret-{name}.json"), "roles/secretmanager.secretAccessor"
    ):
        raise SystemExit(f"Voice harness has unnecessary Firebase secret access: {name}")

worker_member = f"serviceAccount:{worker_sa}"
for name in (
    "azure-openai-endpoint",
    "azure-openai-api-key",
    "azure-openai-deployments",
):
    if worker_member not in members_for(
        load(f"secret-{name}.json"), "roles/secretmanager.secretAccessor"
    ):
        raise SystemExit(f"Worker cannot access required Azure judge secret: {name}")

legacy_path = root / "legacy-firebase-secret.json"
if legacy_path.exists():
    legacy_policy = load(legacy_path.name)
    if members_for(legacy_policy, "roles/secretmanager.secretAccessor") & (
        runtime_members | {seed_member}
    ):
        raise SystemExit("A runtime identity can still read legacy Firebase key material")

bucket_policy = load("user-docs-iam.json")
if seed_member not in members_for(bucket_policy, "roles/storage.objectAdmin"):
    raise SystemExit("Seed service account lacks object administration on user documents")
api_member = f"serviceAccount:{api_sa}"
if api_member not in (
    members_for(bucket_policy, "roles/storage.objectViewer")
    | members_for(bucket_policy, "roles/storage.objectAdmin")
):
    raise SystemExit("API runtime cannot read user documents for signed previews")

# deploy.sh can add the intended invoker but cannot remove unexpected members,
# so exact worker IAM is a fail-closed prerequisite as well as a postdeploy check.
worker_policy = load("worker-iam.json")
expected_invokers = {f"serviceAccount:{tasks_sa}"}
if members_for(worker_policy, "roles/run.invoker") != expected_invokers:
    raise SystemExit("Worker invoker policy is not limited to the Cloud Tasks identity")

if verify_mode == "predeploy":
    status = {
        "event": "firebase_predeploy_status",
        "runtime_firebase_viewer": True,
        "seed_firebase_admin": True,
        "seed_secret_scope": True,
        "seed_user_docs_access": True,
        "api_signed_url_signing": True,
        "azure_judge_secret_scope": True,
        "realtime_task_oidc_attach": True,
        "worker_invoker_iam": True,
    }
    print(json.dumps(status, sort_keys=True))
    raise SystemExit(0)
if verify_mode != "postdeploy":
    raise SystemExit(f"Unsupported verification mode: {verify_mode}")

seed_job = load("seed-job.json")
execution = seed_job["spec"]["template"]["spec"]
seed_template = execution.get("template", {}).get("spec", execution)
if seed_template.get("serviceAccountName") != seed_sa:
    raise SystemExit("Seed job does not use the dedicated seed service account")
seed_container = seed_template["containers"][0]
seed_environment = {item["name"]: item for item in seed_container.get("env", [])}
expected_seed_values = {
    "APP_ENV": "production",
    "SEED_ENV": "deployed",
    "SEED_REQUIRE_EXTRACTION": "true",
    "GCP_PROJECT_ID": project_id,
    "GCP_LOCATION": region,
    "FIREBASE_PROJECT_ID": project_id,
    "USER_DOCS_BUCKET": user_docs_bucket,
}
for name, expected in expected_seed_values.items():
    if seed_environment.get(name, {}).get("value") != expected:
        raise SystemExit(f"Seed job environment mismatch: {name}")
for name, secret_name in (
    ("DATABASE_URL", "database-url"),
    ("GOOGLE_API_KEY", "google-api-key"),
):
    ref = seed_environment.get(name, {}).get("valueFrom", {}).get("secretKeyRef", {})
    if ref.get("name") != secret_name:
        raise SystemExit(f"Seed job secret mapping mismatch: {name}")
for forbidden in ("FIREBASE_ADMIN_CREDENTIALS_JSON", "ADMIN_EMAILS"):
    if forbidden in seed_environment:
        raise SystemExit(f"Seed job must use ADC and scoped IAM, not {forbidden}")

worker = load("worker-service.json")
worker_annotations = worker.get("metadata", {}).get("annotations", {}) or {}
if worker_annotations.get("run.googleapis.com/invoker-iam-disabled", "false") == "true":
    raise SystemExit("Worker invoker IAM enforcement is disabled")
worker_url = worker.get("status", {}).get("url", "")
if not worker_url.startswith("https://"):
    raise SystemExit("Worker service does not expose a stable HTTPS URL")
worker_template = worker["spec"]["template"]
worker_container = worker_template["spec"]["containers"][0]
worker_environment = {item["name"]: item for item in worker_container.get("env", [])}
if worker_environment.get("SERVICE_ROLE", {}).get("value") != "worker":
    raise SystemExit("Worker service is not running the worker application role")
for name, expected in (
    ("CLOUD_TASKS_SERVICE_ACCOUNT_EMAIL", tasks_sa),
    ("CLOUD_TASKS_QUEUE", tasks_queue),
    ("WORKER_OIDC_AUDIENCE", worker_url),
):
    if worker_environment.get(name, {}).get("value") != expected:
        raise SystemExit(f"Worker OIDC environment mismatch: {name}")
for name, secret_name in (
    ("AZURE_OPENAI_ENDPOINT", "azure-openai-endpoint"),
    ("AZURE_OPENAI_API_KEY", "azure-openai-api-key"),
    ("AZURE_OPENAI_DEPLOYMENTS", "azure-openai-deployments"),
):
    ref = worker_environment.get(name, {}).get("valueFrom", {}).get("secretKeyRef", {})
    if ref.get("name") != secret_name or ref.get("key") != "latest":
        raise SystemExit(f"Worker Azure judge secret mapping mismatch: {name}")

api_service = load("api-service.json")
api_container = api_service["spec"]["template"]["spec"]["containers"][0]
api_environment = {item["name"]: item for item in api_container.get("env", [])}
for name, expected in (
    ("CLOUD_TASKS_SERVICE_ACCOUNT_EMAIL", tasks_sa),
    ("WORKER_BASE_URL", worker_url),
    ("WORKER_OIDC_AUDIENCE", worker_url),
):
    if api_environment.get(name, {}).get("value") != expected:
        raise SystemExit(f"API worker-dispatch environment mismatch: {name}")
if "FIREBASE_ADMIN_CREDENTIALS_JSON" in api_environment:
    raise SystemExit("API must use Application Default Credentials for Firebase")
admin_ref = api_environment.get("ADMIN_EMAILS", {}).get("valueFrom", {}).get(
    "secretKeyRef", {}
)
if admin_ref.get("name") != "admin-emails":
    raise SystemExit("API admin allowlist secret mapping is missing")

realtime_service = load("realtime-service.json")
realtime_container = realtime_service["spec"]["template"]["spec"]["containers"][0]
realtime_environment = {
    item["name"]: item for item in realtime_container.get("env", [])
}
if realtime_environment.get("SERVICE_ROLE", {}).get("value") != "realtime":
    raise SystemExit("Realtime service is not running the realtime application role")
for name, expected in (
    ("CLOUD_TASKS_SERVICE_ACCOUNT_EMAIL", tasks_sa),
    ("CLOUD_TASKS_QUEUE", tasks_queue),
    ("WORKER_BASE_URL", worker_url),
    ("WORKER_OIDC_AUDIENCE", worker_url),
):
    if realtime_environment.get(name, {}).get("value") != expected:
        raise SystemExit(f"Realtime judge-dispatch environment mismatch: {name}")

status = {
    "event": "firebase_runtime_status",
    "runtime_adc": True,
    "runtime_firebase_viewer": True,
    "seed_identity_dedicated": True,
    "seed_firebase_admin": True,
    "seed_secret_scope": True,
    "seed_user_docs_access": True,
    "api_signed_url_signing": True,
    "worker_invoker_iam": True,
}
pathlib.Path(output_path).write_text(json.dumps(status, indent=2, sort_keys=True) + "\n")
print(json.dumps(status, sort_keys=True))

judgment_status = {
    "event": "m3_judgment_runtime_status",
    "azure_judge_secret_versions_ready": True,
    "azure_judge_secrets_mapped": True,
    "cloud_tasks_queue": tasks_queue,
    "judge_task_route": "/internal/tasks/interview-judge",
    "oidc_audience_matches_worker_url": True,
    "realtime_finalizer_dispatch_configured": True,
    "worker_invoker_iam": True,
    "worker_min_instances": int(required_worker_min_instances),
    "worker_service_role": "worker",
}
pathlib.Path(judgment_output_path).write_text(
    json.dumps(judgment_status, indent=2, sort_keys=True) + "\n"
)
print(json.dumps(judgment_status, sort_keys=True))
PY
  if [[ "$VERIFY_MODE" == "postdeploy" ]]; then
    chmod 600 "$status_file"
    chmod 600 "$judgment_status_file"
  fi
  rm -rf "$work_dir"
  trap - RETURN
}

verify_acme_inventory_access() {
  local work_dir role_file iam_file
  work_dir="$(mktemp -d)"
  trap 'rm -rf "${work_dir:-}"' RETURN

  # These reads stay outside the full ACME runtime check so the deploy preflight
  # catches missing verifier permissions before images are built and pushed.
  gcloud iam roles describe "$ACME_RENEWER_ROLE_ID" \
    --project="$GCP_PROJECT_ID" >/dev/null
  role_file="${work_dir}/deployment-verifier-role.json"
  gcloud iam roles describe "$DEPLOYMENT_VERIFIER_ROLE_ID" \
    --project="$GCP_PROJECT_ID" --format=json >"$role_file"
  python3 - "$role_file" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    role = json.load(source)
expected = {
    "iam.roles.get",
    "iam.serviceAccounts.getIamPolicy",
    "resourcemanager.projects.getIamPolicy",
    "storage.buckets.getIamPolicy",
}
observed = set(role.get("includedPermissions", []))
if observed != expected:
    raise SystemExit(
        f"Deployment verifier permissions differ: expected {sorted(expected)}, "
        f"observed {sorted(observed)}"
    )
PY

  iam_file="${work_dir}/acme-bucket-iam.json"
  gcloud storage buckets get-iam-policy "gs://${ACME_BUCKET}" \
    --project="$GCP_PROJECT_ID" --format=json >"$iam_file"
  python3 - "$iam_file" "$API_RUNTIME_SA" "$ACME_RENEWER_SA" \
    "$ACME_BUCKET" "$ACME_CHALLENGE_PREFIX" <<'PY'
import json
import sys

path, api_service_account, renewer_service_account, bucket, prefix = sys.argv[1:]
with open(path, encoding="utf-8") as source:
    policy = json.load(source)

api_member = f"serviceAccount:{api_service_account}"
renewer_member = f"serviceAccount:{renewer_service_account}"
expected_expression = (
    f'resource.name.startsWith("projects/_/buckets/{bucket}/objects/{prefix}/")'
)
api_prefix_reader = False
renewer_admin = False
for binding in policy.get("bindings", []):
    members = binding.get("members", [])
    if binding.get("role") == "roles/storage.objectViewer" and api_member in members:
        condition = binding.get("condition")
        if not condition:
            raise SystemExit("API has unconditional read access to Certbot private state")
        if condition.get("expression") == expected_expression:
            api_prefix_reader = True
    if binding.get("role") == "roles/storage.objectAdmin" and renewer_member in members:
        renewer_admin = True

if not api_prefix_reader:
    raise SystemExit("API ACME reader is not scoped to the HTTP-01 object prefix")
if not renewer_admin:
    raise SystemExit("ACME renewer is missing object administration access")
PY
  rm -rf "$work_dir"
  trap - RETURN
}

if [[ "$TLS_MODE" == "acme-ip" ]]; then
  verify_acme_inventory_access
fi

verify_worker_min_instances() {
  local expected_min_instances="$1"
  local observed_min_instances
  observed_min_instances="$(gcloud run services describe "$WORKER_SERVICE_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --format=json | python3 -c '
import json
import sys

service = json.load(sys.stdin)
annotations = service.get("spec", {}).get("template", {}).get("metadata", {}).get("annotations", {}) or {}
print(annotations.get("autoscaling.knative.dev/minScale", ""))
')"
  [[ "$observed_min_instances" == "$expected_min_instances" ]] || \
    die "Worker service '${WORKER_SERVICE_NAME}' uses minScale=${observed_min_instances:-missing}; required ${expected_min_instances}."
}

verify_realtime_service_timeout() {
  local expected_timeout="$1"
  local observed_timeout
  observed_timeout="$(gcloud run services describe "$REALTIME_SERVICE_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --format='value(spec.template.spec.timeoutSeconds)')"
  [[ "$observed_timeout" == "$expected_timeout" ]] || \
    die "Realtime service '${REALTIME_SERVICE_NAME}' uses ${observed_timeout:-missing}s request timeout; expected ${expected_timeout}s."
}

if [[ "$VERIFY_MODE" == "postdeploy" ]]; then
  verify_worker_min_instances "$WORKER_MIN_INSTANCES_REQUIRED"
fi

verify_firebase_runtime

if [[ "$VERIFY_MODE" == "postdeploy" ]]; then
  verify_realtime_service_timeout "$REALTIME_SERVICE_TIMEOUT_SECONDS"
fi

verify_voice_harness_job() {
  local job_file status_file
  job_file="$(mktemp)"
  trap 'rm -f "${job_file:-}"' RETURN
  gcloud run jobs describe "$VOICE_HARNESS_JOB_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION" --format=json >"$job_file"
  status_file="$GCP_INFRA_DIR/.generated/harness-status.json"
  mkdir -p "$(dirname "$status_file")"
  python3 - "$job_file" "$VOICE_HARNESS_RUNTIME_SA" "$NETWORK_NAME" \
    "$APP_SUBNET_NAME" "${GCP_PROJECT_ID}:${GCP_REGION}:${SQL_INSTANCE_NAME}" \
    "$VOICE_HARNESS_IMAGE_NAME" "$REPO_ROOT/assets/mock-profiles/manifest.json" \
    "$GCP_PROJECT_ID" "$status_file" <<'PY'
import json
import pathlib
import sys

(
    job_path,
    expected_sa,
    network,
    subnet,
    cloud_sql,
    image_name,
    manifest_path,
    expected_project,
    output_path,
) = sys.argv[1:]
with open(job_path, encoding="utf-8") as source:
    document = json.load(source)
with open(manifest_path, encoding="utf-8") as source:
    accounts = json.load(source).get("authentication_fixtures", {}).get("accounts", [])
profiles = {
    account.get("profile_slug"): account
    for account in accounts
    if account.get("kind") == "profile"
}


def fixture(profile_slug: str) -> tuple[str, str]:
    account = profiles[profile_slug]
    reference = account["password_secret_ref"]
    prefix = f"projects/{expected_project}/secrets/"
    suffix = "/versions/latest"
    assert reference.startswith(prefix) and reference.endswith(suffix)
    return account["email"], reference[len(prefix):-len(suffix)]


arjun_email, arjun_secret = fixture("arjun-mehta")
priya_email, priya_secret = fixture("priya-nair")
rohit_email, rohit_secret = fixture("rohit-sharma")
execution_template = document["spec"]["template"]["spec"]
template = execution_template.get("template", {}).get("spec", execution_template)
assert template["serviceAccountName"] == expected_sa
container = template["containers"][0]
image_path = container["image"].split("@", 1)[0].rsplit(":", 1)[0]
assert image_path.endswith(f"/{image_name}")
assert container.get("command") == ["python"]
assert container.get("args") == ["-m", "tools.deployed_voice_harness"]
environment = {item["name"]: item for item in container.get("env", [])}
for variable, secret_name in (
    ("DATABASE_URL", "database-url"),
    ("REDIS_URL", "redis-url"),
    ("VISAVOICE_TEST_PASSWORD", arjun_secret),
    ("VISAVOICE_PRIYA_TEST_PASSWORD", priya_secret),
    ("VISAVOICE_ROHIT_TEST_PASSWORD", rohit_secret),
    ("FIREBASE_WEB_API_KEY", "firebase-web-api-key"),
):
    secret_ref = environment[variable]["valueFrom"]["secretKeyRef"]
    assert secret_ref["name"] == secret_name
assert environment["VISAVOICE_TEST_EMAIL"]["value"] == arjun_email
assert environment["VISAVOICE_PRIYA_TEST_EMAIL"]["value"] == priya_email
assert environment["VISAVOICE_ROHIT_TEST_EMAIL"]["value"] == rohit_email
assert "VISAVOICE_TEST_TOKEN" not in environment
serialized = json.dumps(document, sort_keys=True)
assert network in serialized
assert subnet in serialized
assert cloud_sql in serialized
status = {
    "event": "voice_harness_job_status",
    "job": document.get("metadata", {}).get("name", ""),
    "service_account": expected_sa,
    "dedicated_image": True,
    "database_secret_mapped": True,
    "redis_secret_mapped": True,
    "firebase_login_secrets_mapped": True,
    "firebase_m2_profile_login_secrets_mapped": True,
    "direct_vpc_configured": True,
    "cloud_sql_attached": True,
}
pathlib.Path(output_path).write_text(json.dumps(status, indent=2, sort_keys=True) + "\n")
print(json.dumps(status, sort_keys=True))
PY
  chmod 600 "$status_file"
  rm -f "$job_file"
  trap - RETURN
}

verify_acme_ip() {
  local lb_ip challenge_token http_status https_status cert_file not_after
  local scheduler_state scheduler_schedule execution_status work_dir job_file status_file
  work_dir="$(mktemp -d)"
  trap 'rm -rf "${work_dir:-}"' RETURN
  lb_ip="$(gcloud compute addresses describe "$LB_IP_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --format='value(address)')"
  [[ "$lb_ip" == "$ACME_EXPECTED_LB_IP" ]] || \
    die "ACME IP mismatch: expected ${ACME_EXPECTED_LB_IP}, observed ${lb_ip}."
  python3 - "$ACME_HOSTNAME" "$lb_ip" <<'PY'
import socket
import sys

hostname, expected_ip = sys.argv[1:]
observed = {item[4][0] for item in socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)}
if observed != {expected_ip}:
    raise SystemExit(
        f"ACME hostname {hostname} resolved to {sorted(observed)}, expected only {expected_ip}"
    )
PY

  gcloud iam service-accounts describe "$ACME_RENEWER_SA" \
    --project="$GCP_PROJECT_ID" >/dev/null
  gcloud iam service-accounts describe "$ACME_SCHEDULER_SA" \
    --project="$GCP_PROJECT_ID" >/dev/null
  job_file="${work_dir}/job.json"
  gcloud run jobs describe "$ACME_RENEWER_JOB_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION" --format=json >"$job_file"
  python3 - "$job_file" "$ACME_RENEWER_SA" "$ACME_BUCKET" \
    "$ACME_CHALLENGE_PREFIX" "$ACME_HOSTNAME" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    document = json.load(source)
expected_service_account, expected_bucket, expected_prefix, expected_hostname = sys.argv[2:]
execution_template = document["spec"]["template"]["spec"]
template = execution_template.get("template", {}).get("spec", execution_template)
assert template["serviceAccountName"] == expected_service_account
environment = {
    item["name"]: item.get("value")
    for item in template["containers"][0].get("env", [])
}
assert environment["ACME_CHALLENGE_GCS_URI"] == f"gs://{expected_bucket}/{expected_prefix}"
assert environment["ACME_STATE_GCS_URI"].startswith(f"gs://{expected_bucket}/")
assert environment["ACME_HOSTNAME"] == expected_hostname
assert environment["ACME_DOMAIN"] == expected_hostname
assert environment["ACME_HTTP_CHALLENGE_BASE_URL"].startswith(f"http://{expected_hostname}/")
assert environment["ACME_VERIFY_URL"].startswith(f"https://{expected_hostname}/")
PY

  scheduler_state="$(gcloud scheduler jobs describe "$ACME_SCHEDULER_JOB_NAME" \
    --project="$GCP_PROJECT_ID" \
    --location="$GCP_REGION" \
    --format='value(state)')"
  scheduler_schedule="$(gcloud scheduler jobs describe "$ACME_SCHEDULER_JOB_NAME" \
    --project="$GCP_PROJECT_ID" \
    --location="$GCP_REGION" \
    --format='value(schedule)')"
  [[ "$scheduler_state" == "ENABLED" ]] || \
    die "ACME scheduler is not enabled; state=${scheduler_state}."
  [[ "$scheduler_schedule" == "$ACME_RENEWAL_SCHEDULE" ]] || \
    die "ACME scheduler uses '${scheduler_schedule}', expected '${ACME_RENEWAL_SCHEDULE}'."

  execution_status="$(gcloud run jobs executions list \
    --job="$ACME_RENEWER_JOB_NAME" \
    --project="$GCP_PROJECT_ID" \
    --region="$GCP_REGION" \
    --limit=1 \
    --format=json | python3 -c '
import json, sys
items = json.load(sys.stdin)
if not items:
    raise SystemExit(1)
item = items[0]
completed = next(
    (condition for condition in item.get("status", {}).get("conditions", []) if condition.get("type") == "Completed"),
    {},
)
print("|".join((
    item.get("metadata", {}).get("name", ""),
    item.get("status", {}).get("completionTime", ""),
    completed.get("status", ""),
)))
')"
  [[ "$execution_status" == *'|True' ]] || \
    die "The latest ACME renewal execution was not successful: ${execution_status}."

  challenge_token='AAAAAAAAAAAAAAAAAAAAAA'
  http_status="$(curl --silent --show-error --output /dev/null \
    --dump-header "${work_dir}/http-headers" --write-out '%{http_code}' \
    --connect-timeout 10 --max-time 20 \
    --resolve "${ACME_HOSTNAME}:80:${lb_ip}" \
    "http://${ACME_HOSTNAME}/.well-known/acme-challenge/${challenge_token}")"
  [[ "$http_status" == "404" ]] || \
    die "The HTTP ACME challenge route returned ${http_status}; expected API 404 without redirect."
  grep -Eiq '^content-type:[[:space:]]*text/plain' "${work_dir}/http-headers" || \
    die 'The HTTP ACME challenge did not reach the API plain-text responder.'
  grep -Eiq '^cache-control:.*no-store' "${work_dir}/http-headers" || \
    die 'The HTTP ACME challenge response is missing the API no-store policy.'
  https_status="$(curl --silent --show-error --output /dev/null \
    --dump-header "${work_dir}/https-headers" --write-out '%{http_code}' \
    --connect-timeout 10 --max-time 20 \
    --resolve "${ACME_HOSTNAME}:443:${lb_ip}" \
    "https://${ACME_HOSTNAME}/.well-known/acme-challenge/${challenge_token}")"
  [[ "$https_status" == "404" ]] || \
    die "The HTTPS ACME challenge route returned ${https_status}; expected API 404."
  grep -Eiq '^content-type:[[:space:]]*text/plain' "${work_dir}/https-headers" || \
    die 'The HTTPS ACME challenge did not reach the API plain-text responder.'

  curl --fail --silent --show-error --connect-timeout 10 --max-time 20 \
    --resolve "${ACME_HOSTNAME}:443:${lb_ip}" \
    "https://${ACME_HOSTNAME}/api/healthz" >/dev/null
  cert_file="${work_dir}/served.pem"
  openssl s_client \
    -connect "${lb_ip}:443" \
    -servername "$ACME_HOSTNAME" \
    -verify_hostname "$ACME_HOSTNAME" \
    -verify_return_error \
    -showcerts </dev/null 2>/dev/null | \
    openssl x509 -outform PEM >"$cert_file"
  openssl x509 -checkend 86400 -noout -in "$cert_file" >/dev/null || \
    die 'The served ACME certificate expires within 24 hours.'
  not_after="$(openssl x509 -enddate -noout -in "$cert_file" | sed 's/^notAfter=//')"

  status_file="$GCP_INFRA_DIR/.generated/acme-status.json"
  mkdir -p "$(dirname "$status_file")"
  python3 - "$ACME_HOSTNAME" "$lb_ip" "$scheduler_state" "$scheduler_schedule" \
    "$execution_status" "$not_after" "$status_file" <<'PY'
import json
import pathlib
import sys

hostname, ip_address, scheduler_state, schedule, execution, not_after, output_path = sys.argv[1:]
name, completed_at, succeeded = execution.split("|", 2)
status = {
    "event": "acme_status",
    "trusted_https_url": f"https://{hostname}",
    "load_balancer_ip": ip_address,
    "certificate_not_after": not_after,
    "scheduler_state": scheduler_state,
    "scheduler_schedule": schedule,
    "last_execution": name,
    "last_execution_completed_at": completed_at,
    "last_execution_succeeded": succeeded == "True",
}
rendered = json.dumps(status, sort_keys=True)
pathlib.Path(output_path).write_text(json.dumps(status, indent=2, sort_keys=True) + "\n")
print(rendered)
PY
  rm -rf "$work_dir"
  trap - RETURN
}

if [[ "$VERIFY_MODE" == "postdeploy" && "$TLS_MODE" == "acme-ip" && "$VERIFY_ACME" == "true" ]]; then
  verify_acme_ip
fi

if [[ "$VERIFY_MODE" == "postdeploy" && "$VERIFY_HARNESS" == "true" ]]; then
  verify_voice_harness_job
fi

if [[ "$VERIFY_MODE" == "postdeploy" && "$RUN_SMOKE" == "true" ]]; then
  smoke_args=()
  if [[ "$TLS_MODE" == "self-signed" ]]; then
    smoke_args+=(--insecure)
  fi
  if [[ "$TLS_MODE" == "acme-ip" ]]; then
    smoke_args+=(--base-url "https://${ACME_HOSTNAME}")
  fi
  "$SCRIPT_DIR/smoke-test.sh" "${smoke_args[@]}"
fi

if [[ "$VERIFY_MODE" == "predeploy" ]]; then
  log 'Predeploy resource, IAM, and secret verification passed.'
else
  log 'Infrastructure inventory and deployed route verification passed.'
fi
