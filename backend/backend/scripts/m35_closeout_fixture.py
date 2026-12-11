"""Guarded fresh-account lifecycle for the M3.5 two-session closeout gate.

This wrapper deliberately leaves the existing M3 timing fixture unchanged. It
reuses M3's literal-signup preparation and identity checks, then records two
same-case reservations (Strict followed by Neutral), validates both canonical
transcripts/reports, and performs multi-session object cleanup.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import Settings
from backend.app.database import Database
from backend.app.models import (
    CaseDocument,
    InterviewPlan,
    InterviewSession,
    Report,
    SessionTurn,
    User,
)
from backend.scripts import m3_fixture
from backend.scripts.m3_fixture import (
    ExactObjectCleaner,
    FirebaseAdminDirectory,
    ObjectRef,
    SeedCanonicalFreshRestorer,
    SqlAlchemyFixtureRepository,
    StateFile,
    _assert_run_identity,
    _required_id,
    cleanup_fixture,
    load_fresh_fixture,
)

STATE_ENV = "VISAVOICE_M35_STATE_FILE"
ENVIRONMENT_ENV = "VISAVOICE_M35_ENVIRONMENT"
EXPECTED_PERSONAS = ("strict", "neutral")
EXPECTED_DOCUMENT_COUNT = 5


@dataclass(frozen=True, slots=True)
class ReservationSnapshot:
    plan_id: str
    session_id: str
    persona_id: str
    case_file_id: str


@dataclass(frozen=True, slots=True)
class CloseoutSessionSnapshot:
    plan_id: str
    session_id: str
    persona_id: str
    case_file_id: str
    session_status: str
    report_status: str | None
    document_count: int


class CloseoutRepository(Protocol):
    async def reservation_snapshot(
        self,
        *,
        org_id: str,
        user_id: str,
        plan_id: str,
        session_id: str,
    ) -> ReservationSnapshot | None: ...

    async def closeout_sessions(
        self,
        *,
        org_id: str,
        user_id: str,
        session_ids: Sequence[str],
    ) -> tuple[CloseoutSessionSnapshot, ...]: ...


EvidenceLoader = Callable[[str, str], Awaitable[dict[str, Any]]]
CanonicalAssertion = Callable[..., dict[str, Any]]
ReportAssertion = Callable[[Mapping[str, Any]], dict[str, Any]]
DiversityAssertion = Callable[..., dict[str, Any]]
FidelityAssertion = Callable[[Mapping[str, Any]], dict[str, Any]]


def assert_arjun_fixture_transcript_fidelity(
    evidence: Mapping[str, Any],
) -> dict[str, Any]:
    """Spot-check canonical caller text against audio phrases streamed by the harness."""

    canonical = evidence.get("canonical_transcript")
    turns = canonical.get("turns") if isinstance(canonical, Mapping) else None
    if not isinstance(turns, list):
        raise AssertionError("M3.5 closeout canonical transcript is missing caller turns")
    caller_text = " ".join(
        str(turn.get("transcript") or "")
        for turn in turns
        if isinstance(turn, Mapping) and turn.get("role") == "user"
    )
    normalized = " ".join(
        "".join(
            character if character.isalnum() else " " for character in caller_text.casefold()
        ).split()
    )
    purpose_ok = (
        "middlebrook state university" in normalized
        and "master" in normalized
        and "computer science" in normalized
    )
    loan_amount_ok = any(marker in normalized for marker in ("forty lakh", "40 lakh", "4000000"))
    loan_ok = (
        "education loan" in normalized
        and loan_amount_ok
        and "father" in normalized
        and ("co signer" in normalized or "cosigner" in normalized)
    )
    if not purpose_ok or not loan_ok:
        raise AssertionError(
            "M3.5 closeout transcript did not preserve the scripted applicant audio anchors"
        )
    return {
        "fixture_transcript_fidelity_verified": True,
        "fixture_transcript_anchor_count": 2,
    }


def _default_voice_contracts() -> tuple[
    EvidenceLoader,
    CanonicalAssertion,
    ReportAssertion,
    DiversityAssertion,
    FidelityAssertion,
]:
    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from tools.voice_harness.assertions import (
        assert_canonical_transcript_integrity,
        assert_report_matches_canonical_transcript,
    )
    from tools.voice_harness.evidence import (
        assert_m35_persona_diversity,
        load_session_evidence,
    )

    return (
        load_session_evidence,
        assert_canonical_transcript_integrity,
        assert_report_matches_canonical_transcript,
        assert_m35_persona_diversity,
        assert_arjun_fixture_transcript_fidelity,
    )


def _state_file_from_environment(environment: Mapping[str, str]) -> StateFile:
    raw = environment.get(STATE_ENV, "").strip()
    if not raw:
        raise RuntimeError(f"{STATE_ENV} is required")
    return StateFile(Path(raw))


def _m3_environment(environment: Mapping[str, str]) -> dict[str, str]:
    translated = dict(environment)
    translated["VISAVOICE_M3_STATE_FILE"] = environment.get(STATE_ENV, "")
    translated["VISAVOICE_M3_ENVIRONMENT"] = environment.get(ENVIRONMENT_ENV, "")
    for suffix in ("EMAIL_UID", "EMAIL", "EMAIL_PASSWORD"):
        m35_name = f"VISAVOICE_M35_{suffix}"
        if environment.get(m35_name):
            translated[f"VISAVOICE_M3_{suffix}"] = environment[m35_name]
    return translated


def _read_stdin_payload() -> dict[str, object]:
    payload = json.load(sys.stdin)
    if not isinstance(payload, dict):
        raise ValueError("M3.5 closeout input must be a JSON object")
    m3_fixture._assert_sanitized(payload)
    return payload


def _reservations(state: Mapping[str, object]) -> list[dict[str, Any]]:
    raw = state.get("reservations", [])
    if not isinstance(raw, list) or any(not isinstance(item, dict) for item in raw):
        raise RuntimeError("M3.5 closeout reservation state is invalid")
    return [dict(item) for item in raw]


def _cleanup_reservation_map(state: Mapping[str, object]) -> dict[str, str]:
    reservations = _reservations(state)
    expected: dict[str, str] = {}
    for reservation in reservations:
        plan_id = _required_id(reservation, "plan_id")
        session_id = _required_id(reservation, "session_id")
        if plan_id in expected or session_id in expected.values():
            raise RuntimeError("M3.5 cleanup state contains duplicate reservations")
        expected[plan_id] = session_id
    return expected


def _assert_exact_cleanup_scope(
    *,
    actual_plan_reservations: Mapping[str, str],
    actual_session_plans: Mapping[str, str],
    expected_plan_reservations: Mapping[str, str],
    recorded_session_id: str | None,
) -> None:
    if dict(actual_plan_reservations) != dict(expected_plan_reservations):
        raise RuntimeError("M3.5 cleanup refuses unexpected or missing plans")
    expected_session_ids = set(expected_plan_reservations.values())
    if not set(actual_session_plans).issubset(expected_session_ids):
        raise RuntimeError("M3.5 cleanup refuses an unexpected session")
    for session_id, plan_id in actual_session_plans.items():
        if expected_plan_reservations.get(plan_id) != session_id:
            raise RuntimeError("M3.5 cleanup refuses a mismatched session reservation")
    if recorded_session_id is not None and recorded_session_id not in expected_session_ids:
        raise RuntimeError("M3.5 cleanup state does not match its reservations")


async def record_reservation(
    *,
    state_file: StateFile,
    repository: CloseoutRepository,
    payload: Mapping[str, object],
) -> dict[str, Any]:
    state = state_file.read()
    if state.get("phase") not in {"identity_recorded", "reservation_recorded"}:
        raise RuntimeError("M3.5 identity must be recorded before a reservation")
    uid = _assert_run_identity(state, payload)
    plan_id = _required_id(payload, "plan_id")
    session_id = _required_id(payload, "session_id")
    persona_id = _required_id(payload, "persona_id")
    reservations = _reservations(state)
    if len(reservations) >= len(EXPECTED_PERSONAS):
        raise RuntimeError("M3.5 closeout already recorded both reservations")
    expected_persona = EXPECTED_PERSONAS[len(reservations)]
    if persona_id != expected_persona:
        raise RuntimeError(
            f"M3.5 closeout requires {expected_persona} as reservation {len(reservations) + 1}"
        )
    if any(
        item.get("plan_id") == plan_id or item.get("session_id") == session_id
        for item in reservations
    ):
        raise RuntimeError("M3.5 closeout refuses a duplicate reservation")
    disposable = state.get("disposable")
    if not isinstance(disposable, dict):
        raise RuntimeError("M3.5 closeout state is missing the disposable identity")
    snapshot = await repository.reservation_snapshot(
        org_id=_required_id(disposable, "org_id"),
        user_id=_required_id(disposable, "user_id"),
        plan_id=plan_id,
        session_id=session_id,
    )
    if snapshot is None:
        raise RuntimeError("M3.5 UI reservation is not owned by the disposable identity")
    if snapshot.persona_id != persona_id:
        raise RuntimeError("M3.5 UI reservation persisted the wrong persona")
    if reservations and snapshot.case_file_id != reservations[0].get("case_file_id"):
        raise RuntimeError("M3.5 closeout reservations did not use the same case")
    entry = {
        "uid": uid,
        "plan_id": snapshot.plan_id,
        "session_id": snapshot.session_id,
        "persona_id": snapshot.persona_id,
        "case_file_id": snapshot.case_file_id,
    }
    reservations.append(entry)
    state["phase"] = "reservation_recorded"
    state["reservations"] = reservations
    # Keep M3 cleanup compatibility while the closeout repository handles all
    # sessions and objects, not only this final reservation.
    state["reservation"] = {
        "uid": uid,
        "plan_id": snapshot.plan_id,
        "session_id": snapshot.session_id,
    }
    state_file.replace(state)
    return state


def _required_history_ids(payload: Mapping[str, object]) -> tuple[str, str]:
    values = payload.get("history_session_ids")
    if not isinstance(values, list) or len(values) != 2:
        raise ValueError("history_session_ids must contain exactly two sessions")
    session_ids = tuple(_required_id({"session_id": value}, "session_id") for value in values)
    if len(set(session_ids)) != 2:
        raise ValueError("history_session_ids must be distinct")
    return session_ids  # type: ignore[return-value]


def _safe_canonical_evidence(evidence: Mapping[str, Any]) -> dict[str, Any]:
    allowed = (
        "canonical_transcript_verified",
        "canonical_transcript_schema_version",
        "canonical_transcript_turn_count",
        "canonical_caller_turn_count",
        "canonical_officer_turn_count",
        "canonical_word_anchor_count",
        "canonical_segment_anchor_count",
        "canonical_transcript_latency_ms",
        "canonical_transcript_estimated_cost_microusd",
        "canonical_transcript_estimated_cost_inr",
        "unplanned_overlap_ms",
        "overlap_engine_source",
        "overlap_engine_model",
        "spoken_verdict",
    )
    return {key: evidence[key] for key in allowed if key in evidence}


async def record_closeout(
    *,
    state_file: StateFile,
    repository: CloseoutRepository,
    database_url: str,
    payload: Mapping[str, object],
    evidence_loader: EvidenceLoader | None = None,
    canonical_assertion: CanonicalAssertion | None = None,
    report_assertion: ReportAssertion | None = None,
    diversity_assertion: DiversityAssertion | None = None,
    fidelity_assertion: FidelityAssertion | None = None,
) -> dict[str, Any]:
    if (
        evidence_loader is None
        or canonical_assertion is None
        or report_assertion is None
        or diversity_assertion is None
        or fidelity_assertion is None
    ):
        defaults = _default_voice_contracts()
        evidence_loader = evidence_loader or defaults[0]
        canonical_assertion = canonical_assertion or defaults[1]
        report_assertion = report_assertion or defaults[2]
        diversity_assertion = diversity_assertion or defaults[3]
        fidelity_assertion = fidelity_assertion or defaults[4]
    state = state_file.read()
    if state.get("phase") != "reservation_recorded":
        raise RuntimeError("M3.5 closeout requires both recorded reservations")
    uid = _assert_run_identity(state, payload)
    reservations = _reservations(state)
    if (
        len(reservations) != 2
        or tuple(item.get("persona_id") for item in reservations) != EXPECTED_PERSONAS
    ):
        raise RuntimeError("M3.5 closeout requires Strict then Neutral reservations")
    recorded_session_ids = tuple(str(item["session_id"]) for item in reservations)
    history_session_ids = _required_history_ids(payload)
    if set(history_session_ids) != set(recorded_session_ids):
        raise RuntimeError("M3.5 history did not expose both recorded sessions")
    disposable = state.get("disposable")
    if not isinstance(disposable, dict):
        raise RuntimeError("M3.5 closeout state is missing the disposable identity")
    snapshots = await repository.closeout_sessions(
        org_id=_required_id(disposable, "org_id"),
        user_id=_required_id(disposable, "user_id"),
        session_ids=recorded_session_ids,
    )
    by_session = {snapshot.session_id: snapshot for snapshot in snapshots}
    if set(by_session) != set(recorded_session_ids):
        raise RuntimeError("M3.5 closeout could not load both sessions")
    for reservation in reservations:
        snapshot = by_session[str(reservation["session_id"])]
        if (
            snapshot.plan_id != reservation["plan_id"]
            or snapshot.persona_id != reservation["persona_id"]
            or snapshot.case_file_id != reservation["case_file_id"]
            or snapshot.session_status != "completed"
            or snapshot.report_status != "ready"
            or snapshot.document_count != EXPECTED_DOCUMENT_COUNT
        ):
            raise RuntimeError("M3.5 closeout session/report persistence is incomplete")

    evidence = [
        await evidence_loader(database_url, session_id) for session_id in recorded_session_ids
    ]
    session_evidence: list[dict[str, Any]] = []
    for reservation, persisted in zip(reservations, evidence, strict=True):
        canonical = canonical_assertion(
            persisted,
            max_unplanned_overlap_ms=250,
            require_spoken_verdict=True,
        )
        report = report_assertion(persisted)
        fidelity = fidelity_assertion(persisted)
        session_evidence.append(
            {
                "plan_id": reservation["plan_id"],
                "session_id": reservation["session_id"],
                "persona_id": reservation["persona_id"],
                **_safe_canonical_evidence(canonical),
                **report,
                **fidelity,
            }
        )
    diversity = diversity_assertion(
        evidence[0],
        evidence[1],
        first_plan_id=str(reservations[0]["plan_id"]),
        second_plan_id=str(reservations[1]["plan_id"]),
    )
    state["phase"] = "completed"
    state["evidence"] = {
        "uid": uid,
        "history_session_ids": list(history_session_ids),
        "sessions": session_evidence,
        "diversity": diversity,
    }
    state_file.replace(state)
    return state


class SqlAlchemyCloseoutRepository(SqlAlchemyFixtureRepository):
    def __init__(
        self,
        session: AsyncSession,
        *,
        expected_cleanup_reservations: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(session)
        self._session = session
        self._expected_cleanup_reservations = (
            dict(expected_cleanup_reservations)
            if expected_cleanup_reservations is not None
            else None
        )

    async def reservation_snapshot(
        self,
        *,
        org_id: str,
        user_id: str,
        plan_id: str,
        session_id: str,
    ) -> ReservationSnapshot | None:
        plan = await self._session.scalar(
            select(InterviewPlan).where(
                InterviewPlan.id == plan_id,
                InterviewPlan.org_id == org_id,
                InterviewPlan.user_id == user_id,
                InterviewPlan.reserved_session_id == session_id,
                InterviewPlan.status == "ready",
            )
        )
        if plan is None:
            return None
        return ReservationSnapshot(
            plan_id=plan.id,
            session_id=plan.reserved_session_id,
            persona_id=plan.persona_id,
            case_file_id=plan.case_file_id,
        )

    async def closeout_sessions(
        self,
        *,
        org_id: str,
        user_id: str,
        session_ids: Sequence[str],
    ) -> tuple[CloseoutSessionSnapshot, ...]:
        sessions = (
            await self._session.scalars(
                select(InterviewSession).where(
                    InterviewSession.org_id == org_id,
                    InterviewSession.user_id == user_id,
                    InterviewSession.id.in_(tuple(session_ids)),
                )
            )
        ).all()
        reports = (
            await self._session.scalars(
                select(Report).where(
                    Report.org_id == org_id,
                    Report.user_id == user_id,
                    Report.session_id.in_(tuple(session_ids)),
                )
            )
        ).all()
        report_by_session = {report.session_id: report for report in reports}
        document_count = len(
            (
                await self._session.scalars(
                    select(CaseDocument).where(CaseDocument.org_id == org_id)
                )
            ).all()
        )
        return tuple(
            CloseoutSessionSnapshot(
                plan_id=str(session.plan_id or ""),
                session_id=session.id,
                persona_id=str(session.persona_id or ""),
                case_file_id=str(session.case_file_id or ""),
                session_status=session.status,
                report_status=(
                    report_by_session[session.id].status
                    if session.id in report_by_session
                    else None
                ),
                document_count=document_count,
            )
            for session in sessions
        )

    async def cleanup_objects(
        self,
        *,
        org_id: str,
        user_id: str,
        session_id: str | None,
    ) -> tuple[ObjectRef, ...]:
        users = (await self._session.scalars(select(User).where(User.org_id == org_id))).all()
        if len(users) != 1 or users[0].id != user_id:
            raise RuntimeError("M3.5 cleanup refuses an organization with unexpected users")
        sessions = (
            await self._session.scalars(
                select(InterviewSession).where(InterviewSession.org_id == org_id)
            )
        ).all()
        plans = (
            await self._session.scalars(select(InterviewPlan).where(InterviewPlan.org_id == org_id))
        ).all()
        expected = self._expected_cleanup_reservations
        if expected is None:
            raise RuntimeError("M3.5 cleanup requires an exact recorded reservation scope")
        _assert_exact_cleanup_scope(
            actual_plan_reservations={plan.id: plan.reserved_session_id for plan in plans},
            actual_session_plans={session.id: str(session.plan_id or "") for session in sessions},
            expected_plan_reservations=expected,
            recorded_session_id=session_id,
        )

        references: dict[tuple[str, str | None], ObjectRef] = {}
        documents = (
            await self._session.scalars(select(CaseDocument).where(CaseDocument.org_id == org_id))
        ).all()
        for document in documents:
            reference = ObjectRef(document.gcs_uri, document.object_generation, "case_document")
            references[(reference.uri, reference.generation)] = reference
        for session in sessions:
            if session.recording_manifest_uri:
                reference = ObjectRef(session.recording_manifest_uri, None, "session_manifest")
                references[(reference.uri, reference.generation)] = reference
            manifest = (
                session.recording_manifest if isinstance(session.recording_manifest, dict) else {}
            )
            tracks = manifest.get("tracks") if isinstance(manifest, dict) else {}
            if isinstance(tracks, dict):
                for track in tracks.values():
                    if not isinstance(track, dict) or not isinstance(track.get("uri"), str):
                        continue
                    generation = (
                        str(track["generation"]) if track.get("generation") is not None else None
                    )
                    reference = ObjectRef(track["uri"], generation, "session_audio")
                    references[(reference.uri, reference.generation)] = reference
        if sessions:
            turns = (
                await self._session.scalars(
                    select(SessionTurn).where(
                        SessionTurn.org_id == org_id,
                        SessionTurn.session_id.in_(tuple(item.id for item in sessions)),
                    )
                )
            ).all()
            for turn in turns:
                if turn.audio_uri:
                    reference = ObjectRef(turn.audio_uri, None, "session_audio")
                    references[(reference.uri, reference.generation)] = reference
        return tuple(
            sorted(references.values(), key=lambda item: (item.uri, item.generation or ""))
        )


async def _run_command(command: str, environment: Mapping[str, str]) -> dict[str, Any]:
    if command in {"prepare", "provision-email", "record-identity"}:
        return await m3_fixture._run_command(command, _m3_environment(environment))

    settings = Settings()
    state_file = _state_file_from_environment(environment)
    database = Database(settings.database_url)
    try:
        async with database.session() as session:
            expected_cleanup_reservations = (
                _cleanup_reservation_map(state_file.read()) if command == "cleanup" else None
            )
            repository = SqlAlchemyCloseoutRepository(
                session,
                expected_cleanup_reservations=expected_cleanup_reservations,
            )
            if command == "record-reservation":
                return await record_reservation(
                    state_file=state_file,
                    repository=repository,
                    payload=_read_stdin_payload(),
                )
            if command == "record-closeout":
                return await record_closeout(
                    state_file=state_file,
                    repository=repository,
                    database_url=settings.database_url,
                    payload=_read_stdin_payload(),
                )
            if command == "cleanup":
                from backend.scripts.seed import (
                    FirebaseAdminAccountProvisioner,
                    GoogleSecretManagerRestReader,
                    load_m2_seed_bundle,
                )

                fixture = load_fresh_fixture()
                firebase = FirebaseAdminDirectory(
                    project_id=settings.firebase_project_id,
                    credentials_json=settings.firebase_admin_credentials_json or None,
                )
                bundle = load_m2_seed_bundle()
                fresh_accounts = tuple(
                    account for account in bundle.accounts if account.kind == "fresh"
                )
                if len(fresh_accounts) != 1:
                    raise RuntimeError("M2 seed bundle must contain exactly one Fresh account")
                restorer = SeedCanonicalFreshRestorer(
                    fixture=fixture,
                    account=fresh_accounts[0],
                    firebase=firebase,
                    firebase_provisioner=FirebaseAdminAccountProvisioner(
                        project_id=settings.firebase_project_id,
                        credentials_json=settings.firebase_admin_credentials_json or None,
                        app_name="visavoice-m35-closeout-restore",
                    ),
                    secret_reader=GoogleSecretManagerRestReader(),
                    repository=repository,
                )
                return await cleanup_fixture(
                    fixture=fixture,
                    state_file=state_file,
                    firebase=firebase,
                    repository=repository,
                    object_cleaner=ExactObjectCleaner(settings=settings),
                    restorer=restorer,
                )
    finally:
        await database.close()
    raise ValueError("unsupported M3.5 closeout command")


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=(
            "prepare",
            "provision-email",
            "record-identity",
            "record-reservation",
            "record-closeout",
            "cleanup",
        ),
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        result = asyncio.run(_run_command(args.command, os.environ))
    except Exception:
        print(
            json.dumps(
                {
                    "command": args.command,
                    "status": "failed",
                    "message": "M3.5 closeout fixture lifecycle failed",
                },
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1
    print(
        json.dumps(
            {
                "command": args.command,
                "status": "ok",
                "phase": result["phase"],
                "run_id": result["run_id"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "EXPECTED_DOCUMENT_COUNT",
    "EXPECTED_PERSONAS",
    "CloseoutSessionSnapshot",
    "ReservationSnapshot",
    "SqlAlchemyCloseoutRepository",
    "assert_arjun_fixture_transcript_fidelity",
    "record_closeout",
    "record_reservation",
]
