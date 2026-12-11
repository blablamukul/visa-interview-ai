#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERIFY_SCRIPT="$SCRIPT_DIR/verify.sh"
STATUS_FILE="$SCRIPT_DIR/.generated/firebase-runtime-status.json"

work_dir="$(mktemp -d)"
status_backup="$work_dir/firebase-runtime-status.json"
status_existed=false
if [[ -f "$STATUS_FILE" ]]; then
  cp "$STATUS_FILE" "$status_backup"
  status_existed=true
fi
cleanup() {
  if [[ "$status_existed" == "true" ]]; then
    mkdir -p "$(dirname "$STATUS_FILE")"
    cp "$status_backup" "$STATUS_FILE"
  else
    rm -f "$STATUS_FILE"
  fi
  rm -rf "$work_dir"
}
trap cleanup EXIT

fake_bin="$work_dir/bin"
mkdir -p "$fake_bin"
cat >"$fake_bin/gcloud" <<'EOF'
#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

has_arg() {
  local expected="$1"
  shift
  local argument
  for argument in "$@"; do
    [[ "$argument" == "$expected" ]] && return 0
  done
  return 1
}

printf '%q ' "$@" >>"$GCLOUD_LOG"
printf '\n' >>"$GCLOUD_LOG"

runtime_sa='visavoice-runtime@visavoice-gcp-project.iam.gserviceaccount.com'
seed_sa='visavoice-seed@visavoice-gcp-project.iam.gserviceaccount.com'
harness_sa='visavoice-voice-harness@visavoice-gcp-project.iam.gserviceaccount.com'
deployer_sa='visa-github-deployer@visavoice-gcp-project.iam.gserviceaccount.com'
renewer_sa='visavoice-acme-renewer@visavoice-gcp-project.iam.gserviceaccount.com'
tasks_agent='service-123456@gcp-sa-cloudtasks.iam.gserviceaccount.com'

if [[ "${1:-}" == "services" && "${2:-}" == "list" ]]; then
  printf '%s\n' 'ENABLED'
  exit 0
fi
if [[ "${1:-}" == "projects" && "${2:-}" == "describe" ]]; then
  if has_arg '--format=value(projectNumber)' "$@"; then
    printf '%s\n' '123456'
  fi
  exit 0
fi
if [[ "${1:-}" == "projects" && "${2:-}" == "get-iam-policy" ]]; then
  if [[ "${BAD_SEED_ADMIN_IAM:-false}" == "true" ]]; then
    printf '{"bindings":[{"role":"roles/firebaseauth.viewer","members":["serviceAccount:%s"]},{"role":"roles/firebaseauth.admin","members":[]}]}\n' \
      "$runtime_sa"
  else
    printf '{"bindings":[{"role":"roles/firebaseauth.viewer","members":["serviceAccount:%s"]},{"role":"roles/firebaseauth.admin","members":["serviceAccount:%s"]}]}\n' \
      "$runtime_sa" "$seed_sa"
  fi
  exit 0
fi
if [[ "${1:-}" == "iam" && "${2:-}" == "service-accounts" && \
  "${3:-}" == "get-iam-policy" ]]; then
  case "${4:-}" in
    "$runtime_sa")
      printf '{"bindings":[{"role":"roles/iam.serviceAccountTokenCreator","members":["serviceAccount:%s","serviceAccount:%s"]},{"role":"roles/iam.serviceAccountUser","members":["serviceAccount:%s"]}]}\n' \
        "$runtime_sa" "$tasks_agent" "$runtime_sa"
      ;;
    "$seed_sa")
      printf '{"bindings":[{"role":"roles/iam.serviceAccountUser","members":["serviceAccount:%s"]}]}\n' \
        "$deployer_sa"
      ;;
    *)
      printf 'Unexpected service-account policy read: %s\n' "${4:-}" >&2
      exit 1
      ;;
  esac
  exit 0
fi
if [[ "${1:-}" == "secrets" && "${2:-}" == "versions" && \
  "${3:-}" == "list" ]]; then
  if [[ "${MISSING_SECRET_VERSION:-}" == "${4:-}" ]]; then
    exit 0
  fi
  printf '%s\n' 'projects/example/secrets/example/versions/1'
  exit 0
fi
if [[ "${1:-}" == "secrets" && "${2:-}" == "describe" ]]; then
  [[ "${3:-}" != "firebase-admin-credentials" ]]
  exit
