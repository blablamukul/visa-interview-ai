#!/usr/bin/env python3
"""Run VisaVoice realtime voice-harness scenarios without a microphone."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path

if __package__:
    from tools.voice_harness.assertions import (
        assert_canonical_transcript_integrity,
        assert_report_matches_canonical_transcript,
        assert_session_evidence,
    )
    from tools.voice_harness.audio import write_pcm16_wav
    from tools.voice_harness.client import VoiceHarnessClient
    from tools.voice_harness.evidence import (
        assert_arjun_loan_trap,
        assert_immediate_case_contradiction_challenge,
        assert_persisted_plan_context,
        assert_persisted_realism,
        assert_plan_want_cutoff,
        load_session_evidence,
        verify_recording_objects,
    )
    from tools.voice_harness.firebase_auth import (
        TokenEndpointRequester,
        resolve_harness_id_token,
    )
    from tools.voice_harness.planner import (
        PlanEndpointRequester,
        PlanReservation,
        planner_url_from_websocket_url,
        reserve_interview_plan,
    )
    from tools.voice_harness.scenarios import HarnessScenarioRunner
    from tools.voice_harness.spectral import (
        assert_production_glass_spectral_attenuation,
    )
else:
    from voice_harness.assertions import (
        assert_canonical_transcript_integrity,
        assert_report_matches_canonical_transcript,
        assert_session_evidence,
    )
    from voice_harness.audio import write_pcm16_wav
    from voice_harness.client import VoiceHarnessClient
    from voice_harness.evidence import (
        assert_arjun_loan_trap,
        assert_immediate_case_contradiction_challenge,
        assert_persisted_plan_context,
        assert_persisted_realism,
        assert_plan_want_cutoff,
        load_session_evidence,
        verify_recording_objects,
    )
    from voice_harness.firebase_auth import (
        TokenEndpointRequester,
        resolve_harness_id_token,
    )
    from voice_harness.planner import (
        PlanEndpointRequester,
        PlanReservation,
        planner_url_from_websocket_url,
        reserve_interview_plan,
    )
    from voice_harness.scenarios import HarnessScenarioRunner
    from voice_harness.spectral import assert_production_glass_spectral_attenuation

REPO_ROOT = Path(__file__).resolve().parents[1]
_FULL_PLAN_EVIDENCE_SCENARIOS = frozenset({"case-plan", "three-minute"})


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=(
            "Authentication reads VISAVOICE_TEST_EMAIL, VISAVOICE_TEST_PASSWORD, "
            "and FIREBASE_WEB_API_KEY from the environment."
        ),
    )
    parser.add_argument("--url", default="ws://127.0.0.1:8000/ws/browser")
    parser.add_argument(
        "--planner-url",
        help="Same-origin /api/interview-plans endpoint; derived from --url by default.",
    )
    parser.add_argument(
        "--scenario",
        choices=(
            "three-minute",
            "ramble-interruption",
            "barge-in",
            "barge-in-partial",
            "long-silence-endpoint",
            "quiet-speech",
            "case-plan",
            "plan-want-interruption",
        ),
        default="ramble-interruption",
    )
    parser.add_argument("--session-id")
    parser.add_argument("--persona-id", default="neutral")
    parser.add_argument("--case-profile", choices=("arjun", "priya", "rohit"))
    parser.add_argument(
        "--verify-arjun-loan-trap",
        action="store_true",
        help="Require persisted setup and probe events for Arjun's 38L/40L loan conflict.",
    )
    parser.add_argument(
        "--verify-immediate-case-contradiction-challenge",
        action="store_true",
        help="Require Arjun's persisted immediate 38L/40L contradiction challenge.",
    )
    parser.add_argument(
        "--verify-plan-want-cutoff",
        action="store_true",
        help="Require a persisted plan-want interruption at the persona patience budget.",
    )
    parser.add_argument("--realism", choices=("clean", "standard", "full"), default="standard")
    parser.add_argument("--provider", choices=("gemini", "azure"), default="gemini")
    parser.add_argument(
        "--azure-role",
        choices=("realtime_default", "realtime_mini", "realtime_alternate"),
    )
    parser.add_argument("--target-seconds", type=float, default=180.0)
    parser.add_argument("--patience-budget-ms", type=int, default=18_000)
    parser.add_argument("--expected-interruption-reason", default="patience_budget")
    parser.add_argument("--fixture-dir", type=Path, default=REPO_ROOT / "assets" / "test-audio")
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--evidence-file", type=Path)
    parser.add_argument("--database-url-env", default="DATABASE_URL")
    parser.add_argument(
        "--verify-recording-objects",
        action="store_true",
        help="Download deployed GCS WAVs and verify checksums plus persisted byte slices.",
    )
    parser.add_argument(
        "--verify-canonical-transcript",
        action="store_true",
        help="Require the post-session Gemini transcript and overlap/cost/timestamp gate.",
    )
    parser.add_argument("--require-spoken-verdict", action="store_true")
    parser.add_argument("--require-cancelled-turn", action="store_true")
    parser.add_argument("--verify-report-canonical", action="store_true")
    parser.add_argument("--allow-partial-session", action="store_true")
    parser.add_argument(
        "--verify-production-glass",
        action="store_true",
        help="Apply the shipped GlassWindowDsp to this live Clean capture and verify attenuation.",
    )
    parser.add_argument("--minimum-glass-attenuation-db", type=float, default=10.0)
    return parser.parse_args()


async def run(
    args: argparse.Namespace,
    *,
    environment: Mapping[str, str] | None = None,
    token_override: str | None = None,
    token_requester: TokenEndpointRequester | None = None,
    plan_requester: PlanEndpointRequester | None = None,
) -> dict[str, object]:
    environment = os.environ if environment is None else environment
    if getattr(args, "session_id", None):
        raise ValueError("Voice harness session IDs are reserved by POST /api/interview-plans")
    token = await resolve_harness_id_token(
        environment,
        token_override=token_override,
        requester=token_requester,
    )
    planner_url = getattr(args, "planner_url", None) or planner_url_from_websocket_url(args.url)
    reservation = await reserve_interview_plan(
        planner_url,
        id_token=token,
        persona_id=getattr(args, "persona_id", "neutral"),
        realism_level=args.realism,
        requester=plan_requester,
    )
    return await run_reserved_scenario(
        args,
        environment=environment,
        token=token,
        reservation=reservation,
    )


async def run_reserved_scenario(
    args: argparse.Namespace,
    *,
    environment: Mapping[str, str],
    token: str,
    reservation: PlanReservation,
) -> dict[str, object]:
    """Run against an already-created reservation.

    This is intentionally lower-level than :func:`run`; callers must validate
    that the bearer and reservation came from the same authenticated UI flow.
    The normal CLI path continues to reject caller-supplied session IDs.
    """

    async with VoiceHarnessClient(
        args.url,
        token=token,
        session_id=reservation.session_id,
        plan_id=reservation.plan_id,
        realism=args.realism,
        provider=args.provider,
        azure_role=args.azure_role,
    ) as client:
        runner = HarnessScenarioRunner(client, args.fixture_dir)
        result = await runner.run(
            args.scenario,
            target_seconds=args.target_seconds,
            patience_budget_ms=args.patience_budget_ms,
            expected_interruption_reason=args.expected_interruption_reason,
            case_profile=getattr(args, "case_profile", None),
        )
        captured_audio = bytes(client.officer_audio)
        if args.capture:
            write_pcm16_wav(args.capture, captured_audio, sample_rate_hz=24_000)
        payload: dict[str, object] = asdict(result)
        payload["plan_id"] = reservation.plan_id
        payload["session_id"] = reservation.session_id
        if args.verify_production_glass:
            payload["glass_attenuation_db"] = assert_production_glass_spectral_attenuation(
                captured_audio,
                sample_rate_hz=24_000,
                minimum_attenuation_db=args.minimum_glass_attenuation_db,
            )
        if args.evidence_file:
            evidence = json.loads(args.evidence_file.read_text(encoding="utf-8"))
            if not isinstance(evidence, dict):
                raise ValueError("Session evidence file must contain a JSON object")
            assert_session_evidence(evidence)
            payload["session_evidence_verified"] = True
        database_url = environment.get(args.database_url_env)
        if database_url:
            evidence = await load_session_evidence(database_url, client.session_id)
            verify_canonical = getattr(args, "verify_canonical_transcript", False)
            verify_report = getattr(args, "verify_report_canonical", False)
            if verify_canonical or verify_report:
                deadline = asyncio.get_running_loop().time() + 60
                while True:
                    transcript_terminal = evidence.get("session", {}).get("transcript_status") in {
                        "ready",
                        "failed",
                    }
                    report = evidence.get("report")
                    report_terminal = isinstance(report, Mapping) and report.get("status") in {
                        "ready",
                        "delayed",
                        "failed",
                    }
                    if transcript_terminal and (not verify_report or report_terminal):
                        break
                    if asyncio.get_running_loop().time() >= deadline:
                        raise TimeoutError(
                            "canonical transcript and report were not ready within 60 seconds"
                        )
                    await asyncio.sleep(1)
                    evidence = await load_session_evidence(database_url, client.session_id)
            assert_session_evidence(
                evidence,
                allow_partial=getattr(args, "allow_partial_session", False),
            )
            if verify_canonical:
                payload.update(
                    assert_canonical_transcript_integrity(
                        evidence,
                        require_spoken_verdict=getattr(args, "require_spoken_verdict", False),
                        require_cancelled_turn=getattr(args, "require_cancelled_turn", False),
                    )
                )
            if verify_report:
                payload.update(assert_report_matches_canonical_transcript(evidence))
            payload.update(assert_persisted_realism(evidence, expected_realism=args.realism))
            if args.scenario in _FULL_PLAN_EVIDENCE_SCENARIOS:
                payload.update(
                    assert_persisted_plan_context(
                        evidence,
                        expected_plan_id=reservation.plan_id,
                        require_provider_backed_planner=args.scenario == "case-plan",
                    )
                )
            if getattr(args, "verify_arjun_loan_trap", False):
                payload.update(
                    assert_arjun_loan_trap(
                        evidence,
                        expected_plan_id=reservation.plan_id,
                    )
                )
            if getattr(args, "verify_immediate_case_contradiction_challenge", False):
                payload.update(
                    assert_immediate_case_contradiction_challenge(
                        evidence,
                        expected_plan_id=reservation.plan_id,
                    )
                )
            if getattr(args, "verify_plan_want_cutoff", False):
                payload.update(
                    assert_plan_want_cutoff(
                        evidence,
                        expected_plan_id=reservation.plan_id,
                    )
                )
            payload["persisted_session_status"] = evidence["session"]["status"]
            payload["persisted_event_count"] = len(evidence["events"])
            payload["session_evidence_verified"] = True
            if args.verify_recording_objects:
                object_evidence = await verify_recording_objects(evidence)
                payload["recording_objects_verified"] = True
                payload["recording_object_count"] = object_evidence["object_count"]
                payload["playable_slice_count"] = object_evidence["playable_slice_count"]
        return payload


def main() -> None:
    args = parse_args()
    result = asyncio.run(run(args))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
