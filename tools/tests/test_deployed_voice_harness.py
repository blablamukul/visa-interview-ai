from __future__ import annotations

import argparse
import hashlib
import io
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import AsyncMock, patch

from tools.deployed_voice_harness import (
    build_execution_plan,
    execute_plan,
    render_structured_log,
    resolve_websocket_url,
)
from tools.voice_harness.assertions import (
    HarnessAssertionError,
    assert_distinct_case_plan_contexts,
)
from tools.voice_harness.evidence import (
    assert_persisted_realism,
    verify_recording_objects,
)
from tools.voice_harness.firebase_auth import (
    FIREBASE_WEB_API_KEY_ENV,
    TEST_EMAIL_ENV,
    TEST_PASSWORD_ENV,
)


def deployed_environment(*, include_database: bool = True) -> dict[str, str]:
    environment = {
        TEST_EMAIL_ENV: "applicant@example.test",
        TEST_PASSWORD_ENV: "password-secret",
        FIREBASE_WEB_API_KEY_ENV: "firebase-api-key",
    }
    if include_database:
        environment["DATABASE_URL"] = "postgresql://redacted"
    return environment


class DeployedHarnessPlanTests(unittest.TestCase):
    def test_m1_plan_uses_live_clean_pcm_for_same_source_production_dsp_gate(
        self,
    ) -> None:
        plan = build_execution_plan("m1")

        self.assertEqual(
            [run.label for run in plan],
            [
                "three-minute",
                "ramble-interruption",
                "barge-in",
                "spectral-clean",
                "spectral-standard",
            ],
        )
        self.assertEqual(plan[3].realism, "clean")
        self.assertEqual(plan[4].realism, "standard")
        self.assertEqual(plan[3].capture_name, "spectral-clean.wav")
        self.assertTrue(plan[3].verify_production_glass)
        self.assertFalse(plan[4].verify_production_glass)

    def test_single_scenario_selection_is_repeatable_for_m6_burn_in(self) -> None:
        plan = build_execution_plan("three-minute")

        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0].scenario, "three-minute")

    def test_m2_plan_runs_arjun_and_priya_with_reserved_case_plan_assertions(
        self,
    ) -> None:
        plan = build_execution_plan("m2")

        self.assertEqual([run.case_profile for run in plan], ["arjun", "priya", "priya"])
        self.assertTrue(plan[0].verify_arjun_loan_trap)
        self.assertTrue(plan[0].verify_immediate_case_contradiction_challenge)
        self.assertFalse(plan[1].verify_arjun_loan_trap)
        self.assertEqual(
            [run.scenario for run in plan],
            ["case-plan", "case-plan", "plan-want-interruption"],
        )
        self.assertTrue(plan[2].verify_plan_want_cutoff)
        self.assertEqual(plan[2].persona_id, "strict")
        self.assertEqual(plan[2].patience_budget_ms, 11_000)
        self.assertEqual(plan[2].expected_interruption_reason, "patience_budget")
        self.assertNotEqual(plan[0].auth_password_env, plan[1].auth_password_env)
        self.assertEqual(plan[1].auth_password_env, plan[2].auth_password_env)

    def test_m35_a_plan_covers_full_truth_patience_and_barge_in(self) -> None:
        plan = build_execution_plan("m35-a")

        self.assertEqual(
            [run.scenario for run in plan],
            ["case-plan", "ramble-interruption", "barge-in-partial"],
        )
        self.assertTrue(plan[0].verify_canonical_transcript)
        self.assertTrue(plan[0].require_spoken_verdict)
        self.assertTrue(plan[0].verify_report_canonical)
        self.assertEqual(plan[1].patience_budget_ms, 11_000)
        self.assertEqual(plan[1].expected_interruption_reason, "patience_budget")
        self.assertTrue(plan[2].verify_canonical_transcript)
        self.assertTrue(plan[2].require_cancelled_turn)
        self.assertTrue(plan[2].allow_partial_session)

    def test_public_https_base_url_becomes_browser_websocket_url(self) -> None:
        self.assertEqual(
            resolve_websocket_url({"PUBLIC_BASE_URL": "https://203.0.113.10"}),
            "wss://203.0.113.10/ws/browser",
        )

    def test_cloud_logging_payload_is_one_compact_json_line(self) -> None:
        rendered = render_structured_log(
            {"event": "voice_harness_suite", "runs": [{"session_id": "session-1"}]}
        )

        self.assertNotIn("\n", rendered)
        self.assertEqual(
            rendered,
            '{"event":"voice_harness_suite","runs":[{"session_id":"session-1"}]}',
        )


class DeployedHarnessExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_m2_gate_proves_distinct_profile_plans_and_arjun_loan_trap(
        self,
    ) -> None:
        observed: list[argparse.Namespace] = []

        async def fake_runner(args: argparse.Namespace) -> dict[str, object]:
            observed.append(args)
            is_arjun = args.case_profile == "arjun"
            is_pressure = args.scenario == "plan-want-interruption"
            payload: dict[str, object] = {
                "session_evidence_verified": True,
                "recording_objects_verified": True,
                "persisted_realism_level": "standard",
                "config_snapshot_realism_level": "standard",
                "persisted_plan_id": (
                    "plan_0123456789abcdef01234567" if is_arjun else "plan_89abcdef0123456701234567"
                ),
                "case_file_id": "case-arjun" if is_arjun else "case-priya",
                "plan_question_fingerprint": "a" * 64 if is_arjun else "b" * 64,
                "plan_question_samples": (
                    ["What is the exact loan amount?"]
                    if is_arjun
                    else ["What is your scholarship coverage?"]
                ),
                "spoken_question_count": 2,
                "spoken_plan_match_count": 2,
                "spoken_question_fingerprint": "c" * 64 if is_arjun else "d" * 64,
                "spoken_question_samples": (
                    [
                        "How much education loan did the bank sanction?",
                        "Which loan figure is correct?",
                    ]
                    if is_arjun
                    else [
                        "What exactly does your scholarship cover?",
                        "What is your sister's status in the United States?",
                    ]
                ),
                "plan_question_semantic_tokens": (
                    ["amount", "father", "income", "loan", "sanction", "university"]
                    if is_arjun
                    else ["funding", "scholarship", "sister", "university", "us"]
                ),
                "spoken_question_semantic_tokens": (
                    ["amount", "loan", "sanction", "university"]
                    if is_arjun
                    else ["funding", "scholarship", "sister", "us"]
                ),
                "planner_provider_backed": True,
                "planner_invocation_fingerprints_verified": True,
                "planner_invocation_count": 1,
                "planner_succeeded_invocation_count": 1,
                "planner_invocation_providers": ["gemini"],
                "planner_invocation_models": ["gemini-3.1-pro-preview"],
                "planner_invocation_statuses": ["succeeded"],
                "planner_invocation_prompt_sha256": "must-not-propagate",
                "loan_trap_phases": ["setup", "probe"] if is_arjun else None,
                "loan_claim_amounts_inr": [3_800_000, 4_000_000] if is_arjun else None,
                "loan_trap_observed_answer_amounts_inr": (
                    {"setup": [4_000_000], "probe": [3_800_000]} if is_arjun else None
                ),
                "loan_trap_ground_truth_fingerprint": "e" * 64 if is_arjun else None,
                "loan_trap_spoken_question_fingerprint": "f" * 64 if is_arjun else None,
                "loan_trap_spoken_question_samples": (
                    [
                        "How much education loan did the bank sanction?",
                        "Which loan figure is correct?",
                    ]
                    if is_arjun
                    else None
                ),
                "loan_trap_officer_turn_sequences": [3, 15] if is_arjun else None,
                "case_contradiction_challenge_verified": is_arjun,
                "case_contradiction_challenge_plan_id": (
                    "plan_0123456789abcdef01234567" if is_arjun else None
                ),
                "case_contradiction_challenge_trap_id": (
                    "loan_amount_conflict" if is_arjun else None
                ),
                "case_contradiction_answered_amount_inr": 4_000_000 if is_arjun else None,
                "case_contradiction_conflicting_amount_inr": 3_800_000 if is_arjun else None,
                "case_contradiction_user_turn_sequence": 4 if is_arjun else None,
                "case_contradiction_officer_turn_sequence": 5 if is_arjun else None,
            }
            if is_pressure:
                payload = {
                    "session_evidence_verified": True,
                    "recording_objects_verified": True,
                    "persisted_realism_level": "standard",
                    "config_snapshot_realism_level": "standard",
                    "plan_want_cutoff_verified": True,
                    "plan_want_cutoff_plan_id": "plan_feedface0123456789abcdef",
                    "plan_want_cutoff_persona_id": "strict",
                    "plan_want_cutoff_reason": "patience_budget",
                    "plan_want_cutoff_transcript_backed": False,
                    "plan_want_cutoff_required_want": "exact scholarship coverage",
                    "plan_want_cutoff_duration_ms": 11_000,
                    "plan_want_cutoff_patience_ms": 11_000,
                    "plan_want_cutoff_probe_area": "finances",
                    "plan_want_cutoff_officer_turn_sequence": 3,
                    "plan_want_cutoff_user_turn_sequence": 4,
                    "plan_want_cutoff_follow_up_turn_sequence": 5,
                    "plan_want_cutoff_follow_up_question_fingerprint": "9" * 64,
                }
            return payload

        environment = deployed_environment()
        environment.update(
            {
                "VISAVOICE_PRIYA_TEST_EMAIL": "priya@example.test",
                "VISAVOICE_PRIYA_TEST_PASSWORD": "priya-password-secret",
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            with patch(
                "tools.deployed_voice_harness.assert_distinct_case_plan_contexts",
                wraps=assert_distinct_case_plan_contexts,
            ) as distinct_assertion:
                result = await execute_plan(
                    build_execution_plan("m2"),
                    repeat=2,
                    websocket_url="wss://example.test/ws/browser",
                    provider="gemini",
                    azure_role=None,
                    target_seconds=180,
                    patience_budget_ms=18_000,
                    expected_interruption_reason="patience_budget",
                    minimum_glass_attenuation_db=10,
                    fixture_dir=Path("/fixtures"),
                    capture_dir=Path(directory),
                    environment=environment,
                    runner=fake_runner,
                )

        self.assertEqual(
            [args.case_profile for args in observed],
            ["arjun", "priya", "priya", "arjun", "priya", "priya"],
        )
        self.assertEqual(distinct_assertion.call_count, 2)
        self.assertTrue(observed[0].verify_arjun_loan_trap)
        self.assertTrue(observed[0].verify_immediate_case_contradiction_challenge)
        self.assertTrue(observed[2].verify_plan_want_cutoff)
        self.assertEqual(observed[2].patience_budget_ms, 11_000)
        self.assertEqual(observed[2].expected_interruption_reason, "patience_budget")
        self.assertTrue(result["m2_case_plan_verified"])
        self.assertTrue(result["m2_immediate_case_contradiction_verified"])
        self.assertTrue(result["m2_plan_want_cutoff_verified"])
        self.assertTrue(result["distinct_case_files"])
        self.assertTrue(result["distinct_question_context"])
        self.assertTrue(result["distinct_spoken_question_context"])
        self.assertTrue(result["case_specific_spoken_questions"])
        self.assertEqual(result["m2_verified_iterations"], 2)
        self.assertTrue(result["runs"][0]["planner_provider_backed"])
        self.assertTrue(result["runs"][0]["case_contradiction_challenge_verified"])
        self.assertTrue(result["runs"][2]["plan_want_cutoff_verified"])
        self.assertFalse(result["runs"][2]["plan_want_cutoff_transcript_backed"])
        self.assertEqual(result["runs"][2]["plan_want_cutoff_patience_ms"], 11_000)
        self.assertEqual(result["runs"][2]["plan_want_cutoff_follow_up_turn_sequence"], 5)
        self.assertEqual(
            result["runs"][2]["plan_want_cutoff_follow_up_question_fingerprint"],
            "9" * 64,
        )
        self.assertEqual(result["runs"][0]["planner_invocation_statuses"], ["succeeded"])
        self.assertNotIn("planner_invocation_prompt_sha256", result["runs"][0])

    async def test_m2_rejects_a_fallback_only_planner_run(self) -> None:
        async def fake_runner(args: argparse.Namespace) -> dict[str, object]:
            del args
            return {
                "session_evidence_verified": True,
                "recording_objects_verified": True,
                "persisted_realism_level": "standard",
                "config_snapshot_realism_level": "standard",
                "persisted_plan_id": "plan_0123456789abcdef01234567",
                "case_file_id": "case-arjun",
                "plan_question_fingerprint": "a" * 64,
                "plan_question_samples": ["What is the exact loan amount?"],
                "spoken_question_count": 2,
                "spoken_plan_match_count": 2,
                "spoken_question_fingerprint": "b" * 64,
                "spoken_question_samples": ["How much was sanctioned?"],
                "plan_question_semantic_tokens": ["amount", "loan"],
                "spoken_question_semantic_tokens": ["amount", "loan"],
                "planner_provider_backed": False,
                "planner_invocation_fingerprints_verified": False,
                "planner_invocation_count": 1,
                "planner_succeeded_invocation_count": 0,
                "planner_invocation_providers": ["gemini"],
                "planner_invocation_models": ["gemini-3.1-pro-preview"],
                "planner_invocation_statuses": ["failed"],
            }

        environment = deployed_environment()
        environment.update(
            {
                "VISAVOICE_PRIYA_TEST_EMAIL": "priya@example.test",
                "VISAVOICE_PRIYA_TEST_PASSWORD": "priya-password-secret",
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(AssertionError, "provider-backed planner"):
                await execute_plan(
                    build_execution_plan("m2"),
                    repeat=1,
                    websocket_url="wss://example.test/ws/browser",
                    provider="gemini",
                    azure_role=None,
                    target_seconds=180,
                    patience_budget_ms=18_000,
                    expected_interruption_reason="patience_budget",
                    minimum_glass_attenuation_db=10,
                    fixture_dir=Path("/fixtures"),
                    capture_dir=Path(directory),
                    environment=environment,
                    runner=fake_runner,
                )

    async def test_default_runner_receives_the_validated_auth_environment(self) -> None:
        environment = deployed_environment()
        runner = AsyncMock(
            return_value={
                "session_evidence_verified": True,
                "recording_objects_verified": True,
                "persisted_realism_level": "standard",
                "config_snapshot_realism_level": "standard",
                "interruption_reason": "patience_budget",
                "interruption_duration_ms": 18_000,
            }
        )

        with tempfile.TemporaryDirectory() as directory:
            with patch("tools.deployed_voice_harness.run_voice_scenario", runner):
                await execute_plan(
                    build_execution_plan("ramble-interruption"),
                    repeat=1,
                    websocket_url="wss://example.test/ws/browser",
                    provider="gemini",
                    azure_role=None,
                    target_seconds=180,
                    patience_budget_ms=18_000,
                    expected_interruption_reason="patience_budget",
                    minimum_glass_attenuation_db=10,
                    fixture_dir=Path("/fixtures"),
                    capture_dir=Path(directory),
                    environment=environment,
                )

        _, kwargs = runner.await_args
        self.assertIs(kwargs["environment"], environment)

    async def test_every_run_requires_and_verifies_persisted_database_evidence(
        self,
    ) -> None:
        observed: list[argparse.Namespace] = []

        async def fake_runner(args: argparse.Namespace) -> dict[str, object]:
            observed.append(args)
            result: dict[str, object] = {
                "name": args.scenario,
                "session_id": f"session-{len(observed)}",
                "session_evidence_verified": True,
                "recording_objects_verified": True,
                "persisted_session_status": "completed",
                "persisted_realism_level": args.realism,
                "config_snapshot_realism_level": args.realism,
            }
            if args.verify_production_glass:
                result["glass_attenuation_db"] = -12.5
            return result

        with tempfile.TemporaryDirectory() as directory:
            capture_dir = Path(directory)
            result = await execute_plan(
                build_execution_plan("spectral"),
                repeat=2,
                websocket_url="wss://example.test/ws/browser",
                provider="gemini",
                azure_role=None,
                target_seconds=180,
                patience_budget_ms=18_000,
                expected_interruption_reason="patience_budget",
                minimum_glass_attenuation_db=10,
                fixture_dir=Path("/fixtures"),
                capture_dir=capture_dir,
                environment=deployed_environment(),
                runner=fake_runner,
            )

        self.assertEqual(len(observed), 4)
        self.assertTrue(all(args.database_url_env == "DATABASE_URL" for args in observed))
        self.assertTrue(all(args.verify_recording_objects for args in observed))
        self.assertTrue(all(args.allow_partial_session for args in observed))
        self.assertTrue(all(not hasattr(args, "token_env") for args in observed))
        self.assertTrue(all(not hasattr(args, "user_id") for args in observed))
        self.assertTrue(all(not hasattr(args, "org_id") for args in observed))
        self.assertEqual(observed[0].realism, "clean")
        self.assertTrue(observed[0].verify_production_glass)
        self.assertEqual(observed[1].realism, "standard")
        self.assertFalse(observed[1].verify_production_glass)
        self.assertTrue(observed[2].verify_production_glass)
        self.assertFalse(observed[3].verify_production_glass)
        self.assertEqual(result["session_count"], 4)
        self.assertTrue(result["all_persisted_evidence_verified"])
        self.assertTrue(result["all_recording_objects_verified"])
        self.assertNotIn("postgresql://redacted", repr(result))
        self.assertNotIn("password-secret", repr(result))
        self.assertNotIn("firebase-api-key", repr(result))

    async def test_missing_database_secret_fails_before_opening_a_websocket(
        self,
    ) -> None:
        called = False

        async def fake_runner(args: argparse.Namespace) -> dict[str, object]:
            nonlocal called
            called = True
            return {"session_evidence_verified": True}

        with self.assertRaisesRegex(RuntimeError, "DATABASE_URL"):
            await execute_plan(
                build_execution_plan("ramble-interruption"),
                repeat=1,
                websocket_url="wss://example.test/ws/browser",
                provider="gemini",
                azure_role=None,
                target_seconds=180,
                patience_budget_ms=18_000,
                expected_interruption_reason="patience_budget",
                minimum_glass_attenuation_db=10,
                fixture_dir=Path("/fixtures"),
                capture_dir=Path("/captures"),
                environment=deployed_environment(include_database=False),
                runner=fake_runner,
            )

        self.assertFalse(called)

    async def test_missing_firebase_auth_fails_before_opening_a_websocket(self) -> None:
        called = False

        async def fake_runner(args: argparse.Namespace) -> dict[str, object]:
            nonlocal called
            del args
            called = True
            return {"session_evidence_verified": True}

        with self.assertRaisesRegex(RuntimeError, TEST_EMAIL_ENV):
            await execute_plan(
                build_execution_plan("ramble-interruption"),
                repeat=1,
                websocket_url="wss://example.test/ws/browser",
                provider="gemini",
                azure_role=None,
                target_seconds=180,
                patience_budget_ms=18_000,
                expected_interruption_reason="patience_budget",
                minimum_glass_attenuation_db=10,
                fixture_dir=Path("/fixtures"),
                capture_dir=Path("/captures"),
                environment={"DATABASE_URL": "postgresql://redacted"},
                runner=fake_runner,
            )

        self.assertFalse(called)

    async def test_live_run_fails_if_persisted_realism_does_not_match_request(
        self,
    ) -> None:
        async def fake_runner(args: argparse.Namespace) -> dict[str, object]:
            return {
                "session_evidence_verified": True,
                "recording_objects_verified": True,
                "persisted_realism_level": "clean",
                "config_snapshot_realism_level": "clean",
            }

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(AssertionError, "did not persist realism 'standard'"):
                await execute_plan(
                    build_execution_plan("quiet-speech"),
                    repeat=1,
                    websocket_url="wss://example.test/ws/browser",
                    provider="gemini",
                    azure_role=None,
                    target_seconds=180,
                    patience_budget_ms=18_000,
                    expected_interruption_reason="patience_budget",
                    minimum_glass_attenuation_db=10,
                    fixture_dir=Path("/fixtures"),
                    capture_dir=Path(directory),
                    environment=deployed_environment(),
                    runner=fake_runner,
                )

    async def test_same_source_spectral_result_must_meet_the_requested_threshold(
        self,
    ) -> None:
        async def fake_runner(args: argparse.Namespace) -> dict[str, object]:
            return {
                "session_evidence_verified": True,
                "recording_objects_verified": True,
                "persisted_realism_level": args.realism,
                "config_snapshot_realism_level": args.realism,
                "glass_attenuation_db": -9.9,
            }

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(AssertionError, "required <= -10.00dB"):
                await execute_plan(
                    build_execution_plan("spectral")[:1],
                    repeat=1,
                    websocket_url="wss://example.test/ws/browser",
                    provider="gemini",
                    azure_role=None,
                    target_seconds=180,
                    patience_budget_ms=18_000,
                    expected_interruption_reason="patience_budget",
                    minimum_glass_attenuation_db=10,
                    fixture_dir=Path("/fixtures"),
                    capture_dir=Path(directory),
                    environment=deployed_environment(),
                    runner=fake_runner,
                )


class PersistedRealismEvidenceTests(unittest.TestCase):
    def test_session_row_and_config_snapshot_must_match_requested_realism(self) -> None:
        evidence = {
            "session": {"realism_level": "standard"},
            "events": [
                {
                    "event_type": "config_snapshot",
                    "payload_json": '{"realism_level":"standard"}',
                }
            ],
        }

        self.assertEqual(
            assert_persisted_realism(evidence, expected_realism="standard"),
            {
                "persisted_realism_level": "standard",
                "config_snapshot_realism_level": "standard",
            },
        )

    def test_config_snapshot_mismatch_is_rejected(self) -> None:
        evidence = {
            "session": {"realism_level": "clean"},
            "events": [
                {
                    "event_type": "config_snapshot",
                    "payload_json": {"realism_level": "standard"},
                }
            ],
        }

        with self.assertRaisesRegex(HarnessAssertionError, "Config snapshot realism"):
            assert_persisted_realism(evidence, expected_realism="clean")


class DeployedRecordingObjectTests(unittest.IsolatedAsyncioTestCase):
    async def test_gcs_wavs_are_downloaded_checksum_verified_and_sliced(self) -> None:
        def wav_bytes(sample_rate_hz: int) -> bytes:
            output = io.BytesIO()
            with wave.open(output, "wb") as wav_file:
                wav_file.setnchannels(1)
                wav_file.setsampwidth(2)
                wav_file.setframerate(sample_rate_hz)
                wav_file.writeframes(b"\x01\x00" * sample_rate_hz)
            return output.getvalue()

        caller = wav_bytes(16_000)
        officer = wav_bytes(24_000)
        objects = {
            "gs://recordings/session/caller.wav": caller,
            "gs://recordings/session/officer.wav": officer,
        }

        async def reader(uri: str, generation: str | None) -> bytes:
            self.assertEqual(generation, "7")
            return objects[uri]

        evidence = {
            "recording_manifest": {
                "tracks": {
                    "caller": {
                        "uri": "gs://recordings/session/caller.wav",
                        "generation": "7",
                        "sample_rate_hz": 16_000,
                        "channels": 1,
                        "sample_width_bytes": 2,
                        "duration_ms": 1_000,
                        "size_bytes": len(caller),
                        "checksum_sha256": hashlib.sha256(caller).hexdigest(),
                        "data_offset_bytes": 44,
                    },
                    "officer": {
                        "uri": "gs://recordings/session/officer.wav",
                        "generation": "7",
                        "sample_rate_hz": 24_000,
                        "channels": 1,
                        "sample_width_bytes": 2,
                        "duration_ms": 1_000,
                        "size_bytes": len(officer),
                        "checksum_sha256": hashlib.sha256(officer).hexdigest(),
                        "data_offset_bytes": 44,
                    },
                }
            },
            "turns": [
                {
                    "role": "user",
                    "audio_track": "caller",
                    "audio_byte_start": 44,
                    "audio_byte_end": 3_244,
                },
                {
                    "role": "officer",
                    "audio_track": "officer",
                    "audio_byte_start": 44,
                    "audio_byte_end": 4_844,
                },
            ],
        }

        result = await verify_recording_objects(evidence, object_reader=reader)

        self.assertEqual(result, {"object_count": 2, "playable_slice_count": 2})


if __name__ == "__main__":
    unittest.main()
