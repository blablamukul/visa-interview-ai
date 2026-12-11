#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/gcp/common.sh
source "$SCRIPT_DIR/common.sh" "$@"

SCENARIO=m1
REPEAT=1
PROVIDER=gemini
AZURE_ROLE=""
TARGET_SECONDS=180

usage() {
  cat <<'EOF'
Usage: infra/gcp/run-voice-harness.sh --apply [--scenario NAME] [--repeat N]
       [--provider gemini|azure] [--azure-role ROLE] [--target-seconds N]
       [--config PATH]

Executes the deployed Cloud Run voice-harness job and writes sanitized execution
and structured-result evidence under infra/gcp/.generated. Without --apply it
prints the exact job command without executing model traffic.

Milestone suites: m1, m2, m35-a, m35-c, m35-e, spectral. Individual scenarios remain available for
targeted checks and burn-in.
EOF
}

while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --apply)
      APPLY=true
      shift
      ;;
    --scenario)
      [[ "$#" -ge 2 ]] || die '--scenario requires a value'
      SCENARIO="$2"
      shift 2
      ;;
    --repeat)
      [[ "$#" -ge 2 ]] || die '--repeat requires a value'
      REPEAT="$2"
      shift 2
      ;;
    --provider)
      [[ "$#" -ge 2 ]] || die '--provider requires a value'
      PROVIDER="$2"
      shift 2
      ;;
    --azure-role)
      [[ "$#" -ge 2 ]] || die '--azure-role requires a value'
      AZURE_ROLE="$2"
      shift 2
      ;;
    --target-seconds)
      [[ "$#" -ge 2 ]] || die '--target-seconds requires a value'
      TARGET_SECONDS="$2"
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

case "$SCENARIO" in
  m1|m2|m35-a|m35-c|m35-e|spectral|three-minute|ramble-interruption|barge-in|barge-in-partial|long-silence-endpoint|quiet-speech|plan-want-interruption) ;;
  *) die "Unsupported harness scenario: $SCENARIO" ;;
esac
[[ "$REPEAT" =~ ^[1-9][0-9]*$ ]] || die '--repeat must be a positive integer'
[[ "$TARGET_SECONDS" =~ ^[0-9]+([.][0-9]+)?$ ]] || die '--target-seconds must be numeric'
case "$PROVIDER" in
  gemini|azure) ;;
  *) die '--provider must be gemini or azure' ;;
esac
if [[ -n "$AZURE_ROLE" ]]; then
  case "$AZURE_ROLE" in
    realtime_default|realtime_mini|realtime_alternate) ;;
    *) die 'Unsupported --azure-role value' ;;
  esac
fi

require_base_commands
assert_expected_project

job_args=(
  -m
  tools.deployed_voice_harness
  "--scenario=${SCENARIO}"
  "--repeat=${REPEAT}"
  "--provider=${PROVIDER}"
  "--target-seconds=${TARGET_SECONDS}"
)
if [[ -n "$AZURE_ROLE" ]]; then
  job_args+=("--azure-role=${AZURE_ROLE}")
fi
joined_args="$(IFS=,; printf '%s' "${job_args[*]}")"

command=(
  gcloud run jobs execute "$VOICE_HARNESS_JOB_NAME"
  --project="$GCP_PROJECT_ID"
  --region="$GCP_REGION"
  --args="$joined_args"
  --wait
  --format=json
)
if [[ "$APPLY" != "true" ]]; then
  print_command "${command[@]}"
  exit 0
fi

resource_exists gcloud run jobs describe "$VOICE_HARNESS_JOB_NAME" \
  --project="$GCP_PROJECT_ID" --region="$GCP_REGION" || \
  die "Voice harness job does not exist: $VOICE_HARNESS_JOB_NAME"

mkdir -p "$GCP_INFRA_DIR/.generated"
execution_file="$GCP_INFRA_DIR/.generated/voice-harness-execution.json"
"${command[@]}" >"$execution_file"
chmod 600 "$execution_file"
execution_name="$(python3 - "$execution_file" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    document = json.load(source)
name = document.get("metadata", {}).get("name") or document.get("name", "")
print(name.rsplit("/", 1)[-1])
PY
)"
[[ -n "$execution_name" ]] || die 'Cloud Run did not return a voice harness execution name.'

