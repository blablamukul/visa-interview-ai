from __future__ import annotations

import io
import json
import subprocess
import sys
import traceback
import unittest
import wave
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from tools.m3_report_verifier import (
    AuthIdentity,
    VerificationError,
    load_database_evidence,
    render_safe_json,
    validate_report_document,
    verify_m3_report,
)

SESSION_ID = "session-m3-01"
TOKEN = "programmatic-id-token-secret"
ORIGIN = "https://visavoice.example.test"
REF_ID = "audio-ref-001"
REPO_ROOT = Path(__file__).resolve().parents[2]


def _wav_bytes(
    *,
    duration_ms: int = 300,
    sample_rate_hz: int = 16_000,
    channels: int = 1,
    silent: bool = False,
    phase: int = 0,
) -> bytes:
    frame_count = duration_ms * sample_rate_hz // 1_000
    samples = bytearray()
    for index in range(frame_count):
        value = 0 if silent else (8_000 if (index + phase) % 2 else -8_000)
        for _ in range(channels):
            samples.extend(value.to_bytes(2, "little", signed=True))
    output = io.BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate_hz)
        wav_file.writeframes(bytes(samples))
    return output.getvalue()


def _ref(audio_ref_id: str = REF_ID, *, start_ms: int = 100, end_ms: int = 400) -> dict[str, Any]:
    return {
        "turn_id": "turn-user-1",
        "start_ms": start_ms,
        "end_ms": end_ms,
        "audio_ref_id": audio_ref_id,
    }


def _audio_ref(
    audio_ref_id: str = REF_ID,
    *,
    start_ms: int = 100,
    end_ms: int = 400,
) -> dict[str, Any]:
    return {
        "id": audio_ref_id,
        "turn_id": "turn-user-1",
        "track": "caller",
        "start_ms": start_ms,
        "end_ms": end_ms,
        "peaks": [7] * 16,
        "path": f"/api/reports/{SESSION_ID}/audio/{audio_ref_id}",
    }


def report_document() -> dict[str, Any]:
    dimensions = []
    for index, key in enumerate(
        (
            "intent_to_return",
            "financial_credibility",
            "academic_purpose_credibility",
            "consistency",
            "delivery",
        ),
        start=1,
    ):
        dimensions.append(
            {
                "key": key,
                "score": 70,
                "weight": 0.2,
                "summary": f"Dimension {index} summary",
                "findings": [
                    {
                        "id": f"finding-{index}",
                        "severity": "warning",
                        "text": f"Finding {index}",
                        "refs": [_ref()],
                        "model_answer": "A concise case-grounded answer.",
                        "drill_category": key,
                    }
                ],
            }
        )
    return {
        "schema_version": "report.v1",
        "session_id": SESSION_ID,
        "readiness_score": 70,
        "band": "nearly_ready",
        "verdict": {
            "outcome": "refused_214b",
            "framing": "In this simulation, this officer would have refused the application.",
            "officer_note": (
                "The funding explanation was inconsistent. "
                "That contradiction made the simulated decision turn against the applicant."
            ),
            "turning_point_ref": _ref(),
        },
        "dimensions": dimensions,
        "traps": [
            {
                "id": "loan-trap",
                "outcome": "contradicted",
                "detail": "The loan amounts conflicted.",
                "applicant_statement": "The amount was forty lakh.",
                "case_file_statement": "The amount was thirty-eight lakh.",
                "refs": [_ref()],
            }
        ],
        "key_moments": [
            {
                "type": "contradiction",
                "ref": _ref(),
                "text": "The loan answer changed.",
            }
        ],
        "delivery_metrics": {},
        "drill_recommendations": [],
        "transcript": [],
        "audio_refs": {REF_ID: _audio_ref()},
        "disclaimer": "Practice simulation.",
        "judge_meta": {},
    }


def _json_response(payload: object, status: int = 200) -> tuple[int, bytes, dict[str, str]]:
    return status, json.dumps(payload).encode(), {"Content-Type": "application/json"}


