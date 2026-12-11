#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIGURE_SCRIPT="$SCRIPT_DIR/configure-firebase-auth.sh"

help_output="$(bash "$CONFIGURE_SCRIPT" --help)"
grep -Fq -- '--plan' <<<"$help_output"
grep -Fq -- '--apply' <<<"$help_output"
grep -Fq -- 'read-only' <<<"$help_output"

printf '%s\n' 'Firebase Auth bootstrap help contract passed.'

work_dir="$(mktemp -d)"
cleanup() {
  rm -rf "$work_dir"
}
trap cleanup EXIT

fake_bin="$work_dir/bin"
state_dir="$work_dir/state"
mkdir -p "$fake_bin" "$state_dir"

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

if [[ "${1:-}" == "auth" && "${2:-}" == "print-access-token" ]]; then
  printf '%s\n' 'fake-access-token-do-not-print'
  exit 0
fi

if [[ "${1:-}" == "projects" && "${2:-}" == "get-iam-policy" ]]; then
  for role in roles/firebase.viewer roles/identitytoolkit.viewer; do
    if [[ "$*" == *"$role"* && -f "$FAKE_STATE_DIR/${role//\//_}" ]]; then
      printf '%s\n' "$role"
    fi
  done
  exit 0
fi

if [[ "${1:-}" == "projects" && "${2:-}" == "add-iam-policy-binding" ]]; then
  for role in roles/firebase.viewer roles/identitytoolkit.viewer; do
    if [[ "$*" == *"--role=$role"* ]]; then
      : >"$FAKE_STATE_DIR/${role//\//_}"
    fi
  done
  exit 0
fi

if [[ "${1:-}" == "services" && "${2:-}" == "enable" ]]; then
  exit 0
fi

printf 'Unexpected fake gcloud call: %s\n' "$*" >&2
exit 1
EOF
chmod +x "$fake_bin/gcloud"

cat >"$fake_bin/curl" <<'EOF'
#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

method=GET
output_file=''
data_source=''
url=''
user_project_header=false

while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --request)
      method="$2"
      shift 2
      ;;
    --output)
      output_file="$2"
      shift 2
      ;;
    --data-binary)
      data_source="$2"
      shift 2
      ;;
    --header)
      if [[ "$2" == 'X-Goog-User-Project: visavoice-gcp-project' ]]; then
        user_project_header=true
      fi
      shift 2
      ;;
    --write-out)
      shift 2
      ;;
    --silent|--show-error)
      shift
      ;;
    http://*|https://*)
      url="$1"
      shift
      ;;
    *)
      printf 'Unexpected fake curl argument: %s\n' "$1" >&2
      exit 1
      ;;
  esac
done

[[ -n "$output_file" && -n "$url" ]]
[[ "$user_project_header" == "true" ]] || {
  printf '%s\n' 'Missing X-Goog-User-Project header.' >&2
  exit 1
}
printf '%s %s\n' "$method" "$url" >>"$CURL_LOG"

