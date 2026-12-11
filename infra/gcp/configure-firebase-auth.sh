#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/gcp/common.sh
source "$SCRIPT_DIR/common.sh" "$@"

usage() {
  cat <<'EOF'
Usage: infra/gcp/configure-firebase-auth.sh [--plan|--apply] [--config PATH]

Without an explicit mode, --plan is used. Plan mode is read-only and reports
the current Firebase Authentication contract. Apply mode reconciles it.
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

FIREBASE_API_BASE="${FIREBASE_API_BASE:-https://firebase.googleapis.com}"
IDENTITY_TOOLKIT_API_BASE="${IDENTITY_TOOLKIT_API_BASE:-https://identitytoolkit.googleapis.com}"
WEB_APP_DISPLAY_NAME="${WEB_APP_DISPLAY_NAME:-VisaVoice Web}"

require_command gcloud
require_command curl
require_command python3
assert_expected_project

if [[ "$APPLY" == "true" ]]; then
  gcloud services enable \
    firebase.googleapis.com \
    identitytoolkit.googleapis.com \
    --project="$GCP_PROJECT_ID" \
    --quiet >/dev/null 2>&1
else
  print_command gcloud services enable \
    firebase.googleapis.com \
    identitytoolkit.googleapis.com \
    --project="$GCP_PROJECT_ID"
fi

ACCESS_TOKEN="$(gcloud auth print-access-token)"
[[ -n "$ACCESS_TOKEN" ]] || die 'The active gcloud identity returned an empty access token.'

work_dir="$(mktemp -d)"
cleanup() {
  rm -rf "$work_dir"
  unset ACCESS_TOKEN
}
trap cleanup EXIT
chmod 700 "$work_dir"

api_request() {
  local method="$1"
  local url="$2"
  local output_file="$3"
  local body_file="${4:-}"
  local http_code
  if [[ -n "$body_file" ]]; then
    http_code="$(curl \
      --silent \
      --show-error \
      --request "$method" \
      --header "Authorization: Bearer ${ACCESS_TOKEN}" \
      --header "X-Goog-User-Project: ${GCP_PROJECT_ID}" \
      --header 'Content-Type: application/json' \
      --data-binary "@${body_file}" \
      --output "$output_file" \
      --write-out '%{http_code}' \
      "$url")"
  else
    http_code="$(curl \
      --silent \
      --show-error \
      --request "$method" \
      --header "Authorization: Bearer ${ACCESS_TOKEN}" \
      --header "X-Goog-User-Project: ${GCP_PROJECT_ID}" \
      --header 'Content-Type: application/json' \
      --output "$output_file" \
      --write-out '%{http_code}' \
      "$url")"
  fi
  printf '%s\n' "$http_code"
}

require_status() {
  local actual="$1"
  local expected="$2"
  local operation="$3"
  [[ "$actual" == "$expected" ]] || \
    die "$operation returned HTTP $actual; response body suppressed."
}

read_config_metrics() {
  local path="$1"
  python3 - "$path" "$GCP_PROJECT_ID" <<'PY'
import json
import sys

path, project_id = sys.argv[1:]
with open(path, encoding="utf-8") as source:
    config = json.load(source)

email = config.get("signIn", {}).get("email", {})
phone = config.get("signIn", {}).get("phoneNumber", {})
test_phones = phone.get("testPhoneNumbers", {})
sms_region_config = config.get("smsRegionConfig", {})
if not isinstance(sms_region_config, dict):
    sms_region_config = {}
allowlist_only = sms_region_config.get("allowlistOnly", {})
if not isinstance(allowlist_only, dict):
    allowlist_only = {}
allowed_sms_regions = {
    region
    for region in allowlist_only.get("allowedRegions", [])
    if isinstance(region, str) and region
}
required_test_phones = {
    "+919999990101": "101101",
    "+919999990102": "102102",
    "+919999990103": "103103",
    "+919999990104": "104104",
}
domains = config.get("authorizedDomains", [])
required_domains = {
    "localhost",
    "127.0.0.1",
    f"{project_id}.firebaseapp.com",
    f"{project_id}.web.app",
    "203-0-113-10.sslip.io",
}

email_enabled = email.get("enabled") is True and email.get("passwordRequired") is True
phone_enabled = phone.get("enabled") is True
test_phones_configured = all(test_phones.get(number) == code for number, code in required_test_phones.items())
required_sms_regions_configured = "IN" in allowed_sms_regions
domains_configured = required_domains.issubset(domains)
changes_required = not all(
    (
        email_enabled,
        phone_enabled,
        test_phones_configured,
        required_sms_regions_configured,
        domains_configured,
    )
)

print(
    "\t".join(
        (
            str(email_enabled).lower(),
            str(phone_enabled).lower(),
            str(test_phones_configured).lower(),
            str(len(test_phones)),
            str(required_sms_regions_configured).lower(),
            str(len(allowed_sms_regions)),
            str(domains_configured).lower(),
            str(len(domains)),
            str(changes_required).lower(),
        )
    )
)
PY
}

read_google_enabled() {
  local path="$1"
  python3 - "$path" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    provider = json.load(source)
print(str(provider.get("enabled") is True).lower())
PY
}

read_web_app_metrics() {
  local path="$1"
  python3 - "$path" "$WEB_APP_DISPLAY_NAME" <<'PY'
import json
import sys

path, display_name = sys.argv[1:]
with open(path, encoding="utf-8") as source:
    response = json.load(source)
matches = [
    app for app in response.get("apps", [])
    if app.get("state", "ACTIVE") == "ACTIVE" and app.get("displayName") == display_name
]
app_id = matches[0].get("appId", "") if len(matches) == 1 else ""
print(f"{len(matches)}\t{app_id}")
PY
}

wait_firebase_operation() {
  local response_file="$1"
  local operation_label="$2"
  local attempt operation_metrics operation_done operation_name has_error operation_file operation_status
  for attempt in $(seq 1 30); do
    operation_metrics="$(python3 - "$response_file" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    operation = json.load(source)
print(
    "\t".join(
        (
            str(operation.get("done") is True).lower(),
            operation.get("name", ""),
            str("error" in operation).lower(),
        )
    )
)
PY
)"
    IFS=$'\t' read -r operation_done operation_name has_error <<<"$operation_metrics"
    [[ "$has_error" == "false" ]] || \
      die "$operation_label failed; operation error details suppressed."
    if [[ "$operation_done" == "true" ]]; then
      return
    fi
    [[ -n "$operation_name" ]] || die "$operation_label returned an unnamed operation."
    sleep 1
    operation_file="$work_dir/operation-${attempt}.json"
    operation_status="$(api_request GET \
      "$FIREBASE_API_BASE/v1beta1/$operation_name" \
      "$operation_file")"
    require_status "$operation_status" 200 "$operation_label operation lookup"
    response_file="$operation_file"
  done
  die "$operation_label did not complete within 30 seconds."
}

