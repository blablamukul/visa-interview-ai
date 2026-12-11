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
    printf 'Missing deployed harness contract %q in %s\n' "$value" "$path" >&2
    exit 1
  }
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
EOF

VISAVOICE_CONFIG_FILE="$config_file"
# shellcheck source=infra/gcp/common.sh
source "$SCRIPT_DIR/common.sh"

[[ "$VOICE_HARNESS_JOB_NAME" == "visavoice-voice-harness" ]]
[[ "$VOICE_HARNESS_IMAGE_NAME" == "visavoice-voice-harness" ]]
[[ "$VOICE_HARNESS_RUNTIME_SA" == \
  "visavoice-voice-harness@visavoice-gcp-project.iam.gserviceaccount.com" ]]

assert_contains "$REPO_ROOT/infra/docker/harness.Dockerfile" \
  'COPY --chown=visavoice:visavoice tools /app/tools'
assert_contains "$REPO_ROOT/infra/docker/harness.Dockerfile" \
  'backend/backend/app/audio_config.py'
assert_contains "$REPO_ROOT/infra/docker/harness.Dockerfile" \
  'backend/backend/app/realtime/glass_dsp.py'
assert_contains "$REPO_ROOT/infra/docker/harness.Dockerfile" \
  'backend/backend/app/planner/schemas.py'
assert_contains "$REPO_ROOT/infra/docker/harness.Dockerfile" \
  'backend/backend/app/judge/corpus_matching.py'
assert_contains "$REPO_ROOT/infra/docker/harness.Dockerfile" \
  'touch /app/backend/backend/app/planner/__init__.py'
assert_contains "$REPO_ROOT/infra/docker/harness.Dockerfile.dockerignore" \
  '!backend/backend/app/realtime/glass_dsp.py'
assert_contains "$REPO_ROOT/infra/docker/harness.Dockerfile.dockerignore" \
  '!backend/backend/app/planner/schemas.py'
assert_contains "$REPO_ROOT/infra/docker/harness.Dockerfile.dockerignore" \
  '!backend/backend/app/judge/corpus_matching.py'
assert_contains "$REPO_ROOT/infra/docker/harness.Dockerfile" \
  'COPY --chown=visavoice:visavoice assets/test-audio /app/assets/test-audio'
assert_contains "$REPO_ROOT/infra/docker/harness.Dockerfile" 'USER 10001:10001'
assert_contains "$REPO_ROOT/infra/docker/harness.Dockerfile" \
  'ENTRYPOINT ["python", "-m", "tools.deployed_voice_harness"]'

assert_contains "$SCRIPT_DIR/build-images.sh" \
  'HARNESS_IMAGE="${HARNESS_IMAGE:-${GAR_HOST}/${GCP_PROJECT_ID}/${ARTIFACT_REPOSITORY}/${VOICE_HARNESS_IMAGE_NAME}:${IMAGE_TAG}}"'
assert_contains "$SCRIPT_DIR/build-images.sh" \
  'build_image "$HARNESS_IMAGE" "$REPO_ROOT/infra/docker/harness.Dockerfile" "$REPO_ROOT"'
assert_contains "$SCRIPT_DIR/bootstrap.sh" \
  '"$VOICE_HARNESS_RUNTIME_SA_NAME|VisaVoice deployed voice harness"'
assert_contains "$SCRIPT_DIR/bootstrap.sh" \
  'ensure_project_iam_binding "serviceAccount:${VOICE_HARNESS_RUNTIME_SA}" roles/cloudsql.client'
assert_contains "$SCRIPT_DIR/bootstrap.sh" \
  'ensure_bucket_binding "$SESSION_AUDIO_BUCKET" "$VOICE_HARNESS_RUNTIME_SA" roles/storage.objectViewer'
assert_contains "$SCRIPT_DIR/bootstrap.sh" \
  'ensure_secret_accessor_binding database-url "$VOICE_HARNESS_RUNTIME_SA"'
assert_contains "$SCRIPT_DIR/bootstrap.sh" \
  'ensure_secret_accessor_binding redis-url "$VOICE_HARNESS_RUNTIME_SA"'

assert_contains "$SCRIPT_DIR/deploy.sh" '--harness-image URI'
assert_contains "$SCRIPT_DIR/deploy.sh" 'DATABASE_URL=database-url:latest'
assert_contains "$SCRIPT_DIR/deploy.sh" 'REDIS_URL=redis-url:latest'
assert_contains "$SCRIPT_DIR/deploy.sh" \
  'VISAVOICE_TEST_PASSWORD=${HARNESS_ARJUN_PASSWORD_SECRET}:latest'
