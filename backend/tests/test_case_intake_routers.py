from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from test_case_intake_service import LoanExtractor, RecordingDispatcher, _pdf

from backend.app.case_intake.api import create_case_intake_api_router
from backend.app.case_intake.extraction import DocumentType
from backend.app.case_intake.service import (
    CaseActor,
    CaseIntakeService,
    InMemoryCaseIntakeRepository,
)
from backend.app.case_intake.storage import LocalDocumentStorage
from backend.app.case_intake.task_auth import TaskIdentity
from backend.app.case_intake.validation import DocumentUploadValidator
from backend.app.case_intake.worker import create_case_intake_worker_router


async def test_case_intake_api_and_worker_expose_the_end_to_end_claim_contract(tmp_path) -> None:
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    app = FastAPI()
    app.state.case_intake_service = service
    app.state.case_intake_actor = CaseActor(org_id="org-demo", user_id="user-arjun")
    app.include_router(create_case_intake_api_router())

    async def worker_service_dependency(request: Request) -> CaseIntakeService:
        assert request.app is app
        return service

    async def task_identity_dependency(request: Request) -> TaskIdentity:
        assert request.app is app
        return TaskIdentity(
            email="tasks@project.iam.gserviceaccount.com",
            subject="task-caller",
            audience="https://worker.example",
            queue_name="case-extraction",
            task_name="case-extraction-test",
        )

    app.include_router(
        create_case_intake_worker_router(
            service_dependency=worker_service_dependency,
            task_identity_dependency=task_identity_dependency,
        )
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        upload = await client.post(
            "/api/case-documents",
            content=_pdf(),
            headers={
                "Content-Type": "application/pdf",
                "X-Filename": "loan-letter.pdf",
                "X-Declared-Document-Type": "loan_sanction",
            },
        )
        assert upload.status_code == 202, upload.text
        uploaded = upload.json()
        assert uploaded["document"]["status"] == "queued"

        task = await client.post(
            "/internal/tasks/case-document-extraction",
            json={"extraction_run_id": uploaded["extraction_run_id"]},
        )
        assert task.status_code == 200
        assert task.json()["status"] == "succeeded"

        update = await client.patch(
            "/api/case-files/current",
            json={
                "base_version": 1,
                "intake_step": 4,
                "updates": [
                    {
                        "field_key": "finances.education_loan",
                        "value": "4000000",
                        "currency": "INR",
                        "entity_key": "bank-of-ashwapur",
                        "source_context": "gap_fill",
                    }
                ],
            },
        )
        assert update.status_code == 200
        assert update.json()["version"] == 2
        assert update.json()["intake_step"] == 4

        step_only = await client.patch(
            "/api/case-files/current",
            json={"base_version": 2, "intake_step": 5, "updates": []},
        )
        assert step_only.status_code == 200
        assert step_only.json()["version"] == 2
        assert step_only.json()["intake_step"] == 5

        stale_finalize = await client.post(
            "/api/case-files/current/finalize",
            json={"base_version": 1},
        )
        assert stale_finalize.status_code == 409
        assert stale_finalize.json()["detail"] == {
            "code": "case_version_conflict",
            "expected_version": 1,
            "actual_version": 2,
            "retryable": False,
        }

        finalized = await client.post(
            "/api/case-files/current/finalize",
            json={"base_version": 2},
        )
        assert finalized.status_code == 200
        assert finalized.json()["status"] == "ready"

        finalized_again = await client.post(
            "/api/case-files/current/finalize",
            json={"base_version": 2},
        )
        assert finalized_again.status_code == 200
        assert finalized_again.json() == finalized.json()

        empty_patch = await client.patch(
            "/api/case-files/current",
            json={"base_version": 2},
        )
        assert empty_patch.status_code == 422

        review = await client.get("/api/case-files/current/review")
        assert review.status_code == 200
        body = review.json()
        assert body["case_file"]["version"] == 2
        assert body["conflicts"][0]["status"] == "unresolved"
        assert {claim["value"] for claim in body["conflicts"][0]["claims"]} == {
            "3800000",
            "4000000",
        }

        cleared = await client.patch(
            "/api/case-files/current",
            json={
                "base_version": 2,
                "updates": [
                    {
                        "field_key": "finances.education_loan",
                        "operation": "clear",
                        "source_context": "review",
                    }
                ],
            },
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["version"] == 3
        assert "finances.education_loan" not in cleared.json()["data"]

        cleared_review = await client.get("/api/case-files/current/review")
        assert cleared_review.json()["conflicts"] == []
        assert cleared_review.json()["claims"][-1]["operation"] == "clear"
        assert cleared_review.json()["claims"][-1]["value"] is None

        rerun = await client.post(
            f"/api/case-documents/{uploaded['document']['id']}/re-extractions",
            json={"base_extraction_run_id": uploaded["extraction_run_id"]},
        )
        assert rerun.status_code == 202
        assert rerun.json()["extraction_run_id"] != uploaded["extraction_run_id"]
        assert rerun.json()["status"] == "queued"
        await service.process_extraction(rerun.json()["extraction_run_id"])

        corrected = await client.patch(
            f"/api/case-documents/{uploaded['document']['id']}/document-type",
            json={
                "document_type": "loan_sanction",
                "base_extraction_run_id": rerun.json()["extraction_run_id"],
            },
        )
        assert corrected.status_code == 202
        assert corrected.json()["document_type"] == DocumentType.LOAN_SANCTION_LETTER


async def test_review_groups_conflict_options_with_full_source_receipts(tmp_path) -> None:
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    app = FastAPI()
    app.state.case_intake_service = service
    app.state.case_intake_actor = CaseActor(
        org_id="org-demo",
        user_id="user-conflict-options",
    )
    app.include_router(create_case_intake_api_router())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        upload = await client.post(
            "/api/case-documents",
            content=_pdf(),
            headers={
                "Content-Type": "application/pdf",
                "X-Filename": "loan-letter.pdf",
                "X-Declared-Document-Type": "loan_sanction",
            },
        )
        await service.process_extraction(upload.json()["extraction_run_id"])
        update = await client.patch(
            "/api/case-files/current",
            json={
                "base_version": 1,
                "updates": [
                    {
                        "field_key": "finances.education_loan",
                        "value": "38 lakh",
                        "currency": "INR",
                        "entity_key": "bank-of-ashwapur",
                        "source_context": "review",
                    },
                    {
                        "field_key": "finances.education_loan",
                        "value": "4000000",
                        "currency": "INR",
                        "entity_key": "bank-of-ashwapur",
                        "source_context": "gap_fill",
                    },
                ],
            },
        )
        assert update.status_code == 200, update.text
        review = await client.get("/api/case-files/current/review")

    assert review.status_code == 200
    [conflict] = review.json()["conflicts"]
    assert conflict["status"] == "unresolved"
    assert len(conflict["options"]) == 2
    assert {option["value"] for option in conflict["options"]} == {"38 lakh", "4000000"}
    extracted_option = next(
        option
        for option in conflict["options"]
        if any(claim["source"]["kind"] == "extracted" for claim in option["claims"])
    )
    assert len(extracted_option["claims"]) == 2
    extracted_receipt = next(
        claim for claim in extracted_option["claims"] if claim["source"]["kind"] == "extracted"
    )
    assert extracted_option["selected_claim_id"] in {
        claim["id"] for claim in extracted_option["claims"]
    }
    assert extracted_receipt["page"] == 1
    assert extracted_receipt["verbatim"] == "Education loan sanctioned: INR 38,00,000"
    assert extracted_receipt["source"]["document_id"] == upload.json()["document"]["id"]
    manual_option = next(option for option in conflict["options"] if option["value"] == "4000000")
    assert manual_option["claims"][0]["source"]["context"] == "gap_fill"


async def test_conflict_resolution_action_returns_refreshed_review_and_rejects_stale_requests(
    tmp_path,
) -> None:
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    app = FastAPI()
    app.state.case_intake_service = service
    app.state.case_intake_actor = CaseActor(
        org_id="org-demo",
        user_id="user-conflict-action",
    )
    app.include_router(create_case_intake_api_router())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        upload = await client.post(
            "/api/case-documents",
            content=_pdf(),
            headers={"Content-Type": "application/pdf", "X-Filename": "loan-letter.pdf"},
        )
        await service.process_extraction(upload.json()["extraction_run_id"])
        update = await client.patch(
            "/api/case-files/current",
            json={
                "base_version": 1,
                "updates": [
                    {
                        "field_key": "finances.education_loan",
                        "value": "4000000",
                        "currency": "INR",
                        "entity_key": "bank-of-ashwapur",
                        "source_context": "gap_fill",
                    }
                ],
            },
        )
        assert update.status_code == 200, update.text
        before = (await client.get("/api/case-files/current/review")).json()
        [conflict] = before["conflicts"]
        selected_option = next(
            option
            for option in conflict["options"]
            if option["claims"][0]["source"]["kind"] == "extracted"
        )
        request_body = {
            "base_version": before["case_file"]["version"],
            "field_key": conflict["field_key"],
            "entity_key": conflict["entity_key"],
            "selected_claim_id": selected_option["selected_claim_id"],
        }
        resolution = await client.post(
            "/api/case-files/current/conflict-resolutions",
            json=request_body,
        )
        stale = await client.post(
            "/api/case-files/current/conflict-resolutions",
            json=request_body,
        )
        no_longer_actionable = await client.post(
            "/api/case-files/current/conflict-resolutions",
            json={**request_body, "base_version": request_body["base_version"] + 1},
        )

    assert resolution.status_code == 200, resolution.text
    resolved = resolution.json()
    assert resolved["case_file"]["version"] == request_body["base_version"] + 1
    assert resolved["case_file"]["data"][conflict["field_key"]]["value"] == "3800000"
    assert resolved["conflicts"] == []
    resolver = resolved["claims"][-1]
    assert resolver["source"]["document_id"] == upload.json()["document"]["id"]
    assert resolver["page"] == 1
    assert set(resolver["resolves_claim_ids"]) == {claim["id"] for claim in conflict["claims"]}
    assert stale.status_code == 409
    assert stale.json()["detail"] == {
        "code": "case_version_conflict",
        "expected_version": request_body["base_version"],
        "actual_version": request_body["base_version"] + 1,
        "retryable": False,
    }
    assert no_longer_actionable.status_code == 409
    assert no_longer_actionable.json()["detail"]["code"] == "conflict_resolution_conflict"


async def test_worker_returns_retryable_conflict_for_a_fresh_running_lease(tmp_path) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    class BlockingExtractor(LoanExtractor):
        async def extract(self, document, *, document_type=None):
            started.set()
            await release.wait()
            return await super().extract(document, document_type=document_type)

    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=BlockingExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-worker-lease")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    app = FastAPI()

    async def worker_service_dependency(request: Request) -> CaseIntakeService:
        return service

    async def task_identity_dependency(request: Request) -> TaskIdentity:
        return TaskIdentity(
            email="tasks@project.iam.gserviceaccount.com",
            subject="task-caller",
            audience="https://worker.example",
            queue_name="case-extraction",
            task_name="case-extraction-test",
        )

    app.include_router(
        create_case_intake_worker_router(
            service_dependency=worker_service_dependency,
            task_identity_dependency=task_identity_dependency,
        )
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = asyncio.create_task(
            client.post(
                "/internal/tasks/case-document-extraction",
                json={"extraction_run_id": uploaded.extraction_run.id},
            )
        )
        await started.wait()
        duplicate = await client.post(
            "/internal/tasks/case-document-extraction",
            json={"extraction_run_id": uploaded.extraction_run.id},
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["detail"] == {
            "code": "extraction_run_in_progress",
            "extraction_run_id": uploaded.extraction_run.id,
            "retryable": True,
        }
        release.set()
        assert (await first).status_code == 200


async def test_upload_route_rejects_an_oversized_body_before_storage(tmp_path) -> None:
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
        validator=DocumentUploadValidator(max_bytes=8),
    )
    app = FastAPI()
    app.state.case_intake_service = service
    app.state.case_intake_actor = CaseActor(org_id="org-demo", user_id="user-arjun")
    app.include_router(create_case_intake_api_router())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/case-documents",
            content=b"%PDF-1.7 too large %%EOF",
            headers={"Content-Type": "application/pdf", "X-Filename": "large.pdf"},
        )

    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "document_too_large"
    assert not list(tmp_path.rglob("*.pdf"))


async def test_document_failure_exposes_only_stable_safe_retry_metadata(tmp_path) -> None:
    class SensitiveFailureExtractor:
        async def extract(self, document, *, document_type=None):
            del document, document_type
            raise RuntimeError("provider endpoint failed with api-key=do-not-expose")

    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=SensitiveFailureExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    app = FastAPI()
    app.state.case_intake_service = service
    app.state.case_intake_actor = CaseActor(org_id="org-demo", user_id="user-arjun")
    app.include_router(create_case_intake_api_router())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        upload = await client.post(
            "/api/case-documents",
            content=_pdf(),
            headers={"Content-Type": "application/pdf", "X-Filename": "unreadable.pdf"},
        )
        payload = upload.json()
        with pytest.raises(RuntimeError, match="do-not-expose"):
            await service.process_extraction(payload["extraction_run_id"])

        document = await client.get(f"/api/case-documents/{payload['document']['id']}")

    assert document.status_code == 200
    latest = document.json()["document"]["latest_extraction"]
    assert latest == {
        "id": payload["extraction_run_id"],
        "status": "failed",
        "error": {
            "code": "document_extraction_failed",
            "message": "We could not read this document. Try again or upload a clearer copy.",
            "retryable": True,
        },
    }
    serialized = document.text.lower()
    assert "runtimeerror" not in serialized
    assert "provider" not in serialized
    assert "api-key" not in serialized
    assert "do-not-expose" not in serialized


async def test_review_claim_serialization_preserves_resolved_source_links(tmp_path) -> None:
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    app = FastAPI()
    app.state.case_intake_service = service
    app.state.case_intake_actor = CaseActor(org_id="org-demo", user_id="user-arjun")
    app.include_router(create_case_intake_api_router())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        upload = await client.post(
            "/api/case-documents",
            content=_pdf(),
            headers={
                "Content-Type": "application/pdf",
                "X-Filename": "loan-letter.pdf",
                "X-Declared-Document-Type": "loan_sanction",
            },
        )
        await service.process_extraction(upload.json()["extraction_run_id"])
        extracted_review = (await client.get("/api/case-files/current/review")).json()
        extracted_claim = next(
            claim
            for claim in extracted_review["claims"]
            if claim["field_key"] == "finances.education_loan"
        )

        update = await client.patch(
            "/api/case-files/current",
            json={
                "base_version": extracted_review["case_file"]["version"],
                "updates": [
                    {
                        "field_key": "finances.education_loan",
                        "value": "3800000",
                        "currency": "INR",
                        "source_context": "review",
                        "source_document_id": upload.json()["document"]["id"],
                        "resolves_claim_ids": [extracted_claim["id"]],
                    }
                ],
            },
        )
        assert update.status_code == 200, update.text
        reviewed = (await client.get("/api/case-files/current/review")).json()

    user_claim = next(
        claim
        for claim in reviewed["claims"]
        if claim["provenance"] == "user_entered" and claim["field_key"] == "finances.education_loan"
    )
    assert user_claim["resolves_claim_ids"] == [extracted_claim["id"]]
    assert user_claim["source"]["document_id"] == upload.json()["document"]["id"]


async def test_case_document_lookup_is_tenant_scoped_and_requires_an_actor(tmp_path) -> None:
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    app = FastAPI()
    app.state.case_intake_service = service
    app.state.case_intake_actor = CaseActor(org_id="org-one", user_id="user-one")
    app.include_router(create_case_intake_api_router())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        upload = await client.post(
            "/api/case-documents",
            content=_pdf(),
            headers={"Content-Type": "application/pdf", "X-Filename": "loan.pdf"},
        )
        document_id = upload.json()["document"]["id"]

        app.state.case_intake_actor = CaseActor(org_id="org-two", user_id="user-two")
        cross_tenant = await client.get(f"/api/case-documents/{document_id}")
        del app.state.case_intake_actor
        anonymous = await client.get(f"/api/case-documents/{document_id}")
        anonymous_finalize = await client.post(
            "/api/case-files/current/finalize",
            json={"base_version": 0},
        )

    assert cross_tenant.status_code == 404
    assert anonymous.status_code == 401
    assert anonymous_finalize.status_code == 401


async def test_remove_document_is_tenant_scoped_and_hides_the_archive(tmp_path) -> None:
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    owner = CaseActor(org_id="org-one", user_id="user-one")
    app = FastAPI()
    app.state.case_intake_service = service
    app.state.case_intake_actor = owner
    app.include_router(create_case_intake_api_router())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        upload = await client.post(
            "/api/case-documents",
            content=_pdf(),
            headers={"Content-Type": "application/pdf", "X-Filename": "loan.pdf"},
        )
        payload = upload.json()
        await service.process_extraction(payload["extraction_run_id"])

        app.state.case_intake_actor = CaseActor(org_id="org-two", user_id="user-two")
        cross_tenant = await client.request(
            "DELETE",
            f"/api/case-documents/{payload['document']['id']}",
            json={"base_extraction_run_id": payload["extraction_run_id"]},
        )

        app.state.case_intake_actor = owner
        deleted = await client.request(
            "DELETE",
            f"/api/case-documents/{payload['document']['id']}",
            json={"base_extraction_run_id": payload["extraction_run_id"]},
        )
        missing = await client.get(f"/api/case-documents/{payload['document']['id']}")
        review = await client.get("/api/case-files/current/review")

    assert cross_tenant.status_code == 404
    assert deleted.status_code == 204
    assert deleted.content == b""
    assert missing.status_code == 404
    review_payload = review.json()
    assert review_payload["documents"] == []
    assert review_payload["claims"] == []
    assert review_payload["case_file"]["data"] == {}
    assert review_payload["case_file"]["version"] == 2


async def test_document_lifecycle_routes_report_processing_and_stale_run_conflicts(
    tmp_path,
) -> None:
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    app = FastAPI()
    app.state.case_intake_service = service
    app.state.case_intake_actor = CaseActor(org_id="org-one", user_id="user-one")
    app.include_router(create_case_intake_api_router())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        upload = await client.post(
            "/api/case-documents",
            content=_pdf(),
            headers={"Content-Type": "application/pdf", "X-Filename": "loan.pdf"},
        )
        payload = upload.json()
        document_url = f"/api/case-documents/{payload['document']['id']}"
        base = {"base_extraction_run_id": payload["extraction_run_id"]}

        processing = await client.post(f"{document_url}/re-extractions", json=base)
        await service.process_extraction(payload["extraction_run_id"])
        rerun = await client.post(f"{document_url}/re-extractions", json=base)
        stale_delete = await client.request("DELETE", document_url, json=base)

    assert processing.status_code == 409
    assert processing.json()["detail"] == {
        "code": "document_processing",
        "actual_extraction_run_id": payload["extraction_run_id"],
        "retryable": True,
    }
    assert rerun.status_code == 202
    assert stale_delete.status_code == 409
    assert stale_delete.json()["detail"] == {
        "code": "extraction_run_conflict",
        "actual_extraction_run_id": rerun.json()["extraction_run_id"],
        "retryable": False,
    }


async def test_detaching_document_is_hidden_and_blocks_concurrent_api_actions(tmp_path) -> None:
    detach_started = asyncio.Event()
    release_detach = asyncio.Event()

    class BlockingRepository(InMemoryCaseIntakeRepository):
        async def complete_document_detachment(self, detachment, *, case_file) -> None:
            detach_started.set()
            await release_detach.wait()
            await super().complete_document_detachment(detachment, case_file=case_file)

    service = CaseIntakeService(
        repository=BlockingRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    app = FastAPI()
    app.state.case_intake_service = service
    app.state.case_intake_actor = CaseActor(org_id="org-one", user_id="user-detaching")
    app.include_router(create_case_intake_api_router())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        upload = await client.post(
            "/api/case-documents",
            content=_pdf(),
            headers={"Content-Type": "application/pdf", "X-Filename": "loan.pdf"},
        )
        payload = upload.json()
        await service.process_extraction(payload["extraction_run_id"])
        summarized = await client.patch(
            "/api/case-files/current",
            json={"base_version": 1, "intake_step": 5, "updates": []},
        )
        document_url = f"/api/case-documents/{payload['document']['id']}"
        base = {"base_extraction_run_id": payload["extraction_run_id"]}
        detaching = asyncio.create_task(client.request("DELETE", document_url, json=base))
        await detach_started.wait()
        try:
            get_document = await client.get(document_url)
            preview = await client.get(f"{document_url}/preview-url")
            review = await client.get("/api/case-files/current/review")
            duplicate_upload = await client.post(
                "/api/case-documents",
                content=_pdf(),
                headers={"Content-Type": "application/pdf", "X-Filename": "loan-again.pdf"},
            )
            reextract = await client.post(f"{document_url}/re-extractions", json=base)
            finalize = await client.post(
                "/api/case-files/current/finalize",
                json={"base_version": summarized.json()["version"]},
            )
        finally:
            release_detach.set()
            removed = await detaching

    assert removed.status_code == 204
    assert get_document.status_code == 404
    assert preview.status_code == 404
    assert review.json()["documents"] == []
    assert review.json()["claims"] == []
    assert review.json()["case_file"]["data"] == {}
    assert duplicate_upload.status_code == 409
    assert duplicate_upload.json()["detail"]["code"] == "document_processing"
    assert reextract.status_code == 409
    assert reextract.json()["detail"]["code"] == "document_processing"
    assert finalize.status_code == 409
    assert finalize.json()["detail"]["code"] == "case_documents_processing"