write_desired_identity_config() {
  local current_file="$1"
  local desired_file="$2"
  python3 - "$current_file" "$desired_file" "$GCP_PROJECT_ID" <<'PY'
import json
import sys

current_path, desired_path, project_id = sys.argv[1:]
with open(current_path, encoding="utf-8") as source:
    current = json.load(source)

test_phones = dict(current.get("signIn", {}).get("phoneNumber", {}).get("testPhoneNumbers", {}))
test_phones.update(
    {
        "+919999990101": "101101",
        "+919999990102": "102102",
        "+919999990103": "103103",
        "+919999990104": "104104",
    }
)
sms_region_config = current.get("smsRegionConfig", {})
if not isinstance(sms_region_config, dict):
    sms_region_config = {}
allowlist_only = sms_region_config.get("allowlistOnly", {})
if not isinstance(allowlist_only, dict):
    allowlist_only = {}
allowed_sms_regions = {
    region
    for region in allowlist_only.get("allowedRegions", [])
    if isinstance(region, str) and region
}
allowed_sms_regions.add("IN")
domains = set(current.get("authorizedDomains", []))
domains.update(
    {
        "localhost",
        "127.0.0.1",
        f"{project_id}.firebaseapp.com",
        f"{project_id}.web.app",
        "203-0-113-10.sslip.io",
    }
)

desired = {
    "name": f"projects/{project_id}/config",
    "signIn": {
        "email": {"enabled": True, "passwordRequired": True},
        "phoneNumber": {"enabled": True, "testPhoneNumbers": dict(sorted(test_phones.items()))},
    },
    "smsRegionConfig": {
        "allowlistOnly": {"allowedRegions": sorted(allowed_sms_regions)},
    },
    "authorizedDomains": sorted(domains),
}
with open(desired_path, "w", encoding="utf-8") as destination:
    json.dump(desired, destination, separators=(",", ":"), sort_keys=True)
PY
  chmod 600 "$desired_file"
}

project_file="$work_dir/firebase-project.json"
project_status="$(api_request GET \
  "$FIREBASE_API_BASE/v1beta1/projects/$GCP_PROJECT_ID" \
  "$project_file")"
