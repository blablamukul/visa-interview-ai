from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from backend.scripts.m3_fixture import StateFile
from backend.scripts.m35_closeout_fixture import (
    CloseoutSessionSnapshot,
    ReservationSnapshot,
    _assert_exact_cleanup_scope,
    assert_arjun_fixture_transcript_fidelity,
    record_closeout,
    record_reservation,
)


class FakeCloseoutRepository:
    def __init__(self) -> None:
        self.reservations = {
            "plan_strict": ReservationSnapshot(
                plan_id="plan_strict",
                session_id="session_strict",
                persona_id="strict",
                case_file_id="case_shared",
            ),
            "plan_neutral": ReservationSnapshot(
                plan_id="plan_neutral",
                session_id="session_neutral",
                persona_id="neutral",
                case_file_id="case_shared",
            ),
        }

    async def reservation_snapshot(
        self,
        *,
        org_id: str,
        user_id: str,
        plan_id: str,
        session_id: str,
    ) -> ReservationSnapshot | None:
        assert (org_id, user_id) == ("org_disposable", "user_disposable")
        snapshot = self.reservations.get(plan_id)
        return snapshot if snapshot and snapshot.session_id == session_id else None

    async def closeout_sessions(
        self,
        *,
        org_id: str,
        user_id: str,
        session_ids: Sequence[str],
    ) -> tuple[CloseoutSessionSnapshot, ...]:
        assert (org_id, user_id) == ("org_disposable", "user_disposable")
        return tuple(
            CloseoutSessionSnapshot(
                plan_id=snapshot.plan_id,
                session_id=snapshot.session_id,
                persona_id=snapshot.persona_id,
                case_file_id=snapshot.case_file_id,
                session_status="completed",
                report_status="ready",
                document_count=5,
            )
            for snapshot in self.reservations.values()
            if snapshot.session_id in session_ids
        )


def prepared_state(path: Path) -> StateFile:
    state_file = StateFile(path)
    state_file.create(
        {
            "state_version": 1,
            "phase": "identity_recorded",
            "run_id": "run_closeout",
            "disposable": {
                "uid": "uid_disposable",
                "user_id": "user_disposable",
                "org_id": "org_disposable",
            },
        }
    )
    return state_file


async def record_both(
    state_file: StateFile,
    repository: FakeCloseoutRepository,
) -> None:
    await record_reservation(
        state_file=state_file,
        repository=repository,
        payload={
            "uid": "uid_disposable",
            "plan_id": "plan_strict",
            "session_id": "session_strict",
            "persona_id": "strict",
        },
    )
    await record_reservation(
        state_file=state_file,
        repository=repository,
        payload={
            "uid": "uid_disposable",
            "plan_id": "plan_neutral",
            "session_id": "session_neutral",
            "persona_id": "neutral",
        },
    )


@pytest.mark.asyncio
async def test_records_strict_then_neutral_on_one_case(tmp_path: Path) -> None:
    state_file = prepared_state(tmp_path / "state.json")
    repository = FakeCloseoutRepository()

    await record_both(state_file, repository)

    state = state_file.read()
    assert state["phase"] == "reservation_recorded"
    assert [item["persona_id"] for item in state["reservations"]] == ["strict", "neutral"]
    assert {item["case_file_id"] for item in state["reservations"]} == {"case_shared"}
    assert state["reservation"]["session_id"] == "session_neutral"


@pytest.mark.asyncio
async def test_rejects_wrong_persona_order(tmp_path: Path) -> None:
    state_file = prepared_state(tmp_path / "state.json")
    repository = FakeCloseoutRepository()

    with pytest.raises(RuntimeError, match="requires strict"):
        await record_reservation(
            state_file=state_file,
            repository=repository,
            payload={
                "uid": "uid_disposable",
                "plan_id": "plan_neutral",
                "session_id": "session_neutral",
                "persona_id": "neutral",
            },
        )


