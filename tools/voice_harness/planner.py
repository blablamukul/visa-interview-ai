"""Authenticated interview-plan reservation for real voice-harness runs."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen

_REQUEST_TIMEOUT_SECONDS = 120.0
_MAX_RESPONSE_BYTES = 64 * 1024
_PLAN_ID_PATTERN = re.compile(r"^plan_[a-f0-9]{24}$")
_SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

PlanEndpointRequester = Callable[
    [str, str, bytes | None, Mapping[str, str], float],
    tuple[int, bytes],
]


@dataclass(frozen=True, slots=True)
class PlanReservation:
    plan_id: str
    session_id: str
    status: str


def planner_url_from_websocket_url(websocket_url: str) -> str:
    """Return the same-origin planner endpoint without retaining WS query data."""

    parts = urlsplit(websocket_url.strip())
    schemes = {"ws": "http", "wss": "https"}
    scheme = schemes.get(parts.scheme.lower())
    if scheme is None or not parts.netloc:
        raise ValueError("websocket_url must be an absolute ws:// or wss:// URL")
    return urlunsplit((scheme, parts.netloc, "/api/interview-plans", "", ""))


def _request_plan_endpoint(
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


def _normalize_realism(value: str) -> str:
    normalized = value.strip().lower().replace("-", "_").replace(" ", "_")
    if normalized == "full":
        normalized = "full_consulate"
    if normalized not in {"clean", "standard", "full_consulate"}:
        raise ValueError("unsupported realism level")
    return normalized


def _validated_reservation(payload: object) -> PlanReservation:
    if not isinstance(payload, dict):
        raise ValueError("planner response must be an object")
    plan_id = payload.get("plan_id")
    session_id = payload.get("session_id")
    status = payload.get("status")
    if not isinstance(plan_id, str) or _PLAN_ID_PATTERN.fullmatch(plan_id) is None:
        raise ValueError("planner response has an invalid plan ID")
    if not isinstance(session_id, str) or _SESSION_ID_PATTERN.fullmatch(session_id) is None:
        raise ValueError("planner response has an invalid session ID")
    if status not in {"ready", "pending"}:
        raise ValueError("planner response has an invalid status")
    return PlanReservation(plan_id=plan_id, session_id=session_id, status=status)


def _reserve_interview_plan(
    planner_url: str,
    *,
    id_token: str,
    persona_id: str,
    realism_level: str,
    requester: PlanEndpointRequester,
    poll_interval_seconds: float,
    max_poll_attempts: int,
) -> PlanReservation:
    parts = urlsplit(planner_url.strip())
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ValueError("planner_url must be an absolute HTTP URL")
    token = id_token.strip()
    persona = persona_id.strip()
    if not token or not persona:
        raise ValueError("plan reservation requires authentication and a persona")

    body = json.dumps(
        {
            "persona_id": persona,
            "realism_level": _normalize_realism(realism_level),
            "session_kind": "interview",
        },
        separators=(",", ":"),
    ).encode("utf-8")
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    status, response_body = requester(
        "POST",
        planner_url,
        body,
        headers,
        _REQUEST_TIMEOUT_SECONDS,
    )
    if not 200 <= status < 300 or len(response_body) > _MAX_RESPONSE_BYTES:
        raise ValueError("plan reservation was rejected")
    reservation = _validated_reservation(json.loads(response_body))
    if reservation.status == "ready":
        return reservation

    poll_url = f"{planner_url.rstrip('/')}/{reservation.plan_id}"
    poll_headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
    }
    for _ in range(max_poll_attempts):
        if poll_interval_seconds:
            time.sleep(poll_interval_seconds)
        poll_status, poll_body = requester(
            "GET",
            poll_url,
            None,
            poll_headers,
            _REQUEST_TIMEOUT_SECONDS,
        )
        if not 200 <= poll_status < 300 or len(poll_body) > _MAX_RESPONSE_BYTES:
            raise ValueError("plan status lookup was rejected")
        current = _validated_reservation(json.loads(poll_body))
        if current.plan_id != reservation.plan_id or current.session_id != reservation.session_id:
            raise ValueError("plan reservation identity changed while pending")
        if current.status == "ready":
            return current
    raise TimeoutError("interview plan did not become ready")


async def reserve_interview_plan(
    planner_url: str,
    *,
    id_token: str,
    persona_id: str,
    realism_level: str,
    requester: PlanEndpointRequester | None = None,
    poll_interval_seconds: float = 0.25,
    max_poll_attempts: int = 20,
) -> PlanReservation:
    """Reserve a server-owned session without exposing credentials in failures."""

    if poll_interval_seconds < 0 or max_poll_attempts < 1:
        raise ValueError("invalid interview-plan polling configuration")
    try:
        return await asyncio.to_thread(
            _reserve_interview_plan,
            planner_url,
            id_token=id_token,
            persona_id=persona_id,
            realism_level=realism_level,
            requester=requester or _request_plan_endpoint,
            poll_interval_seconds=poll_interval_seconds,
            max_poll_attempts=max_poll_attempts,
        )
    except Exception:
        raise RuntimeError("Interview plan reservation failed") from None


__all__ = [
    "PlanEndpointRequester",
    "PlanReservation",
    "planner_url_from_websocket_url",
    "reserve_interview_plan",
]
