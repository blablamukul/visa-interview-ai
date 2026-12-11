from __future__ import annotations

import asyncio
import base64
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

from google.auth.credentials import Signing
from google.auth.transport.requests import Request as GoogleAuthRequest

_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")


@dataclass(frozen=True, slots=True)
class StoredDocument:
    uri: str
    object_name: str
    size_bytes: int
    content_type: str
    generation: str | None = None


@dataclass(frozen=True, slots=True)
class SignedPreview:
    url: str
    expires_at: datetime


class DocumentStorage(Protocol):
    async def put(
        self,
        object_name: str,
        data: bytes,
        *,
        content_type: str,
    ) -> StoredDocument: ...

    async def read(self, stored: StoredDocument) -> bytes: ...

    async def create_signed_preview(
        self,
        stored: StoredDocument,
        *,
        expires_in_seconds: int,
    ) -> SignedPreview: ...


def build_document_object_name(
    *,
    org_id: str,
    user_id: str,
    document_id: str,
    safe_filename: str,
) -> str:
    for label, value in (
        ("org_id", org_id),
        ("user_id", user_id),
        ("document_id", document_id),
    ):
        if not _IDENTIFIER.fullmatch(value):
            raise ValueError(f"{label} contains unsupported characters")
    if not safe_filename or Path(safe_filename).name != safe_filename:
        raise ValueError("safe_filename must be one path segment")
    return f"orgs/{org_id}/users/{user_id}/case-documents/{document_id}/{safe_filename}"


class LocalDocumentStorage:
    """Local adapter with the same immutable object-name contract as GCS."""

    def __init__(
        self,
        root: Path,
        *,
        max_preview_bytes: int = 20 * 1024 * 1024,
    ) -> None:
        if max_preview_bytes <= 0:
            raise ValueError("local preview limit must be positive")
        self._root = root.resolve()
        self._max_preview_bytes = max_preview_bytes

    def _path(self, object_name: str) -> Path:
        path = (self._root / object_name).resolve()
        if not path.is_relative_to(self._root):
            raise ValueError("document object name escapes storage root")
        return path

    async def put(
        self,
        object_name: str,
        data: bytes,
        *,
        content_type: str,
    ) -> StoredDocument:
        path = self._path(object_name)

        def _write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

        await asyncio.to_thread(_write)
        return StoredDocument(
            uri=path.as_uri(),
            object_name=object_name,
            size_bytes=len(data),
            content_type=content_type,
        )

    async def read(self, stored: StoredDocument) -> bytes:
        return await asyncio.to_thread(self._path(stored.object_name).read_bytes)

    async def create_signed_preview(
        self,
        stored: StoredDocument,
        *,
        expires_in_seconds: int,
    ) -> SignedPreview:
        if expires_in_seconds <= 0:
            raise ValueError("preview expiry must be positive")
        if stored.size_bytes > self._max_preview_bytes:
            raise ValueError("local document exceeds the browser preview limit")
        data = await self.read(stored)
        if len(data) > self._max_preview_bytes:
            raise ValueError("local document exceeds the browser preview limit")
        encoded = base64.b64encode(data).decode("ascii")
        return SignedPreview(
            url=f"data:{stored.content_type};base64,{encoded}",
            expires_at=datetime.now(UTC) + timedelta(seconds=expires_in_seconds),
        )


class GcsDocumentStorage:
    """GCS adapter; the bucket client is injected for testability and ADC reuse."""

    def __init__(
        self,
        bucket: Any,
        *,
        bucket_name: str | None = None,
        signing_credentials: Any | None = None,
    ) -> None:
        self._bucket = bucket
        self._bucket_name = bucket_name or str(bucket.name)
        self._signing_credentials = signing_credentials

    async def put(
        self,
        object_name: str,
        data: bytes,
        *,
        content_type: str,
    ) -> StoredDocument:
        def _upload() -> StoredDocument:
            blob = self._bucket.blob(object_name)
            blob.upload_from_string(
                data,
                content_type=content_type,
                if_generation_match=0,
            )
            blob.reload()
            return StoredDocument(
                uri=f"gs://{self._bucket_name}/{object_name}",
                object_name=object_name,
                size_bytes=len(data),
                content_type=content_type,
                generation=str(blob.generation) if blob.generation is not None else None,
            )

        return await asyncio.to_thread(_upload)

    async def read(self, stored: StoredDocument) -> bytes:
        def _download() -> bytes:
            blob = self._bucket.blob(stored.object_name, generation=stored.generation)
            return bytes(blob.download_as_bytes())

        return await asyncio.to_thread(_download)

    async def create_signed_preview(
        self,
        stored: StoredDocument,
        *,
        expires_in_seconds: int,
    ) -> SignedPreview:
        if expires_in_seconds <= 0:
            raise ValueError("preview expiry must be positive")
        expires_at = datetime.now(UTC) + timedelta(seconds=expires_in_seconds)
        encoded_filename = quote(Path(stored.object_name).name)

        def _sign() -> str:
            blob = self._bucket.blob(stored.object_name, generation=stored.generation)
            signing: dict[str, Any] = {}
            credentials = self._signing_credentials
            if isinstance(credentials, Signing):
                signing["credentials"] = credentials
            elif credentials is not None:
                email = getattr(credentials, "service_account_email", None)
                token = getattr(credentials, "token", None)
                if not getattr(credentials, "valid", False) or not email or not token:
                    credentials.refresh(GoogleAuthRequest())
                    email = getattr(credentials, "service_account_email", None)
                    token = getattr(credentials, "token", None)
                if not email or not token:
                    raise RuntimeError("ADC credentials cannot sign GCS preview URLs")
                signing.update(service_account_email=email, access_token=token)
            return str(
                blob.generate_signed_url(
                    version="v4",
                    expiration=expires_at,
                    method="GET",
                    response_disposition=f"inline; filename*=UTF-8''{encoded_filename}",
                    response_type=stored.content_type,
                    **signing,
                )
            )

        return SignedPreview(url=await asyncio.to_thread(_sign), expires_at=expires_at)
