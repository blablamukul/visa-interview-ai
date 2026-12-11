#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/gcp/common.sh
source "$SCRIPT_DIR/common.sh" "$@"

JOB_NAME="${LATENCY_PROBE_JOB_NAME:-${RESOURCE_PREFIX}-provider-latency}"
ATTEMPTS="${LATENCY_PROBE_ATTEMPTS:-3}"
TIMEOUT_SECONDS="${LATENCY_PROBE_TIMEOUT_SECONDS:-35}"
IMAGE="${LATENCY_PROBE_IMAGE:-}"
BUILD_IMAGE=true
OUTPUT_PATH="${LATENCY_PROBE_OUTPUT:-$GCP_INFRA_DIR/.generated/latency-probe.json}"

usage() {
  cat <<'EOF'
Usage: infra/gcp/latency-probe.sh [--apply] [--attempts N] [--timeout SECONDS]
                                    [--image URI] [--no-build] [--output PATH]
                                    [--config PATH]

Builds a dedicated probe image, executes it as a Cloud Run job in asia-south1,
and writes the sanitized provider timing JSON to infra/gcp/.generated.
The default mode prints a read-only plan.
EOF
}

while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --apply)
      APPLY=true
      shift
      ;;
    --attempts)
      [[ "$#" -ge 2 ]] || die '--attempts requires a value'
      ATTEMPTS="$2"
      shift 2
      ;;
    --timeout)
      [[ "$#" -ge 2 ]] || die '--timeout requires a value'
      TIMEOUT_SECONDS="$2"
      shift 2
      ;;
    --image)
      [[ "$#" -ge 2 ]] || die '--image requires a value'
      IMAGE="$2"
      BUILD_IMAGE=false
      shift 2
      ;;
    --no-build)
      BUILD_IMAGE=false
      shift
      ;;
    --output)
      [[ "$#" -ge 2 ]] || die '--output requires a value'
      OUTPUT_PATH="$2"
      shift 2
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

[[ "$ATTEMPTS" =~ ^[1-9][0-9]*$ ]] || die '--attempts must be a positive integer'
[[ "$TIMEOUT_SECONDS" =~ ^[1-9][0-9]*$ ]] || die '--timeout must be a positive integer'

require_base_commands
require_command docker
assert_expected_project
[[ "$GCP_REGION" == "asia-south1" ]] || die 'Latency evidence must run from asia-south1.'

for required_secret in \
  google-api-key \
  azure-openai-endpoint \
  azure-openai-api-key \
  azure-openai-deployments; do
  enabled_secret_version "$required_secret" || \
    die "Secret '$required_secret' has no enabled version."
done

if [[ "$BUILD_IMAGE" != "true" && -z "$IMAGE" ]]; then
  die '--no-build requires --image or LATENCY_PROBE_IMAGE.'
fi
if [[ -z "$IMAGE" ]]; then
  image_tag="$(git -C "$REPO_ROOT" rev-parse --short=12 HEAD)-$(date -u +%Y%m%d%H%M%S)"
  IMAGE="${GAR_HOST}/${GCP_PROJECT_ID}/${ARTIFACT_REPOSITORY}/visavoice-latency-probe:${image_tag}"
fi

if [[ "$BUILD_IMAGE" == "true" ]]; then
  if [[ "$APPLY" == "true" ]]; then
    gcloud auth configure-docker "$GAR_HOST" --quiet >/dev/null
    docker buildx build \
      --platform linux/amd64 \
      --file "$REPO_ROOT/tools/latency_probe/Dockerfile" \
      --tag "$IMAGE" \
      --push \
      "$REPO_ROOT"
  else
    print_command docker buildx build \
      --platform linux/amd64 \
      --file "$REPO_ROOT/tools/latency_probe/Dockerfile" \
      --tag "$IMAGE" \
      --push \
      "$REPO_ROOT"
  fi
fi

job_args=(
  --project="$GCP_PROJECT_ID"
  --region="$GCP_REGION"
  --image="$IMAGE"
  --service-account="$REALTIME_RUNTIME_SA"
  --task-timeout=600
  --max-retries=0
  --cpu=1
  --memory=512Mi
  --set-env-vars="GCP_REGION=${GCP_REGION},LATENCY_PROBE_ATTEMPTS=${ATTEMPTS},LATENCY_PROBE_TIMEOUT_SECONDS=${TIMEOUT_SECONDS},GEMINI_LIVE_MODEL=gemini-3.1-flash-live-preview"
  --set-secrets="GOOGLE_API_KEY=google-api-key:latest,AZURE_OPENAI_ENDPOINT=azure-openai-endpoint:latest,AZURE_OPENAI_API_KEY=azure-openai-api-key:latest,AZURE_OPENAI_DEPLOYMENTS=azure-openai-deployments:latest"
  --quiet
)

if resource_exists gcloud run jobs describe "$JOB_NAME" \
  --project="$GCP_PROJECT_ID" --region="$GCP_REGION"; then
  run_mutation gcloud run jobs update "$JOB_NAME" "${job_args[@]}"
else
  run_mutation gcloud run jobs create "$JOB_NAME" "${job_args[@]}"
fi

if [[ "$APPLY" != "true" ]]; then
  print_command gcloud run jobs execute "$JOB_NAME" \
    --project="$GCP_PROJECT_ID" --region="$GCP_REGION" --wait
  log "Probe image: $IMAGE"
  exit 0
fi

started_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
gcloud run jobs execute "$JOB_NAME" \
  --project="$GCP_PROJECT_ID" \
  --region="$GCP_REGION" \
  --wait \
  --quiet >/dev/null

mkdir -p "$(dirname "$OUTPUT_PATH")"
logs_file="$(mktemp)"
trap 'rm -f "$logs_file"' EXIT
gcloud logging read \
  "resource.type=cloud_run_job AND resource.labels.job_name=${JOB_NAME} AND timestamp>=\"${started_at}\"" \
  --project="$GCP_PROJECT_ID" \
  --order=desc \
  --limit=200 \
  --format=json >"$logs_file"

python3 - "$logs_file" "$OUTPUT_PATH" <<'PY'
import json
import pathlib
import sys

entries = json.loads(pathlib.Path(sys.argv[1]).read_text())
payload = None
for entry in entries:
    candidate = entry.get("jsonPayload")
    if isinstance(candidate, dict) and candidate.get("schema_version") == 1:
        payload = candidate
        break
    text = entry.get("textPayload")
    if isinstance(text, str):
        try:
            candidate = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, dict) and candidate.get("schema_version") == 1:
            payload = candidate
            break
if payload is None:
    raise SystemExit("Latency probe completed without a result payload in Cloud Logging")
destination = pathlib.Path(sys.argv[2])
destination.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
print(json.dumps(payload, indent=2, sort_keys=True))
PY

log "Latency evidence written to $OUTPUT_PATH"