class FakeRequester:
    def __init__(self) -> None:
        self.responses: dict[tuple[str, str], deque[tuple[int, bytes, dict[str, str]]]] = (
            defaultdict(deque)
        )
        self.calls: list[tuple[str, str, dict[str, str]]] = []

    def add(
        self,
        method: str,
        path: str,
        response: tuple[int, bytes, dict[str, str]],
    ) -> None:
        self.responses[(method, path)].append(response)

    def __call__(
        self,
        method: str,
        url: str,
        body: bytes | None,
        headers: dict[str, str],
        timeout_seconds: float,
        max_response_bytes: int,
    ) -> tuple[int, bytes, dict[str, str]]:
        del body, timeout_seconds, max_response_bytes
        path = urlsplit(url).path
        self.calls.append((method, path, dict(headers)))
        queue = self.responses[(method, path)]
        if not queue:
            raise AssertionError(f"No fake response for {method} {path}")
        return queue.popleft()


async def _no_sleep(_: float) -> None:
    return None


def ready_requester(
    *,
    report: dict[str, Any] | None = None,
    wav: bytes | None = None,
    audio_content_type: str = "audio/wav",
) -> FakeRequester:
    requester = FakeRequester()
    requester.add(
        "GET",
        "/api/auth/me",
        _json_response({"user_id": "user-m3", "org_id": "org-m3"}),
    )
    requester.add(
        "GET",
        f"/api/interview-sessions/{SESSION_ID}",
        _json_response(
            {
                "session_id": SESSION_ID,
                "status": "completed",
                "report_status": "ready",
                "report_ready": True,
            }
        ),
    )
    requester.add("GET", f"/api/reports/{SESSION_ID}", _json_response(report or report_document()))
    requester.add(
        "GET",
        f"/api/reports/{SESSION_ID}/audio/{REF_ID}",
        (200, wav or _wav_bytes(), {"Content-Type": audio_content_type}),
    )
    return requester


class ReportContractTests(unittest.TestCase):
    def test_validates_mandatory_report_sections_and_exact_reference_map(self) -> None:
        contract = validate_report_document(report_document(), expected_session_id=SESSION_ID)

        self.assertEqual(contract.dimensions, 5)
        self.assertEqual(contract.findings, 5)
        self.assertEqual(contract.traps, 1)
        self.assertEqual(contract.key_moments, 1)
        self.assertEqual(set(contract.audio_refs), {REF_ID})

    def test_rejects_finding_without_a_playable_reference(self) -> None:
        report = report_document()
        report["dimensions"][0]["findings"][0]["refs"] = []

        with self.assertRaisesRegex(
            VerificationError, "finding has no playable reference"
        ) as raised:
            validate_report_document(report, expected_session_id=SESSION_ID)

        self.assertEqual(raised.exception.code, "missing_playable_reference")

    def test_rejects_verdict_without_a_playable_reference(self) -> None:
        report = report_document()
        report["verdict"].pop("turning_point_ref")

        with self.assertRaises(VerificationError) as raised:
            validate_report_document(report, expected_session_id=SESSION_ID)

        self.assertEqual(raised.exception.code, "missing_playable_reference")

    def test_rejects_one_sentence_officer_note(self) -> None:
        report = report_document()
        report["verdict"]["officer_note"] = "The funding explanation was inconsistent."

        with self.assertRaisesRegex(VerificationError, "two or three sentences") as raised:
            validate_report_document(report, expected_session_id=SESSION_ID)

        self.assertEqual(raised.exception.code, "invalid_report")

    def test_rejects_reused_reference_id_with_different_span(self) -> None:
        report = report_document()
        report["dimensions"][1]["findings"][0]["refs"] = [_ref(start_ms=101, end_ms=400)]

        with self.assertRaises(VerificationError) as raised:
            validate_report_document(report, expected_session_id=SESSION_ID)

        self.assertEqual(raised.exception.code, "duplicate_reference_mismatch")

    def test_rejects_orphaned_audio_map_entries(self) -> None:
        report = report_document()
        report["audio_refs"]["audio-ref-orphan"] = _audio_ref("audio-ref-orphan")

        with self.assertRaises(VerificationError) as raised:
            validate_report_document(report, expected_session_id=SESSION_ID)

        self.assertEqual(raised.exception.code, "reference_map_mismatch")

    def test_accepts_not_observed_trap_without_a_reference(self) -> None:
        report = report_document()
        report["traps"][0]["outcome"] = "not_observed"
        report["traps"][0]["refs"] = []

        contract = validate_report_document(report, expected_session_id=SESSION_ID)

        self.assertEqual(contract.traps, 1)

    def test_rejects_observed_trap_without_a_reference(self) -> None:
        report = report_document()
        report["traps"][0]["refs"] = []

        with self.assertRaises(VerificationError) as raised:
            validate_report_document(report, expected_session_id=SESSION_ID)

        self.assertEqual(raised.exception.code, "missing_playable_reference")

    def test_rejects_missing_trap_evidence(self) -> None:
        report = report_document()
        report["traps"] = []

        with self.assertRaises(VerificationError) as raised:
            validate_report_document(report, expected_session_id=SESSION_ID)

        self.assertEqual(raised.exception.code, "invalid_report")


