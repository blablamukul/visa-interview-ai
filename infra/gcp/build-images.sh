#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/gcp/common.sh
source "$SCRIPT_DIR/common.sh" "$@"

IMAGE_TAG="${IMAGE_TAG:-}"
OUTPUT_MODE=load

usage() {
  cat <<'EOF'
Usage: infra/gcp/build-images.sh --tag TAG [--push|--load] [--apply] [--config PATH]

Builds the backend, frontend, deployed voice harness, and ACME renewer as
linux/amd64 images. --push writes immutable SHA-style tags to Artifact
Registry; --load imports local amd64 images into the Docker engine for smoke
tests.
EOF
}

while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --tag)
      [[ "$#" -ge 2 ]] || die '--tag requires a value'
      IMAGE_TAG="$2"
      shift 2
      ;;
    --push)
      OUTPUT_MODE=push
      shift
      ;;
    --load)
      OUTPUT_MODE=load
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

[[ -n "$IMAGE_TAG" ]] || die 'An image tag is required.'
[[ "$IMAGE_TAG" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]] || die "Invalid image tag: $IMAGE_TAG"
require_command docker

BACKEND_IMAGE="${BACKEND_IMAGE:-${GAR_HOST}/${GCP_PROJECT_ID}/${ARTIFACT_REPOSITORY}/visavoice-backend:${IMAGE_TAG}}"
FRONTEND_IMAGE="${FRONTEND_IMAGE:-${GAR_HOST}/${GCP_PROJECT_ID}/${ARTIFACT_REPOSITORY}/visavoice-frontend:${IMAGE_TAG}}"
ACME_RENEWER_IMAGE="${ACME_RENEWER_IMAGE:-${GAR_HOST}/${GCP_PROJECT_ID}/${ARTIFACT_REPOSITORY}/${ACME_RENEWER_IMAGE_NAME}:${IMAGE_TAG}}"
HARNESS_IMAGE="${HARNESS_IMAGE:-${GAR_HOST}/${GCP_PROJECT_ID}/${ARTIFACT_REPOSITORY}/${VOICE_HARNESS_IMAGE_NAME}:${IMAGE_TAG}}"

firebase_temp_files=()
firebase_web_config=""

cleanup_firebase_temp_files() {
  local path
  for path in "${firebase_temp_files[@]}"; do
    if [[ -e "$path" ]]; then
      unlink "$path"
    fi
  done
}
trap cleanup_firebase_temp_files EXIT

validate_firebase_config() {
  local config_file="$1"
  python3 - "$config_file" "$GCP_PROJECT_ID" <<'PY'
import json
import sys

path, expected_project = sys.argv[1:]
with open(path, encoding="utf-8") as source:
    config = json.load(source)

required = (
    "apiKey",
    "authDomain",
    "projectId",
    "storageBucket",
    "messagingSenderId",
    "appId",
)
missing = [name for name in required if not config.get(name)]
if missing:
    raise SystemExit("Firebase Web config is missing required fields")
if config["projectId"] != expected_project:
    raise SystemExit("Firebase Web config projectId does not match GCP_PROJECT_ID")
PY
}

fetch_firebase_web_config() {
  if [[ -n "$FIREBASE_WEB_CONFIG_FILE" ]]; then
    [[ -r "$FIREBASE_WEB_CONFIG_FILE" ]] || \
      die "FIREBASE_WEB_CONFIG_FILE is not readable: $FIREBASE_WEB_CONFIG_FILE"
    validate_firebase_config "$FIREBASE_WEB_CONFIG_FILE"
    firebase_web_config="$FIREBASE_WEB_CONFIG_FILE"
    return
  fi

  if [[ "$OUTPUT_MODE" != "push" ]]; then
    return
  fi

  require_command curl
  require_command python3

  local auth_config apps_file raw_config normalized_config access_token app_id
  auth_config="$(mktemp)"
  apps_file="$(mktemp)"
  raw_config="$(mktemp)"
  normalized_config="$(mktemp)"
  firebase_temp_files+=("$auth_config" "$apps_file" "$raw_config" "$normalized_config")
  chmod 600 "$auth_config" "$apps_file" "$raw_config" "$normalized_config"

  access_token="$(gcloud auth print-access-token)"
  [[ -n "$access_token" ]] || die 'gcloud did not return an access token for Firebase config retrieval.'
  printf 'header = "Authorization: Bearer %s"\nheader = "X-Goog-User-Project: %s"\n' \
    "$access_token" "$GCP_PROJECT_ID" >"$auth_config"
  unset access_token

  curl --fail --silent --show-error \
    --config "$auth_config" \
    "https://firebase.googleapis.com/v1beta1/projects/${GCP_PROJECT_ID}/webApps" \
    >"$apps_file"

  app_id="$(python3 - "$apps_file" "$FIREBASE_WEB_APP_DISPLAY_NAME" <<'PY'
import json
import sys

path, display_name = sys.argv[1:]
with open(path, encoding="utf-8") as source:
    apps = json.load(source).get("apps", [])

matches = [
    app
    for app in apps
    if app.get("displayName") == display_name and app.get("state") == "ACTIVE"
]
if len(matches) != 1:
    raise SystemExit(
        f"Expected exactly one active Firebase Web app named {display_name!r}; "
        f"found {len(matches)}"
    )
print(matches[0]["appId"])
PY
)"

  curl --fail --silent --show-error \
    --config "$auth_config" \
    "https://firebase.googleapis.com/v1beta1/projects/${GCP_PROJECT_ID}/webApps/${app_id}/config" \
    >"$raw_config"

  python3 - "$raw_config" "$normalized_config" <<'PY'