status=200
body='{}'
case "$method $url" in
  "GET https://firebase.googleapis.com/v1beta1/projects/visavoice-gcp-project")
    if [[ "${FAKE_FIREBASE_MISSING:-false}" == "true" && ! -f "$FAKE_STATE_DIR/firebase-initialized" ]]; then
      status=404
      body='{}'
    else
      body='{"projectId":"visavoice-gcp-project","state":"ACTIVE"}'
    fi
    ;;
  "GET https://identitytoolkit.googleapis.com/v2/projects/visavoice-gcp-project/config")
    if [[ "${FAKE_IDENTITY_MISSING:-false}" == "true" && ! -f "$FAKE_STATE_DIR/identity-initialized" ]]; then
      status=404
      body='{}'
    elif [[ -f "$FAKE_STATE_DIR/configured" ]]; then
      body="$(cat "$FAKE_STATE_DIR/configured.json")"
    elif [[ "${FAKE_SMS_ONLY_DRIFT:-false}" == "true" ]]; then
      body='{"name":"projects/visavoice-gcp-project/config","subtype":"FIREBASE_AUTH","signIn":{"email":{"enabled":true,"passwordRequired":true},"phoneNumber":{"enabled":true,"testPhoneNumbers":{"+919999990101":"101101","+919999990102":"102102","+919999990103":"103103","+919999990104":"104104"}}},"smsRegionConfig":{"allowlistOnly":{}},"authorizedDomains":["localhost","127.0.0.1","visavoice-gcp-project.firebaseapp.com","visavoice-gcp-project.web.app","203-0-113-10.sslip.io"]}'
    else
      body='{"name":"projects/visavoice-gcp-project/config","subtype":"FIREBASE_AUTH","signIn":{"email":{"enabled":false,"passwordRequired":false},"phoneNumber":{"enabled":false,"testPhoneNumbers":{"+15550000000":"000000"}}},"smsRegionConfig":{"allowlistOnly":{"allowedRegions":["US"]}},"authorizedDomains":["existing.example"]}'
    fi
    ;;
  "GET https://identitytoolkit.googleapis.com/v2/projects/visavoice-gcp-project/defaultSupportedIdpConfigs/google.com")
    if [[ "${FAKE_IDENTITY_MISSING:-false}" == "true" && ! -f "$FAKE_STATE_DIR/identity-initialized" ]]; then
      status=404
      body='{}'
    else
      body='{"name":"projects/visavoice-gcp-project/defaultSupportedIdpConfigs/google.com","enabled":true,"clientSecret":"provider-secret-do-not-print"}'
    fi
    ;;
  "GET https://firebase.googleapis.com/v1beta1/projects/visavoice-gcp-project/webApps?pageSize=100")
    if [[ "${FAKE_FIREBASE_MISSING:-false}" == "true" && ! -f "$FAKE_STATE_DIR/firebase-initialized" ]]; then
      status=404
      body='{}'
    elif [[ "${FAKE_DUPLICATE_WEB_APPS:-false}" == "true" ]]; then
      body='{"apps":[{"appId":"1:123456789:web:first","displayName":"VisaVoice Web","state":"ACTIVE"},{"appId":"1:123456789:web:second","displayName":"VisaVoice Web","state":"ACTIVE"}]}'
    elif [[ -f "$FAKE_STATE_DIR/web-app-created" ]]; then
      body='{"apps":[{"appId":"1:123456789:web:visavoice","displayName":"VisaVoice Web","state":"ACTIVE"}]}'
    else
      body='{"apps":[]}'
    fi
    ;;
  "PATCH https://identitytoolkit.googleapis.com/v2/projects/visavoice-gcp-project/config?updateMask=signIn.email.enabled%2CsignIn.email.passwordRequired%2CsignIn.phoneNumber.enabled%2CsignIn.phoneNumber.testPhoneNumbers%2CsmsRegionConfig%2CauthorizedDomains")
    [[ "$data_source" == @* ]]
    cp "${data_source#@}" "$FAKE_STATE_DIR/configured.json"
    : >"$FAKE_STATE_DIR/configured"
    body="$(cat "$FAKE_STATE_DIR/configured.json")"
    ;;
  "POST https://firebase.googleapis.com/v1beta1/projects/visavoice-gcp-project/webApps")
    [[ "$data_source" == @* ]]
    python3 - "${data_source#@}" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    request = json.load(source)
assert request == {"displayName": "VisaVoice Web"}
PY
    : >"$FAKE_STATE_DIR/web-app-created"
    body='{"name":"operations/create-visavoice-web","done":true,"response":{"appId":"1:123456789:web:visavoice"}}'
    ;;
  "POST https://firebase.googleapis.com/v1beta1/projects/visavoice-gcp-project:addFirebase")
    : >"$FAKE_STATE_DIR/firebase-initialized"
    body='{"name":"operations/add-firebase","done":true,"response":{"projectId":"visavoice-gcp-project"}}'
    ;;
  "POST https://identitytoolkit.googleapis.com/v2/projects/visavoice-gcp-project/identityPlatform:initializeAuth")
    : >"$FAKE_STATE_DIR/identity-initialized"
    body='{}'
    ;;
  *)
    printf 'Unexpected fake curl request: %s %s\n' "$method" "$url" >&2
    exit 1
    ;;
esac

printf '%s' "$body" >"$output_file"
printf '%s' "$status"
EOF
chmod +x "$fake_bin/curl"

config_file="$work_dir/config.env"
cat >"$config_file" <<'EOF'
GCP_PROJECT_ID=visavoice-gcp-project
GCP_REGION=asia-south1
RESOURCE_PREFIX=visavoice
DEPLOYER_SERVICE_ACCOUNT_NAME=visa-github-deployer
EOF

plan_json="$work_dir/plan.json"
plan_log="$work_dir/plan.log"
gcloud_log="$work_dir/gcloud-plan.log"
curl_log="$work_dir/curl-plan.log"
: >"$gcloud_log"
: >"$curl_log"

