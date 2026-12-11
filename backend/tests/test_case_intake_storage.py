from __future__ import annotations

import base64
from datetime import UTC, datetime

import pytest

from backend.app.case_intake.storage import (
    GcsDocumentStorage,
    LocalDocumentStorage,
    build_document_object_name,
)


async def test_local_document_storage_round_trips_an_immutable_tenant_object(tmp_path) -> None:
    storage = LocalDocumentStorage(tmp_path)
    payload = b"%PDF-1.7\n%%EOF\n"
    object_name = build_document_object_name(
        org_id="org123",
        user_id="user456",
        document_id="doc789",
        safe_filename="loan-letter.pdf",
    )

    stored = await storage.put(
        object_name,
        payload,
        content_type="application/pdf",
    )

    assert stored.uri.startswith("file://")
    assert stored.size_bytes == len(payload)
    assert await storage.read(stored) == payload
    preview = await storage.create_signed_preview(stored, expires_in_seconds=300)
    assert preview.url.startswith("data:application/pdf;base64,")
    assert base64.b64decode(preview.url.partition(",")[2]) == payload
    assert preview.expires_at > datetime.now(UTC)


async def test_local_document_storage_rejects_an_object_path_escape(tmp_path) -> None:
    storage = LocalDocumentStorage(tmp_path)

    with pytest.raises(ValueError, match="escapes storage root"):
        await storage.put("../secret.pdf", b"secret", content_type="application/pdf")


async def test_local_document_storage_bounds_browser_preview_payloads(tmp_path) -> None:
    storage = LocalDocumentStorage(tmp_path, max_preview_bytes=4)
    stored = await storage.put(
        "orgs/o/users/u/case-documents/d/photo.jpg",
        b"12345",
        content_type="image/jpeg",
    )

    with pytest.raises(ValueError, match="browser preview limit"):
        await storage.create_signed_preview(stored, expires_in_seconds=300)


class FakeBlob:
    def __init__(self, name: str, generation: str | None = None) -> None:
        self.name = name
        self.generation = generation
        self.data = b""
        self.upload_args: dict[str, object] = {}
        self.sign_args: dict[str, object] = {}

    def upload_from_string(self, data: bytes, **kwargs) -> None:
        self.data = data
        self.upload_args = kwargs
        self.generation = "42"

    def reload(self) -> None:
        return None

    def download_as_bytes(self) -> bytes:
        return self.data

    def generate_signed_url(self, **kwargs) -> str:
        self.sign_args = kwargs
        return f"https://storage.example/{self.name}?signed=yes"


class FakeBucket:
    name = "private-user-docs"

    def __init__(self) -> None:
        self.blobs: dict[str, FakeBlob] = {}

    def blob(self, name: str, generation: str | None = None) -> FakeBlob:
        blob = self.blobs.setdefault(name, FakeBlob(name, generation))
        if generation is not None:
            blob.generation = generation
        return blob


async def test_gcs_storage_uses_create_only_generation_and_short_lived_signed_get() -> None:
    bucket = FakeBucket()
    storage = GcsDocumentStorage(bucket)

    stored = await storage.put(
        "orgs/o/users/u/case-documents/d/loan.pdf",
        b"private",
        content_type="application/pdf",
    )
    preview = await storage.create_signed_preview(stored, expires_in_seconds=300)

    blob = bucket.blobs[stored.object_name]
    assert stored.generation == "42"
    assert blob.upload_args["if_generation_match"] == 0
    assert blob.sign_args["version"] == "v4"
    assert blob.sign_args["method"] == "GET"
    assert preview.url.endswith("?signed=yes")


class FakeComputeCredentials:
    def __init__(self) -> None:
        self.valid = False
        self.service_account_email = None
        self.token = None
        self.refreshes = 0

    def refresh(self, request) -> None:
        del request
        self.refreshes += 1
        self.valid = True
        self.service_account_email = "api@visa-project.iam.gserviceaccount.com"
        self.token = "adc-access-token"


async def test_gcs_preview_uses_iam_signing_for_cloud_run_adc() -> None:
    bucket = FakeBucket()
    credentials = FakeComputeCredentials()
    storage = GcsDocumentStorage(bucket, signing_credentials=credentials)
    stored = await storage.put(
        "orgs/o/users/u/case-documents/d/loan.pdf",
        b"private",
        content_type="application/pdf",
    )

    await storage.create_signed_preview(stored, expires_in_seconds=300)

    assert credentials.refreshes == 1
    assert bucket.blobs[stored.object_name].sign_args["service_account_email"] == (
        "api@visa-project.iam.gserviceaccount.com"
    )
    assert bucket.blobs[stored.object_name].sign_args["access_token"] == "adc-access-token"
