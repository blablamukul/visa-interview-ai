"""Explicit M3.5-E case preparation before interview-plan reservation."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable, Mapping
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen

from .assertions import HarnessAssertionError
from .firebase_auth import TokenEndpointRequester, resolve_harness_id_token

_REQUEST_TIMEOUT_SECONDS = 30.0
_MAX_RESPONSE_BYTES = 512 * 1024
_SHA256_RE = re.compile(r"[0-9a-f]{64}", re.IGNORECASE)

CaseEndpointRequester = Callable[
    [str, str, bytes | None, Mapping[str, str], float],
    tuple[int, bytes],
]


def _asyncpg_url(database_url: str) -> str:
    return database_url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _api_url(websocket_url: str, path: str) -> str:
    parts = urlsplit(websocket_url.strip())
    scheme = {"ws": "http", "wss": "https"}.get(parts.scheme.casefold())
    if scheme is None or not parts.netloc or not path.startswith("/"):
        raise ValueError("websocket_url must be absolute and API paths must start with /")
    return urlunsplit((scheme, parts.netloc, path, "", ""))


def _request_case_endpoint(
    method: str,
    url: str,
    body: bytes | None,
    headers: Mapping[str, str],
    timeout_seconds: float,
) -> tuple[int, bytes]:
    request = Request(url, data=body, headers=dict(headers), method=method)
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            payload = response.read(_MAX_RESPONSE_BYTES + 1)
            return response.status, payload
    except HTTPError as error:
        error.close()
        return error.code, b""


def _response_object(
    status: int,
    body: bytes,
    *,
    operation: str,
) -> dict[str, Any]:
    if not 200 <= status < 300 or len(body) > _MAX_RESPONSE_BYTES:
        raise HarnessAssertionError(f"M3.5-E {operation} request was rejected")
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HarnessAssertionError(f"M3.5-E {operation} returned invalid JSON") from None
    if not isinstance(payload, dict):
        raise HarnessAssertionError(f"M3.5-E {operation} response is not an object")
    return payload


def _claim_source(claim: Mapping[str, Any]) -> Mapping[str, Any]:
    source = claim.get("source")
    return source if isinstance(source, Mapping) else {}


def _is_ds160_claim(claim: Mapping[str, Any]) -> bool:
    source = _claim_source(claim)
    return (
        str(source.get("kind") or "").casefold().startswith("ds160_")
        or str(source.get("context") or "").casefold().startswith("ds160:")
        or str(claim.get("field_key") or "").casefold().startswith("ds160.")
    )


def _is_non_ds160_document_claim(claim: Mapping[str, Any]) -> bool:
    source = _claim_source(claim)
    page = claim.get("page")
    return (
        not _is_ds160_claim(claim)
        and bool(source.get("document_id"))
        and isinstance(page, int)
        and not isinstance(page, bool)
        and page > 0
    )


def _prepare_m35_ds160_case(
    websocket_url: str,
    *,
    id_token: str,
    expectation: str,
    requester: CaseEndpointRequester,
) -> dict[str, object]:
    if expectation not in {"clean", "mismatch"}:
        raise ValueError("DS-160 preparation expectation must be clean or mismatch")
    token = id_token.strip()
    if not token:
        raise ValueError("DS-160 preparation requires authentication")
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
    }
    status, response_body = requester(
        "GET",
        _api_url(websocket_url, "/api/ds160/current"),
        None,
        headers,
        _REQUEST_TIMEOUT_SECONDS,
    )
    snapshot = _response_object(status, response_body, operation="render snapshot")
    form = snapshot.get("form")
    case_version = snapshot.get("case_version")
    rendered_case_file_id = form.get("case_file_id") if isinstance(form, Mapping) else None
    if (
        not isinstance(rendered_case_file_id, str)
        or not rendered_case_file_id
        or not isinstance(case_version, int)
        or isinstance(case_version, bool)
        or case_version < 1
    ):
        raise HarnessAssertionError("M3.5-E rendered DS-160 case identity is malformed")
    conflicts = snapshot.get("conflicts")
    if not isinstance(conflicts, list) or any(
        not isinstance(conflict, Mapping) for conflict in conflicts
    ):
        raise HarnessAssertionError("M3.5-E rendered DS-160 conflicts are malformed")

    if expectation == "clean":
        if conflicts:
            raise HarnessAssertionError("M3.5-E Priya render is not a clean DS-160 case")
        return {
            "m35_ds160_preparation_verified": True,
            "m35_ds160_rendered_conflict_count": 0,
            "m35_ds160_render_exposure_recorded": False,
            "m35_ds160_render_source_contract_verified": True,
        }

    if len(conflicts) != 1:
        raise HarnessAssertionError(
            "M3.5-E Rohit render must contain exactly one DS-160/document mismatch"
        )
    conflict = conflicts[0]
    assert isinstance(conflict, Mapping)
    field_key = conflict.get("field_key")
    entity_key = conflict.get("entity_key")
    claim_ids = conflict.get("claim_ids")
    fingerprint = conflict.get("conflict_fingerprint")
    claims = conflict.get("claims")
    options = conflict.get("options")
    if (
        conflict.get("status") != "unresolved"
        or not isinstance(field_key, str)
        or not field_key.strip()
        or (entity_key is not None and not isinstance(entity_key, str))
        or not isinstance(claim_ids, list)
        or len(claim_ids) < 2
        or any(not isinstance(claim_id, str) or not claim_id for claim_id in claim_ids)
        or len(set(claim_ids)) != len(claim_ids)
        or not isinstance(fingerprint, str)
        or _SHA256_RE.fullmatch(fingerprint) is None
        or not isinstance(claims, list)
        or any(not isinstance(claim, Mapping) for claim in claims)
        or not isinstance(options, list)
        or len(options) != 2
        or any(not isinstance(option, Mapping) for option in options)
    ):
        raise HarnessAssertionError("M3.5-E Rohit rendered mismatch is malformed")
    if field_key != "admission.university":
        raise HarnessAssertionError(
            "M3.5-E Rohit mismatch must be the seeded university discrepancy"
        )
    rendered_claims = [claim for claim in claims if isinstance(claim, Mapping)]
    rendered_claim_ids = {str(claim.get("id") or "") for claim in rendered_claims}
    if "" in rendered_claim_ids or rendered_claim_ids != set(claim_ids):
        raise HarnessAssertionError("M3.5-E rendered mismatch claim receipts are incomplete")
    option_claim_ids = {
        str(option_claim.get("id") or "")
        for option in options
        if isinstance(option, Mapping)
        for option_claim in option.get("claims", ())
        if isinstance(option_claim, Mapping)
    }
    option_values = {
        json.dumps(
            [option.get("value"), option.get("currency")],
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        for option in options
        if isinstance(option, Mapping)
    }
    if option_claim_ids != set(claim_ids) or len(option_values) != 2:
        raise HarnessAssertionError(
            "M3.5-E mismatch is not an exact UI-renderable two-value conflict"
        )
    if not any(_is_ds160_claim(claim) for claim in rendered_claims) or not any(
        _is_non_ds160_document_claim(claim) for claim in rendered_claims
    ):
        raise HarnessAssertionError(
            "M3.5-E Rohit mismatch is not between DS-160 and document receipts"
        )

    request_body = json.dumps(
        {
            "field_key": field_key,
            "entity_key": entity_key,
            "claim_ids": claim_ids,
        },
        separators=(",", ":"),
    ).encode("utf-8")
    exposure_headers = {
        **headers,
        "Content-Type": "application/json",
    }
    exposure_status, exposure_body = requester(
        "POST",
        _api_url(websocket_url, "/api/case-files/current/conflict-exposures"),
        request_body,
        exposure_headers,
        _REQUEST_TIMEOUT_SECONDS,
    )
    exposure_payload = _response_object(
        exposure_status,
        exposure_body,
        operation="render exposure",
    )
    exposure = exposure_payload.get("exposure")
    if (
        not isinstance(exposure, Mapping)
        or exposure.get("field_key") != field_key
        or exposure.get("entity_key") != entity_key
        or exposure.get("claim_ids") != claim_ids
        or exposure.get("conflict_fingerprint") != fingerprint
        or exposure.get("case_file_version") != case_version
        or not isinstance(exposure.get("id"), str)
        or not exposure.get("id")
        or not isinstance(exposure.get("case_file_id"), str)
        or not exposure.get("case_file_id")
        or exposure.get("case_file_id") != rendered_case_file_id
        or not isinstance(exposure.get("exposed_at"), str)
        or not exposure.get("exposed_at")
    ):
        raise HarnessAssertionError(
            "M3.5-E render exposure does not match the exact rendered conflict"
        )
    return {
        "m35_ds160_preparation_verified": True,
        "m35_ds160_rendered_conflict_count": 1,
        "m35_ds160_render_exposure_recorded": True,
        "m35_ds160_render_source_contract_verified": True,
        "m35_ds160_render_exposure_case_version": case_version,
        "m35_ds160_render_exposure_field_key": field_key,
        "m35_ds160_render_exposure_claim_count": len(claim_ids),
        "m35_ds160_render_exposure_fingerprint": fingerprint,
        "m35_ds160_render_exposure_id": str(exposure["id"]),
        "m35_ds160_render_exposure_case_file_id": str(exposure["case_file_id"]),
    }


async def prepare_m35_ds160_case(
    websocket_url: str,
    *,
    environment: Mapping[str, str],
    expectation: str,
    token_override: str | None = None,
    token_requester: TokenEndpointRequester | None = None,
    requester: CaseEndpointRequester | None = None,
) -> dict[str, object]:
    """Replay the UI render contract and record its exact conflict exposure.

    This deliberately does not infer exposure from seed state, case readiness, or a
    planner snapshot. The exposure POST is made only after the authenticated current
    DS-160 payload has returned the exact actionable two-option conflict, document
    receipts, and claim IDs that the committed ConflictReview component would render.
    """

    id_token = await resolve_harness_id_token(
        environment,
        token_override=token_override,
        requester=token_requester,
    )
    return await asyncio.to_thread(
        _prepare_m35_ds160_case,
        websocket_url,
        id_token=id_token,
        expectation=expectation,
        requester=requester or _request_case_endpoint,
    )


async def load_m35_conflict_exposure_evidence(
    database_url: str,
    session_id: str,
    *,
    connector: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Load the owner-scoped exposure rows used before one persisted plan."""

    if not database_url.strip() or not session_id.strip():
        raise ValueError("database_url and session_id are required")
    if connector is None:
        try:
            import asyncpg
        except ModuleNotFoundError as exc:  # pragma: no cover - dependency gate
            raise RuntimeError("asyncpg is required for M3.5 exposure evidence") from exc
        connector = asyncpg.connect
    connection = await connector(_asyncpg_url(database_url))
    try:
        plan_context = await connection.fetchrow(
            """
            SELECT s.org_id, s.user_id, s.case_file_id, s.case_file_version, s.plan_id,
                   p.created_at AS plan_created_at
            FROM interview_sessions AS s
            JOIN interview_plans AS p
              ON p.id = s.plan_id AND p.org_id = s.org_id
            WHERE s.id = $1
            """,
            session_id,
        )
        if plan_context is None:
            raise LookupError(f"M3.5 persisted plan context was not found: {session_id}")
        exposures = await connection.fetch(
            """
            SELECT id, case_file_id, case_file_version, field_key, entity_key,
                   claim_ids, conflict_fingerprint, exposed_at
            FROM case_conflict_exposures
            WHERE org_id = $1
              AND user_id = $2
              AND case_file_id = $3
              AND case_file_version = $4
            ORDER BY exposed_at, id
            """,
            plan_context["org_id"],
            plan_context["user_id"],
            plan_context["case_file_id"],
            plan_context["case_file_version"],
        )
    finally:
        await connection.close()
    return {
        "m35_plan_created_at": plan_context["plan_created_at"],
        "m35_exposure_plan_id": plan_context["plan_id"],
        "conflict_exposures": [dict(row) for row in exposures],
    }


__all__ = [
    "CaseEndpointRequester",
    "load_m35_conflict_exposure_evidence",
    "prepare_m35_ds160_case",
]