PATH="$fake_bin:$PATH" \
  FAKE_STATE_DIR="$state_dir" \
  GCLOUD_LOG="$gcloud_log" \
  CURL_LOG="$curl_log" \
  VISAVOICE_CONFIG_FILE="$config_file" \
  bash "$CONFIGURE_SCRIPT" --plan >"$plan_json" 2>"$plan_log"

python3 - "$plan_json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    result = json.load(source)

assert result["project_id"] == "visavoice-gcp-project"
assert result["apply_mode"] is False
assert result["firebase_project_initialized"] is True
assert result["identity_config_initialized"] is True
assert result["email_password_enabled"] is False
assert result["phone_enabled"] is False
assert result["required_test_phones_configured"] is False
assert result["test_phone_count"] == 1
assert result["required_sms_regions_configured"] is False
assert result["sms_allowed_region_count"] == 1
assert result["required_authorized_domains_configured"] is False
assert result["authorized_domain_count"] == 1
assert result["google_provider_enabled"] is True
assert result["google_provider_preserved"] is True
assert result["visavoice_web_app_count"] == 0
assert result["deployer_firebase_viewer"] is False
assert result["deployer_identitytoolkit_viewer"] is False
assert result["configuration_changes_required"] is True
PY

grep -Fq -- 'roles/firebase.viewer' "$plan_log"
grep -Fq -- 'roles/identitytoolkit.viewer' "$plan_log"
if grep -Eq '^(POST|PATCH) ' "$curl_log"; then
  printf '%s\n' 'Plan mode issued a mutating REST request.' >&2
  exit 1
fi

combined_output="$(cat "$plan_json" "$plan_log")"
for forbidden in \
  fake-access-token-do-not-print \
  provider-secret-do-not-print \
  101101 102102 103103 104104; do
  if grep -Fq -- "$forbidden" <<<"$combined_output"; then
    printf 'Sensitive value was printed: %s\n' "$forbidden" >&2
    exit 1
  fi
done

printf '%s\n' 'Firebase Auth read-only plan contract passed.'

apply_json="$work_dir/apply.json"
apply_log="$work_dir/apply.log"
gcloud_log="$work_dir/gcloud-apply.log"
curl_log="$work_dir/curl-apply.log"
: >"$gcloud_log"
: >"$curl_log"

PATH="$fake_bin:$PATH" \
  FAKE_STATE_DIR="$state_dir" \
  GCLOUD_LOG="$gcloud_log" \
  CURL_LOG="$curl_log" \
  VISAVOICE_CONFIG_FILE="$config_file" \
  bash "$CONFIGURE_SCRIPT" --apply >"$apply_json" 2>"$apply_log"

python3 - "$apply_json" "$state_dir/configured.json" <<'PY'
import json
import sys

result_path, config_path = sys.argv[1:]
with open(result_path, encoding="utf-8") as source:
    result = json.load(source)
with open(config_path, encoding="utf-8") as source:
    config = json.load(source)

assert result["apply_mode"] is True
assert result["firebase_project_initialized"] is True
assert result["identity_config_initialized"] is True
assert result["email_password_enabled"] is True
assert result["phone_enabled"] is True
assert result["required_test_phones_configured"] is True
assert result["test_phone_count"] == 5
assert result["required_sms_regions_configured"] is True
assert result["sms_allowed_region_count"] == 2
assert result["required_authorized_domains_configured"] is True
assert result["authorized_domain_count"] == 6
assert result["google_provider_enabled"] is True
assert result["google_provider_preserved"] is True
assert result["visavoice_web_app_count"] == 1
assert result["visavoice_web_app_id"] == "1:123456789:web:visavoice"
assert result["deployer_firebase_viewer"] is True
assert result["deployer_identitytoolkit_viewer"] is True
assert result["configuration_changes_required"] is False

assert config["signIn"]["email"] == {"enabled": True, "passwordRequired": True}
assert config["signIn"]["phoneNumber"]["enabled"] is True
assert config["signIn"]["phoneNumber"]["testPhoneNumbers"] == {
    "+15550000000": "000000",
    "+919999990101": "101101",
    "+919999990102": "102102",
    "+919999990103": "103103",
    "+919999990104": "104104",
}
assert config["smsRegionConfig"] == {
    "allowlistOnly": {"allowedRegions": ["IN", "US"]}
}
assert set(config["authorizedDomains"]) == {
    "existing.example",
    "localhost",
    "127.0.0.1",
    "visavoice-gcp-project.firebaseapp.com",
    "visavoice-gcp-project.web.app",
    "203-0-113-10.sslip.io",
}
PY

