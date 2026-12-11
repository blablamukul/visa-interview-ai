from __future__ import annotations

import importlib.util
import stat
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_ENV_HELPER = REPO_ROOT / "scripts" / "configure_frontend_env.py"


def _load_frontend_env_helper() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "configure_frontend_env",
        FRONTEND_ENV_HELPER,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_setup_fetches_checksum_pinned_turn_taking_models() -> None:
    result = subprocess.run(
        ["make", "--dry-run", "setup"],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert "uv run python scripts/fetch_turn_taking_models.py" in result.stdout


def test_frontend_env_cli_fetches_existing_web_app_without_exposing_values(
    tmp_path: Path,
    capsys: Any,
) -> None:
    helper = _load_frontend_env_helper()
    output_path = tmp_path / ".env.local"
    output_path.write_text(
        "BACKEND_URL=http://backend.internal:8000\nNEXT_PUBLIC_FIREBASE_API_KEY=stale-value\n",
        encoding="utf-8",
    )

    access_token = "fake-access-token-do-not-print"
    firebase_config = {
        "apiKey": "fake-web-api-key-do-not-print",
        "authDomain": "visavoice-gcp-project.firebaseapp.com",
        "projectId": "visavoice-gcp-project",
        "storageBucket": "visavoice-gcp-project.firebasestorage.app",
        "messagingSenderId": "123456789",
        "appId": "1:123456789:web:abcdef",
        "measurementId": "G-EXAMPLE",
    }
    requests: list[tuple[str, str, str]] = []

    def command_runner(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        assert command == ["gcloud", "auth", "print-access-token", "--quiet"]
        return subprocess.CompletedProcess(command, 0, f"{access_token}\n", "")

    def firebase_get_json(url: str, *, token: str, project_id: str) -> dict[str, Any]:
        requests.append((url, token, project_id))
        if url.endswith("/webApps?pageSize=100"):
            return {
                "apps": [
                    {
                        "appId": firebase_config["appId"],
                        "displayName": "VisaVoice Web",
                        "state": "ACTIVE",
                    }
                ]
            }
        assert url.endswith(f"/webApps/{firebase_config['appId']}/config")
        return firebase_config

    result = helper.main(
        ["--output", str(output_path)],
        command_runner=command_runner,
        firebase_get_json=firebase_get_json,
    )

    assert result == 0
    assert len(requests) == 2
    assert all(request[1] == access_token for request in requests)
    assert all(request[2] == "visavoice-gcp-project" for request in requests)

    configured = dict(
        line.split("=", 1)
        for line in output_path.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    )
    assert configured == {
        "BACKEND_URL": "http://backend.internal:8000",
        "NEXT_PUBLIC_FIREBASE_API_KEY": firebase_config["apiKey"],
        "NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN": firebase_config["authDomain"],
        "NEXT_PUBLIC_FIREBASE_PROJECT_ID": firebase_config["projectId"],
        "NEXT_PUBLIC_FIREBASE_STORAGE_BUCKET": firebase_config["storageBucket"],
        "NEXT_PUBLIC_FIREBASE_MESSAGING_SENDER_ID": firebase_config["messagingSenderId"],
        "NEXT_PUBLIC_FIREBASE_APP_ID": firebase_config["appId"],
        "NEXT_PUBLIC_FIREBASE_MEASUREMENT_ID": firebase_config["measurementId"],
    }
    assert stat.S_IMODE(output_path.stat().st_mode) == 0o600

    captured = capsys.readouterr()
    combined_output = f"{captured.out}\n{captured.err}"
    for sensitive_value in (access_token, *firebase_config.values()):
        assert sensitive_value not in combined_output


def test_frontend_env_cli_fails_atomically_when_config_is_incomplete(
    tmp_path: Path,
    capsys: Any,
) -> None:
    helper = _load_frontend_env_helper()
    output_path = tmp_path / ".env.local"
    original = "BACKEND_URL=http://127.0.0.1:8000\n"
    output_path.write_text(original, encoding="utf-8")

    def command_runner(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, "fake-access-token\n", "")

    def firebase_get_json(url: str, **_: Any) -> dict[str, Any]:
        if url.endswith("/webApps?pageSize=100"):
            return {
                "apps": [
                    {
                        "appId": "1:123456789:web:abcdef",
                        "displayName": "VisaVoice Web",
                        "state": "ACTIVE",
                    }
                ]
            }
        return {
            "authDomain": "visavoice-gcp-project.firebaseapp.com",
            "projectId": "visavoice-gcp-project",
            "storageBucket": "visavoice-gcp-project.firebasestorage.app",
            "messagingSenderId": "123456789",
            "appId": "1:123456789:web:abcdef",
        }

    result = helper.main(
        ["--output", str(output_path)],
        command_runner=command_runner,
        firebase_get_json=firebase_get_json,
    )

    assert result == 1
    assert output_path.read_text(encoding="utf-8") == original
    captured = capsys.readouterr()
    assert "missing required fields: apiKey" in captured.err
    assert "fake-access-token" not in captured.err


def test_frontend_env_cli_refuses_ambiguous_web_app_without_overwriting(
    tmp_path: Path,
    capsys: Any,
) -> None:
    helper = _load_frontend_env_helper()
    output_path = tmp_path / ".env.local"
    original = "BACKEND_URL=http://127.0.0.1:8000\n"
    output_path.write_text(original, encoding="utf-8")

    def command_runner(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, "fake-access-token\n", "")

    def firebase_get_json(_: str, **__: Any) -> dict[str, Any]:
        return {
            "apps": [
                {
                    "appId": "1:123456789:web:first",
                    "displayName": "VisaVoice Web",
                    "state": "ACTIVE",
                },
                {
                    "appId": "1:123456789:web:second",
                    "displayName": "VisaVoice Web",
                    "state": "ACTIVE",
                },
            ]
        }

    result = helper.main(
        ["--output", str(output_path)],
        command_runner=command_runner,
        firebase_get_json=firebase_get_json,
    )

    assert result == 1
    assert output_path.read_text(encoding="utf-8") == original
    captured = capsys.readouterr()
    assert (
        "expected exactly one active Firebase Web app named 'VisaVoice Web'; found 2"
        in captured.err
    )
    assert "web:first" not in captured.err
    assert "web:second" not in captured.err