assert_contains "$SCRIPT_DIR/deploy.sh" \
  'VISAVOICE_PRIYA_TEST_PASSWORD=${HARNESS_PRIYA_PASSWORD_SECRET}:latest'
assert_contains "$SCRIPT_DIR/deploy.sh" \
  'VISAVOICE_PRIYA_TEST_EMAIL=${HARNESS_PRIYA_EMAIL}'
assert_contains "$SCRIPT_DIR/deploy.sh" \
  'VISAVOICE_ROHIT_TEST_PASSWORD=${HARNESS_ROHIT_PASSWORD_SECRET}:latest'
assert_contains "$SCRIPT_DIR/deploy.sh" \
  'VISAVOICE_ROHIT_TEST_EMAIL=${HARNESS_ROHIT_EMAIL}'
assert_contains "$SCRIPT_DIR/configure-firebase-runtime.sh" \
  '"$secret_name" == "$harness_priya_password_secret"'
assert_contains "$SCRIPT_DIR/configure-firebase-runtime.sh" \
  '"$secret_name" == "$harness_rohit_password_secret"'
assert_contains "$SCRIPT_DIR/configure-firebase-runtime.sh" \
  'remove_secret_accessor_binding_if_present "$secret_name" "$VOICE_HARNESS_RUNTIME_SA"'
assert_contains "$SCRIPT_DIR/deploy.sh" '--service-account="$VOICE_HARNESS_RUNTIME_SA"'
assert_contains "$SCRIPT_DIR/deploy.sh" '--network="$NETWORK_NAME"'
assert_contains "$SCRIPT_DIR/deploy.sh" '--subnet="$APP_SUBNET_NAME"'
assert_contains "$SCRIPT_DIR/deploy.sh" '--vpc-egress=private-ranges-only'
assert_contains "$SCRIPT_DIR/deploy.sh" \
  '--set-cloudsql-instances="${GCP_PROJECT_ID}:${GCP_REGION}:${SQL_INSTANCE_NAME}"'
assert_contains "$SCRIPT_DIR/deploy.sh" '--command=python'
assert_contains "$SCRIPT_DIR/deploy.sh" '--args=-m,tools.deployed_voice_harness'

assert_contains "$REPO_ROOT/.github/workflows/deploy.yml" 'HARNESS_IMAGE=$HARNESS_IMAGE'
assert_contains "$REPO_ROOT/.github/workflows/deploy.yml" '--harness-image "$HARNESS_IMAGE"'
assert_contains "$SCRIPT_DIR/run-voice-harness.sh" '--scenario NAME'
assert_contains "$SCRIPT_DIR/run-voice-harness.sh" '--repeat N'
assert_contains "$SCRIPT_DIR/run-voice-harness.sh" \
  'Milestone suites: m1, m2, m35-a, m35-c, m35-e, spectral.'
assert_contains "$SCRIPT_DIR/run-voice-harness.sh" \
  'm1|m2|m35-a|m35-c|m35-e|spectral|three-minute|ramble-interruption'
assert_contains "$SCRIPT_DIR/run-voice-harness.sh" \
  '"m35_e_render_exposures_recorded": repeat'
assert_contains "$SCRIPT_DIR/run-voice-harness.sh" \
  'labels != {"m35-e-priya-ds160-clean", "m35-e-rohit-ds160-mismatch"}'
assert_contains "$SCRIPT_DIR/run-voice-harness.sh" \
  'rohit.get("m35_ds160_probe_spoken_verified") is not True'
assert_contains "$SCRIPT_DIR/run-voice-harness.sh" \
  'rohit.get("m35_ds160_exposure_preceded_plan") is not True'
assert_contains "$SCRIPT_DIR/verify.sh" '"event": "voice_harness_job_status"'
assert_contains "$SCRIPT_DIR/verify.sh" '"VISAVOICE_PRIYA_TEST_PASSWORD", priya_secret'
assert_contains "$SCRIPT_DIR/verify.sh" '"VISAVOICE_PRIYA_TEST_EMAIL"'
assert_contains "$SCRIPT_DIR/verify.sh" '"VISAVOICE_ROHIT_TEST_PASSWORD", rohit_secret'
assert_contains "$SCRIPT_DIR/verify.sh" '"VISAVOICE_ROHIT_TEST_EMAIL"'

printf '%s\n' 'Deployed voice harness infrastructure contract passed.'