[[ "$(grep -c '^PATCH ' "$curl_log")" == "1" ]]
[[ "$(grep -c '^POST ' "$curl_log")" == "1" ]]
grep -Fq -- 'roles/firebase.viewer' "$gcloud_log"
grep -Fq -- 'roles/identitytoolkit.viewer' "$gcloud_log"

combined_output="$(cat "$apply_json" "$apply_log")"
for forbidden in \
  fake-access-token-do-not-print \
  provider-secret-do-not-print \
  101101 102102 103103 104104; do
  if grep -Fq -- "$forbidden" <<<"$combined_output"; then
    printf 'Sensitive value was printed during apply: %s\n' "$forbidden" >&2
    exit 1
  fi
done

second_apply_json="$work_dir/second-apply.json"
second_apply_log="$work_dir/second-apply.log"
: >"$gcloud_log"
: >"$curl_log"
PATH="$fake_bin:$PATH" \
  FAKE_STATE_DIR="$state_dir" \
  GCLOUD_LOG="$gcloud_log" \
  CURL_LOG="$curl_log" \
  VISAVOICE_CONFIG_FILE="$config_file" \
  bash "$CONFIGURE_SCRIPT" --apply >"$second_apply_json" 2>"$second_apply_log"

python3 - "$second_apply_json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    result = json.load(source)
assert result["configuration_changes_required"] is False
assert result["visavoice_web_app_count"] == 1
assert result["deployer_firebase_viewer"] is True
assert result["deployer_identitytoolkit_viewer"] is True
assert result["required_sms_regions_configured"] is True
assert result["sms_allowed_region_count"] == 2
PY

if grep -Eq '^(POST|PATCH) ' "$curl_log"; then
  printf '%s\n' 'Second apply issued a mutating REST request.' >&2
  exit 1
fi
if grep -Fq -- 'add-iam-policy-binding' "$gcloud_log"; then
  printf '%s\n' 'Second apply repeated an IAM mutation.' >&2
  exit 1
fi

printf '%s\n' 'Firebase Auth apply and idempotence contract passed.'

sms_only_state_dir="$work_dir/sms-only-state"
mkdir -p "$sms_only_state_dir"
: >"$sms_only_state_dir/roles_firebase.viewer"
: >"$sms_only_state_dir/roles_identitytoolkit.viewer"
: >"$sms_only_state_dir/web-app-created"
sms_only_plan_json="$work_dir/sms-only-plan.json"
sms_only_plan_log="$work_dir/sms-only-plan.log"
sms_only_apply_json="$work_dir/sms-only-apply.json"
sms_only_apply_log="$work_dir/sms-only-apply.log"
gcloud_log="$work_dir/gcloud-empty-sms.log"
curl_log="$work_dir/curl-empty-sms.log"
: >"$gcloud_log"
: >"$curl_log"
PATH="$fake_bin:$PATH" \
  FAKE_STATE_DIR="$sms_only_state_dir" \
  FAKE_SMS_ONLY_DRIFT=true \
  GCLOUD_LOG="$gcloud_log" \
  CURL_LOG="$curl_log" \
  VISAVOICE_CONFIG_FILE="$config_file" \
  bash "$CONFIGURE_SCRIPT" --plan >"$sms_only_plan_json" 2>"$sms_only_plan_log"

python3 - "$sms_only_plan_json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    result = json.load(source)

assert result["email_password_enabled"] is True
assert result["phone_enabled"] is True
assert result["required_test_phones_configured"] is True
assert result["required_authorized_domains_configured"] is True
assert result["visavoice_web_app_count"] == 1
assert result["deployer_firebase_viewer"] is True
assert result["deployer_identitytoolkit_viewer"] is True
assert result["required_sms_regions_configured"] is False
assert result["sms_allowed_region_count"] == 0
assert result["configuration_changes_required"] is True
PY

if grep -Eq '^(POST|PATCH) ' "$curl_log"; then
  printf '%s\n' 'SMS-only plan issued a mutating REST request.' >&2
  exit 1
fi

