from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_SCRIPT = REPO_ROOT / "infra" / "gcp" / "deploy.sh"


def _write_fake_gcloud(tmp_path: Path) -> tuple[Path, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_path = tmp_path / "gcloud.log"
    gcloud = bin_dir / "gcloud"
    gcloud.write_text(
        """#!/usr/bin/env bash
set -o errexit
set -o nounset
set -o pipefail

printf '%q ' "$@" >>"$FAKE_GCLOUD_LOG"
printf '\n' >>"$FAKE_GCLOUD_LOG"

if [[ "$1" == "compute" && "$2" == "addresses" && "$3" == "describe" ]]; then
  printf '%s\n' '203.0.113.10'
  exit 0
fi

if [[ "$1" == "secrets" && "$2" == "versions" && "$3" == "list" ]]; then
  printf '%s\n' 'projects/example/secrets/example/versions/1'
  exit 0
fi

if [[ "$1" == "run" && "$2" == "services" && "$3" == "describe" ]]; then
  printf '%s\n' 'https://visavoice-worker.example.invalid'
  exit 0
fi

if [[ "${FAIL_SEED_EXECUTION:-false}" == "true" ]] \
  && [[ "$1" == "run" && "$2" == "jobs" && "$3" == "execute" ]]; then
  for argument in "$@"; do
    if [[ "$argument" == "--args=seed" ]]; then
      exit 17
    fi
  done
fi
"""
    )
    gcloud.chmod(0o755)
    return bin_dir, log_path


def _write_config(tmp_path: Path) -> Path:
    config = tmp_path / "config.env"
    config.write_text(
        "\n".join(
            (
                "GCP_PROJECT_ID=visavoice-gcp-project",
                "GCP_REGION=asia-south1",
                "RESOURCE_PREFIX=visavoice",
                "TLS_MODE=self-signed",
                "PUBLIC_BASE_URL=https://visavoice.example.invalid",
                "",
            )
        )
    )
    return config


def _run_deploy(
    tmp_path: Path, *, apply: bool, fail_seed: bool = False
) -> subprocess.CompletedProcess[str]:
    bin_dir, log_path = _write_fake_gcloud(tmp_path)
    config = _write_config(tmp_path)
    command = [
        str(DEPLOY_SCRIPT),
        "--backend-image",
        "example.invalid/visavoice-backend:test",
        "--frontend-image",
        "example.invalid/visavoice-frontend:test",
        "--harness-image",
        "example.invalid/visavoice-voice-harness:test",
        "--config",
        str(config),
    ]
    if apply:
        command.insert(1, "--apply")

    environment = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_GCLOUD_LOG": str(log_path),
        "FAIL_SEED_EXECUTION": "true" if fail_seed else "false",
    }
    return subprocess.run(
        command,
        cwd=REPO_ROOT,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )


def test_deploy_plan_seeds_after_schema_and_registry_before_services(tmp_path: Path) -> None:
    result = _run_deploy(tmp_path, apply=False)

    assert result.returncode == 0, result.stderr
    output = f"{result.stdout}\n{result.stderr}"
    planned = output.splitlines()
    migrate_position = next(
        index
        for index, line in enumerate(planned)
        if "gcloud run jobs execute visavoice-migrate" in line and "--args=migrate" in line
    )
    registry_position = next(
        index
        for index, line in enumerate(planned)
        if "gcloud run jobs execute visavoice-migrate" in line and "--args=registry-sync" in line
    )
    seed_position = next(
        index
        for index, line in enumerate(planned)
        if "gcloud run jobs execute visavoice-seed" in line and "--args=seed" in line
    )
    worker_position = next(
        index for index, line in enumerate(planned) if "gcloud run deploy visavoice-worker" in line
    )
    assert migrate_position < registry_position < seed_position < worker_position

    release_job_plan = next(
        line for line in planned if "gcloud run jobs update visavoice-migrate" in line
    )
    seed_job_plan = next(
        line for line in planned if "gcloud run jobs update visavoice-seed" in line
    )
    assert "--network=visavoice-vpc" in release_job_plan
    assert "--subnet=visavoice-app" in release_job_plan
    assert "--vpc-egress=private-ranges-only" in release_job_plan
    assert "DATABASE_URL=database-url:latest" in release_job_plan
    assert (
        "--service-account=visavoice-seed@visavoice-gcp-project.iam.gserviceaccount.com"
        in seed_job_plan
    )
    assert "SEED_ENV=deployed" in seed_job_plan
    assert "SEED_REQUIRE_EXTRACTION=true" in seed_job_plan
    assert "DATABASE_URL=database-url:latest" in seed_job_plan
    assert "GOOGLE_API_KEY=google-api-key:latest" in seed_job_plan
    harness_job_plan = next(
        line for line in planned if "gcloud run jobs update visavoice-voice-harness" in line
    )
    assert "VISAVOICE_TEST_EMAIL=arjun.test@visavoice.test" in harness_job_plan
    assert "VISAVOICE_TEST_PASSWORD=visavoice-test-arjun-password:latest" in harness_job_plan
    assert "VISAVOICE_PRIYA_TEST_EMAIL=priya.test@visavoice.test" in harness_job_plan
    assert "VISAVOICE_PRIYA_TEST_PASSWORD=visavoice-test-priya-password:latest" in harness_job_plan
    assert "secrets versions access" not in output


def test_seed_failure_stops_release_before_service_deployment(tmp_path: Path) -> None:
    result = _run_deploy(tmp_path, apply=True, fail_seed=True)

    assert result.returncode != 0
    assert "Release task 'seed' failed; service deployment was not started." in result.stderr
    gcloud_log = (tmp_path / "gcloud.log").read_text()
    assert "--args=seed" in gcloud_log
    assert "run deploy" not in gcloud_log
    assert "secrets versions access" not in gcloud_log
