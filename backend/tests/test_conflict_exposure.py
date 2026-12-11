from __future__ import annotations

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from test_case_intake_service import LoanExtractor, RecordingDispatcher

from backend.app.case_intake.api import create_case_intake_api_router
from backend.app.case_intake.service import (
    CaseActor,
    CaseConflictExposureError,
    CaseFieldUpdate,
    CaseIntakeService,
    InMemoryCaseIntakeRepository,
)
from backend.app.case_intake.storage import LocalDocumentStorage


def _service(
    repository: InMemoryCaseIntakeRepository,
    tmp_path,
) -> CaseIntakeService:
    return CaseIntakeService(
        repository=repository,
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )


async def _create_conflict(
    service: CaseIntakeService,
    actor: CaseActor,
):
    return await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="finances.education_loan",
                value="38 lakh",
                currency="INR",
                entity_key="bank-of-ashwapur",
                source_context="review",
            ),
            CaseFieldUpdate(
                field_key="finances.education_loan",
                value="40 lakh",
                currency="INR",
                entity_key="bank-of-ashwapur",
                source_context="gap_fill",
            ),
        ],
        base_version=0,
    )


async def test_conflict_exposure_is_owner_scoped_idempotent_and_evidence_exact(
    tmp_path,
) -> None:
    repository = InMemoryCaseIntakeRepository()
    service = _service(repository, tmp_path)
    actor = CaseActor(org_id="org-exposure", user_id="user-exposure")
    conflicted = await _create_conflict(service, actor)
    [conflict] = conflicted.current_version.conflicts
    claim_ids = tuple(sorted(claim.id for claim in conflict.claims))

    first = await service.record_conflict_exposure(
        actor,
        field_key=conflict.field_key,
        entity_key=conflict.entity_key,
        claim_ids=claim_ids,
    )
    repeated = await service.record_conflict_exposure(
        actor,
        field_key=conflict.field_key,
        entity_key=conflict.entity_key,
        claim_ids=tuple(reversed(claim_ids)),
    )

    assert repeated == first
    assert len(repository.conflict_exposures) == 1
    assert first.org_id == actor.org_id
    assert first.user_id == actor.user_id
    assert first.case_file_id == conflicted.case_file_id
    assert first.case_file_version == conflicted.version
    assert first.claim_ids == claim_ids

    other_actor = CaseActor(org_id=actor.org_id, user_id="user-other")
    with pytest.raises(CaseConflictExposureError):
        await service.record_conflict_exposure(
            other_actor,
            field_key=conflict.field_key,
            entity_key=conflict.entity_key,
            claim_ids=claim_ids,
        )

    changed = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key=conflict.field_key,
                value="42 lakh",
                currency="INR",
                entity_key=conflict.entity_key,
                source_context="gap_fill",
            )
        ],
        base_version=conflicted.version,
    )
    assert changed.version == conflicted.version + 1
    with pytest.raises(CaseConflictExposureError, match="evidence changed"):
        await service.record_conflict_exposure(
            actor,
            field_key=conflict.field_key,
            entity_key=conflict.entity_key,
            claim_ids=claim_ids,
        )


async def test_conflict_exposure_api_records_only_an_exact_rendered_conflict(
    tmp_path,
) -> None:
    repository = InMemoryCaseIntakeRepository()
    service = _service(repository, tmp_path)
    actor = CaseActor(org_id="org-exposure-api", user_id="user-exposure-api")
    await _create_conflict(service, actor)
    app = FastAPI()
    app.state.case_intake_service = service
    app.state.case_intake_actor = actor
    app.include_router(create_case_intake_api_router())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        review = await client.get("/api/case-files/current/review")
        assert review.status_code == 200
        assert repository.conflict_exposures == {}
        [conflict] = review.json()["conflicts"]

        recorded = await client.post(
            "/api/case-files/current/conflict-exposures",
            json={
                "field_key": conflict["field_key"],
                "entity_key": conflict["entity_key"],
                "claim_ids": list(reversed(conflict["claim_ids"])),
            },
        )
        repeated = await client.post(
            "/api/case-files/current/conflict-exposures",
            json={
                "field_key": conflict["field_key"],
                "entity_key": conflict["entity_key"],
                "claim_ids": conflict["claim_ids"],
            },
        )
        stale = await client.post(
            "/api/case-files/current/conflict-exposures",
            json={
                "field_key": conflict["field_key"],
                "entity_key": conflict["entity_key"],
                "claim_ids": [*conflict["claim_ids"], "stale-claim"],
            },
        )

    assert recorded.status_code == 200, recorded.text
    assert repeated.status_code == 200, repeated.text
    assert repeated.json() == recorded.json()
    exposure = recorded.json()["exposure"]
    assert exposure["conflict_fingerprint"] == conflict["conflict_fingerprint"]
    assert exposure["claim_ids"] == sorted(conflict["claim_ids"])
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "conflict_exposure_conflict"


async def test_resolved_or_semantically_clean_values_cannot_be_recorded_as_exposure(
    tmp_path,
) -> None:
    repository = InMemoryCaseIntakeRepository()
    service = _service(repository, tmp_path)
    actor = CaseActor(org_id="org-clean-exposure", user_id="user-clean-exposure")
    clean = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="finances.education_loan",
                value="₹38 lakh",
                currency="INR",
                source_context="review",
            ),
            CaseFieldUpdate(
                field_key="finances.education_loan",
                value="3800000",
                currency="INR",
                source_context="gap_fill",
            ),
        ],
        base_version=0,
    )

    assert clean.current_version.conflicts == ()
    with pytest.raises(CaseConflictExposureError):
        await service.record_conflict_exposure(
            actor,
            field_key="finances.education_loan",
            entity_key=None,
            claim_ids=tuple(claim.id for claim in clean.current_version.claims),
        )
