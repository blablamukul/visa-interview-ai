from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from backend.app.case_intake import runtime as runtime_module
from backend.app.case_intake.extraction import (
    DocumentPayload,
    DocumentType,
    ModelResult,
    NullInvocationRecorder,
)
from backend.app.case_intake.runtime import (
    CaseIntakeRuntimeConfig,
    CaseIntakeRuntimeMode,
    create_case_document_storage,
    create_case_intake_runtime,
    create_sql_invocation_recorder,
    create_structured_model_client,
    install_case_intake_runtime,
)
from backend.app.case_intake.service import (
    CaseActor,
    InMemoryCaseIntakeRepository,
)
from backend.app.case_intake.storage import GcsDocumentStorage, LocalDocumentStorage
from backend.app.database import get_db


class LoanModelClient:
    async def generate(
        self,
        *,
        model: str,
        prompt: str,
        document: DocumentPayload,
        response_schema: type[Any],
    ) -> ModelResult:
        del model, prompt, document, response_schema
        return ModelResult(
            output={
                "document_type": "loan_sanction_letter",
                "schema_version": "loan_sanction_letter.v1",
                "claims": [
                    {
                        "field_key": "finances.education_loan",
                        "value": "3800000",
                        "currency": "INR",
                        "entity_key": "bank-of-ashwapur",
                        "confidence": 0.98,
                        "page": 1,
                        "verbatim": "Education loan sanctioned: INR 38,00,000",
                    }
                ],
                "warnings": [],
            }
        )


class FakeCloudTasksClient:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def queue_path(self, project: str, location: str, queue: str) -> str:
        return f"projects/{project}/locations/{location}/queues/{queue}"

    async def create_task(self, request: dict[str, Any]) -> object:
        self.requests.append(request)
        return object()


def _pdf() -> bytes:
    return b"%PDF-1.7\n1 0 obj << /Type /Page >> endobj\n%%EOF\n"


def _local_config(tmp_path: Path) -> CaseIntakeRuntimeConfig:
    return CaseIntakeRuntimeConfig(
        mode=CaseIntakeRuntimeMode.LOCAL,
        google_api_key="",
        local_document_dir=tmp_path,
    )


def _deployed_config() -> CaseIntakeRuntimeConfig:
    return CaseIntakeRuntimeConfig(
        mode=CaseIntakeRuntimeMode.DEPLOYED,
        google_api_key="test-key",
        gcp_project_id="visa-project",
        user_docs_bucket="visa-user-docs",
        cloud_tasks_location="asia-south1",
        cloud_tasks_queue="visavoice-worker",
        cloud_tasks_service_account_email="tasks@visa-project.iam.gserviceaccount.com",
        worker_base_url="https://worker.example.run.app",
        worker_oidc_audience="https://worker.example.run.app",
        trust_cloud_run_iam=True,
    )


async def test_local_runtime_processes_extraction_inline_through_same_service(tmp_path) -> None:
    repository = InMemoryCaseIntakeRepository()
    runtime = create_case_intake_runtime(
        _local_config(tmp_path),
        dispatch_enabled=True,
        task_verification_enabled=False,
        storage=LocalDocumentStorage(tmp_path),
        model_client=LoanModelClient(),
        repository_factory=lambda session: repository,
        invocation_recorder_factory=lambda session: NullInvocationRecorder(),
    )
    service = runtime.create_service(object())  # type: ignore[arg-type]
    actor = CaseActor(org_id="org-demo", user_id="user-arjun")

    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
        declared_document_type=DocumentType.LOAN_SANCTION_LETTER,
    )

    assert uploaded.document.status == "done"
    assert uploaded.extraction_run.status == "succeeded"
    review = await service.review(actor)
    assert review.case_file.version == 1
    assert review.case_file.claims[0].value == "3800000"