case "$project_status" in
  200)
    firebase_project_initialized=true
    ;;
  404)
    firebase_project_initialized=false
    log 'Would add Firebase resources to the existing Google Cloud project.'
    ;;
  *)
    die "Firebase project lookup returned HTTP $project_status; response body suppressed."
    ;;
esac

config_file="$work_dir/identity-config.json"
config_status="$(api_request GET \
  "$IDENTITY_TOOLKIT_API_BASE/v2/projects/$GCP_PROJECT_ID/config" \
  "$config_file")"
case "$config_status" in
  200)
    identity_config_initialized=true
    ;;
  404)
    identity_config_initialized=false
    printf '%s' '{}' >"$config_file"
    log 'Would initialize Identity Platform or Firebase Authentication.'
    ;;
  *)
    die "Identity configuration lookup returned HTTP $config_status; response body suppressed."
    ;;
esac

config_metrics="$(read_config_metrics "$config_file")"
IFS=$'\t' read -r \
  email_password_enabled \
  phone_enabled \
  required_test_phones_configured \
  test_phone_count \
  required_sms_regions_configured \
  sms_allowed_region_count \
  required_authorized_domains_configured \
  authorized_domain_count \
  config_changes_required <<<"$config_metrics"

if [[ "$config_changes_required" == "true" ]]; then
  if [[ "$APPLY" == "true" ]]; then
    log 'Reconciling email/password, phone authentication, test phones, SMS regions, and authorized domains.'
  else
    log 'Would enable email/password and phone authentication, reconcile test phones and SMS regions, and merge authorized domains.'
  fi
fi

google_file="$work_dir/google-provider.json"
google_status="$(api_request GET \
  "$IDENTITY_TOOLKIT_API_BASE/v2/projects/$GCP_PROJECT_ID/defaultSupportedIdpConfigs/google.com" \
  "$google_file")"
case "$google_status" in
  200)
    google_provider_enabled="$(read_google_enabled "$google_file")"
    ;;
  404)
    google_provider_enabled=false
    ;;
  *)
    die "Google provider lookup returned HTTP $google_status; response body suppressed."
    ;;
esac
google_provider_preserved=true

web_apps_file="$work_dir/web-apps.json"
web_apps_status="$(api_request GET \
  "$FIREBASE_API_BASE/v1beta1/projects/$GCP_PROJECT_ID/webApps?pageSize=100" \
  "$web_apps_file")"
case "$web_apps_status" in
  200)
    web_app_metrics="$(read_web_app_metrics "$web_apps_file")"
    ;;
  404)
    [[ "$firebase_project_initialized" == "false" ]] || \
      die 'Firebase Web App lookup returned HTTP 404 for an initialized Firebase project.'
    web_app_metrics=$'0\t'
    ;;
  *)
    die "Firebase Web App lookup returned HTTP $web_apps_status; response body suppressed."
    ;;
esac
IFS=$'\t' read -r visavoice_web_app_count visavoice_web_app_id <<<"$web_app_metrics"
[[ "$visavoice_web_app_count" -le 1 ]] || \
  die "Found $visavoice_web_app_count active Web Apps named '$WEB_APP_DISPLAY_NAME'; refusing destructive deduplication."
if [[ "$visavoice_web_app_count" == "0" ]]; then
  log "Would create the single Firebase Web App named '$WEB_APP_DISPLAY_NAME'."
fi

project_has_binding() {
  local member="$1"
  local role="$2"
  local existing
  existing="$(gcloud projects get-iam-policy "$GCP_PROJECT_ID" \
    --project="$GCP_PROJECT_ID" \
    --flatten='bindings[].members' \
    --filter="bindings.role:${role} AND bindings.members:${member}" \
    --format='value(bindings.role)' 2>/dev/null || true)"
  [[ "$existing" == "$role" ]]
}

deployer_member="serviceAccount:${DEPLOYER_SERVICE_ACCOUNT}"
if project_has_binding "$deployer_member" roles/firebase.viewer; then
  deployer_firebase_viewer=true
else
  deployer_firebase_viewer=false
fi
if project_has_binding "$deployer_member" roles/identitytoolkit.viewer; then
  deployer_identitytoolkit_viewer=true
else
  deployer_identitytoolkit_viewer=false
fi

ensure_project_iam_binding "$deployer_member" roles/firebase.viewer >/dev/null
ensure_project_iam_binding "$deployer_member" roles/identitytoolkit.viewer >/dev/null