results_file="$GCP_INFRA_DIR/.generated/voice-harness-results.json"
result_observed=false
for _attempt in $(seq 1 24); do
  gcloud logging read \
    "resource.type=\"cloud_run_job\" AND resource.labels.job_name=\"${VOICE_HARNESS_JOB_NAME}\" AND labels.\"run.googleapis.com/execution_name\"=\"${execution_name}\" AND jsonPayload.event=\"voice_harness_suite\"" \
    --project="$GCP_PROJECT_ID" \
    --freshness=6h \
    --limit=10 \
    --order=desc \
    --format=json >"$results_file"
  if python3 - "$results_file" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    raise SystemExit(0 if json.load(source) else 1)
PY
  then
    result_observed=true
    break
  fi
  sleep 5
done
chmod 600 "$results_file"
[[ "$result_observed" == "true" ]] || \
  die 'Harness execution completed but its structured result did not reach Cloud Logging within 120s.'
python3 - "$results_file" "$SCENARIO" "$REPEAT" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    entries = json.load(source)
if not entries:
    raise SystemExit("Harness execution completed without a structured suite result")
payload = entries[0].get("jsonPayload", {})
if not payload.get("all_persisted_evidence_verified"):
    raise SystemExit("Harness result did not verify persisted database evidence")
if not payload.get("all_recording_objects_verified"):
    raise SystemExit("Harness result did not verify deployed recording objects")
scenario = sys.argv[2]
repeat = int(sys.argv[3])
if scenario == "m35-e":
    expected_counts = {
        "m35_e_verified_iterations": repeat,
        "m35_e_clean_verifications": repeat,
        "m35_e_mismatch_verifications": repeat,
        "m35_e_clean_render_preparations": repeat,
        "m35_e_mismatch_render_preparations": repeat,
        "m35_e_render_exposures_recorded": repeat,
    }
    if payload.get("m35_e_verified") is not True:
        raise SystemExit("M3.5-E suite did not complete its acceptance gate")
    for field, expected in expected_counts.items():
        if payload.get(field) != expected:
            raise SystemExit(f"M3.5-E result has invalid {field}")
    runs = payload.get("runs")
    if (
        not isinstance(runs, list)
        or len(runs) != repeat * 2
        or any(not isinstance(run, dict) for run in runs)
    ):
        raise SystemExit("M3.5-E result does not contain the Priya/Rohit pair")
    for iteration in range(1, repeat + 1):
        pair = [run for run in runs if run.get("iteration") == iteration]
        labels = {run.get("label") for run in pair}
        if labels != {"m35-e-priya-ds160-clean", "m35-e-rohit-ds160-mismatch"}:
            raise SystemExit("M3.5-E iteration did not run clean Priya and mismatched Rohit")
        priya = next(run for run in pair if run.get("label") == "m35-e-priya-ds160-clean")
        rohit = next(run for run in pair if run.get("label") == "m35-e-rohit-ds160-mismatch")
        if (
            priya.get("m35_ds160_rendered_conflict_count") != 0
            or priya.get("m35_ds160_render_exposure_recorded") is not False
            or priya.get("m35_ds160_clean_zero_probes") is not True
        ):
            raise SystemExit("M3.5-E Priya run was not clean")
        if (
            rohit.get("m35_ds160_rendered_conflict_count") != 1
            or rohit.get("m35_ds160_render_exposure_recorded") is not True
            or rohit.get("m35_ds160_render_source_contract_verified") is not True
            or rohit.get("m35_ds160_probe_count") != 1
            or rohit.get("m35_ds160_probe_event_count") != 1
            or rohit.get("m35_ds160_probe_spoken_verified") is not True
            or rohit.get("m35_ds160_exposure_verified") is not True
            or rohit.get("m35_ds160_exposure_preceded_plan") is not True
            or rohit.get("m35_ds160_document_mismatch_verified") is not True
        ):
            raise SystemExit("M3.5-E Rohit run lacks exact rendered and spoken mismatch evidence")
print(json.dumps(payload, sort_keys=True))
PY

log "Voice harness execution passed: $execution_name"
