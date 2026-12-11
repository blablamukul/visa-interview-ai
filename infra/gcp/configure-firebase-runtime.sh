#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/gcp/common.sh
source "$SCRIPT_DIR/common.sh" "$@"

usage() {
  cat <<'EOF'
Usage: infra/gcp/configure-firebase-runtime.sh [--plan|--apply] [--config PATH]

Without an explicit mode, --plan is used. The command reconciles keyless
Firebase runtime IAM, the isolated seed identity, and non-exported test-account
secrets. Secret payloads are never printed or placed in command arguments.
EOF
}

while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --plan)
      APPLY=false
      shift
      ;;
    --apply)
      APPLY=true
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

require_command gcloud
require_command python3
assert_expected_project

FIREBASE_API_BASE="${FIREBASE_API_BASE:-https://firebase.googleapis.com}"

manifest_path="$REPO_ROOT/assets/mock-profiles/manifest.json"
[[ -f "$manifest_path" ]] || die "Firebase fixture manifest is missing: $manifest_path"

fixture_contract="$(python3 - "$manifest_path" "$GCP_PROJECT_ID" <<'PY'
import json
import sys

path, expected_project = sys.argv[1:]
with open(path, encoding="utf-8") as source:
    manifest = json.load(source)

accounts = manifest.get("authentication_fixtures", {}).get("accounts", [])
superadmins = [account for account in accounts if account.get("kind") == "superadmin"]
if len(accounts) != 5 or len(superadmins) != 1:
    raise SystemExit("Firebase fixture manifest must contain five accounts and one superadmin")

admin = superadmins[0]
admin_email = admin.get("email", "").strip()
admin_ref = admin.get("admin_allowlist_secret_ref", "")
if not admin_email or f"projects/{expected_project}/secrets/admin-emails/" not in admin_ref:
    raise SystemExit("Superadmin fixture does not reference the production admin allowlist")

password_secrets = []
profile_password_secrets = {}
for account in accounts:
    reference = account.get("password_secret_ref", "")
    prefix = f"projects/{expected_project}/secrets/"
    suffix = "/versions/latest"
    if not reference.startswith(prefix) or not reference.endswith(suffix):
        raise SystemExit("Firebase password fixture has an unexpected Secret Manager reference")
    password_secrets.append(reference[len(prefix):-len(suffix)])
    profile_slug = account.get("profile_slug")
    if account.get("kind") == "profile" and profile_slug:
        profile_password_secrets[profile_slug] = password_secrets[-1]
if len(set(password_secrets)) != len(password_secrets):
    raise SystemExit("Firebase password fixtures must use distinct secrets")
for required_profile in ("arjun-mehta", "priya-nair", "rohit-sharma"):
    if required_profile not in profile_password_secrets:
        raise SystemExit(f"Firebase fixture manifest is missing {required_profile}")

print("\t".join((
    admin_email,
    ",".join(password_secrets),
    str(len(accounts)),
    profile_password_secrets["arjun-mehta"],
    profile_password_secrets["priya-nair"],
    profile_password_secrets["rohit-sharma"],
)))
PY
)"
IFS=$'\t' read -r admin_email password_secret_csv fixture_count \
  harness_arjun_password_secret harness_priya_password_secret \
  harness_rohit_password_secret <<<"$fixture_contract"
IFS=',' read -r -a password_secrets <<<"$password_secret_csv"
[[ "${#password_secrets[@]}" -eq 5 ]] || die 'Expected five Firebase password secrets.'

for account in "$FRONTEND_RUNTIME_SA" "$API_RUNTIME_SA" "$REALTIME_RUNTIME_SA" "$WORKER_RUNTIME_SA" \
  "$MIGRATOR_RUNTIME_SA" "$VOICE_HARNESS_RUNTIME_SA" "$TASKS_SERVICE_ACCOUNT" \
  "$DEPLOYER_SERVICE_ACCOUNT"; do
  [[ "$SEED_RUNTIME_SA" != "$account" ]] || \
    die 'SEED_RUNTIME_SA_NAME must resolve to a dedicated service account.'
done

ensure_seed_service_account() {
  if resource_exists gcloud iam service-accounts describe "$SEED_RUNTIME_SA" \
    --project="$GCP_PROJECT_ID"; then
    return
  fi
  run_mutation gcloud iam service-accounts create "$SEED_RUNTIME_SA_NAME" \
    --project="$GCP_PROJECT_ID" \
    --display-name='VisaVoice Firebase and specimen seed runtime'
}

