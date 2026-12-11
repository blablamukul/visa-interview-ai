from __future__ import annotations

import argparse
import json
import traceback
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from tools import voice_client
from tools.voice_harness.firebase_auth import (
    FIREBASE_WEB_API_KEY_ENV,
    TEST_EMAIL_ENV,
    TEST_PASSWORD_ENV,
    firebase_password_credentials,
    resolve_harness_id_token,
)
from tools.voice_harness.planner import PlanReservation


def auth_environment() -> dict[str, str]:
    return {
        TEST_EMAIL_ENV: "applicant@example.test",
        TEST_PASSWORD_ENV: "password-secret",
        FIREBASE_WEB_API_KEY_ENV: "firebase-api-key",
    }


@dataclass(frozen=True)
class _ScenarioResult:
    name: str


class _FakeVoiceHarnessClient:
    observed_token: str | None = None
    observed_session_id: str | None = None
    observed_plan_id: str | None = None

    def __init__(
        self,
        url: str,
        *,
        token: str,
        session_id: str | None,
        plan_id: str | None,
        **kwargs: object,
    ) -> None:
        del url, kwargs
        type(self).observed_token = token
        type(self).observed_session_id = session_id
        type(self).observed_plan_id = plan_id
        self.session_id = session_id or "generated-session"
        self.officer_audio = bytearray()

    async def __aenter__(self) -> _FakeVoiceHarnessClient:
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        del exc_type, exc, traceback


class _FakeScenarioRunner:
    def __init__(self, client: _FakeVoiceHarnessClient, fixture_dir: Path) -> None:
        del client, fixture_dir

    async def run(self, scenario: str, **kwargs: object) -> _ScenarioResult:
        del kwargs
        return _ScenarioResult(name=scenario)


class FirebasePasswordCredentialsTests(unittest.TestCase):
    def test_credentials_never_expose_values_in_their_representation(self) -> None:
        environment = auth_environment()

        credentials = firebase_password_credentials(environment)
        rendered = repr(credentials)

        for secret in environment.values():
            self.assertNotIn(secret, rendered)

    def test_missing_configuration_names_variables_without_exposing_supplied_values(self) -> None:
        environment = auth_environment()
        environment.pop(FIREBASE_WEB_API_KEY_ENV)

        with self.assertRaisesRegex(RuntimeError, FIREBASE_WEB_API_KEY_ENV) as raised:
            firebase_password_credentials(environment)

        rendered = str(raised.exception)
        self.assertNotIn(environment[TEST_EMAIL_ENV], rendered)
        self.assertNotIn(environment[TEST_PASSWORD_ENV], rendered)