: >"$gcloud_log"
: >"$curl_log"
PATH="$fake_bin:$PATH" \
  FAKE_STATE_DIR="$sms_only_state_dir" \
  FAKE_SMS_ONLY_DRIFT=true \
  GCLOUD_LOG="$gcloud_log" \
  CURL_LOG="$curl_log" \
  VISAVOICE_CONFIG_FILE="$config_file" \
  bash "$CONFIGURE_SCRIPT" --apply >"$sms_only_apply_json" 2>"$sms_only_apply_log"

python3 - "$sms_only_apply_json" "$sms_only_state_dir/configured.json" <<'PY'
import json
import sys

result_path, config_path = sys.argv[1:]
with open(result_path, encoding="utf-8") as source:
    result = json.load(source)
with open(config_path, encoding="utf-8") as source:
    config = json.load(source)

assert result["required_sms_regions_configured"] is True
assert result["sms_allowed_region_count"] == 1
assert result["configuration_changes_required"] is False
assert config["smsRegionConfig"] == {
    "allowlistOnly": {"allowedRegions": ["IN"]}
}
PY

[[ "$(grep -c '^PATCH ' "$curl_log")" == "1" ]]
[[ "$(grep -c '^POST ' "$curl_log")" == "0" ]]
if grep -Fq -- 'add-iam-policy-binding' "$gcloud_log"; then
  printf '%s\n' 'SMS-only apply repeated an IAM mutation.' >&2
  exit 1
fi

printf '%s\n' 'Isolated empty SMS-region allowlist reconciliation contract passed.'

cold_state_dir="$work_dir/cold-state"
mkdir -p "$cold_state_dir"
cold_json="$work_dir/cold-apply.json"
cold_log="$work_dir/cold-apply.log"
gcloud_log="$work_dir/gcloud-cold.log"
curl_log="$work_dir/curl-cold.log"
: >"$gcloud_log"
: >"$curl_log"
PATH="$fake_bin:$PATH" \
  FAKE_STATE_DIR="$cold_state_dir" \
  FAKE_FIREBASE_MISSING=true \
  FAKE_IDENTITY_MISSING=true \
  GCLOUD_LOG="$gcloud_log" \
  CURL_LOG="$curl_log" \
  VISAVOICE_CONFIG_FILE="$config_file" \
  bash "$CONFIGURE_SCRIPT" --apply >"$cold_json" 2>"$cold_log"

python3 - "$cold_json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    result = json.load(source)
assert result["firebase_project_initialized"] is True
assert result["identity_config_initialized"] is True
assert result["email_password_enabled"] is True
assert result["phone_enabled"] is True
assert result["required_test_phones_configured"] is True
assert result["required_sms_regions_configured"] is True
assert result["sms_allowed_region_count"] == 1
assert result["required_authorized_domains_configured"] is True
assert result["visavoice_web_app_count"] == 1
assert result["configuration_changes_required"] is False
PY

grep -Fq -- 'POST https://firebase.googleapis.com/v1beta1/projects/visavoice-gcp-project:addFirebase' "$curl_log"
grep -Fq -- 'POST https://identitytoolkit.googleapis.com/v2/projects/visavoice-gcp-project/identityPlatform:initializeAuth' "$curl_log"
grep -Fq -- 'POST https://firebase.googleapis.com/v1beta1/projects/visavoice-gcp-project/webApps' "$curl_log"
[[ "$(grep -c '^PATCH ' "$curl_log")" == "1" ]]

printf '%s\n' 'Firebase and Identity Platform initialization contract passed.'

duplicate_log="$work_dir/duplicate.log"
: >"$gcloud_log"
: >"$curl_log"
if PATH="$fake_bin:$PATH" \
  FAKE_STATE_DIR="$state_dir" \
  FAKE_DUPLICATE_WEB_APPS=true \
  GCLOUD_LOG="$gcloud_log" \
  CURL_LOG="$curl_log" \
  VISAVOICE_CONFIG_FILE="$config_file" \
  bash "$CONFIGURE_SCRIPT" --plan >/dev/null 2>"$duplicate_log"; then
  printf '%s\n' 'Duplicate VisaVoice Web Apps were accepted.' >&2
  exit 1
fi
grep -Fq -- 'refusing destructive deduplication' "$duplicate_log"
if grep -Eq '^(POST|PATCH) ' "$curl_log"; then
  printf '%s\n' 'Duplicate detection issued a mutating REST request.' >&2
  exit 1
fi

printf '%s\n' 'Duplicate Firebase Web App protection contract passed.'