ensure_runtime_secret_bindings() {
  local secret_name
  for secret_name in database-url redis-url google-api-key azure-openai-endpoint \
    azure-openai-api-key azure-openai-deployments admin-emails; do
    ensure_secret_accessor_binding "$secret_name" "$API_RUNTIME_SA"
  done
  for secret_name in database-url redis-url google-api-key azure-openai-endpoint \
    azure-openai-api-key azure-openai-deployments; do
    ensure_secret_accessor_binding "$secret_name" "$REALTIME_RUNTIME_SA"
    ensure_secret_accessor_binding "$secret_name" "$WORKER_RUNTIME_SA"
  done
  ensure_secret_accessor_binding database-url "$MIGRATOR_RUNTIME_SA"
  ensure_secret_accessor_binding database-url "$VOICE_HARNESS_RUNTIME_SA"
  ensure_secret_accessor_binding redis-url "$VOICE_HARNESS_RUNTIME_SA"
}

remove_broad_secret_access() {
  local seen='' account
  for account in "$FRONTEND_RUNTIME_SA" "$API_RUNTIME_SA" "$REALTIME_RUNTIME_SA" "$WORKER_RUNTIME_SA" \
    "$MIGRATOR_RUNTIME_SA" "$SEED_RUNTIME_SA" "$VOICE_HARNESS_RUNTIME_SA" \
    "$TASKS_SERVICE_ACCOUNT" "$DEPLOYER_SERVICE_ACCOUNT"; do
    if [[ " $seen " == *" $account "* ]]; then
      continue
    fi
    seen+=" $account"
    remove_project_iam_binding_if_present \
      "serviceAccount:${account}" roles/secretmanager.secretAccessor
  done
}

remove_legacy_credential_access() {
  local seen='' account
  if ! resource_exists gcloud secrets describe firebase-admin-credentials \
    --project="$GCP_PROJECT_ID"; then
    return
  fi
  for account in "$FRONTEND_RUNTIME_SA" "$API_RUNTIME_SA" "$REALTIME_RUNTIME_SA" "$WORKER_RUNTIME_SA" \
    "$MIGRATOR_RUNTIME_SA" "$SEED_RUNTIME_SA" "$VOICE_HARNESS_RUNTIME_SA" \
    "$TASKS_SERVICE_ACCOUNT" "$DEPLOYER_SERVICE_ACCOUNT"; do
    if [[ " $seen " == *" $account "* ]]; then
      continue
    fi
    seen+=" $account"
    remove_secret_accessor_binding_if_present firebase-admin-credentials "$account"
  done
}

ensure_fixture_secret_versions() {
  ensure_secret_container admin-emails
  if ! enabled_secret_version admin-emails; then
    add_secret_version_if_missing admin-emails "$admin_email"
  elif [[ "$APPLY" == "true" ]]; then
    local current_allowlist merged_allowlist
    current_allowlist="$(gcloud secrets versions access latest \
      --project="$GCP_PROJECT_ID" \
      --secret=admin-emails)"
    merged_allowlist="$(python3 -c '
import re
import sys

required = sys.argv[1].strip().casefold()
source = sys.stdin.read()
emails = [item.strip().casefold() for item in re.split(r"[,\r\n]+", source) if item.strip()]
if required not in emails:
    emails.append(required)
print(",".join(dict.fromkeys(emails)), end="")
' "$admin_email" <<<"$current_allowlist")"
    if [[ "$current_allowlist" != "$merged_allowlist" ]]; then
      run_mutation_with_input "$merged_allowlist" \
        gcloud secrets versions add admin-emails \
          --project="$GCP_PROJECT_ID" \
          --data-file=- >/dev/null
    fi
    unset current_allowlist merged_allowlist
  fi

  local secret_name generated_password
  for secret_name in "${password_secrets[@]}"; do
    ensure_secret_container "$secret_name"
    if ! enabled_secret_version "$secret_name"; then
      generated_password="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32), end="")')"
      add_secret_version_if_missing "$secret_name" "$generated_password"
      unset generated_password
    fi
  done
}

