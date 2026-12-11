#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIGURE_SCRIPT="$SCRIPT_DIR/configure-firebase-runtime.sh"
DEPLOY_SCRIPT="$SCRIPT_DIR/deploy.sh"

help_output="$(bash "$CONFIGURE_SCRIPT" --help)"
grep -Fq -- '--plan' <<<"$help_output"
grep -Fq -- '--apply' <<<"$help_output"
grep -Fq -- 'Secret payloads are never printed' <<<"$help_output"

work_dir="$(mktemp -d)"
cleanup() {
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

printf '%q ' "$@" >>"$GCLOUD_LOG"
printf '\n' >>"$GCLOUD_LOG"

if [[ "${1:-}" == "projects" && "${2:-}" == "describe" ]]; then
  exit 0
fi
if [[ "${1:-}" == "projects" && "${2:-}" == "get-iam-policy" ]]; then
  exit 0
fi
if [[ "${1:-}" == "iam" && "${2:-}" == "service-accounts" \
  && "${3:-}" == "describe" ]]; then
  exit 1
fi
if [[ "${1:-}" == "secrets" && "${2:-}" == "describe" ]]; then
  exit 1
fi
if [[ "${1:-}" == "secrets" && "${2:-}" == "versions" \
  && "${3:-}" == "list" ]]; then
  exit 0
fi

printf 'Unexpected mutating/read call in plan mode: %s\n' "$*" >&2
exit 1
EOF
chmod +x "$fake_bin/gcloud"
cat >"$fake_bin/python3" <<'EOF'
#!/usr/bin/env bash
exec /usr/bin/python3 "$@"
EOF
chmod +x "$fake_bin/python3"

config_file="$work_dir/config.env"
cat >"$config_file" <<'EOF'
GCP_PROJECT_ID=visavoice-gcp-project
GCP_REGION=asia-south1
RESOURCE_PREFIX=visavoice
DEPLOYER_SERVICE_ACCOUNT_NAME=visa-github-deployer
EOF

plan_json="$work_dir/plan.json"
plan_log="$work_dir/plan.log"
gcloud_log="$work_dir/gcloud.log"
: >"$gcloud_log"
PATH="$fake_bin:$PATH" \
  GCLOUD_LOG="$gcloud_log" \
  VISAVOICE_CONFIG_FILE="$config_file" \
  bash "$CONFIGURE_SCRIPT" --plan >"$plan_json" 2>"$plan_log"

/usr/bin/python3 - "$plan_json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    result = json.load(source)
assert result == {
    "admin_email_secret_ready": False,
    "apply_mode": False,
    "configuration_changes_required": True,
    "firebase_fixture_count": 5,
    "firebase_web_api_key_secret_ready": False,
    "non_seed_firebase_admin_absent": True,
    "password_secret_versions_ready": 0,
    "project_id": "visavoice-gcp-project",
    "runtime_firebase_viewer_ready": False,
    "seed_firebase_admin_ready": False,
}
PY

grep -Fq -- 'roles/firebaseauth.viewer' "$plan_log"
grep -Fq -- 'roles/firebaseauth.admin' "$plan_log"
grep -Fq -- 'visavoice-seed' "$plan_log"
grep -Fq -- 'visavoice-test-superadmin-password' "$plan_log"
grep -Fq -- 'firebase-web-api-key' "$plan_log"
grep -Fq -- '--data-file=-' "$plan_log"

if grep -Fq -- 'superadmin.test@visavoice.test' "$plan_log"; then
  printf '%s\n' 'Plan output exposed the admin allowlist payload.' >&2
  exit 1
fi
if grep -Eq 'service-accounts (create|add-iam-policy-binding)|secrets (create|add-iam-policy-binding)|versions add|projects (add|remove)-iam-policy-binding|storage buckets add-iam-policy-binding' "$gcloud_log"; then
  printf '%s\n' 'Plan mode executed a mutating gcloud command.' >&2
  exit 1
fi

grep -Fq -- '--service-account="$SEED_RUNTIME_SA"' "$DEPLOY_SCRIPT"
grep -Fq -- 'execute_release_task "$SEED_JOB_NAME" seed' "$DEPLOY_SCRIPT"
grep -Fq -- 'SEED_REQUIRE_EXTRACTION=true' "$DEPLOY_SCRIPT"
grep -Fq -- 'VISAVOICE_TEST_PASSWORD=${HARNESS_ARJUN_PASSWORD_SECRET}:latest' "$DEPLOY_SCRIPT"
grep -Fq -- 'VISAVOICE_PRIYA_TEST_PASSWORD=${HARNESS_PRIYA_PASSWORD_SECRET}:latest' "$DEPLOY_SCRIPT"
grep -Fq -- 'VISAVOICE_PRIYA_TEST_EMAIL=${HARNESS_PRIYA_EMAIL}' "$DEPLOY_SCRIPT"
grep -Fq -- 'VISAVOICE_ROHIT_TEST_PASSWORD=${HARNESS_ROHIT_PASSWORD_SECRET}:latest' "$DEPLOY_SCRIPT"
grep -Fq -- 'VISAVOICE_ROHIT_TEST_EMAIL=${HARNESS_ROHIT_EMAIL}' "$DEPLOY_SCRIPT"
grep -Fq -- 'FIREBASE_WEB_API_KEY=firebase-web-api-key:latest' "$DEPLOY_SCRIPT"
grep -Fq -- '--invoker-iam-check' "$DEPLOY_SCRIPT"
grep -Fq -- 'WORKER_OIDC_AUDIENCE=${worker_url}' "$DEPLOY_SCRIPT"
grep -Fq -- 'service-${number}@gcp-sa-cloudtasks.iam.gserviceaccount.com' "$SCRIPT_DIR/bootstrap.sh"
grep -Fq -- 'roles/iam.serviceAccountTokenCreator' "$SCRIPT_DIR/bootstrap.sh"
grep -Fq -- 'resourcemanager.projects.getIamPolicy' "$SCRIPT_DIR/bootstrap.sh"
grep -Fq -- 'iam.serviceAccounts.getIamPolicy' "$SCRIPT_DIR/verify.sh"
grep -Fq -- 'Cloud Tasks service agent cannot mint worker OIDC tokens' "$SCRIPT_DIR/verify.sh"
grep -Fq -- 'API runtime cannot read user documents for signed previews' "$SCRIPT_DIR/verify.sh"
grep -Fq -- 'VERIFY_MODE=predeploy' "$SCRIPT_DIR/verify.sh"
grep -Fq -- 'infra/gcp/verify.sh --predeploy' "$SCRIPT_DIR/../../.github/workflows/deploy.yml"
grep -Fq -- 'gcloud secrets versions access latest' "$CONFIGURE_SCRIPT"
grep -Fq -- 'touch "$auth_config"' "$CONFIGURE_SCRIPT"
grep -Fq -- 'harness_priya_password_secret' "$CONFIGURE_SCRIPT"
grep -Fq -- 'harness_rohit_password_secret' "$CONFIGURE_SCRIPT"
for password_secret in arjun priya rohit fresh superadmin; do
  grep -Fq -- "visavoice-test-${password_secret}-password" \
    "$SCRIPT_DIR/../../assets/mock-profiles/manifest.json"
done
if grep -Fq -- 'FIREBASE_ADMIN_CREDENTIALS_JSON=' "$DEPLOY_SCRIPT"; then
  printf '%s\n' 'Deploy still maps long-lived Firebase Admin credentials.' >&2
  exit 1
fi
if grep -Eq 'VOICE_HARNESS_(USER|ORG)_ID|VISAVOICE_TEST_TOKEN' "$DEPLOY_SCRIPT"; then
  printf '%s\n' 'Deploy still maps a deprecated harness identity or token.' >&2
  exit 1
fi

printf '%s\n' 'Firebase runtime plan and deployment contracts passed.'
