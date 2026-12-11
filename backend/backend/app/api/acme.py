from __future__ import annotations

import logging
import os
import re
from functools import lru_cache

from fastapi import APIRouter
from fastapi.responses import PlainTextResponse, Response
from starlette.concurrency import run_in_threadpool

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/.well-known/acme-challenge", tags=["acme"])

_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{22,128}\Z", re.ASCII)
_THUMBPRINT_RE = re.compile(r"[A-Za-z0-9_-]{43}\Z", re.ASCII)
_BUCKET_RE = re.compile(r"[a-z0-9][a-z0-9._-]{1,221}[a-z0-9]\Z", re.ASCII)
_DEFAULT_PREFIX = "http-01"
_MAX_KEY_AUTHORIZATION_BYTES = 256
_NO_STORE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'",
}


def _not_found() -> Response:
    return Response(status_code=404, headers=_NO_STORE_HEADERS, media_type="text/plain")


def _valid_prefix(value: str) -> bool:
    if not value or value.startswith(("/", ".")) or value.endswith("/"):
        return False
    if "//" in value or ".." in value:
        return False
    return all(part and re.fullmatch(r"[A-Za-z0-9._-]+", part) for part in value.split("/"))


@lru_cache(maxsize=4)
def _gcs_bucket(project_id: str, bucket_name: str):
    from google.cloud import storage

    client = storage.Client(project=project_id or None)
    return client.bucket(bucket_name)


def _download_challenge(token: str) -> bytes | None:
    from google.api_core.exceptions import NotFound

    bucket_name = os.getenv("ACME_CHALLENGE_BUCKET", "").strip()
    prefix = os.getenv("ACME_CHALLENGE_PREFIX", _DEFAULT_PREFIX).strip().strip("/")
    project_id = os.getenv("GCP_PROJECT_ID", "").strip()

    if not _BUCKET_RE.fullmatch(bucket_name) or not _valid_prefix(prefix):
        logger.error("ACME challenge storage is not configured", extra={"event": "acme_config"})
        return None

    try:
        blob = _gcs_bucket(project_id, bucket_name).blob(f"{prefix}/{token}")
        return blob.download_as_bytes(timeout=5)
    except NotFound:
        return None
    except Exception as exc:  # GCS errors intentionally collapse to a public 404.
        logger.warning(
            "ACME challenge lookup failed",
            extra={"event": "acme_lookup_failed", "error_type": type(exc).__name__},
        )
        return None


def _validated_key_authorization(token: str) -> str | None:
    raw = _download_challenge(token)
    if raw is None or not raw or len(raw) > _MAX_KEY_AUTHORIZATION_BYTES:
        return None
    try:
        value = raw.decode("ascii")
    except UnicodeDecodeError:
        return None

    token_prefix, separator, thumbprint = value.partition(".")
    if separator != "." or token_prefix != token or not _THUMBPRINT_RE.fullmatch(thumbprint):
        return None
    return value


@router.get("", include_in_schema=False)
@router.get("/", include_in_schema=False)
async def empty_acme_challenge() -> Response:
    return _not_found()


@router.get("/{token:path}", include_in_schema=False, response_class=PlainTextResponse)
async def acme_http_01(token: str) -> Response:
    """Serve one private-GCS HTTP-01 key authorization and nothing else."""

    if not _TOKEN_RE.fullmatch(token):
        return _not_found()

    key_authorization = await run_in_threadpool(_validated_key_authorization, token)
    if key_authorization is None:
        return _not_found()
    return PlainTextResponse(key_authorization, headers=_NO_STORE_HEADERS)