ensure_firebase_web_api_key() {
  ensure_secret_container firebase-web-api-key
  if enabled_secret_version firebase-web-api-key; then
    return
  fi
  if [[ "$APPLY" != "true" ]]; then
    print_command gcloud secrets versions add firebase-web-api-key \
      --project="$GCP_PROJECT_ID" --data-file=-
    return
  fi

  require_command curl
  local work_dir auth_config apps_file config_file access_token app_id http_code api_key
  work_dir="$(mktemp -d)"
  trap 'rm -rf "${work_dir:-}"' RETURN
  chmod 700 "$work_dir"
  auth_config="$work_dir/curl.conf"
  apps_file="$work_dir/apps.json"
  config_file="$work_dir/config.json"
  touch "$auth_config"
  chmod 600 "$auth_config"
  access_token="$(gcloud auth print-access-token)"
  [[ -n "$access_token" ]] || die 'gcloud returned an empty Firebase access token.'
  printf 'header = "Authorization: Bearer %s"\nheader = "X-Goog-User-Project: %s"\n' \
    "$access_token" "$GCP_PROJECT_ID" >"$auth_config"
  unset access_token

  http_code="$(curl --silent --show-error --config "$auth_config" \
    --output "$apps_file" --write-out '%{http_code}' \
    "$FIREBASE_API_BASE/v1beta1/projects/${GCP_PROJECT_ID}/webApps?pageSize=100")"
  [[ "$http_code" == "200" ]] || {
    rm -rf "$work_dir"
    die "Firebase Web App listing returned HTTP $http_code; response body suppressed."
  }
  app_id="$(python3 - "$apps_file" "$FIREBASE_WEB_APP_DISPLAY_NAME" <<'PY'
import json
import sys

path, display_name = sys.argv[1:]
with open(path, encoding="utf-8") as source:
    apps = json.load(source).get("apps", [])
matches = [
    app
    for app in apps
    if app.get("state", "ACTIVE") == "ACTIVE" and app.get("displayName") == display_name
]
if len(matches) != 1:
    raise SystemExit("Expected exactly one active VisaVoice Firebase Web App")
print(matches[0].get("appId", ""))
PY
)"
  [[ -n "$app_id" ]] || {
    rm -rf "$work_dir"
    die 'Firebase Web App did not report an app ID.'
  }
  http_code="$(curl --silent --show-error --config "$auth_config" \
    --output "$config_file" --write-out '%{http_code}' \
    "$FIREBASE_API_BASE/v1beta1/projects/${GCP_PROJECT_ID}/webApps/${app_id}/config")"
  [[ "$http_code" == "200" ]] || {
    rm -rf "$work_dir"
    die "Firebase Web SDK config returned HTTP $http_code; response body suppressed."
  }
  api_key="$(python3 - "$config_file" "$GCP_PROJECT_ID" <<'PY'
import json
import sys

path, expected_project = sys.argv[1:]
with open(path, encoding="utf-8") as source:
    config = json.load(source)
if config.get("projectId") != expected_project or not config.get("apiKey"):
    raise SystemExit("Firebase Web SDK config is incomplete or belongs to another project")
print(config["apiKey"], end="")
PY
)"
  add_secret_version_if_missing firebase-web-api-key "$api_key"
  unset api_key
  rm -rf "$work_dir"
  trap - RETURN
}

ensure_firebase_iam() {
  local seen='' account
  for account in "$API_RUNTIME_SA" "$REALTIME_RUNTIME_SA"; do
    if [[ " $seen " == *" $account "* ]]; then
      continue
    fi
    seen+=" $account"
    ensure_project_iam_binding "serviceAccount:${account}" roles/firebaseauth.viewer
  done

  seen=''
  for account in "$FRONTEND_RUNTIME_SA" "$API_RUNTIME_SA" "$REALTIME_RUNTIME_SA" "$WORKER_RUNTIME_SA" \
    "$MIGRATOR_RUNTIME_SA" "$VOICE_HARNESS_RUNTIME_SA" "$TASKS_SERVICE_ACCOUNT" \
    "$DEPLOYER_SERVICE_ACCOUNT"; do
    if [[ " $seen " == *" $account "* ]]; then
      continue
    fi
    seen+=" $account"
    remove_project_iam_binding_if_present \
      "serviceAccount:${account}" roles/firebaseauth.admin
  done

  ensure_project_iam_binding "serviceAccount:${SEED_RUNTIME_SA}" roles/firebaseauth.admin
  ensure_project_iam_binding "serviceAccount:${SEED_RUNTIME_SA}" roles/cloudsql.client
  ensure_project_iam_binding "serviceAccount:${SEED_RUNTIME_SA}" roles/logging.logWriter
  ensure_project_iam_binding "serviceAccount:${SEED_RUNTIME_SA}" roles/monitoring.metricWriter
  ensure_project_iam_binding "serviceAccount:${SEED_RUNTIME_SA}" roles/cloudtrace.agent
  ensure_service_account_user_binding \
    "$SEED_RUNTIME_SA" "serviceAccount:${DEPLOYER_SERVICE_ACCOUNT}"
}