fi
if [[ "${1:-}" == "secrets" && "${2:-}" == "get-iam-policy" ]]; then
  case "${3:-}" in
    database-url|google-api-key|visavoice-test-fresh-password|visavoice-test-superadmin-password)
      printf '{"bindings":[{"role":"roles/secretmanager.secretAccessor","members":["serviceAccount:%s"]}]}\n' \
        "$seed_sa"
      ;;
    visavoice-test-arjun-password|visavoice-test-priya-password|visavoice-test-rohit-password)
      printf '{"bindings":[{"role":"roles/secretmanager.secretAccessor","members":["serviceAccount:%s","serviceAccount:%s"]}]}\n' \
        "$seed_sa" "$harness_sa"
      ;;
    firebase-web-api-key)
      printf '{"bindings":[{"role":"roles/secretmanager.secretAccessor","members":["serviceAccount:%s"]}]}\n' \
        "$harness_sa"
      ;;
    admin-emails)
      printf '%s\n' '{"bindings":[]}'
      ;;
    azure-openai-endpoint|azure-openai-api-key|azure-openai-deployments)
      printf '{"bindings":[{"role":"roles/secretmanager.secretAccessor","members":["serviceAccount:%s"]}]}\n' \
        "$runtime_sa"
      ;;
    *)
      printf 'Unexpected secret policy read: %s\n' "${3:-}" >&2
      exit 1
      ;;
  esac
  exit 0
fi
if [[ "${1:-}" == "storage" && "${2:-}" == "buckets" && \
  "${3:-}" == "get-iam-policy" ]]; then
  case "${4:-}" in
    gs://visavoice-gcp-project-user-docs)
      printf '{"bindings":[{"role":"roles/storage.objectAdmin","members":["serviceAccount:%s"]},{"role":"roles/storage.objectViewer","members":["serviceAccount:%s"]}]}\n' \
        "$seed_sa" "$runtime_sa"
      ;;
    gs://visavoice-gcp-project-acme)
      printf '{"bindings":[{"role":"roles/storage.objectAdmin","members":["serviceAccount:%s"]},{"role":"roles/storage.objectViewer","members":["serviceAccount:%s"],"condition":{"expression":"resource.name.startsWith(\\\"projects/_/buckets/visavoice-gcp-project-acme/objects/http-01/\\\")"}}]}\n' \
        "$renewer_sa" "$runtime_sa"
      ;;
    *)
      printf 'Unexpected bucket policy read: %s\n' "${4:-}" >&2
      exit 1
      ;;
  esac
  exit 0
fi
if [[ "${1:-}" == "run" && "${2:-}" == "services" && \
  "${3:-}" == "get-iam-policy" ]]; then
  printf '{"bindings":[{"role":"roles/run.invoker","members":["serviceAccount:%s"]}]}\n' \
    "$runtime_sa"
  exit 0
fi
if [[ "${1:-}" == "run" && ( "${2:-}" == "jobs" || "${2:-}" == "services" ) && \
  "${3:-}" == "describe" ]] && has_arg '--format=json' "$@"; then
  case "${4:-}" in
    visavoice-seed) runtime_contract=seed ;;
    visavoice-worker) runtime_contract=worker ;;
    visavoice-api) runtime_contract=api ;;
    visavoice-realtime) runtime_contract=realtime ;;
    *) runtime_contract=other ;;
  esac
  if [[ "${RUNTIME_READ_FAILURE:-}" == "$runtime_contract" ]]; then
    printf 'Postdeploy %s runtime definition read reached.\n' "$runtime_contract" >&2
    exit 42
  fi
  if [[ "$runtime_contract" == "worker" ]]; then
    printf '%s\n' '{"spec":{"template":{"metadata":{"annotations":{"autoscaling.knative.dev/minScale":"1"}}}}}'
    exit 0
  fi
  printf '%s\n' '{}'
  exit 0
fi
if [[ "${1:-}" == "iam" && "${2:-}" == "roles" && "${3:-}" == "describe" ]]; then
  if [[ "${4:-}" == "visavoiceDeploymentVerifier" ]]; then
    printf '%s\n' '{"includedPermissions":["iam.roles.get","iam.serviceAccounts.getIamPolicy","resourcemanager.projects.getIamPolicy","storage.buckets.getIamPolicy"]}'
  fi
  exit 0
fi
if has_arg describe "$@"; then
  exit 0
fi

printf 'Unexpected gcloud call: %s\n' "$*" >&2
exit 1
EOF
chmod +x "$fake_bin/gcloud"

config_file="$work_dir/config.env"
cat >"$config_file" <<'EOF'
GCP_PROJECT_ID=visavoice-gcp-project
GCP_REGION=asia-south1
RESOURCE_PREFIX=visavoice
TLS_MODE=acme-ip
EOF

predeploy_log="$work_dir/predeploy.log"
gcloud_log="$work_dir/gcloud-predeploy.log"
: >"$gcloud_log"
PATH="$fake_bin:$PATH" \
  GCLOUD_LOG="$gcloud_log" \
  bash "$VERIFY_SCRIPT" --predeploy --config "$config_file" >"$predeploy_log" 2>&1