@pytest.mark.asyncio
async def test_closeout_persists_only_sanitized_two_session_evidence(tmp_path: Path) -> None:
    state_file = prepared_state(tmp_path / "state.json")
    repository = FakeCloseoutRepository()
    await record_both(state_file, repository)

    async def load_evidence(database_url: str, session_id: str) -> dict[str, Any]:
        assert database_url == "postgresql+asyncpg://fixture"
        return {"session_id": session_id}

    def assert_canonical(
        evidence: Mapping[str, Any],
        **options: object,
    ) -> dict[str, Any]:
        assert options == {
            "max_unplanned_overlap_ms": 250,
            "require_spoken_verdict": True,
        }
        return {
            "canonical_transcript_verified": True,
            "canonical_transcript_input_tokens": 123,
            "unplanned_overlap_ms": 0,
            "spoken_verdict": "approved",
            "session_marker": evidence["session_id"],
        }

    def assert_report(evidence: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "report_id": f"report_{evidence['session_id']}",
            "report_verdict": "approved",
            "report_canonical_transcript_verified": True,
        }

    def assert_diversity(
        first: Mapping[str, Any],
        second: Mapping[str, Any],
        **ids: str,
    ) -> dict[str, Any]:
        assert first["session_id"] == "session_strict"
        assert second["session_id"] == "session_neutral"
        assert ids == {
            "first_plan_id": "plan_strict",
            "second_plan_id": "plan_neutral",
        }
        return {
            "m35_persona_diversity_verified": True,
            "m35_plan_near_duplicate_fraction": 0.2,
            "m35_spoken_near_duplicate_fraction": 0.0,
            "m35_prior_question_exclusion_count": 3,
            "m35_probe_emphasis_verified": True,
        }

    def assert_fidelity(evidence: Mapping[str, Any]) -> dict[str, Any]:
        assert evidence["session_id"] in {"session_strict", "session_neutral"}
        return {
            "fixture_transcript_fidelity_verified": True,
            "fixture_transcript_anchor_count": 2,
        }

    completed = await record_closeout(
        state_file=state_file,
        repository=repository,
        database_url="postgresql+asyncpg://fixture",
        payload={
            "uid": "uid_disposable",
            "history_session_ids": ["session_neutral", "session_strict"],
        },
        evidence_loader=load_evidence,
        canonical_assertion=assert_canonical,
        report_assertion=assert_report,
        diversity_assertion=assert_diversity,
        fidelity_assertion=assert_fidelity,
    )

    assert completed["phase"] == "completed"
    assert len(completed["evidence"]["sessions"]) == 2
    assert completed["evidence"]["diversity"]["m35_plan_near_duplicate_fraction"] == 0.2
    serialized = state_file.path.read_text(encoding="utf-8")
    assert "input_tokens" not in serialized
    assert "session_strict" in serialized
    assert "session_neutral" in serialized


def test_spot_checks_scripted_applicant_audio_anchors() -> None:
    result = assert_arjun_fixture_transcript_fidelity(
        {
            "canonical_transcript": {
                "turns": [
                    {
                        "role": "user",
                        "transcript": (
                            "I am going to Middlebrook State University for a master's "
                            "in computer science."
                        ),
                    },
                    {
                        "role": "user",
                        "transcript": (
                            "My education loan is 40 lakh rupees and my father is the co-signer."
                        ),
                    },
                ]
            }
        }
    )

    assert result == {
        "fixture_transcript_fidelity_verified": True,
        "fixture_transcript_anchor_count": 2,
    }


def test_rejects_canonical_transcript_that_loses_audio_content() -> None:
    with pytest.raises(AssertionError, match="scripted applicant audio anchors"):
        assert_arjun_fixture_transcript_fidelity(
            {
                "canonical_transcript": {
                    "turns": [
                        {"role": "user", "transcript": "Unrelated transcript content."},
                    ]
                }
            }
        )


def test_cleanup_scope_refuses_an_unrecorded_extra_plan() -> None:
    with pytest.raises(RuntimeError, match="unexpected or missing plans"):
        _assert_exact_cleanup_scope(
            actual_plan_reservations={
                "plan_strict": "session_strict",
                "plan_neutral": "session_neutral",
                "plan_extra": "session_extra",
            },
            actual_session_plans={
                "session_strict": "plan_strict",
                "session_neutral": "plan_neutral",
                "session_extra": "plan_extra",
            },
            expected_plan_reservations={
                "plan_strict": "session_strict",
                "plan_neutral": "session_neutral",
            },
            recorded_session_id="session_neutral",
        )


def test_cleanup_scope_accepts_only_recorded_started_sessions() -> None:
    _assert_exact_cleanup_scope(
        actual_plan_reservations={
            "plan_strict": "session_strict",
            "plan_neutral": "session_neutral",
        },
        actual_session_plans={"session_strict": "plan_strict"},
        expected_plan_reservations={
            "plan_strict": "session_strict",
            "plan_neutral": "session_neutral",
        },
        recorded_session_id="session_neutral",
    )


@pytest.mark.asyncio
async def test_closeout_requires_both_history_links(tmp_path: Path) -> None:
    state_file = prepared_state(tmp_path / "state.json")
    repository = FakeCloseoutRepository()
    await record_both(state_file, repository)

    with pytest.raises(ValueError, match="exactly two"):
        await record_closeout(
            state_file=state_file,
            repository=repository,
            database_url="postgresql+asyncpg://fixture",
            payload={
                "uid": "uid_disposable",
                "history_session_ids": ["session_strict"],
            },
        )
