#!/usr/bin/env python3
"""Run strict VisaVoice voice scenarios from the deployed Cloud Run job."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from tools.voice_client import run as run_voice_scenario
from tools.voice_harness.assertions import assert_distinct_case_plan_contexts
from tools.voice_harness.evidence import (
    assert_m35_contextual_follow_up,
    assert_m35_contextual_interruption,
    assert_m35_ds160_acceptance,
    assert_m35_dynamic_plan,
    assert_m35_persona_diversity,
    assert_m35_report_corpus_grounding,
    load_session_evidence,
)
from tools.voice_harness.firebase_auth import (
    TEST_EMAIL_ENV,
    TEST_PASSWORD_ENV,
    require_firebase_password_auth,
)
from tools.voice_harness.m35_preparation import (
    load_m35_conflict_exposure_evidence,
    prepare_m35_ds160_case,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FIXTURE_DIR = REPO_ROOT / "assets" / "test-audio"
DEFAULT_CAPTURE_DIR = Path("/tmp/visavoice-harness")

ScenarioRunner = Callable[[argparse.Namespace], Awaitable[dict[str, object]]]
EvidenceLoader = Callable[[str, str], Awaitable[dict[str, Any]]]
M35DS160Preparer = Callable[
    [str, Mapping[str, str], str],
    Awaitable[dict[str, object]],
]
M35ExposureLoader = Callable[[str, str], Awaitable[dict[str, Any]]]
PRIYA_TEST_EMAIL_ENV = "VISAVOICE_PRIYA_TEST_EMAIL"
PRIYA_TEST_PASSWORD_ENV = "VISAVOICE_PRIYA_TEST_PASSWORD"
ROHIT_TEST_EMAIL_ENV = "VISAVOICE_ROHIT_TEST_EMAIL"
ROHIT_TEST_PASSWORD_ENV = "VISAVOICE_ROHIT_TEST_PASSWORD"
_SAFE_INVOCATION_LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]*")
_SHA256_RE = re.compile(r"[0-9a-f]{64}", re.IGNORECASE)
_REAL_PLANNER_PROVIDERS = frozenset({"azure", "gemini"})


@dataclass(frozen=True, slots=True)
class HarnessRun:
    label: str
    scenario: str
    realism: str = "standard"
    capture_name: str | None = None
    verify_production_glass: bool = False
    persona_id: str = "neutral"
    case_profile: str | None = None
    verify_arjun_loan_trap: bool = False
    verify_immediate_case_contradiction_challenge: bool = False
    verify_plan_want_cutoff: bool = False
    verify_canonical_transcript: bool = False
    require_spoken_verdict: bool = False
    require_cancelled_turn: bool = False
    verify_report_canonical: bool = False
    allow_partial_session: bool = False
    verify_m35_dynamic_plan: bool = False
    require_m35_prior_exclusions: bool = False
    m35_trap_expectation: str = "ignore"
    verify_m35_contextual_follow_up: bool = False
    verify_m35_contextual_interruption: bool = False
    verify_m35_report_corpus_grounding: bool = False
    verify_m35_ds160: bool = False
    m35_ds160_expectation: str = "ignore"
    patience_budget_ms: int | None = None
    expected_interruption_reason: str | None = None
    auth_email_env: str = TEST_EMAIL_ENV
    auth_password_env: str = TEST_PASSWORD_ENV


_SINGLE_SCENARIOS = frozenset(
    {
        "three-minute",
        "ramble-interruption",
        "barge-in",
        "barge-in-partial",
        "long-silence-endpoint",
        "quiet-speech",
        "plan-want-interruption",
    }
)
_SPECTRAL_PLAN = (
    HarnessRun(
        label="spectral-clean",
        scenario="quiet-speech",
        realism="clean",
        capture_name="spectral-clean.wav",
        verify_production_glass=True,
    ),
    HarnessRun(
        label="spectral-standard",
        scenario="quiet-speech",
        realism="standard",
        capture_name="spectral-standard.wav",
    ),
)


def build_execution_plan(selection: str) -> tuple[HarnessRun, ...]:
    normalized = selection.strip().lower()
    if normalized == "m1":
        return (
            HarnessRun(label="three-minute", scenario="three-minute"),
            HarnessRun(label="ramble-interruption", scenario="ramble-interruption"),
            HarnessRun(label="barge-in", scenario="barge-in"),
            *_SPECTRAL_PLAN,
        )
    if normalized == "spectral":
        return _SPECTRAL_PLAN
    if normalized == "m2":
        return (
            HarnessRun(
                label="m2-arjun-case-plan",
                scenario="case-plan",
                persona_id="strict",
                case_profile="arjun",
                verify_arjun_loan_trap=True,
                verify_immediate_case_contradiction_challenge=True,
            ),
            HarnessRun(
                label="m2-priya-case-plan",
                scenario="case-plan",
                persona_id="strict",
                case_profile="priya",
                auth_email_env=PRIYA_TEST_EMAIL_ENV,
                auth_password_env=PRIYA_TEST_PASSWORD_ENV,
            ),
            HarnessRun(
                label="m2-priya-plan-want-interruption",
                scenario="plan-want-interruption",
                persona_id="strict",
                case_profile="priya",
                verify_plan_want_cutoff=True,
                patience_budget_ms=11_000,
                expected_interruption_reason="patience_budget",
                auth_email_env=PRIYA_TEST_EMAIL_ENV,
                auth_password_env=PRIYA_TEST_PASSWORD_ENV,
            ),
        )
    if normalized == "m35-a":
        return (
            HarnessRun(
                label="m35-a-realistic-full-interview",
                scenario="case-plan",
                persona_id="strict",
                case_profile="priya",
                verify_canonical_transcript=True,
                require_spoken_verdict=True,
                verify_report_canonical=True,
                auth_email_env=PRIYA_TEST_EMAIL_ENV,
                auth_password_env=PRIYA_TEST_PASSWORD_ENV,
            ),
            HarnessRun(
                label="m35-a-persona-patience",
                scenario="ramble-interruption",
                persona_id="strict",
                patience_budget_ms=11_000,
                expected_interruption_reason="patience_budget",
            ),
            HarnessRun(
                label="m35-a-barge-in-cancellation",
                scenario="barge-in-partial",
                persona_id="strict",
                verify_canonical_transcript=True,
                require_cancelled_turn=True,
                allow_partial_session=True,
            ),
        )
    if normalized == "m35-c":
        return (
            HarnessRun(
                label="m35-c-priya-neutral",
                scenario="case-plan",
                persona_id="neutral",
                case_profile="priya",
                verify_canonical_transcript=True,
                require_spoken_verdict=True,
                verify_report_canonical=True,
                verify_m35_dynamic_plan=True,
                m35_trap_expectation="clean",
                verify_m35_contextual_follow_up=True,
                verify_m35_report_corpus_grounding=True,
                auth_email_env=PRIYA_TEST_EMAIL_ENV,
                auth_password_env=PRIYA_TEST_PASSWORD_ENV,
            ),
            HarnessRun(
                label="m35-c-priya-strict",
                scenario="case-plan",
                persona_id="strict",
                case_profile="priya",
                verify_canonical_transcript=True,
                require_spoken_verdict=True,
                verify_report_canonical=True,
                verify_m35_dynamic_plan=True,
                require_m35_prior_exclusions=True,
                m35_trap_expectation="clean",
                verify_m35_contextual_follow_up=True,
                verify_m35_report_corpus_grounding=True,
                auth_email_env=PRIYA_TEST_EMAIL_ENV,
                auth_password_env=PRIYA_TEST_PASSWORD_ENV,
            ),
            HarnessRun(
                label="m35-c-arjun-conflict",
                scenario="case-plan",
                persona_id="strict",
                case_profile="arjun",
                verify_m35_dynamic_plan=True,
                m35_trap_expectation="armed_conflict",
            ),
            HarnessRun(
                label="m35-c-contextual-interruption",
                scenario="ramble-interruption",
                persona_id="strict",
                patience_budget_ms=11_000,
                expected_interruption_reason="patience_budget",
                verify_m35_contextual_interruption=True,
            ),
        )
    if normalized == "m35-e":
        return (
            HarnessRun(
                label="m35-e-priya-ds160-clean",
                scenario="case-plan",
                persona_id="neutral",
                case_profile="priya",
                verify_canonical_transcript=True,
                require_spoken_verdict=True,
                verify_report_canonical=True,
                verify_m35_dynamic_plan=True,
                m35_trap_expectation="clean",
                verify_m35_ds160=True,
                m35_ds160_expectation="clean",
                auth_email_env=PRIYA_TEST_EMAIL_ENV,
                auth_password_env=PRIYA_TEST_PASSWORD_ENV,
            ),
            HarnessRun(
                label="m35-e-rohit-ds160-mismatch",
                scenario="case-plan",
                persona_id="strict",
                case_profile="rohit",
                verify_canonical_transcript=True,
                require_spoken_verdict=True,
                verify_report_canonical=True,
                verify_m35_dynamic_plan=True,
                m35_trap_expectation="armed_conflict",
                verify_m35_ds160=True,
                m35_ds160_expectation="mismatch",
                auth_email_env=ROHIT_TEST_EMAIL_ENV,
                auth_password_env=ROHIT_TEST_PASSWORD_ENV,
            ),
        )
    if normalized in _SINGLE_SCENARIOS:
        return (HarnessRun(label=normalized, scenario=normalized),)
    raise ValueError(f"Unknown deployed harness scenario: {selection}")


def resolve_websocket_url(environment: Mapping[str, str]) -> str:
    explicit = environment.get("VOICE_HARNESS_WS_URL", "").strip()
    if explicit:
        parts = urlsplit(explicit)
        if parts.scheme not in {"ws", "wss"} or not parts.netloc:
            raise RuntimeError("VOICE_HARNESS_WS_URL must be an absolute ws:// or wss:// URL")
        return explicit

    public_base_url = environment.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if not public_base_url:
        raise RuntimeError("PUBLIC_BASE_URL or VOICE_HARNESS_WS_URL is required")
    parts = urlsplit(public_base_url)
    schemes = {"http": "ws", "https": "wss"}
    if parts.scheme not in schemes or not parts.netloc:
        raise RuntimeError("PUBLIC_BASE_URL must be an absolute http:// or https:// URL")
    return urlunsplit((schemes[parts.scheme], parts.netloc, "/ws/browser", "", ""))


def _environment_for_run(
    environment: Mapping[str, str],
    spec: HarnessRun,
) -> Mapping[str, str]:
    if spec.auth_email_env == TEST_EMAIL_ENV and spec.auth_password_env == TEST_PASSWORD_ENV:
        return environment
    email = environment.get(spec.auth_email_env, "").strip()
    password = environment.get(spec.auth_password_env, "").rstrip("\r\n")
    missing = [
        name
        for name, value in (
            (spec.auth_email_env, email),
            (spec.auth_password_env, password),
        )
        if not value.strip()
    ]
    if missing:
        raise RuntimeError(
            "Firebase harness authentication is not configured; missing " + ", ".join(missing)
        )
    scoped = dict(environment)
    scoped[TEST_EMAIL_ENV] = email
    scoped[TEST_PASSWORD_ENV] = password
    return scoped


def _require_provider_backed_planner_summary(
    payload: Mapping[str, object],
    *,
    label: str,
) -> None:
    if payload.get("planner_provider_backed") is not True:
        raise AssertionError(f"{label} did not verify a provider-backed planner invocation")
    if payload.get("planner_invocation_fingerprints_verified") is not True:
        raise AssertionError(f"{label} did not verify planner invocation fingerprints")
    invocation_count = payload.get("planner_invocation_count")
    succeeded_count = payload.get("planner_succeeded_invocation_count")
    if (
        not isinstance(invocation_count, int)
        or isinstance(invocation_count, bool)
        or not isinstance(succeeded_count, int)
        or isinstance(succeeded_count, bool)
        or invocation_count < 1
        or succeeded_count < 1
        or succeeded_count > invocation_count
    ):
        raise AssertionError(f"{label} has inconsistent planner invocation counts")

    for field, max_length in (
        ("planner_invocation_providers", 64),
        ("planner_invocation_models", 255),
        ("planner_invocation_statuses", 32),
    ):
        values = payload.get(field)
        if (
            not isinstance(values, list)
            or not values
            or any(
                not isinstance(value, str)
                or not value
                or len(value) > max_length
                or _SAFE_INVOCATION_LABEL_RE.fullmatch(value) is None
                for value in values
            )
        ):
            raise AssertionError(f"{label} has unsafe persisted {field}")
    statuses = payload["planner_invocation_statuses"]
    if not isinstance(statuses, list) or "succeeded" not in statuses:
        raise AssertionError(f"{label} has no succeeded planner invocation status")
    providers = payload["planner_invocation_providers"]
    models = payload["planner_invocation_models"]
    if not isinstance(providers, list) or not any(
        provider in _REAL_PLANNER_PROVIDERS for provider in providers
    ):
        raise AssertionError(f"{label} has no real planner provider")
    if not isinstance(models, list) or not any(model.casefold() != "unknown" for model in models):
        raise AssertionError(f"{label} has no identified planner model")


async def execute_plan(
    plan: Sequence[HarnessRun],
    *,
    repeat: int,
    websocket_url: str,
    provider: str,
    azure_role: str | None,
    target_seconds: float,
    patience_budget_ms: int,
    expected_interruption_reason: str,
    minimum_glass_attenuation_db: float,
    fixture_dir: Path,
    capture_dir: Path,
    environment: Mapping[str, str],
    runner: ScenarioRunner | None = None,
    evidence_loader: EvidenceLoader = load_session_evidence,
    m35_ds160_preparer: M35DS160Preparer | None = None,
    m35_exposure_loader: M35ExposureLoader = load_m35_conflict_exposure_evidence,
) -> dict[str, Any]:
    if repeat < 1:
        raise ValueError("repeat must be at least 1")
    if not environment.get("DATABASE_URL", "").strip():
        raise RuntimeError("DATABASE_URL is required for strict persisted evidence")
    require_firebase_password_auth(environment)
    if not plan:
        raise ValueError("deployed harness plan must contain at least one run")
    m2_suite = any(spec.label.startswith("m2-") for spec in plan)
    for spec in plan:
        require_firebase_password_auth(_environment_for_run(environment, spec))

    await asyncio.to_thread(capture_dir.mkdir, parents=True, exist_ok=True)
    results: list[dict[str, object]] = []
    profile_results: dict[int, dict[str, Mapping[str, object]]] = {}
    m35_persona_runs: dict[
        int,
        dict[str, tuple[str, Mapping[str, Any]]],
    ] = {}
    immediate_challenge_verifications = 0
    plan_want_cutoff_verifications = 0
    m35_follow_up_verifications = 0
    m35_contextual_interruption_verifications = 0
    m35_trap_gating_verifications = 0
    m35_report_corpus_grounding_count = 0
    m35_ds160_clean_verifications = 0
    m35_ds160_mismatch_verifications = 0
    m35_ds160_clean_preparations = 0
    m35_ds160_mismatch_preparations = 0
    m35_ds160_render_exposures = 0
    for iteration in range(1, repeat + 1):
        prefix = f"run-{iteration:03d}-"
        for spec in plan:
            run_environment = _environment_for_run(environment, spec)
            require_firebase_password_auth(run_environment)
            preparation: dict[str, object] = {}
            if spec.verify_m35_ds160:
                if m35_ds160_preparer is None:
                    preparation = await prepare_m35_ds160_case(
                        websocket_url,
                        environment=run_environment,
                        expectation=spec.m35_ds160_expectation,
                    )
                else:
                    preparation = await m35_ds160_preparer(
                        websocket_url,
                        run_environment,
                        spec.m35_ds160_expectation,
                    )
                if preparation.get("m35_ds160_preparation_verified") is not True:
                    raise AssertionError(
                        f"{spec.label} did not verify explicit DS-160 render preparation"
                    )
                if preparation.get("m35_ds160_render_source_contract_verified") is not True:
                    raise AssertionError(
                        f"{spec.label} did not verify DS-160/document render sources"
                    )
                rendered_conflicts = preparation.get("m35_ds160_rendered_conflict_count")
                exposure_recorded = preparation.get("m35_ds160_render_exposure_recorded")
                if spec.m35_ds160_expectation == "clean":
                    if rendered_conflicts != 0 or exposure_recorded is not False:
                        raise AssertionError(
                            f"{spec.label} did not prepare a clean Priya DS-160 render"
                        )
                    m35_ds160_clean_preparations += 1
                elif spec.m35_ds160_expectation == "mismatch":
                    if rendered_conflicts != 1 or exposure_recorded is not True:
                        raise AssertionError(
                            f"{spec.label} did not expose exactly one Rohit DS-160 mismatch"
                        )
                    if (
                        preparation.get("m35_ds160_render_exposure_field_key")
                        != "admission.university"
                    ):
                        raise AssertionError(
                            f"{spec.label} exposed the wrong Rohit DS-160 mismatch"
                        )
                    m35_ds160_mismatch_preparations += 1
                    m35_ds160_render_exposures += 1
                else:
                    raise AssertionError(f"{spec.label} has an invalid DS-160 expectation")
            capture = capture_dir / f"{prefix}{spec.capture_name}" if spec.capture_name else None
            args = argparse.Namespace(
                url=websocket_url,
                planner_url=None,
                scenario=spec.scenario,
                session_id=None,
                persona_id=spec.persona_id,
                case_profile=spec.case_profile,
                verify_arjun_loan_trap=spec.verify_arjun_loan_trap,
                verify_immediate_case_contradiction_challenge=(
                    spec.verify_immediate_case_contradiction_challenge
                ),
                verify_plan_want_cutoff=spec.verify_plan_want_cutoff,
                verify_canonical_transcript=spec.verify_canonical_transcript,
                require_spoken_verdict=spec.require_spoken_verdict,
                require_cancelled_turn=spec.require_cancelled_turn,
                verify_report_canonical=spec.verify_report_canonical,
                allow_partial_session=(spec.allow_partial_session or spec.scenario != "case-plan"),
                realism=spec.realism,
                provider=provider,
                azure_role=azure_role,
                target_seconds=target_seconds,
                patience_budget_ms=spec.patience_budget_ms or patience_budget_ms,
                expected_interruption_reason=(
                    spec.expected_interruption_reason or expected_interruption_reason
                ),
                fixture_dir=fixture_dir,
                capture=capture,
                evidence_file=None,
                database_url_env="DATABASE_URL",
                verify_recording_objects=True,
                verify_production_glass=spec.verify_production_glass,
                minimum_glass_attenuation_db=minimum_glass_attenuation_db,
            )
            if runner is None:
                payload = await run_voice_scenario(args, environment=run_environment)
            else:
                payload = await runner(args)
            payload.update(preparation)
            if payload.get("session_evidence_verified") is not True:
                raise AssertionError(f"{spec.label} did not verify persisted database evidence")
            if payload.get("recording_objects_verified") is not True:
                raise AssertionError(f"{spec.label} did not verify deployed recording objects")
            if payload.get("persisted_realism_level") != spec.realism:
                raise AssertionError(f"{spec.label} did not persist realism {spec.realism!r}")
            if payload.get("config_snapshot_realism_level") != spec.realism:
                raise AssertionError(
                    f"{spec.label} config snapshot did not preserve realism {spec.realism!r}"
                )
            if spec.verify_canonical_transcript:
                if payload.get("canonical_transcript_verified") is not True:
                    raise AssertionError(f"{spec.label} did not verify the canonical transcript")
                if payload.get("overlap_engine_source") != "separated_audio_vad":
                    raise AssertionError(
                        f"{spec.label} did not derive overlap from the separated audio"
                    )
                if payload.get("unplanned_overlap_ms", 0) > 250:
                    raise AssertionError(f"{spec.label} exceeded the unplanned overlap budget")
                if spec.require_spoken_verdict and not payload.get("spoken_verdict"):
                    raise AssertionError(f"{spec.label} did not persist a spoken verdict")
                if spec.require_cancelled_turn and not payload.get(
                    "cancelled_officer_turn_sequences"
                ):
                    raise AssertionError(f"{spec.label} did not persist a cancelled officer turn")
            if spec.verify_report_canonical:
                if payload.get("report_canonical_transcript_verified") is not True:
                    raise AssertionError(f"{spec.label} report did not use canonical references")
                report_latency_ms = payload.get("report_ready_latency_ms")
                if not isinstance(report_latency_ms, int) or report_latency_ms > 60_000:
                    raise AssertionError(f"{spec.label} report missed the 60-second deadline")
                if payload.get("report_verdict") != payload.get("spoken_verdict"):
                    raise AssertionError(f"{spec.label} report verdict differs from spoken verdict")
            needs_m35_evidence = any(
                (
                    spec.verify_m35_dynamic_plan,
                    spec.verify_m35_contextual_follow_up,
                    spec.verify_m35_contextual_interruption,
                    spec.verify_m35_report_corpus_grounding,
                    spec.verify_m35_ds160,
                )
            )
            if needs_m35_evidence:
                session_id = payload.get("session_id")
                if not isinstance(session_id, str) or not session_id:
                    raise AssertionError(f"{spec.label} did not return a persisted session ID")
                evidence = await evidence_loader(environment["DATABASE_URL"], session_id)
                plan_id = payload.get("persisted_plan_id") or payload.get("plan_id")
                if not isinstance(plan_id, str) or not plan_id:
                    session = evidence.get("session")
                    plan_id = session.get("plan_id") if isinstance(session, Mapping) else None
                if not isinstance(plan_id, str) or not plan_id:
                    raise AssertionError(f"{spec.label} did not expose its persisted plan ID")
                if spec.m35_trap_expectation == "armed_conflict":
                    evidence.update(
                        await m35_exposure_loader(environment["DATABASE_URL"], session_id)
                    )
                if spec.verify_m35_dynamic_plan:
                    payload.update(
                        assert_m35_dynamic_plan(
                            evidence,
                            expected_plan_id=plan_id,
                            expected_persona_id=spec.persona_id,
                            require_prior_exclusions=spec.require_m35_prior_exclusions,
                            trap_expectation=spec.m35_trap_expectation,
                        )
                    )
                    if spec.m35_trap_expectation == "armed_conflict" and (
                        payload.get("m35_trap_gating_verified") is not True
                        or payload.get("m35_trap_exposure_verified") is not True
                        or payload.get("m35_trap_spoken_verified") is not True
                    ):
                        raise AssertionError(
                            f"{spec.label} did not prove the exposed trap was spoken"
                        )
                    if payload.get("m35_trap_gating_verified") is True:
                        m35_trap_gating_verifications += 1
                if spec.verify_m35_contextual_follow_up:
                    payload.update(
                        assert_m35_contextual_follow_up(
                            evidence,
                            expected_plan_id=plan_id,
                        )
                    )
                    m35_follow_up_verifications += 1
                if spec.verify_m35_contextual_interruption:
                    payload.update(
                        assert_m35_contextual_interruption(
                            evidence,
                            expected_plan_id=plan_id,
                        )
                    )
                    m35_contextual_interruption_verifications += 1
                if spec.verify_m35_report_corpus_grounding:
                    grounding = assert_m35_report_corpus_grounding(
                        evidence,
                        expected_plan_id=plan_id,
                    )
                    payload.update(grounding)
                    m35_report_corpus_grounding_count += int(
                        grounding["m35_report_corpus_grounding_count"]
                    )
                if spec.verify_m35_ds160:
                    if spec.m35_trap_expectation != "armed_conflict":
                        evidence.update(
                            await m35_exposure_loader(environment["DATABASE_URL"], session_id)
                        )
                    ds160 = assert_m35_ds160_acceptance(
                        evidence,
                        expected_plan_id=plan_id,
                        expectation=spec.m35_ds160_expectation,
                    )
                    payload.update(ds160)
                    if spec.m35_ds160_expectation == "clean":
                        m35_ds160_clean_verifications += 1
                    elif spec.m35_ds160_expectation == "mismatch":
                        m35_ds160_mismatch_verifications += 1
                        if payload.get("m35_ds160_probe_spoken_verified") is not True:
                            raise AssertionError(
                                f"{spec.label} did not verify a persisted spoken discrepancy probe"
                            )
                        if payload.get("m35_ds160_probe_event_count") != 1:
                            raise AssertionError(
                                f"{spec.label} did not persist exactly one discrepancy probe event"
                            )
                        preparation_links = {
                            "m35_ds160_render_exposure_id": "m35_ds160_exposure_id",
                            "m35_ds160_render_exposure_case_file_id": (
                                "m35_ds160_exposure_case_file_id"
                            ),
                            "m35_ds160_render_exposure_case_version": (
                                "m35_ds160_exposure_case_version"
                            ),
                            "m35_ds160_render_exposure_field_key": ("m35_ds160_exposure_field_key"),
                            "m35_ds160_render_exposure_claim_count": (
                                "m35_ds160_exposure_claim_count"
                            ),
                            "m35_ds160_render_exposure_fingerprint": (
                                "m35_ds160_exposure_fingerprint"
                            ),
                        }
                        for (
                            prepared_field,
                            persisted_field,
                        ) in preparation_links.items():
                            if payload.get(prepared_field) != payload.get(persisted_field):
                                raise AssertionError(
                                    f"{spec.label} preparation did not match persisted exposure "
                                    f"evidence {persisted_field}"
                                )
                if spec.label in {"m35-c-priya-neutral", "m35-c-priya-strict"}:
                    m35_persona_runs.setdefault(iteration, {})[spec.persona_id] = (
                        plan_id,
                        evidence,
                    )
            if spec.scenario == "ramble-interruption":
                duration_ms = payload.get("interruption_duration_ms")
                expected_reason = spec.expected_interruption_reason or expected_interruption_reason
                expected_patience_ms = spec.patience_budget_ms or patience_budget_ms
                if payload.get("interruption_reason") != expected_reason:
                    raise AssertionError(f"{spec.label} interruption reason did not match")
                if (
                    not isinstance(duration_ms, int)
                    or abs(duration_ms - expected_patience_ms) > 750
                ):
                    raise AssertionError(f"{spec.label} did not honor persona patience")
            if spec.verify_production_glass:
                attenuation_db = payload.get("glass_attenuation_db")
                if not isinstance(attenuation_db, (int, float)):
                    raise AssertionError(f"{spec.label} did not verify the production glass DSP")
                if attenuation_db > -minimum_glass_attenuation_db:
                    raise AssertionError(
                        f"{spec.label} glass attenuation was {attenuation_db:.2f}dB, "
                        f"required <= {-minimum_glass_attenuation_db:.2f}dB"
                    )
            if spec.scenario == "case-plan":
                _require_provider_backed_planner_summary(payload, label=spec.label)
                for field in (
                    "persisted_plan_id",
                    "case_file_id",
                    "plan_question_fingerprint",
                    "plan_question_samples",
                    "spoken_question_count",
                    "spoken_plan_match_count",
                    "spoken_question_fingerprint",
                    "spoken_question_samples",
                    "plan_question_semantic_tokens",
                    "spoken_question_semantic_tokens",
                ):
                    if not payload.get(field):
                        raise AssertionError(f"{spec.label} did not verify persisted {field}")
                if spec.verify_arjun_loan_trap:
                    if payload.get("loan_trap_phases") != ["setup", "probe"]:
                        raise AssertionError(
                            f"{spec.label} did not verify loan trap setup and probe events"
                        )
                    if payload.get("loan_claim_amounts_inr") != [3_800_000, 4_000_000]:
                        raise AssertionError(f"{spec.label} did not preserve the 38L/40L conflict")
                    for field in (
                        "loan_trap_observed_answer_amounts_inr",
                        "loan_trap_ground_truth_fingerprint",
                        "loan_trap_spoken_question_fingerprint",
                        "loan_trap_spoken_question_samples",
                        "loan_trap_officer_turn_sequences",
                    ):
                        if not payload.get(field):
                            raise AssertionError(
                                f"{spec.label} did not verify semantic trap evidence {field}"
                            )
                if m2_suite:
                    assert spec.case_profile is not None
                    profile_results.setdefault(iteration, {})[spec.case_profile] = payload
            if spec.verify_immediate_case_contradiction_challenge:
                if payload.get("case_contradiction_challenge_verified") is not True:
                    raise AssertionError(
                        f"{spec.label} did not verify the immediate case contradiction challenge"
                    )
                expected_challenge_fields = {
                    "case_contradiction_challenge_trap_id": "loan_amount_conflict",
                    "case_contradiction_answered_amount_inr": 4_000_000,
                    "case_contradiction_conflicting_amount_inr": 3_800_000,
                }
                for field, expected in expected_challenge_fields.items():
                    if payload.get(field) != expected:
                        raise AssertionError(
                            f"{spec.label} has invalid immediate contradiction evidence {field}"
                        )
                for field in (
                    "case_contradiction_challenge_plan_id",
                    "case_contradiction_user_turn_sequence",
                    "case_contradiction_officer_turn_sequence",
                ):
                    if not payload.get(field):
                        raise AssertionError(
                            f"{spec.label} did not verify immediate contradiction evidence {field}"
                        )
                immediate_challenge_verifications += 1
            if spec.verify_plan_want_cutoff:
                expected_patience_ms = spec.patience_budget_ms or patience_budget_ms
                expected_reason = spec.expected_interruption_reason or expected_interruption_reason
                if payload.get("plan_want_cutoff_verified") is not True:
                    raise AssertionError(
                        f"{spec.label} did not verify the persisted plan-want cutoff"
                    )
                if payload.get("plan_want_cutoff_reason") != expected_reason:
                    raise AssertionError(
                        f"{spec.label} did not persist plan-want reason {expected_reason!r}"
                    )
                if payload.get("plan_want_cutoff_persona_id") != spec.persona_id:
                    raise AssertionError(
                        f"{spec.label} did not verify strict persona cutoff context"
                    )
                if payload.get("plan_want_cutoff_patience_ms") != expected_patience_ms:
                    raise AssertionError(
                        f"{spec.label} did not verify actual persisted persona patience"
                    )
                cutoff_duration = payload.get("plan_want_cutoff_duration_ms")
                if (
                    not isinstance(cutoff_duration, int)
                    or isinstance(cutoff_duration, bool)
                    or cutoff_duration < expected_patience_ms - 750
                    or cutoff_duration > expected_patience_ms + 750
                ):
                    raise AssertionError(f"{spec.label} did not honor persisted persona patience")
                transcript_backed = payload.get("plan_want_cutoff_transcript_backed")
                if expected_reason == "patience_budget":
                    if not isinstance(transcript_backed, bool):
                        raise AssertionError(
                            f"{spec.label} did not preserve transcript timing evidence"
                        )
                elif expected_reason == "missing_plan_want":
                    if transcript_backed is not True:
                        raise AssertionError(
                            f"{spec.label} did not verify transcript-backed missing_plan_want"
                        )
                else:
                    raise AssertionError(f"{spec.label} has an unsupported plan-want reason")
                for field in (
                    "plan_want_cutoff_plan_id",
                    "plan_want_cutoff_required_want",
                    "plan_want_cutoff_probe_area",
                    "plan_want_cutoff_officer_turn_sequence",
                    "plan_want_cutoff_user_turn_sequence",
                ):
                    if not payload.get(field):
                        raise AssertionError(
                            f"{spec.label} did not verify persisted cutoff evidence {field}"
                        )
                user_turn_sequence = payload["plan_want_cutoff_user_turn_sequence"]
                follow_up_sequence = payload.get("plan_want_cutoff_follow_up_turn_sequence")
                if (
                    not isinstance(user_turn_sequence, int)
                    or isinstance(user_turn_sequence, bool)
                    or not isinstance(follow_up_sequence, int)
                    or isinstance(follow_up_sequence, bool)
                    or follow_up_sequence <= user_turn_sequence
                ):
                    raise AssertionError(
                        f"{spec.label} did not verify the immediate persisted plan-want re-ask"
                    )
                follow_up_fingerprint = payload.get(
                    "plan_want_cutoff_follow_up_question_fingerprint"
                )
                if (
                    not isinstance(follow_up_fingerprint, str)
                    or _SHA256_RE.fullmatch(follow_up_fingerprint) is None
                ):
                    raise AssertionError(f"{spec.label} has an unsafe plan-want re-ask fingerprint")
                plan_want_cutoff_verifications += 1
            results.append(_safe_result(spec, iteration=iteration, payload=payload))

    result: dict[str, Any] = {
        "event": "voice_harness_suite",
        "session_count": len(results),
        "all_persisted_evidence_verified": True,
        "all_recording_objects_verified": True,
        "runs": results,
    }
    verified_iterations = 0
    for iteration in sorted(profile_results):
        profiles = profile_results[iteration]
        if set(profiles) != {"arjun", "priya"}:
            raise AssertionError(f"M2 iteration {iteration} did not run both fixture profiles")
        result.update(assert_distinct_case_plan_contexts(profiles["arjun"], profiles["priya"]))
        verified_iterations += 1
    if verified_iterations:
        result["m2_case_plan_verified"] = True
        result["m2_verified_iterations"] = verified_iterations
    if immediate_challenge_verifications:
        result["m2_immediate_case_contradiction_verified"] = True
        result["m2_immediate_case_contradiction_verifications"] = immediate_challenge_verifications
    if plan_want_cutoff_verifications:
        result["m2_plan_want_cutoff_verified"] = True
        result["m2_plan_want_cutoff_verifications"] = plan_want_cutoff_verifications
    if any(spec.label.startswith("m35-a-") for spec in plan):
        result["m35_a_verified"] = True
    if any(spec.label.startswith("m35-c-") for spec in plan):
        if m35_report_corpus_grounding_count == 0:
            raise AssertionError("M3.5-C did not verify any corpus-grounded report finding")
        verified_iterations = 0
        for iteration in range(1, repeat + 1):
            personas = m35_persona_runs.get(iteration, {})
            if set(personas) != {"neutral", "strict"}:
                raise AssertionError(
                    f"M3.5-C iteration {iteration} did not run both Priya personas"
                )
            neutral_plan_id, neutral_evidence = personas["neutral"]
            strict_plan_id, strict_evidence = personas["strict"]
            result.update(
                assert_m35_persona_diversity(
                    neutral_evidence,
                    strict_evidence,
                    first_plan_id=neutral_plan_id,
                    second_plan_id=strict_plan_id,
                )
            )
            verified_iterations += 1
        result.update(
            {
                "m35_c_verified": True,
                "m35_c_verified_iterations": verified_iterations,
                "m35_c_contextual_follow_up_verifications": m35_follow_up_verifications,
                "m35_c_contextual_interruption_verifications": (
                    m35_contextual_interruption_verifications
                ),
                "m35_c_trap_gating_verifications": m35_trap_gating_verifications,
                "m35_c_report_corpus_grounding_count": m35_report_corpus_grounding_count,
                "m35_c_report_corpus_grounding_observed": (m35_report_corpus_grounding_count > 0),
                "m35_c_report_corpus_grounding_pending_live_match": False,
            }
        )
    if any(spec.label.startswith("m35-e-") for spec in plan):
        if m35_ds160_clean_preparations != repeat:
            raise AssertionError("M3.5-E did not prepare one clean Priya case per iteration")
        if m35_ds160_mismatch_preparations != repeat:
            raise AssertionError("M3.5-E did not prepare one mismatched Rohit case per iteration")
        if m35_ds160_render_exposures != repeat:
            raise AssertionError("M3.5-E did not record one render-time exposure per iteration")
        if m35_ds160_clean_verifications != repeat:
            raise AssertionError("M3.5-E did not verify one clean DS-160 case per iteration")
        if m35_ds160_mismatch_verifications != repeat:
            raise AssertionError("M3.5-E did not verify one mismatched DS-160 case per iteration")
        result.update(
            {
                "m35_e_verified": True,
                "m35_e_verified_iterations": repeat,
                "m35_e_clean_verifications": m35_ds160_clean_verifications,
                "m35_e_mismatch_verifications": m35_ds160_mismatch_verifications,
                "m35_e_clean_render_preparations": m35_ds160_clean_preparations,
                "m35_e_mismatch_render_preparations": m35_ds160_mismatch_preparations,
                "m35_e_render_exposures_recorded": m35_ds160_render_exposures,
            }
        )
    return result


def _safe_result(
    spec: HarnessRun,
    *,
    iteration: int,
    payload: Mapping[str, object],
) -> dict[str, object]:
    allowed = (
        "name",
        "duration_seconds",
        "event_count",
        "officer_audio_bytes",
        "sent_audio_bytes",
        "interruption_reason",
        "interruption_duration_ms",
        "session_id",
        "glass_attenuation_db",
        "persisted_session_status",
        "persisted_realism_level",
        "config_snapshot_realism_level",
        "persisted_event_count",
        "recording_object_count",
        "playable_slice_count",
        "persisted_plan_id",
        "case_file_id",
        "case_file_version",
        "persona_id",
        "plan_probe_areas",
        "plan_question_count",
        "plan_question_fingerprint",
        "plan_question_samples",
        "spoken_question_count",
        "spoken_plan_match_count",
        "spoken_question_fingerprint",
        "spoken_question_samples",
        "plan_question_semantic_tokens",
        "spoken_question_semantic_tokens",
        "planner_provider_backed",
        "planner_invocation_fingerprints_verified",
        "planner_invocation_count",
        "planner_succeeded_invocation_count",
        "planner_invocation_providers",
        "planner_invocation_models",
        "planner_invocation_statuses",
        "loan_trap_id",
        "loan_trap_phases",
        "loan_claim_amounts_inr",
        "loan_trap_observed_answer_amounts_inr",
        "loan_trap_ground_truth_fingerprint",
        "loan_trap_spoken_question_fingerprint",
        "loan_trap_spoken_question_samples",
        "loan_trap_officer_turn_sequences",
        "case_contradiction_challenge_verified",
        "case_contradiction_challenge_plan_id",
        "case_contradiction_challenge_trap_id",
        "case_contradiction_answered_amount_inr",
        "case_contradiction_conflicting_amount_inr",
        "case_contradiction_user_turn_sequence",
        "case_contradiction_officer_turn_sequence",
        "plan_want_cutoff_verified",
        "plan_want_cutoff_plan_id",
        "plan_want_cutoff_persona_id",
        "plan_want_cutoff_reason",
        "plan_want_cutoff_transcript_backed",
        "plan_want_cutoff_required_want",
        "plan_want_cutoff_duration_ms",
        "plan_want_cutoff_patience_ms",
        "plan_want_cutoff_probe_area",
        "plan_want_cutoff_officer_turn_sequence",
        "plan_want_cutoff_user_turn_sequence",
        "plan_want_cutoff_follow_up_turn_sequence",
        "plan_want_cutoff_follow_up_question_fingerprint",
        "canonical_transcript_verified",
        "canonical_transcript_schema_version",
        "canonical_transcript_turn_count",
        "canonical_caller_turn_count",
        "canonical_officer_turn_count",
        "canonical_word_anchor_count",
        "canonical_segment_anchor_count",
        "canonical_transcript_latency_ms",
        "canonical_transcript_input_tokens",
        "canonical_transcript_output_tokens",
        "canonical_transcript_estimated_cost_microusd",
        "canonical_transcript_estimated_cost_inr",
        "overlap_engine_source",
        "overlap_engine_model",
        "unplanned_overlap_ms",
        "cancelled_officer_turn_sequences",
        "spoken_verdict",
        "report_id",
        "report_verdict",
        "report_ready_latency_ms",
        "report_canonical_transcript_verified",
        "report_canonical_reference_count",
        "m35_dynamic_plan_verified",
        "m35_plan_persona_id",
        "m35_plan_pacing",
        "m35_plan_follow_up_target",
        "m35_plan_exclusion_count",
        "m35_plan_follow_up_branch_count",
        "m35_security_questions_spoken",
        "m35_security_question_bank_ids",
        "m35_matched_corpus_heuristic_count",
        "m35_clean_case_zero_traps",
        "m35_trap_gating_verified",
        "m35_trap_exposure_verified",
        "m35_trap_exposure_fingerprints",
        "m35_trap_exposure_case_versions",
        "m35_trap_exposure_claim_ids",
        "m35_trap_spoken_verified",
        "m35_trap_spoken_ids",
        "m35_trap_spoken_question_fingerprints",
        "m35_trap_spoken_officer_turn_sequences",
        "m35_contextual_follow_up_verified",
        "m35_contextual_follow_up_count",
        "m35_contextual_follow_up_modes",
        "m35_contextual_interruption_verified",
        "m35_interruption_reason",
        "m35_interruption_user_turn_sequence",
        "m35_interruption_officer_turn_sequence",
        "m35_interruption_reaction_token_count",
        "m35_interruption_question_fingerprint",
        "m35_report_corpus_grounding_verified",
        "m35_report_corpus_grounding_count",
        "m35_report_corpus_heuristic_ids",
        "m35_report_active_corpus_heuristic_ids",
        "m35_report_positive_corpus_match_verified",
        "m35_report_triggered_corpus_heuristic_count",
        "m35_report_raw_corpus_absent",
        "m35_ds160_material_consumed",
        "m35_ds160_clean_zero_probes",
        "m35_ds160_mismatch_grounded",
        "m35_ds160_probe_count",
        "m35_ds160_trap_ids",
        "m35_ds160_probe_spoken_verified",
        "m35_ds160_probe_event_count",
        "m35_ds160_probe_receipt_count",
        "m35_ds160_probe_spoken_fingerprint",
        "m35_ds160_probe_officer_turn_sequences",
        "m35_ds160_document_mismatch_verified",
        "m35_ds160_preparation_verified",
        "m35_ds160_rendered_conflict_count",
        "m35_ds160_render_exposure_recorded",
        "m35_ds160_render_source_contract_verified",
        "m35_ds160_render_exposure_case_version",
        "m35_ds160_render_exposure_field_key",
        "m35_ds160_render_exposure_claim_count",
        "m35_ds160_render_exposure_fingerprint",
        "m35_ds160_render_exposure_id",
        "m35_ds160_render_exposure_case_file_id",
        "m35_ds160_exposure_verified",
        "m35_ds160_exposure_id",
        "m35_ds160_exposure_case_file_id",
        "m35_ds160_exposure_case_version",
        "m35_ds160_exposure_field_key",
        "m35_ds160_exposure_claim_count",
        "m35_ds160_exposure_fingerprint",
        "m35_ds160_exposure_preceded_plan",
    )
    result: dict[str, object] = {
        "iteration": iteration,
        "label": spec.label,
        "realism": spec.realism,
    }
    result.update({key: payload[key] for key in allowed if key in payload})
    return result


def render_structured_log(payload: Mapping[str, object]) -> str:
    return json.dumps(payload, separators=(",", ":"), sort_keys=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=(
            "Authentication reads VISAVOICE_TEST_EMAIL, VISAVOICE_TEST_PASSWORD, "
            "and FIREBASE_WEB_API_KEY from the job environment."
        ),
    )
    parser.add_argument(
        "--scenario",
        choices=(
            "m1",
            "m2",
            "m35-a",
            "m35-c",
            "m35-e",
            "spectral",
            *sorted(_SINGLE_SCENARIOS),
        ),
        default="m1",
        help="Use m1 for the complete milestone gate; repeat a single scenario for burn-in.",
    )
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--url")
    parser.add_argument("--provider", choices=("gemini", "azure"), default="gemini")
    parser.add_argument(
        "--azure-role",
        choices=("realtime_default", "realtime_mini", "realtime_alternate"),
    )
    parser.add_argument("--target-seconds", type=float, default=180.0)
    parser.add_argument("--patience-budget-ms", type=int, default=18_000)
    parser.add_argument("--expected-interruption-reason", default="patience_budget")
    parser.add_argument("--minimum-glass-attenuation-db", type=float, default=10.0)
    parser.add_argument("--fixture-dir", type=Path, default=DEFAULT_FIXTURE_DIR)
    parser.add_argument("--capture-dir", type=Path, default=DEFAULT_CAPTURE_DIR)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    try:
        websocket_url = args.url or resolve_websocket_url(os.environ)
        result = asyncio.run(
            execute_plan(
                build_execution_plan(args.scenario),
                repeat=args.repeat,
                websocket_url=websocket_url,
                provider=args.provider,
                azure_role=args.azure_role,
                target_seconds=args.target_seconds,
                patience_budget_ms=args.patience_budget_ms,
                expected_interruption_reason=args.expected_interruption_reason,
                minimum_glass_attenuation_db=args.minimum_glass_attenuation_db,
                fixture_dir=args.fixture_dir,
                capture_dir=args.capture_dir,
                environment=os.environ,
            )
        )
    except Exception as exc:
        failure = {
            "event": "voice_harness_failed",
            "error_type": type(exc).__name__,
        }
        print(render_structured_log(failure), file=sys.stderr)
        raise SystemExit(1) from None
    # One JSON line lets Cloud Logging preserve this as a structured payload.
    print(render_structured_log(result))


if __name__ == "__main__":
    main()