configuration_changes_required=false
for desired in \
  "$firebase_project_initialized" \
  "$identity_config_initialized" \
  "$email_password_enabled" \
  "$phone_enabled" \
  "$required_test_phones_configured" \
  "$required_sms_regions_configured" \
  "$required_authorized_domains_configured" \
  "$google_provider_preserved" \
  "$deployer_firebase_viewer" \
  "$deployer_identitytoolkit_viewer"; do
  if [[ "$desired" != "true" ]]; then
    configuration_changes_required=true
  fi
done
if [[ "$visavoice_web_app_count" != "1" ]]; then
  configuration_changes_required=true
fi

if [[ "$APPLY" == "true" ]]; then
  empty_request="$work_dir/empty-request.json"
  printf '%s' '{}' >"$empty_request"
  chmod 600 "$empty_request"

  if [[ "$firebase_project_initialized" == "false" ]]; then
    firebase_operation_file="$work_dir/firebase-add-operation.json"
    firebase_add_status="$(api_request POST \
      "$FIREBASE_API_BASE/v1beta1/projects/$GCP_PROJECT_ID:addFirebase" \
      "$firebase_operation_file" \
      "$empty_request")"
    require_status "$firebase_add_status" 200 'Firebase project initialization'
    wait_firebase_operation "$firebase_operation_file" 'Firebase project initialization'
    firebase_project_initialized=true
  fi

  if [[ "$identity_config_initialized" == "false" ]]; then
    identity_init_file="$work_dir/identity-init.json"
    identity_init_status="$(api_request POST \
      "$IDENTITY_TOOLKIT_API_BASE/v2/projects/$GCP_PROJECT_ID/identityPlatform:initializeAuth" \
      "$identity_init_file" \
      "$empty_request")"
    require_status "$identity_init_status" 200 'Identity Platform initialization'
    identity_config_initialized=true
  fi

  if [[ "$config_changes_required" == "true" ]]; then
    desired_config_file="$work_dir/desired-identity-config.json"
    write_desired_identity_config "$config_file" "$desired_config_file"
    config_patch_file="$work_dir/config-patch-response.json"
    config_patch_status="$(api_request PATCH \
      "$IDENTITY_TOOLKIT_API_BASE/v2/projects/$GCP_PROJECT_ID/config?updateMask=signIn.email.enabled%2CsignIn.email.passwordRequired%2CsignIn.phoneNumber.enabled%2CsignIn.phoneNumber.testPhoneNumbers%2CsmsRegionConfig%2CauthorizedDomains" \
      "$config_patch_file" \
      "$desired_config_file")"
    require_status "$config_patch_status" 200 'Identity configuration update'
  fi

  final_config_status="$(api_request GET \
    "$IDENTITY_TOOLKIT_API_BASE/v2/projects/$GCP_PROJECT_ID/config" \
    "$config_file")"
  require_status "$final_config_status" 200 'Identity configuration verification'
  config_metrics="$(read_config_metrics "$config_file")"
  IFS=$'\t' read -r \
    email_password_enabled \
    phone_enabled \
    required_test_phones_configured \
    test_phone_count \
    required_sms_regions_configured \
    sms_allowed_region_count \
    required_authorized_domains_configured \
    authorized_domain_count \
    config_changes_required <<<"$config_metrics"

  if [[ "$visavoice_web_app_count" == "0" ]]; then
    web_app_request="$work_dir/web-app-request.json"
    python3 - "$web_app_request" "$WEB_APP_DISPLAY_NAME" <<'PY'
import json
import sys

path, display_name = sys.argv[1:]
with open(path, "w", encoding="utf-8") as destination:
    json.dump({"displayName": display_name}, destination, separators=(",", ":"))
