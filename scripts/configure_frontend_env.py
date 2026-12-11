#!/usr/bin/env python3
"""Write local Firebase Web SDK config without exposing credential values."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = REPO_ROOT / "frontend" / ".env.local"
DEFAULT_PROJECT_ID = "visavoice-gcp-project"
DEFAULT_WEB_APP_DISPLAY_NAME = "VisaVoice Web"
FIREBASE_API_BASE = "https://firebase.googleapis.com"
DEFAULT_BACKEND_URL = "http://127.0.0.1:8000"

FIREBASE_ENV_FIELDS = (
    ("apiKey", "NEXT_PUBLIC_FIREBASE_API_KEY"),
    ("authDomain", "NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN"),
    ("projectId", "NEXT_PUBLIC_FIREBASE_PROJECT_ID"),
    ("storageBucket", "NEXT_PUBLIC_FIREBASE_STORAGE_BUCKET"),
    ("messagingSenderId", "NEXT_PUBLIC_FIREBASE_MESSAGING_SENDER_ID"),
    ("appId", "NEXT_PUBLIC_FIREBASE_APP_ID"),
    ("measurementId", "NEXT_PUBLIC_FIREBASE_MEASUREMENT_ID"),
)
REQUIRED_FIREBASE_FIELDS = tuple(
    firebase_name for firebase_name, _ in FIREBASE_ENV_FIELDS if firebase_name != "measurementId"
)
SAFE_APP_ID = re.compile(r"^[A-Za-z0-9._:-]+$")


class CommandRunner(Protocol):
    def __call__(self, command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]: ...


FirebaseGetJson = Callable[..., dict[str, Any]]


class FrontendBootstrapError(RuntimeError):
    """A safe-to-display local bootstrap failure."""


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Fetch the existing Firebase Web SDK config with the active gcloud identity and "
            "write frontend/.env.local without printing config values."
        )
    )
    parser.add_argument("--project", default=DEFAULT_PROJECT_ID)
    parser.add_argument("--app-display-name", default=DEFAULT_WEB_APP_DISPLAY_NAME)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    return parser.parse_args(argv)


def _gcloud_access_token(command_runner: CommandRunner) -> str:
    try:
        result = command_runner(
            ["gcloud", "auth", "print-access-token", "--quiet"],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError as error:
        raise FrontendBootstrapError(
            "gcloud is unavailable; install it and authenticate before retrying"
        ) from error
    if result.returncode != 0:
        raise FrontendBootstrapError(
            "gcloud could not mint an access token; its diagnostic output was suppressed"
        )
    token = result.stdout.strip()
    if not token:
        raise FrontendBootstrapError("gcloud returned an empty access token")
    return token


def _firebase_get_json(url: str, *, token: str, project_id: str) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "X-Goog-User-Project": project_id,
            "Accept": "application/json",
            "User-Agent": "visavoice-local-bootstrap/1",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        raise FrontendBootstrapError(
            f"Firebase Management API returned HTTP {error.code}; response body suppressed"
        ) from error
    except urllib.error.URLError as error:
        raise FrontendBootstrapError("Firebase Management API request failed") from error
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise FrontendBootstrapError("Firebase Management API returned invalid JSON") from error
    if not isinstance(payload, dict):
        raise FrontendBootstrapError("Firebase Management API returned an invalid response shape")
    return payload


def _list_matching_apps(
    *,
    project_id: str,
    display_name: str,
    token: str,
    firebase_get_json: FirebaseGetJson,
) -> list[dict[str, Any]]:
    apps: list[dict[str, Any]] = []
    page_token = ""
    while True:
        query = {"pageSize": "100"}
        if page_token:
            query["pageToken"] = page_token
        url = (
            f"{FIREBASE_API_BASE}/v1beta1/projects/{project_id}/webApps?"
            f"{urllib.parse.urlencode(query)}"
        )
        payload = firebase_get_json(url, token=token, project_id=project_id)
        raw_apps = payload.get("apps", [])
        if not isinstance(raw_apps, list):
            raise FrontendBootstrapError("Firebase Web app listing had an invalid response shape")
        apps.extend(
            app
            for app in raw_apps
            if isinstance(app, dict)
            and app.get("displayName") == display_name
            and app.get("state", "ACTIVE") == "ACTIVE"
        )
        next_page_token = payload.get("nextPageToken", "")
        if not next_page_token:
            return apps
        if not isinstance(next_page_token, str):
            raise FrontendBootstrapError("Firebase Web app listing had an invalid page token")
        page_token = next_page_token


def _fetch_existing_web_config(
    *,
    project_id: str,
    display_name: str,
    token: str,
    firebase_get_json: FirebaseGetJson,
) -> dict[str, str]:
    matches = _list_matching_apps(
        project_id=project_id,
        display_name=display_name,
        token=token,
        firebase_get_json=firebase_get_json,
    )
    if len(matches) != 1:
        raise FrontendBootstrapError(
            f"expected exactly one active Firebase Web app named {display_name!r}; "
            f"found {len(matches)}"
        )

    app_id = matches[0].get("appId")
    if not isinstance(app_id, str) or not SAFE_APP_ID.fullmatch(app_id):
        raise FrontendBootstrapError("Firebase Web app returned an invalid app ID")
    url = f"{FIREBASE_API_BASE}/v1beta1/projects/{project_id}/webApps/{app_id}/config"
    payload = firebase_get_json(url, token=token, project_id=project_id)

    missing = [
        name
        for name in REQUIRED_FIREBASE_FIELDS
        if not isinstance(payload.get(name), str) or not payload[name].strip()
    ]
    if missing:
        raise FrontendBootstrapError(
            f"Firebase Web config is missing required fields: {', '.join(missing)}"
        )
    if payload["projectId"] != project_id:
        raise FrontendBootstrapError("Firebase Web config project ID does not match --project")

    normalized: dict[str, str] = {}
    for firebase_name, _ in FIREBASE_ENV_FIELDS:
        value = payload.get(firebase_name)
        if value is None and firebase_name == "measurementId":
            continue
        assert isinstance(value, str)
        if any(character in value for character in ("\x00", "\r", "\n")):
            raise FrontendBootstrapError(
                f"Firebase Web config field {firebase_name} contains unsafe characters"
            )
        normalized[firebase_name] = value
    return normalized


def _read_backend_url_assignment(output_path: Path) -> str:
    if not output_path.exists():
        return DEFAULT_BACKEND_URL
    try:
        lines = output_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as error:
        raise FrontendBootstrapError(
            "existing frontend environment file could not be read"
        ) from error

    assignments: list[str] = []
    for line in lines:
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, value = stripped.split("=", 1)
        if name.strip() == "BACKEND_URL":
            assignments.append(value)
    if len(assignments) > 1:
        raise FrontendBootstrapError(
            "existing frontend environment has duplicate BACKEND_URL values"
        )
    return assignments[0] if assignments else DEFAULT_BACKEND_URL


def _dotenv_value(value: str) -> str:
    if any(character in value for character in ("\x00", "\r", "\n")):
        raise FrontendBootstrapError("Firebase Web config contains an unsafe environment value")
    if re.fullmatch(r"[A-Za-z0-9_./:@+-]*", value):
        return value
    return json.dumps(value, ensure_ascii=False)


def _write_frontend_env(
    output_path: Path,
    *,
    backend_url_assignment: str,
    firebase_config: dict[str, str],
) -> None:
    lines = [
        "# Generated by scripts/configure_frontend_env.py. Do not commit this file.",
        f"BACKEND_URL={backend_url_assignment}",
        "",
    ]
    for firebase_name, environment_name in FIREBASE_ENV_FIELDS:
        value = firebase_config.get(firebase_name, "")
        lines.append(f"{environment_name}={_dotenv_value(value)}")
    rendered = "\n".join(lines) + "\n"

    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            dir=output_path.parent,
            prefix=f".{output_path.name}.",
            text=True,
        )
        temporary_path = Path(temporary_name)
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as destination:
            destination.write(rendered)
            destination.flush()
            os.fsync(destination.fileno())
        os.replace(temporary_path, output_path)
        os.chmod(output_path, 0o600)
        temporary_path = None
    except OSError as error:
        raise FrontendBootstrapError("frontend environment file could not be written") from error
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def main(
    argv: Sequence[str] | None = None,
    *,
    command_runner: CommandRunner = subprocess.run,
    firebase_get_json: FirebaseGetJson = _firebase_get_json,
) -> int:
    args = _parse_args(argv)
    try:
        token = _gcloud_access_token(command_runner)
        firebase_config = _fetch_existing_web_config(
            project_id=args.project,
            display_name=args.app_display_name,
            token=token,
            firebase_get_json=firebase_get_json,
        )
        backend_url_assignment = _read_backend_url_assignment(args.output)
        _write_frontend_env(
            args.output,
            backend_url_assignment=backend_url_assignment,
            firebase_config=firebase_config,
        )
    except FrontendBootstrapError as error:
        print(f"Frontend Firebase configuration failed: {error}.", file=sys.stderr)
        return 1
    finally:
        if "token" in locals():
            token = ""

    print("Frontend Firebase configuration written securely; credential values were not printed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