import json
import os
import sys

source_path, destination_path = sys.argv[1:]
with open(source_path, encoding="utf-8") as source:
    config = json.load(source)

allowed = (
    "apiKey",
    "authDomain",
    "projectId",
    "storageBucket",
    "messagingSenderId",
    "appId",
    "measurementId",
)
normalized = {name: config[name] for name in allowed if config.get(name)}
with open(destination_path, "w", encoding="utf-8") as destination:
    json.dump(normalized, destination, separators=(",", ":"))
    destination.write("\n")
os.chmod(destination_path, 0o600)
PY
  validate_firebase_config "$normalized_config"
  log "Fetched Firebase Web SDK config for '${FIREBASE_WEB_APP_DISPLAY_NAME}' without exposing credential values."
  firebase_web_config="$normalized_config"
}

tag_digest() {
  local image_base="$1"
  local digest
  digest="$(gcloud artifacts docker images list "$image_base" \
    --project="$GCP_PROJECT_ID" \
    --include-tags \
    --filter="tags=${IMAGE_TAG}" \
    --format='value(version)' \
    --limit=2 2>/dev/null || true)"
  if [[ "$digest" == *$'\n'* ]]; then
    die "Artifact Registry returned multiple digests for immutable tag ${IMAGE_TAG}."
  fi
  printf '%s' "$digest"
}

build_image() {
  local image="$1"
  local dockerfile="$2"
  local context="$3"
  local secret_file="${4:-}"
  local image_base="${image%:*}"
  local existing_digest=""
  if [[ "$OUTPUT_MODE" == "push" ]]; then
    existing_digest="$(tag_digest "$image_base")"
    if [[ -n "$existing_digest" ]]; then
      [[ "$existing_digest" =~ ^sha256:[0-9a-f]{64}$ ]] || \
        die "Artifact Registry returned an invalid digest for ${image}: ${existing_digest}"
      log "Immutable image tag already exists; preserving ${image}@${existing_digest}."
      return
    fi
  fi

  local output_flag="--load"
  if [[ "$OUTPUT_MODE" == "push" ]]; then
    output_flag="--push"
  fi
  local build_args=(
    docker buildx build
    --platform=linux/amd64
    --provenance=false
    --sbom=false
    --file="$dockerfile"
    --tag="$image"
    "$output_flag"
  )
  if [[ -n "$secret_file" ]]; then
    build_args+=(--secret "id=firebase_config,src=${secret_file}")
  fi
  build_args+=("$context")
  run_mutation "${build_args[@]}"
}

if [[ "$OUTPUT_MODE" == "push" ]]; then
  require_command gcloud
  assert_expected_project
fi

fetch_firebase_web_config
build_image "$BACKEND_IMAGE" "$REPO_ROOT/infra/docker/backend.Dockerfile" "$REPO_ROOT"
build_image \
  "$FRONTEND_IMAGE" \
  "$REPO_ROOT/infra/docker/frontend.Dockerfile" \
  "$REPO_ROOT/frontend" \
  "$firebase_web_config"
build_image "$HARNESS_IMAGE" "$REPO_ROOT/infra/docker/harness.Dockerfile" "$REPO_ROOT"
build_image "$ACME_RENEWER_IMAGE" "$REPO_ROOT/infra/acme-renewer/Dockerfile" "$REPO_ROOT"

write_output_file "$GCP_INFRA_DIR/.generated/images.env" \
  "IMAGE_TAG=${IMAGE_TAG}" \
  "BACKEND_IMAGE=${BACKEND_IMAGE}" \
  "FRONTEND_IMAGE=${FRONTEND_IMAGE}" \
  "HARNESS_IMAGE=${HARNESS_IMAGE}" \
  "ACME_RENEWER_IMAGE=${ACME_RENEWER_IMAGE}"

if [[ "$APPLY" == "true" ]]; then
  printf 'BACKEND_IMAGE=%s\nFRONTEND_IMAGE=%s\nHARNESS_IMAGE=%s\nACME_RENEWER_IMAGE=%s\n' \
    "$BACKEND_IMAGE" "$FRONTEND_IMAGE" "$HARNESS_IMAGE" "$ACME_RENEWER_IMAGE"
fi