async def test_deployed_runtime_dispatches_authenticated_cloud_task(tmp_path) -> None:
    tasks = FakeCloudTasksClient()
    repository = InMemoryCaseIntakeRepository()
    runtime = create_case_intake_runtime(
        _deployed_config(),
        dispatch_enabled=True,
        task_verification_enabled=False,
        storage=LocalDocumentStorage(tmp_path),
        model_client=LoanModelClient(),
        cloud_tasks_client=tasks,
        repository_factory=lambda session: repository,
        invocation_recorder_factory=lambda session: NullInvocationRecorder(),
    )
    service = runtime.create_service(object())  # type: ignore[arg-type]

    uploaded = await service.upload_document(
        actor=CaseActor(org_id="org-demo", user_id="user-arjun"),
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
        declared_document_type=DocumentType.LOAN_SANCTION_LETTER,
    )

    assert uploaded.document.status == "queued"
    assert len(tasks.requests) == 1
    oidc = tasks.requests[0]["task"]["http_request"]["oidc_token"]
    assert oidc["service_account_email"] == ("tasks@visa-project.iam.gserviceaccount.com")


@dataclass
class SettingsStub:
    app_env: str = "production"
    google_api_key: str = "api-key"
    gcp_project_id: str = "visa-project"
    case_task_trust_cloud_run_iam: bool = False


def test_runtime_config_reads_missing_shared_settings_from_deploy_environment() -> None:
    config = CaseIntakeRuntimeConfig.from_settings(
        SettingsStub(),
        environ={
            "USER_DOCS_BUCKET": "visa-user-docs",
            "CLOUD_TASKS_LOCATION": "asia-south1",
            "CLOUD_TASKS_QUEUE": "visavoice-worker",
            "CLOUD_TASKS_SERVICE_ACCOUNT_EMAIL": ("tasks@visa-project.iam.gserviceaccount.com"),
            "WORKER_BASE_URL": "https://worker.example.run.app",
            "WORKER_OIDC_AUDIENCE": "https://worker.example.run.app",
        },
    )

    assert config.mode is CaseIntakeRuntimeMode.DEPLOYED
    assert config.user_docs_bucket == "visa-user-docs"
    assert config.worker_oidc_audience == "https://worker.example.run.app"
    assert config.trust_cloud_run_iam