class FirebaseIdTokenTests(unittest.IsolatedAsyncioTestCase):
    async def test_voice_client_acquires_a_fresh_token_before_connecting(self) -> None:
        environment = auth_environment()
        resolver = AsyncMock(return_value="fresh-id-token")
        reserver = AsyncMock(
            return_value=PlanReservation(
                plan_id="plan_0123456789abcdef01234567",
                session_id="reserved-session-7",
                status="ready",
            )
        )
        args = argparse.Namespace(
            url="ws://example.test/ws/browser",
            planner_url=None,
            scenario="quiet-speech",
            session_id=None,
            persona_id="strict",
            case_profile=None,
            realism="standard",
            provider="gemini",
            azure_role=None,
            target_seconds=1,
            patience_budget_ms=18_000,
            expected_interruption_reason="patience_budget",
            fixture_dir=Path("/fixtures"),
            capture=None,
            evidence_file=None,
            database_url_env="DATABASE_URL",
            verify_recording_objects=False,
            verify_production_glass=False,
            minimum_glass_attenuation_db=10.0,
        )

        with (
            patch.object(voice_client, "resolve_harness_id_token", resolver),
            patch.object(voice_client, "reserve_interview_plan", reserver),
            patch.object(voice_client, "VoiceHarnessClient", _FakeVoiceHarnessClient),
            patch.object(voice_client, "HarnessScenarioRunner", _FakeScenarioRunner),
        ):
            result = await voice_client.run(args, environment=environment)

        resolver.assert_awaited_once_with(
            environment,
            token_override=None,
            requester=None,
        )
        self.assertEqual(_FakeVoiceHarnessClient.observed_token, "fresh-id-token")
        self.assertEqual(_FakeVoiceHarnessClient.observed_session_id, "reserved-session-7")
        self.assertEqual(
            _FakeVoiceHarnessClient.observed_plan_id,
            "plan_0123456789abcdef01234567",
        )
        reserver.assert_awaited_once_with(
            "http://example.test/api/interview-plans",
            id_token="fresh-id-token",
            persona_id="strict",
            realism_level="standard",
            requester=None,
        )
        self.assertEqual(
            result,
            {
                "name": "quiet-speech",
                "plan_id": "plan_0123456789abcdef01234567",
                "session_id": "reserved-session-7",
            },
        )
        self.assertNotIn("fresh-id-token", repr(result))

    async def test_password_sign_in_returns_only_the_fresh_id_token(self) -> None:
        observed: dict[str, object] = {}

        def requester(
            url: str,
            body: bytes,
            headers: dict[str, str],
            timeout_seconds: float,
        ) -> tuple[int, bytes]:
            observed.update(
                url=url,
                body=json.loads(body),
                headers=dict(headers),
                timeout_seconds=timeout_seconds,
            )
            return 200, json.dumps(
                {
                    "idToken": "fresh-id-token",
                    "refreshToken": "unused-refresh-token",
                    "expiresIn": "3600",
                }
            ).encode()

        token = await resolve_harness_id_token(
            auth_environment(),
            requester=requester,
        )

        self.assertEqual(token, "fresh-id-token")
        self.assertEqual(
            parse_qs(urlsplit(str(observed["url"])).query)["key"], ["firebase-api-key"]
        )
        self.assertEqual(
            observed["body"],
            {
                "email": "applicant@example.test",
                "password": "password-secret",
                "returnSecureToken": True,
            },
        )
        self.assertEqual(
            observed["headers"], {"Accept": "application/json", "Content-Type": "application/json"}
        )
        self.assertEqual(observed["timeout_seconds"], 20.0)

    async def test_explicit_test_override_bypasses_password_auth(self) -> None:
        called = False

        def requester(
            url: str,
            body: bytes,
            headers: dict[str, str],
            timeout_seconds: float,
        ) -> tuple[int, bytes]:
            nonlocal called
            del url, body, headers, timeout_seconds
            called = True
            return 500, b""

        token = await resolve_harness_id_token(
            {},
            token_override=" isolated-test-token ",
            requester=requester,
        )

        self.assertEqual(token, "isolated-test-token")
        self.assertFalse(called)

    async def test_transport_failures_suppress_urls_and_credentials(self) -> None:
        environment = auth_environment()

        def requester(
            url: str,
            body: bytes,
            headers: dict[str, str],
            timeout_seconds: float,
        ) -> tuple[int, bytes]:
            del timeout_seconds
            raise RuntimeError(f"{url} {body!r} {headers!r}")

        with self.assertRaisesRegex(
            RuntimeError,
            "^Firebase test-account authentication failed$",
        ) as raised:
            await resolve_harness_id_token(environment, requester=requester)

        rendered = "".join(traceback.format_exception(raised.exception))
        for secret in environment.values():
            self.assertNotIn(secret, rendered)

    async def test_rejected_responses_do_not_expose_response_tokens(self) -> None:
        def requester(
            url: str,
            body: bytes,
            headers: dict[str, str],
            timeout_seconds: float,
        ) -> tuple[int, bytes]:
            del url, body, headers, timeout_seconds
            return 400, b'{"idToken":"rejected-token","refreshToken":"refresh-secret"}'

        with self.assertRaisesRegex(
            RuntimeError,
            "^Firebase test-account authentication failed$",
        ) as raised:
            await resolve_harness_id_token(auth_environment(), requester=requester)

        self.assertNotIn("rejected-token", str(raised.exception))
        self.assertNotIn("refresh-secret", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