class M3VerifierHttpAndAudioTests(unittest.IsolatedAsyncioTestCase):
    async def test_complete_gate_polls_and_fetches_every_resource_with_auth(self) -> None:
        requester = ready_requester()
        requester.responses[("GET", f"/api/interview-sessions/{SESSION_ID}")].appendleft(
            _json_response(
                {
                    "session_id": SESSION_ID,
                    "status": "completed",
                    "report_status": "judging",
                    "report_ready": False,
                }
            )
        )

        result = await verify_m3_report(
            base_url=ORIGIN,
            session_id=SESSION_ID,
            environment={},
            token_override=TOKEN,
            requester=requester,
            sleeper=_no_sleep,
        )

        self.assertEqual(result["event"], "m3_report_verified")
        self.assertEqual(result["status_poll_count"], 2)
        self.assertEqual(result["audio"]["reference_count"], 1)
        self.assertEqual(result["audio"]["total_duration_ms"], 300)
        self.assertNotIn(TOKEN, render_safe_json(result, secrets=(TOKEN,)))
        self.assertTrue(requester.calls)
        for _, _, headers in requester.calls:
            self.assertEqual(headers["Authorization"], f"Bearer {TOKEN}")

    async def test_delayed_report_is_retried_once_then_polled(self) -> None:
        requester = ready_requester()
        status_path = f"/api/interview-sessions/{SESSION_ID}"
        requester.responses[("GET", status_path)].appendleft(
            _json_response(
                {
                    "session_id": SESSION_ID,
                    "status": "completed",
                    "report_status": "delayed",
                    "report_ready": False,
                }
            )
        )
        requester.add(
            "POST",
            f"/api/reports/{SESSION_ID}/retry",
            _json_response({"status": "queued", "path": "/interview/processing"}),
        )

        await verify_m3_report(
            base_url=ORIGIN,
            session_id=SESSION_ID,
            environment={},
            token_override=TOKEN,
            requester=requester,
            sleeper=_no_sleep,
        )

        retry_calls = [
            call
            for call in requester.calls
            if call[:2] == ("POST", f"/api/reports/{SESSION_ID}/retry")
        ]
        self.assertEqual(len(retry_calls), 1)

    async def test_rejects_audio_content_type_mismatch(self) -> None:
        requester = ready_requester(audio_content_type="application/octet-stream")

        with self.assertRaises(VerificationError) as raised:
            await verify_m3_report(
                base_url=ORIGIN,
                session_id=SESSION_ID,
                environment={},
                token_override=TOKEN,
                requester=requester,
                sleeper=_no_sleep,
            )

        self.assertEqual(raised.exception.code, "audio_type_mismatch")

    async def test_rejects_stereo_wav(self) -> None:
        requester = ready_requester(wav=_wav_bytes(channels=2))

        with self.assertRaises(VerificationError) as raised:
            await verify_m3_report(
                base_url=ORIGIN,
                session_id=SESSION_ID,
                environment={},
                token_override=TOKEN,
                requester=requester,
                sleeper=_no_sleep,
            )

        self.assertEqual(raised.exception.code, "invalid_audio_format")

    async def test_rejects_silent_wav(self) -> None:
        requester = ready_requester(wav=_wav_bytes(silent=True))

        with self.assertRaises(VerificationError) as raised:
            await verify_m3_report(
                base_url=ORIGIN,
                session_id=SESSION_ID,
                environment={},
                token_override=TOKEN,
                requester=requester,
                sleeper=_no_sleep,
            )

        self.assertEqual(raised.exception.code, "silent_audio")

    async def test_rejects_wav_duration_outside_tolerance(self) -> None:
        requester = ready_requester(wav=_wav_bytes(duration_ms=500))

        with self.assertRaises(VerificationError) as raised:
            await verify_m3_report(
                base_url=ORIGIN,
                session_id=SESSION_ID,
                environment={},
                token_override=TOKEN,
                requester=requester,
                sleeper=_no_sleep,
                duration_tolerance_ms=20,
            )

        self.assertEqual(raised.exception.code, "audio_duration_mismatch")

    async def test_rejects_duplicate_spans_that_return_different_audio(self) -> None:
        second_id = "audio-ref-002"
        report = report_document()
        report["audio_refs"][second_id] = _audio_ref(second_id)
        report["dimensions"][1]["findings"][0]["refs"] = [_ref(second_id)]
        requester = ready_requester(report=report)
        requester.add(
            "GET",
            f"/api/reports/{SESSION_ID}/audio/{second_id}",
            (200, _wav_bytes(phase=1), {"Content-Type": "audio/wav"}),
        )

        with self.assertRaises(VerificationError) as raised:
            await verify_m3_report(
                base_url=ORIGIN,
                session_id=SESSION_ID,
                environment={},
                token_override=TOKEN,
                requester=requester,
                sleeper=_no_sleep,
            )

        self.assertEqual(raised.exception.code, "duplicate_audio_mismatch")

    async def test_transport_exception_cannot_leak_token_through_traceback(self) -> None:
        def leaking_requester(*args: object, **kwargs: object) -> tuple[int, bytes, dict[str, str]]:
            del args, kwargs
            raise RuntimeError(f"request failed with Authorization Bearer {TOKEN}")

        with self.assertRaises(VerificationError) as raised:
            await verify_m3_report(
                base_url=ORIGIN,
                session_id=SESSION_ID,
                environment={},
                token_override=TOKEN,
                requester=leaking_requester,
                sleeper=_no_sleep,
            )

        rendered_traceback = "".join(traceback.format_exception(raised.exception))
        self.assertEqual(raised.exception.code, "http_request_failed")
        self.assertNotIn(TOKEN, rendered_traceback)


