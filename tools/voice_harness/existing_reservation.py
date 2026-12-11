"""Strict M3 bridge from a UI-created reservation to the voice harness."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import traceback
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path

from tools.voice_client import REPO_ROOT, run_reserved_scenario
from tools.voice_harness.planner import PlanReservation

BEARER_ENV = "VISAVOICE_M3_BEARER"
PLAN_ID_ENV = "VISAVOICE_M3_PLAN_ID"
SESSION_ID_ENV = "VISAVOICE_M3_SESSION_ID"
WS_URL_ENV = "VISAVOICE_M3_WS_URL"
_PLAN_ID_PATTERN = re.compile(r"^plan_[a-f0-9]{24}$")
_SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

ReservedRunner = Callable[
    [argparse.Namespace],
    Awaitable[dict[str, object]],
]


def _required(environment: Mapping[str, str], name: str) -> str:
    value = environment.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def _failure_metadata(exc: Exception) -> dict[str, str]:
    frames = traceback.extract_tb(exc.__traceback__)
    location = "unknown"
    if frames:
        frame = frames[-1]
        location = f"{Path(frame.filename).name}:{frame.lineno}"
    return {
        "error_type": type(exc).__name__,
        "error_location": location,
    }


def reservation_from_environment(environment: Mapping[str, str]) -> PlanReservation:
    plan_id = _required(environment, PLAN_ID_ENV)
    session_id = _required(environment, SESSION_ID_ENV)
    if _PLAN_ID_PATTERN.fullmatch(plan_id) is None:
        raise RuntimeError("M3 UI plan ID is invalid")
    if _SESSION_ID_PATTERN.fullmatch(session_id) is None:
        raise RuntimeError("M3 UI session ID is invalid")
    return PlanReservation(plan_id=plan_id, session_id=session_id, status="ready")


def scenario_args(environment: Mapping[str, str]) -> argparse.Namespace:
    websocket_url = _required(environment, WS_URL_ENV)
    provider = environment.get("VISAVOICE_M3_VOICE_PROVIDER", "gemini").strip().lower()
    if provider not in {"azure", "gemini"}:
        raise RuntimeError("VISAVOICE_M3_VOICE_PROVIDER must be azure or gemini")
    azure_role = environment.get("VISAVOICE_M3_AZURE_ROLE", "").strip() or None
    if azure_role not in {None, "realtime_default", "realtime_mini", "realtime_alternate"}:
        raise RuntimeError("VISAVOICE_M3_AZURE_ROLE is invalid")
    return argparse.Namespace(
        url=websocket_url,
        planner_url=None,
        scenario="case-plan",
        session_id=None,
        persona_id="strict",
        case_profile="arjun",
        verify_arjun_loan_trap=False,
        verify_immediate_case_contradiction_challenge=False,
        verify_plan_want_cutoff=False,
        realism="standard",
        provider=provider,
        azure_role=azure_role,
        target_seconds=180.0,
        patience_budget_ms=18_000,
        expected_interruption_reason="patience_budget",
        fixture_dir=Path(environment.get("VISAVOICE_M3_AUDIO_FIXTURES", "")).resolve()
        if environment.get("VISAVOICE_M3_AUDIO_FIXTURES", "").strip()
        else REPO_ROOT / "assets" / "test-audio",
        capture=None,
        evidence_file=None,
        database_url_env="DATABASE_URL",
        verify_recording_objects=False,
        verify_production_glass=False,
        minimum_glass_attenuation_db=10.0,
    )


async def run_existing_reservation(
    *,
    environment: Mapping[str, str],
    runner: Callable[..., Awaitable[dict[str, object]]] = run_reserved_scenario,
) -> dict[str, object]:
    """Run the case-plan scenario using only the exact UI reservation.

    The bearer is accepted solely in memory through the child environment.  It
    is never accepted as a CLI argument or copied into the returned evidence.
    """

    token = _required(environment, BEARER_ENV)
    if not environment.get("DATABASE_URL", "").strip():
        raise RuntimeError("DATABASE_URL is required for completed-session evidence")
    reservation = reservation_from_environment(environment)
    result = await runner(
        scenario_args(environment),
        environment=environment,
        token=token,
        reservation=reservation,
    )
    if result.get("plan_id") != reservation.plan_id:
        raise AssertionError("voice result plan does not match the UI reservation")
    if result.get("session_id") != reservation.session_id:
        raise AssertionError("voice result session does not match the UI reservation")
    if result.get("persisted_session_status") != "completed":
        raise AssertionError("M3 voice session did not persist as completed")
    sanitized = dict(result)
    for field in (
        "token",
        "plan_question_semantic_tokens",
        "spoken_question_semantic_tokens",
    ):
        sanitized.pop(field, None)
    sanitized["ui_reservation_verified"] = True
    return sanitized


def main() -> int:
    try:
        result = asyncio.run(run_existing_reservation(environment=os.environ))
    except Exception as exc:
        print(
            json.dumps(
                {
                    "status": "failed",
                    "message": "M3 existing-reservation voice harness failed",
                    **_failure_metadata(exc),
                },
                sort_keys=True,
            ),
        )
        return 1
    print(json.dumps({"status": "ok", **result}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "BEARER_ENV",
    "PLAN_ID_ENV",
    "SESSION_ID_ENV",
    "WS_URL_ENV",
    "_failure_metadata",
    "reservation_from_environment",
    "run_existing_reservation",
    "scenario_args",
]