grep -Fq -- 'Predeploy resource, IAM, and secret verification passed.' "$predeploy_log"
grep -Fq -- 'secrets versions list database-url' "$gcloud_log"
grep -Fq -- 'projects get-iam-policy visavoice-gcp-project' "$gcloud_log"
grep -Fq -- 'iam service-accounts get-iam-policy' "$gcloud_log"
grep -Fq -- 'storage buckets get-iam-policy' "$gcloud_log"
grep -Fq -- 'run services get-iam-policy visavoice-worker' "$gcloud_log"
grep -Fq -- 'iam roles describe visavoiceDeploymentVerifier' "$gcloud_log"
grep -Fq -- 'storage buckets get-iam-policy gs://visavoice-gcp-project-acme' "$gcloud_log"
if grep -E 'run (jobs|services) describe .*--format=json' "$gcloud_log" >/dev/null; then
  printf '%s\n' 'Predeploy verification inspected a final runtime definition.' >&2
  exit 1
fi
if grep -Fq -- '--format=value(spec.template.spec.timeoutSeconds)' "$gcloud_log"; then
  printf '%s\n' 'Predeploy verification inspected the deployed realtime timeout.' >&2
  exit 1
fi

missing_secret_log="$work_dir/missing-secret.log"
gcloud_log="$work_dir/gcloud-missing-secret.log"
: >"$gcloud_log"
if PATH="$fake_bin:$PATH" \
  GCLOUD_LOG="$gcloud_log" \
  MISSING_SECRET_VERSION=google-api-key \
  bash "$VERIFY_SCRIPT" --predeploy --config "$config_file" \
    >"$missing_secret_log" 2>&1; then
  printf '%s\n' 'Predeploy verification accepted a missing required secret version.' >&2
  exit 1
fi
grep -Fq -- 'Required runtime secret has no enabled version: google-api-key' \
  "$missing_secret_log"
if grep -E 'run (jobs|services) describe .*--format=json' "$gcloud_log" >/dev/null; then
  printf '%s\n' 'Secret readiness failure occurred after runtime definition reads.' >&2
  exit 1
fi

missing_azure_log="$work_dir/missing-azure.log"
gcloud_log="$work_dir/gcloud-missing-azure.log"
: >"$gcloud_log"
if PATH="$fake_bin:$PATH" \
  GCLOUD_LOG="$gcloud_log" \
  MISSING_SECRET_VERSION=azure-openai-api-key \
  bash "$VERIFY_SCRIPT" --predeploy --config "$config_file" \
    >"$missing_azure_log" 2>&1; then
  printf '%s\n' 'Predeploy verification accepted a missing Azure judge secret version.' >&2
  exit 1
fi
grep -Fq -- 'Required runtime secret has no enabled version: azure-openai-api-key' \
  "$missing_azure_log"

bad_iam_log="$work_dir/bad-iam.log"
gcloud_log="$work_dir/gcloud-bad-iam.log"
: >"$gcloud_log"
if PATH="$fake_bin:$PATH" \
  GCLOUD_LOG="$gcloud_log" \
  BAD_SEED_ADMIN_IAM=true \
  bash "$VERIFY_SCRIPT" --predeploy --config "$config_file" \
    >"$bad_iam_log" 2>&1; then
  printf '%s\n' 'Predeploy verification accepted missing seed Firebase admin IAM.' >&2
  exit 1
fi
grep -Fq -- 'Dedicated seed service account lacks Firebase Authentication admin' \
  "$bad_iam_log"
if grep -E 'run (jobs|services) describe .*--format=json' "$gcloud_log" >/dev/null; then
  printf '%s\n' 'IAM failure occurred after runtime definition reads.' >&2
  exit 1
fi

for runtime_contract in seed worker api realtime; do
  postdeploy_log="$work_dir/postdeploy-${runtime_contract}.log"
  gcloud_log="$work_dir/gcloud-postdeploy-${runtime_contract}.log"
  : >"$gcloud_log"
  if PATH="$fake_bin:$PATH" \
    GCLOUD_LOG="$gcloud_log" \
    RUNTIME_READ_FAILURE="$runtime_contract" \
    bash "$VERIFY_SCRIPT" --no-smoke --skip-acme --skip-harness \
      --config "$config_file" >"$postdeploy_log" 2>&1; then
    printf 'Postdeploy verification skipped the %s runtime contract read.\n' \
      "$runtime_contract" >&2
    exit 1
  fi
  grep -Fq -- "Postdeploy ${runtime_contract} runtime definition read reached." \
    "$postdeploy_log"
done
grep -E 'run jobs describe visavoice-seed .*--format=json' \
  "$work_dir/gcloud-postdeploy-seed.log" >/dev/null
grep -E 'run services describe visavoice-worker .*--format=json' \
  "$work_dir/gcloud-postdeploy-worker.log" >/dev/null
grep -E 'run services describe visavoice-api .*--format=json' \
  "$work_dir/gcloud-postdeploy-api.log" >/dev/null
grep -E 'run services describe visavoice-realtime .*--format=json' \
  "$work_dir/gcloud-postdeploy-realtime.log" >/dev/null

printf '%s\n' 'Predeploy and postdeploy verification mode contracts passed.'