ensure_seed_data_access() {
  local secret_name
  ensure_secret_accessor_binding database-url "$SEED_RUNTIME_SA"
  ensure_secret_accessor_binding google-api-key "$SEED_RUNTIME_SA"
  for secret_name in "${password_secrets[@]}"; do
    ensure_secret_accessor_binding "$secret_name" "$SEED_RUNTIME_SA"
    if [[ "$secret_name" == "$harness_arjun_password_secret" || \
      "$secret_name" == "$harness_priya_password_secret" || \
      "$secret_name" == "$harness_rohit_password_secret" ]]; then
      ensure_secret_accessor_binding "$secret_name" "$VOICE_HARNESS_RUNTIME_SA"
    else
      remove_secret_accessor_binding_if_present "$secret_name" "$VOICE_HARNESS_RUNTIME_SA"
    fi
  done
  ensure_bucket_binding "$USER_DOCS_BUCKET" "$SEED_RUNTIME_SA" roles/storage.objectAdmin
  ensure_secret_accessor_binding firebase-web-api-key "$VOICE_HARNESS_RUNTIME_SA"
}

project_role_present() {
  local account="$1"
  local role="$2"
  local observed
  observed="$(gcloud projects get-iam-policy "$GCP_PROJECT_ID" \
    --project="$GCP_PROJECT_ID" \
    --flatten='bindings[].members' \
    --filter="bindings.role:${role} AND bindings.members:serviceAccount:${account}" \
    --format='value(bindings.role)' 2>/dev/null || true)"
  [[ "$observed" == "$role" ]]
}

ensure_seed_service_account
ensure_fixture_secret_versions
ensure_firebase_web_api_key
ensure_runtime_secret_bindings
remove_broad_secret_access
remove_legacy_credential_access
ensure_firebase_iam
ensure_seed_data_access

admin_secret_ready=false
firebase_web_api_key_ready=false
password_versions_ready=0
runtime_viewer_ready=false
seed_admin_ready=false
shared_admin_absent=true
if enabled_secret_version admin-emails; then
  admin_secret_ready=true
fi
if enabled_secret_version firebase-web-api-key; then
  firebase_web_api_key_ready=true
fi
for secret_name in "${password_secrets[@]}"; do
  if enabled_secret_version "$secret_name"; then
    ((password_versions_ready += 1))
  fi
done
if project_role_present "$API_RUNTIME_SA" roles/firebaseauth.viewer && \
  project_role_present "$REALTIME_RUNTIME_SA" roles/firebaseauth.viewer; then
  runtime_viewer_ready=true
fi
if project_role_present "$SEED_RUNTIME_SA" roles/firebaseauth.admin; then
  seed_admin_ready=true
fi
for account in "$FRONTEND_RUNTIME_SA" "$API_RUNTIME_SA" "$REALTIME_RUNTIME_SA" "$WORKER_RUNTIME_SA" \
  "$MIGRATOR_RUNTIME_SA" "$VOICE_HARNESS_RUNTIME_SA" "$TASKS_SERVICE_ACCOUNT" \
  "$DEPLOYER_SERVICE_ACCOUNT"; do
  if project_role_present "$account" roles/firebaseauth.admin; then
    shared_admin_absent=false
    break
  fi
done

python3 - "$GCP_PROJECT_ID" "$APPLY" "$fixture_count" "$admin_secret_ready" \
  "$firebase_web_api_key_ready" \
  "$password_versions_ready" "$runtime_viewer_ready" "$seed_admin_ready" \
  "$shared_admin_absent" <<'PY'
import json
import sys

(
    project_id,
    apply_mode,
    fixture_count,
    admin_secret_ready,
    firebase_web_api_key_ready,
    password_versions_ready,
    runtime_viewer_ready,
    seed_admin_ready,
    shared_admin_absent,
) = sys.argv[1:]
result = {
    "project_id": project_id,
    "apply_mode": apply_mode == "true",
    "firebase_fixture_count": int(fixture_count),
    "admin_email_secret_ready": admin_secret_ready == "true",
    "firebase_web_api_key_secret_ready": firebase_web_api_key_ready == "true",
    "password_secret_versions_ready": int(password_versions_ready),
    "runtime_firebase_viewer_ready": runtime_viewer_ready == "true",
    "seed_firebase_admin_ready": seed_admin_ready == "true",
    "non_seed_firebase_admin_absent": shared_admin_absent == "true",
}
result["configuration_changes_required"] = not all(
    (
        result["admin_email_secret_ready"],
        result["firebase_web_api_key_secret_ready"],
        result["password_secret_versions_ready"] == result["firebase_fixture_count"],
        result["runtime_firebase_viewer_ready"],
        result["seed_firebase_admin_ready"],
        result["non_seed_firebase_admin_absent"],
    )
)
print(json.dumps(result, sort_keys=True))
PY