PY
    chmod 600 "$web_app_request"
    web_app_operation_file="$work_dir/web-app-operation.json"
    web_app_create_status="$(api_request POST \
      "$FIREBASE_API_BASE/v1beta1/projects/$GCP_PROJECT_ID/webApps" \
      "$web_app_operation_file" \
      "$web_app_request")"
    require_status "$web_app_create_status" 200 'Firebase Web App creation'
    wait_firebase_operation "$web_app_operation_file" 'Firebase Web App creation'
  fi

  web_apps_status="$(api_request GET \
    "$FIREBASE_API_BASE/v1beta1/projects/$GCP_PROJECT_ID/webApps?pageSize=100" \
    "$web_apps_file")"
  require_status "$web_apps_status" 200 'Firebase Web App verification'
  web_app_metrics="$(read_web_app_metrics "$web_apps_file")"
  IFS=$'\t' read -r visavoice_web_app_count visavoice_web_app_id <<<"$web_app_metrics"
  [[ "$visavoice_web_app_count" == "1" ]] || \
    die "Expected exactly one active Web App named '$WEB_APP_DISPLAY_NAME', found $visavoice_web_app_count."

  final_google_file="$work_dir/google-provider-final.json"
  final_google_status="$(api_request GET \
    "$IDENTITY_TOOLKIT_API_BASE/v2/projects/$GCP_PROJECT_ID/defaultSupportedIdpConfigs/google.com" \
    "$final_google_file")"
  case "$final_google_status" in
    200)
      final_google_provider_enabled="$(read_google_enabled "$final_google_file")"
      ;;
    404)
      final_google_provider_enabled=false
      ;;
    *)
      die "Final Google provider lookup returned HTTP $final_google_status; response body suppressed."
      ;;
  esac
  if [[ "$google_provider_enabled" == "true" && "$final_google_provider_enabled" != "true" ]]; then
    die 'Google sign-in was enabled before reconciliation but is no longer enabled.'
  fi
  google_provider_enabled="$final_google_provider_enabled"
  google_provider_preserved=true

  if project_has_binding "$deployer_member" roles/firebase.viewer; then
    deployer_firebase_viewer=true
  else
    deployer_firebase_viewer=false
  fi
  if project_has_binding "$deployer_member" roles/identitytoolkit.viewer; then
    deployer_identitytoolkit_viewer=true
  else
    deployer_identitytoolkit_viewer=false
  fi

  configuration_changes_required=false
  for desired in \
    "$firebase_project_initialized" \
    "$identity_config_initialized" \
    "$email_password_enabled" \
    "$phone_enabled" \
    "$required_test_phones_configured" \
    "$required_sms_regions_configured" \
    "$required_authorized_domains_configured" \
    "$google_provider_preserved" \
    "$deployer_firebase_viewer" \
    "$deployer_identitytoolkit_viewer"; do
    if [[ "$desired" != "true" ]]; then
      configuration_changes_required=true
    fi
  done
  if [[ "$visavoice_web_app_count" != "1" ]]; then
    configuration_changes_required=true
  fi
  [[ "$configuration_changes_required" == "false" ]] || \
    die 'Firebase Authentication reconciliation did not satisfy the required contract.'
fi

python3 - \
  "$GCP_PROJECT_ID" \
  "$APPLY" \
  "$firebase_project_initialized" \
  "$identity_config_initialized" \
  "$email_password_enabled" \
  "$phone_enabled" \
  "$required_test_phones_configured" \
  "$test_phone_count" \
  "$required_sms_regions_configured" \
  "$sms_allowed_region_count" \
  "$required_authorized_domains_configured" \
  "$authorized_domain_count" \
  "$google_provider_enabled" \
  "$google_provider_preserved" \
  "$visavoice_web_app_count" \
  "$visavoice_web_app_id" \
  "$deployer_firebase_viewer" \
  "$deployer_identitytoolkit_viewer" \
  "$configuration_changes_required" <<'PY'
import json
import sys

(
    project_id,
    apply_mode,
    firebase_initialized,
    identity_initialized,
    email_enabled,
    phone_enabled,
    test_phones_configured,
    test_phone_count,
    sms_regions_configured,
    sms_allowed_region_count,
    domains_configured,
    domain_count,
    google_enabled,
    google_preserved,
    web_app_count,
    web_app_id,
    firebase_viewer,
    identity_viewer,
    changes_required,
) = sys.argv[1:]

as_bool = lambda value: value == "true"
print(
    json.dumps(
        {
            "project_id": project_id,
            "apply_mode": as_bool(apply_mode),
            "firebase_project_initialized": as_bool(firebase_initialized),
            "identity_config_initialized": as_bool(identity_initialized),
            "email_password_enabled": as_bool(email_enabled),
            "phone_enabled": as_bool(phone_enabled),
            "required_test_phones_configured": as_bool(test_phones_configured),
            "test_phone_count": int(test_phone_count),
            "required_sms_regions_configured": as_bool(sms_regions_configured),
            "sms_allowed_region_count": int(sms_allowed_region_count),
            "required_authorized_domains_configured": as_bool(domains_configured),
            "authorized_domain_count": int(domain_count),
            "google_provider_enabled": as_bool(google_enabled),
            "google_provider_preserved": as_bool(google_preserved),
            "visavoice_web_app_count": int(web_app_count),
            "visavoice_web_app_id": web_app_id or None,
            "deployer_firebase_viewer": as_bool(firebase_viewer),
            "deployer_identitytoolkit_viewer": as_bool(identity_viewer),
            "configuration_changes_required": as_bool(changes_required),
        },
        sort_keys=True,
    )
)
PY