def test_explicit_local_storage_override_keeps_production_smoke_off_adc(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = CaseIntakeRuntimeConfig.from_settings(
        SettingsStub(),
        environ={
            "CASE_INTAKE_MODE": "local",
            "LOCAL_USER_DOCS_DIR": str(tmp_path),
        },
    )
    monkeypatch.setattr(
        runtime_module.google.auth,
        "default",
        lambda **kwargs: pytest.fail(f"smoke-local storage requested ADC: {kwargs}"),
    )

    storage = create_case_document_storage(config)

    assert config.mode is CaseIntakeRuntimeMode.LOCAL
    assert isinstance(storage, LocalDocumentStorage)
    assert storage._root == tmp_path.resolve()


class FakeBucket:
    def __init__(self, name: str) -> None:
        self.name = name


class FakeGcsClient:
    def __init__(self) -> None:
        self.requested_bucket: str | None = None
        self._credentials = object()

    def bucket(self, name: str) -> FakeBucket:
        self.requested_bucket = name
        return FakeBucket(name)


def test_deployed_storage_factory_wires_private_user_docs_bucket() -> None:
    client = FakeGcsClient()

    storage = create_case_document_storage(_deployed_config(), gcs_client=client)

    assert isinstance(storage, GcsDocumentStorage)
    assert client.requested_bucket == "visa-user-docs"


def test_runtime_factories_build_google_client_and_unscoped_sql_recorder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api_keys: list[str] = []

    class FakeGoogleModelClient:
        def __init__(self, *, api_key: str) -> None:
            api_keys.append(api_key)

    monkeypatch.setattr(runtime_module, "GoogleGenAIModelClient", FakeGoogleModelClient)
    config = CaseIntakeRuntimeConfig(
        mode=CaseIntakeRuntimeMode.LOCAL,
        google_api_key="google-api-key",
    )

    model_client = create_structured_model_client(config)
    session = object()
    recorder = create_sql_invocation_recorder(session)  # type: ignore[arg-type]

    assert isinstance(model_client, FakeGoogleModelClient)
    assert api_keys == ["google-api-key"]
    assert recorder._db is session


async def test_install_interface_mounts_role_routes_and_runtime_state(tmp_path) -> None:
    repository = InMemoryCaseIntakeRepository()
    config = _local_config(tmp_path)
    runtime = create_case_intake_runtime(
        config,
        dispatch_enabled=True,
        task_verification_enabled=False,
        storage=LocalDocumentStorage(tmp_path),
        model_client=LoanModelClient(),
        repository_factory=lambda session: repository,
        invocation_recorder_factory=lambda session: NullInvocationRecorder(),
    )

    async def actor_dependency(request: Request) -> CaseActor:
        del request
        return CaseActor(org_id="org-demo", user_id="user-arjun")

    app = FastAPI()
    installed = install_case_intake_runtime(
        app,
        config=config,
        service_role="combined",
        actor_dependency=actor_dependency,
        runtime=runtime,
    )

    paths = set(app.openapi()["paths"])
    assert installed is runtime
    assert app.state.case_intake_runtime is runtime
    assert "/api/case-documents" in paths
    assert "/api/ds160/schema" in paths
    assert "/api/ds160/current" in paths
    assert "/internal/tasks/case-document-extraction" in paths

    async def database_dependency():
        yield object()

    app.dependency_overrides[get_db] = database_dependency
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        uploaded = await client.post(
            "/api/case-documents",
            content=_pdf(),
            headers={
                "Content-Type": "application/pdf",
                "X-Filename": "loan-letter.pdf",
                "X-Declared-Document-Type": "loan_sanction_letter",
            },
        )

    assert uploaded.status_code == 202
    assert uploaded.json()["document"]["status"] == "done"


async def test_worker_install_requires_verified_cloud_task_identity(tmp_path) -> None:
    config = _deployed_config()
    runtime = create_case_intake_runtime(
        config,
        dispatch_enabled=False,
        task_verification_enabled=True,
        storage=LocalDocumentStorage(tmp_path),
        model_client=LoanModelClient(),
        repository_factory=lambda session: InMemoryCaseIntakeRepository(),
        invocation_recorder_factory=lambda session: NullInvocationRecorder(),
    )
    app = FastAPI()
    install_case_intake_runtime(
        app,
        config=config,
        service_role="worker",
        runtime=runtime,
    )

    async def database_dependency():
        yield object()

    app.dependency_overrides[get_db] = database_dependency
    claims = {
        "iss": "https://accounts.google.com",
        "sub": "task-caller",
        "aud": config.worker_oidc_audience,
        "email": config.cloud_tasks_service_account_email,
        "email_verified": True,
        "iat": int(time.time()) - 5,
        "exp": int(time.time()) + 300,
    }
    header = base64.urlsafe_b64encode(b'{"alg":"RS256"}').rstrip(b"=").decode()
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    redacted_token = f"{header}.{payload}.SIGNATURE_REMOVED_BY_GOOGLE"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        anonymous = await client.post(
            "/internal/tasks/case-document-extraction",
            json={"extraction_run_id": "missing-run"},
        )
        authenticated = await client.post(
            "/internal/tasks/case-document-extraction",
            json={"extraction_run_id": "missing-run"},
            headers={
                "Authorization": f"Bearer {redacted_token}",
                "X-CloudTasks-QueueName": config.cloud_tasks_queue,
                "X-CloudTasks-TaskName": "case-extraction-test",
            },
        )

    assert anonymous.status_code == 401
    assert authenticated.status_code == 404