class FakeDatabaseConnection:
    def __init__(self, *, latency_ms: int = 42_000, unsafe_model: bool = False) -> None:
        ended_at = datetime(2026, 7, 21, 4, 0, tzinfo=UTC)
        self.session = {"id": SESSION_ID, "status": "completed", "ended_at": ended_at}
        self.report = {
            "status": "ready",
            "schema_version": "report.v1",
            "ready_at": ended_at + timedelta(milliseconds=latency_ms),
        }
        self.invocations = [
            {
                "provider": "azure",
                "model_id": "bad model secret" if unsafe_model else "gpt-5.6-sol",
                "status": "succeeded",
                "latency_ms": 12_345,
                "input_tokens": 900,
                "output_tokens": 300,
                "cost_microusd": 12_000,
            }
        ]
        self.query_args: list[tuple[str, tuple[object, ...]]] = []
        self.closed = False

    async def fetchrow(self, query: str, *args: object) -> dict[str, Any] | None:
        self.query_args.append((query, args))
        return self.session if "FROM interview_sessions" in query else self.report

    async def fetch(self, query: str, *args: object) -> list[dict[str, Any]]:
        self.query_args.append((query, args))
        return self.invocations

    async def close(self) -> None:
        self.closed = True


class DatabaseEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_database_evidence_is_owner_and_tenant_scoped_and_allow_listed(self) -> None:
        connection = FakeDatabaseConnection()
        observed_url: list[str] = []

        async def connector(url: str) -> FakeDatabaseConnection:
            observed_url.append(url)
            return connection

        result = await load_database_evidence(
            "postgresql+asyncpg://db-user:db-password@db.example.test/app",
            session_id=SESSION_ID,
            identity=AuthIdentity(user_id="user-m3", org_id="org-m3"),
            connector=connector,
        )

        self.assertEqual(result["end_to_ready_ms"], 42_000)
        self.assertEqual(result["judge_invocation_count"], 1)
        self.assertEqual(
            result["judge_invocations"][0],
            {
                "provider": "azure",
                "model": "gpt-5.6-sol",
                "status": "succeeded",
                "latency_ms": 12_345,
                "input_tokens": 900,
                "output_tokens": 300,
                "cost_microusd": 12_000,
            },
        )
        self.assertEqual(
            observed_url,
            ["postgresql://db-user:db-password@db.example.test/app"],
        )
        self.assertTrue(connection.closed)
        self.assertEqual(len(connection.query_args), 3)
        for query, args in connection.query_args:
            self.assertIn("org_id = $2", query)
            self.assertIn("user_id = $3", query)
            self.assertEqual(args, (SESSION_ID, "org-m3", "user-m3"))
        rendered = render_safe_json(result, secrets=("db-password",))
        self.assertNotIn("user-m3", rendered)
        self.assertNotIn("org-m3", rendered)
        self.assertNotIn("db-password", rendered)

    async def test_database_gate_rejects_end_to_ready_latency_over_three_minutes(self) -> None:
        connection = FakeDatabaseConnection(latency_ms=180_001)

        async def connector(_: str) -> FakeDatabaseConnection:
            return connection

        with self.assertRaises(VerificationError) as raised:
            await load_database_evidence(
                "postgresql://redacted",
                session_id=SESSION_ID,
                identity=AuthIdentity(user_id="user-m3", org_id="org-m3"),
                connector=connector,
            )

        self.assertEqual(raised.exception.code, "report_latency_exceeded")

    async def test_database_gate_rejects_unsafe_provider_model_labels(self) -> None:
        connection = FakeDatabaseConnection(unsafe_model=True)

        async def connector(_: str) -> FakeDatabaseConnection:
            return connection

        with self.assertRaises(VerificationError) as raised:
            await load_database_evidence(
                "postgresql://redacted",
                session_id=SESSION_ID,
                identity=AuthIdentity(user_id="user-m3", org_id="org-m3"),
                connector=connector,
            )

        self.assertEqual(raised.exception.code, "unsafe_database_evidence")


class SafeOutputTests(unittest.TestCase):
    def test_verifier_is_directly_runnable_from_the_repository_root(self) -> None:
        completed = subprocess.run(
            [sys.executable, "tools/m3_report_verifier.py", "--help"],
            cwd=REPO_ROOT,
            check=False,
            capture_output=True,
            text=True,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("intentionally not accepted as CLI arguments", completed.stdout)

    def test_safe_renderer_rejects_any_secret_that_reaches_the_summary(self) -> None:
        with self.assertRaises(VerificationError) as raised:
            render_safe_json({"unsafe": TOKEN}, secrets=(TOKEN,))

        self.assertEqual(raised.exception.code, "unsafe_output")

    def test_programmatic_auth_identity_representation_hides_owner_ids(self) -> None:
        identity = AuthIdentity(user_id="user-private", org_id="org-private")

        self.assertNotIn("user-private", repr(identity))
        self.assertNotIn("org-private", repr(identity))


if __name__ == "__main__":
    unittest.main()
