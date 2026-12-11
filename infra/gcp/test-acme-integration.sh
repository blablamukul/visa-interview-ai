#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

assert_contains() {
  local path="$1"
  local value="$2"
  grep -Fq -- "$value" "$path" || {
    printf 'Missing ACME contract %q in %s\n' "$value" "$path" >&2
    exit 1
  }
}

assert_not_contains() {
  local path="$1"
  local value="$2"
  if grep -Fq -- "$value" "$path"; then
    printf 'Forbidden ACME contract %q found in %s\n' "$value" "$path" >&2
    exit 1
  fi
}

config_file="$(mktemp)"
cleanup() {
  rm -f "$config_file"
}
trap cleanup EXIT
cat >"$config_file" <<'EOF'
GCP_PROJECT_ID=visavoice-gcp-project
GCP_REGION=asia-south1
RESOURCE_PREFIX=visavoice
TLS_MODE=acme-ip
ACME_EMAIL=operator@example.invalid
ACME_HOSTNAME=203-0-113-10.sslip.io
EOF

VISAVOICE_CONFIG_FILE="$config_file"
# shellcheck source=infra/gcp/common.sh
source "$SCRIPT_DIR/common.sh"

[[ "$ACME_BUCKET" == "visavoice-gcp-project-acme" ]]
[[ "$ACME_EXPECTED_LB_IP" == "203.0.113.10" ]]
[[ "$ACME_HOSTNAME" == "203-0-113-10.sslip.io" ]]
[[ "$ACME_RENEWAL_SCHEDULE" == "0 */12 * * *" ]]
[[ "$ACME_RENEWER_SA" == \
  "visavoice-acme-renewer@visavoice-gcp-project.iam.gserviceaccount.com" ]]
[[ "$ACME_SCHEDULER_SA" == \
  "visavoice-acme-scheduler@visavoice-gcp-project.iam.gserviceaccount.com" ]]
[[ "$DEPLOYMENT_VERIFIER_ROLE_ID" == "visavoiceDeploymentVerifier" ]]

assert_contains "$SCRIPT_DIR/bootstrap.sh" 'cloudscheduler.googleapis.com'
assert_contains "$SCRIPT_DIR/bootstrap.sh" 'roles/storage.objectAdmin'
assert_contains "$SCRIPT_DIR/bootstrap.sh" 'compute.regionSslCertificates.create'
assert_contains "$SCRIPT_DIR/bootstrap.sh" 'compute.regionSslCertificates.delete'
assert_contains "$SCRIPT_DIR/bootstrap.sh" 'compute.regionSslCertificates.get'
assert_contains "$SCRIPT_DIR/bootstrap.sh" 'compute.regionSslCertificates.list'
assert_contains "$SCRIPT_DIR/bootstrap.sh" 'compute.regionTargetHttpsProxies.get'
assert_contains "$SCRIPT_DIR/bootstrap.sh" 'compute.regionTargetHttpsProxies.setSslCertificates'
assert_contains "$SCRIPT_DIR/bootstrap.sh" 'compute.regionTargetHttpsProxies.update'
assert_contains "$SCRIPT_DIR/bootstrap.sh" 'compute.regionUrlMaps.use'
assert_contains "$SCRIPT_DIR/bootstrap.sh" 'iam.roles.get,iam.serviceAccounts.getIamPolicy,resourcemanager.projects.getIamPolicy,storage.buckets.getIamPolicy'
assert_contains "$SCRIPT_DIR/bootstrap.sh" \
  '"projects/${GCP_PROJECT_ID}/roles/${DEPLOYMENT_VERIFIER_ROLE_ID}"'
assert_contains "$SCRIPT_DIR/bootstrap.sh" \
  '"serviceAccount:${DEPLOYER_SERVICE_ACCOUNT}" roles/iam.roleViewer'
assert_contains "$SCRIPT_DIR/bootstrap.sh" 'remove_unconditional_bucket_binding_if_present'
assert_contains "$SCRIPT_DIR/bootstrap.sh" 'ensure_bucket_conditional_binding'
assert_contains "$SCRIPT_DIR/bootstrap.sh" 'resource.name.startsWith'
assert_not_contains "$SCRIPT_DIR/bootstrap.sh" 'compute.sslCertificates.create'
assert_not_contains "$SCRIPT_DIR/bootstrap.sh" 'compute.targetHttpsProxies.setSslCertificates'
assert_contains "$SCRIPT_DIR/configure-load-balancer.sh" '/.well-known/acme-challenge/*'
assert_contains "$SCRIPT_DIR/configure-load-balancer.sh" 'ACME mode is preserving the certificate set'
assert_contains "$SCRIPT_DIR/deploy.sh" 'ACME_CHALLENGE_BUCKET=${ACME_BUCKET}'
assert_contains "$SCRIPT_DIR/deploy.sh" 'PUBLIC_BASE_URL="https://${ACME_HOSTNAME}"'
assert_contains "$SCRIPT_DIR/deploy.sh" 'ACME_HOSTNAME=${ACME_HOSTNAME}'
assert_contains "$SCRIPT_DIR/deploy.sh" 'ACME_DOMAIN=${ACME_HOSTNAME}'
assert_contains "$SCRIPT_DIR/deploy.sh" 'gcloud scheduler jobs create http'
assert_contains "$SCRIPT_DIR/deploy.sh" '--oauth-service-account-email="$ACME_SCHEDULER_SA"'
assert_contains "$SCRIPT_DIR/build-images.sh" 'ACME_RENEWER_IMAGE=${ACME_RENEWER_IMAGE}'
assert_contains "$REPO_ROOT/.github/workflows/deploy.yml" '--acme-renewer-image "$ACME_RENEWER_IMAGE"'
assert_contains "$SCRIPT_DIR/verify.sh" '"event": "acme_status"'
assert_contains "$SCRIPT_DIR/verify.sh" 'https://${ACME_HOSTNAME}'
assert_contains "$SCRIPT_DIR/verify.sh" '--resolve "${ACME_HOSTNAME}:443:${lb_ip}"'
assert_contains "$SCRIPT_DIR/verify.sh" '-connect "${lb_ip}:443"'
assert_contains "$SCRIPT_DIR/verify.sh" 'API has unconditional read access to Certbot private state'
assert_contains "$SCRIPT_DIR/verify.sh" 'gcloud iam roles describe "$ACME_RENEWER_ROLE_ID"'
assert_contains "$SCRIPT_DIR/verify.sh" \
  'gcloud iam roles describe "$DEPLOYMENT_VERIFIER_ROLE_ID"'
assert_contains "$SCRIPT_DIR/verify.sh" \
  'gcloud storage buckets get-iam-policy "gs://${ACME_BUCKET}"'
assert_contains "$SCRIPT_DIR/verify.sh" \
  '"resourcemanager.projects.getIamPolicy",'
assert_contains "$REPO_ROOT/.github/workflows/deploy.yml" \
  'infra/gcp/verify.sh --predeploy'
assert_contains "$SCRIPT_DIR/verify.sh" \
  'template = execution_template.get("template", {}).get("spec", execution_template)'

printf '%s\n' 'ACME fixed-IP DNS TLS infrastructure contract passed.'
