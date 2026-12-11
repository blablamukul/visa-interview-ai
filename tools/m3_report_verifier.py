#!/usr/bin/env python3
"""Verify the authenticated M3 report, audio references, and persisted evidence.

The command emits one allow-listed JSON line. Authentication material and database
connection details are never included in success or failure output.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import math
import os
import re
import struct
import sys
import time
import wave
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import Request, urlopen

if __package__:
    from tools.voice_harness.firebase_auth import resolve_harness_id_token
else:
    from voice_harness.firebase_auth import resolve_harness_id_token

_HTTP_TIMEOUT_SECONDS = 30.0
_MAX_JSON_BYTES = 8 * 1024 * 1024
_MAX_AUDIO_BYTES = 32 * 1024 * 1024
_SESSION_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SAFE_LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+()-]*")
_SENTENCE_END_RE = re.compile(r"[.!?]+(?:[\"\u201d\u2019')\]]*)?(?=\s+(?:[A-Z0-9₹(]|$)|$)")
_DIMENSION_KEYS = frozenset(
    {
        "intent_to_return",
        "financial_credibility",
        "academic_purpose_credibility",
        "consistency",
        "delivery",
    }
)
_TRAP_OUTCOMES = frozenset({"passed", "contradicted", "unclear", "not_observed"})
_SECRET_NAME_PARTS = ("TOKEN", "PASSWORD", "API_KEY", "SECRET", "DATABASE_URL")

HttpRequester = Callable[
    [str, str, bytes | None, Mapping[str, str], float, int],
    tuple[int, bytes, Mapping[str, str]],
]
AsyncSleeper = Callable[[float], Awaitable[None]]


class VerificationError(RuntimeError):
    """A verifier failure whose code and message are safe to render."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class AuthIdentity:
    user_id: str = field(repr=False)
    org_id: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class AudioReferenceSpec:
    audio_ref_id: str
    turn_id: str
    track: str
    start_ms: int
    end_ms: int
    path: str

    @property
    def span(self) -> tuple[str, int, int]:
        return (self.turn_id, self.start_ms, self.end_ms)


@dataclass(frozen=True, slots=True)
class ReportContract:
    session_id: str
    schema_version: str
    readiness_score: int
    band: str
    verdict_outcome: str
    dimensions: int
    findings: int
    traps: int
    key_moments: int
    audio_refs: dict[str, AudioReferenceSpec]


@dataclass(frozen=True, slots=True)
class AudioVerification:
    count: int
    total_duration_ms: int
    sample_rates_hz: tuple[int, ...]


def _request_endpoint(
    method: str,
    url: str,
    body: bytes | None,
    headers: Mapping[str, str],
    timeout_seconds: float,
    max_response_bytes: int,
) -> tuple[int, bytes, Mapping[str, str]]:
    request = Request(url, data=body, headers=dict(headers), method=method)
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            payload = response.read(max_response_bytes + 1)
            return response.status, payload, dict(response.headers.items())
    except HTTPError as error:
        try:
            payload = error.read(max_response_bytes + 1)
            return error.code, payload, dict(error.headers.items())
        finally:
            error.close()


def _safe_origin(base_url: str) -> str:
    parts = urlsplit(base_url.strip())
    if (
        parts.scheme not in {"http", "https"}
        or not parts.netloc
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or parts.path not in {"", "/"}
    ):
        raise VerificationError("invalid_base_url", "Base URL must be an HTTP origin.")
    return urlunsplit((parts.scheme, parts.netloc, "", "", ""))


def _api_url(origin: str, path: str) -> str:
    if not path.startswith("/") or "?" in path or "#" in path:
        raise VerificationError("invalid_api_path", "The report contains an invalid API path.")
    return f"{origin}{path}"


async def _request(
    requester: HttpRequester,
    *,
    method: str,
    url: str,
    token: str,
    max_response_bytes: int,
    body: bytes | None = None,
) -> tuple[int, bytes, dict[str, str]]:
    headers = {
        "Accept": "audio/wav" if max_response_bytes == _MAX_AUDIO_BYTES else "application/json",
        "Authorization": f"Bearer {token}",
    }
    if body is not None:
        headers["Content-Type"] = "application/json"
    try:
        status, payload, response_headers = await asyncio.to_thread(
            requester,
            method,
            url,
            body,
            headers,
            _HTTP_TIMEOUT_SECONDS,
            max_response_bytes,
        )
    except Exception:
        raise VerificationError(
            "http_request_failed", "An authenticated API request failed."
        ) from None
    if len(payload) > max_response_bytes:
        raise VerificationError("response_too_large", "An API response exceeded the safe limit.")
    return (
        status,
        payload,
        {str(key).casefold(): str(value) for key, value in response_headers.items()},
    )


def _json_object(payload: bytes, *, code: str) -> dict[str, Any]:
    try:
        decoded = json.loads(payload)
    except Exception:
        raise VerificationError(code, "An API response was not valid JSON.") from None
    if not isinstance(decoded, dict):
        raise VerificationError(code, "An API response was not a JSON object.")
    return decoded


def _safe_text(value: object, *, field_name: str, max_length: int = 255) -> str:
    if not isinstance(value, str):
        raise VerificationError("invalid_report", f"Report field {field_name} is invalid.")
    normalized = value.strip()
    if not normalized or len(normalized) > max_length:
        raise VerificationError("invalid_report", f"Report field {field_name} is invalid.")
    return normalized


def _safe_label(value: object, *, field_name: str, max_length: int = 255) -> str:
    normalized = _safe_text(value, field_name=field_name, max_length=max_length)
    if _SAFE_LABEL_RE.fullmatch(normalized) is None:
        raise VerificationError(
            "unsafe_database_evidence", "Database evidence has an unsafe label."
        )
    return normalized


def _integer(value: object, *, field_name: str, minimum: int = 0) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise VerificationError("invalid_report", f"Report field {field_name} is invalid.")
    return value


def _reference_tuple(raw: object, *, context: str) -> tuple[str, str, int, int]:
    if not isinstance(raw, dict):
        raise VerificationError(
            "missing_playable_reference", f"{context} has no playable reference."
        )
    audio_ref_id = _safe_text(raw.get("audio_ref_id"), field_name="audio_ref_id", max_length=64)
    turn_id = _safe_text(raw.get("turn_id"), field_name="turn_id", max_length=64)
    start_ms = _integer(raw.get("start_ms"), field_name="start_ms")
    end_ms = _integer(raw.get("end_ms"), field_name="end_ms", minimum=1)
    if end_ms <= start_ms:
        raise VerificationError("invalid_report", "A report reference has an invalid duration.")
    return audio_ref_id, turn_id, start_ms, end_ms


def validate_report_document(report: object, *, expected_session_id: str) -> ReportContract:
    """Validate the M3 shape and return only the fields needed for safe verification."""

    if not isinstance(report, dict):
        raise VerificationError("invalid_report", "The report response is not an object.")
    if report.get("session_id") != expected_session_id:
        raise VerificationError("report_identity_mismatch", "The report session identity changed.")
    schema_version = _safe_text(
        report.get("schema_version"), field_name="schema_version", max_length=64
    )
    if schema_version != "report.v1":
        raise VerificationError("invalid_report", "The report schema version is unsupported.")
    readiness_score = _integer(report.get("readiness_score"), field_name="readiness_score")
    if readiness_score > 100:
        raise VerificationError("invalid_report", "The readiness score is out of range.")
    band = _safe_text(report.get("band"), field_name="band", max_length=32)

    raw_audio_refs = report.get("audio_refs")
    if not isinstance(raw_audio_refs, dict) or not raw_audio_refs:
        raise VerificationError("invalid_reference_map", "The report has no audio reference map.")
    audio_refs: dict[str, AudioReferenceSpec] = {}
    for map_id, raw in raw_audio_refs.items():
        if not isinstance(map_id, str) or not isinstance(raw, dict):
            raise VerificationError("invalid_reference_map", "The audio reference map is invalid.")
        audio_ref_id = _safe_text(raw.get("id"), field_name="audio reference id", max_length=64)
        if map_id != audio_ref_id:
            raise VerificationError(
                "duplicate_reference_mismatch", "An audio reference ID is inconsistent."
            )
        turn_id = _safe_text(raw.get("turn_id"), field_name="audio turn_id", max_length=64)
        track = _safe_text(raw.get("track"), field_name="audio track", max_length=16)
        if track not in {"caller", "officer"}:
            raise VerificationError("invalid_reference_map", "An audio reference track is invalid.")
        start_ms = _integer(raw.get("start_ms"), field_name="audio start_ms")
        end_ms = _integer(raw.get("end_ms"), field_name="audio end_ms", minimum=1)
        if end_ms <= start_ms:
            raise VerificationError(
                "invalid_reference_map", "An audio reference duration is invalid."
            )
        peaks = raw.get("peaks")
        if (
            not isinstance(peaks, list)
            or len(peaks) < 8
            or any(
                not isinstance(peak, int) or isinstance(peak, bool) or peak < 0 for peak in peaks
            )
        ):
            raise VerificationError(
                "invalid_reference_map", "An audio reference has invalid peaks."
            )
        path = _safe_text(raw.get("path"), field_name="audio path", max_length=512)
        expected_path = (
            f"/api/reports/{quote(expected_session_id, safe='')}/audio/"
            f"{quote(audio_ref_id, safe='')}"
        )
        if path != expected_path:
            raise VerificationError(
                "audio_path_mismatch", "An audio reference path is inconsistent."
            )
        audio_refs[audio_ref_id] = AudioReferenceSpec(
            audio_ref_id=audio_ref_id,
            turn_id=turn_id,
            track=track,
            start_ms=start_ms,
            end_ms=end_ms,
            path=path,
        )

    citations: dict[str, tuple[str, int, int]] = {}

    def register_reference(raw: object, *, context: str) -> None:
        audio_ref_id, turn_id, start_ms, end_ms = _reference_tuple(raw, context=context)
        expected = audio_refs.get(audio_ref_id)
        if expected is None:
            raise VerificationError(
                "missing_playable_reference", f"{context} has no playable reference."
            )
        span = (turn_id, start_ms, end_ms)
        previous = citations.get(audio_ref_id)
        if previous is not None and previous != span:
            raise VerificationError(
                "duplicate_reference_mismatch",
                "A repeated audio reference resolves to different spans.",
            )
        if expected.span != span:
            raise VerificationError(
                "reference_map_mismatch",
                "A report citation does not match its audio reference.",
            )
        citations[audio_ref_id] = span

    verdict = report.get("verdict")
    if not isinstance(verdict, dict):
        raise VerificationError("invalid_report", "The report verdict is missing.")
    verdict_outcome = _safe_text(
        verdict.get("outcome"), field_name="verdict outcome", max_length=32
    )
    if verdict_outcome not in {"approved", "refused_214b"}:
        raise VerificationError("invalid_report", "The report verdict outcome is invalid.")
    _safe_text(verdict.get("framing"), field_name="verdict framing", max_length=1_000)
    officer_note = _safe_text(
        verdict.get("officer_note"), field_name="officer note", max_length=4_000
    )
    if len(_SENTENCE_END_RE.findall(officer_note)) not in {2, 3}:
        raise VerificationError(
            "invalid_report", "The officer note must contain two or three sentences."
        )
    register_reference(verdict.get("turning_point_ref"), context="The verdict")

    dimensions = report.get("dimensions")
    if not isinstance(dimensions, list) or len(dimensions) != 5:
        raise VerificationError("invalid_report", "The report must contain five dimensions.")
    observed_dimension_keys: set[str] = set()
    finding_count = 0
    for raw_dimension in dimensions:
        if not isinstance(raw_dimension, dict):
            raise VerificationError("invalid_report", "A report dimension is invalid.")
        key = _safe_text(raw_dimension.get("key"), field_name="dimension key", max_length=64)
        observed_dimension_keys.add(key)
        _integer(raw_dimension.get("score"), field_name="dimension score")
        findings = raw_dimension.get("findings")
        if not isinstance(findings, list) or not findings:
            raise VerificationError("invalid_report", "Every dimension must contain findings.")
        for finding in findings:
            if not isinstance(finding, dict):
                raise VerificationError("invalid_report", "A report finding is invalid.")
            _safe_text(finding.get("id"), field_name="finding id", max_length=64)
            _safe_text(finding.get("severity"), field_name="finding severity", max_length=16)
            _safe_text(finding.get("text"), field_name="finding text", max_length=8_000)
            _safe_text(finding.get("model_answer"), field_name="model answer", max_length=8_000)
            _safe_text(finding.get("drill_category"), field_name="drill category", max_length=128)
            refs = finding.get("refs")
            if not isinstance(refs, list) or not refs:
                raise VerificationError(
                    "missing_playable_reference",
                    "A report finding has no playable reference.",
                )
            for ref in refs:
                register_reference(ref, context="A report finding")
            finding_count += 1
    if observed_dimension_keys != _DIMENSION_KEYS:
        raise VerificationError("invalid_report", "The report dimensions do not match the rubric.")

    traps = report.get("traps")
    if not isinstance(traps, list) or not traps:
        raise VerificationError("invalid_report", "The report has no trap evidence.")
    for trap in traps:
        if not isinstance(trap, dict):
            raise VerificationError("invalid_report", "A report trap is invalid.")
        for field_name in ("id", "detail", "applicant_statement", "case_file_statement"):
            _safe_text(trap.get(field_name), field_name=f"trap {field_name}", max_length=8_000)
        outcome = _safe_text(trap.get("outcome"), field_name="trap outcome", max_length=32)
        if outcome not in _TRAP_OUTCOMES:
            raise VerificationError("invalid_report", "A report trap outcome is invalid.")
        refs = trap.get("refs")
        if not isinstance(refs, list):
            raise VerificationError("invalid_report", "A report trap reference list is invalid.")
        if outcome != "not_observed" and not refs:
            raise VerificationError(
                "missing_playable_reference", "A report trap has no playable reference."
            )
        for ref in refs:
            register_reference(ref, context="A report trap")

    key_moments = report.get("key_moments")
    if not isinstance(key_moments, list) or not key_moments:
        raise VerificationError("invalid_report", "The report has no key moments.")
    for moment in key_moments:
        if not isinstance(moment, dict):
            raise VerificationError("invalid_report", "A report key moment is invalid.")
        _safe_text(moment.get("type"), field_name="key moment type", max_length=64)
        _safe_text(moment.get("text"), field_name="key moment text", max_length=8_000)
        register_reference(moment.get("ref"), context="A report key moment")

    if set(citations) != set(audio_refs):
        raise VerificationError(
            "reference_map_mismatch",
            "The audio reference map does not exactly match report citations.",
        )
    return ReportContract(
        session_id=expected_session_id,
        schema_version=schema_version,
        readiness_score=readiness_score,
        band=band,
        verdict_outcome=verdict_outcome,
        dimensions=len(dimensions),
        findings=finding_count,
        traps=len(traps),
        key_moments=len(key_moments),
        audio_refs=audio_refs,
    )


def _decode_wav(
    payload: bytes,
    *,
    expected_duration_ms: int,
    duration_tolerance_ms: int,
) -> tuple[int, int, str]:
    try:
        with wave.open(io.BytesIO(payload), "rb") as wav_file:
            channels = wav_file.getnchannels()
            sample_width = wav_file.getsampwidth()
            sample_rate = wav_file.getframerate()
            frame_count = wav_file.getnframes()
            compression = wav_file.getcomptype()
            frames = wav_file.readframes(frame_count)
    except Exception:
        raise VerificationError(
            "invalid_audio_wav", "An audio endpoint did not return a valid WAV."
        ) from None
    if channels != 1 or compression != "NONE" or sample_width != 2 or sample_rate <= 0:
        raise VerificationError("invalid_audio_format", "Report audio must be mono PCM16 WAV.")
    if len(frames) != frame_count * sample_width:
        raise VerificationError("invalid_audio_wav", "A report WAV is truncated.")
    actual_duration_ms = round(frame_count * 1_000 / sample_rate)
    if abs(actual_duration_ms - expected_duration_ms) > duration_tolerance_ms:
        raise VerificationError(
            "audio_duration_mismatch", "A report WAV duration does not match its ref."
        )
    if not frames:
        raise VerificationError("silent_audio", "A report WAV contains no audio frames.")
    sample_count = len(frames) // 2
    sum_squares = 0
    peak = 0
    for (sample,) in struct.iter_unpack("<h", frames):
        magnitude = abs(sample)
        peak = max(peak, magnitude)
        sum_squares += sample * sample
    rms = math.sqrt(sum_squares / sample_count)
    if peak < 2 or rms < 1.0:
        raise VerificationError("silent_audio", "A report WAV is silent.")
    return actual_duration_ms, sample_rate, hashlib.sha256(payload).hexdigest()


async def verify_audio_references(
    *,
    origin: str,
    token: str,
    audio_refs: Mapping[str, AudioReferenceSpec],
    requester: HttpRequester,
    duration_tolerance_ms: int,
) -> AudioVerification:
    total_duration_ms = 0
    sample_rates: set[int] = set()
    span_hashes: dict[tuple[str, int, int], str] = {}
    for audio_ref_id in sorted(audio_refs):
        reference = audio_refs[audio_ref_id]
        status, payload, headers = await _request(
            requester,
            method="GET",
            url=_api_url(origin, reference.path),
            token=token,
            max_response_bytes=_MAX_AUDIO_BYTES,
        )
        if status != 200:
            raise VerificationError("audio_endpoint_failed", "A report audio endpoint failed.")
        content_type = headers.get("content-type", "").split(";", 1)[0].strip().casefold()
        if content_type != "audio/wav":
            raise VerificationError(
                "audio_type_mismatch", "A report audio endpoint has the wrong type."
            )
        duration_ms, sample_rate, digest = _decode_wav(
            payload,
            expected_duration_ms=reference.end_ms - reference.start_ms,
            duration_tolerance_ms=duration_tolerance_ms,
        )
        previous_digest = span_hashes.get(reference.span)
        if previous_digest is not None and previous_digest != digest:
            raise VerificationError(
                "duplicate_audio_mismatch",
                "Duplicate audio spans returned different WAV data.",
            )
        span_hashes[reference.span] = digest
        total_duration_ms += duration_ms
        sample_rates.add(sample_rate)
    return AudioVerification(
        count=len(audio_refs),
        total_duration_ms=total_duration_ms,
        sample_rates_hz=tuple(sorted(sample_rates)),
    )


async def _load_identity(*, origin: str, token: str, requester: HttpRequester) -> AuthIdentity:
    status, payload, _ = await _request(
        requester,
        method="GET",
        url=_api_url(origin, "/api/auth/me"),
        token=token,
        max_response_bytes=_MAX_JSON_BYTES,
    )
    if status != 200:
        raise VerificationError("authentication_failed", "Authenticated identity lookup failed.")
    identity = _json_object(payload, code="invalid_identity_response")
    user_id = _safe_text(identity.get("user_id"), field_name="user_id", max_length=64)
    org_id = _safe_text(identity.get("org_id"), field_name="org_id", max_length=64)
    return AuthIdentity(user_id=user_id, org_id=org_id)


async def _wait_for_report(
    *,
    origin: str,
    session_id: str,
    token: str,
    requester: HttpRequester,
    sleeper: AsyncSleeper,
    poll_interval_seconds: float,
    max_wait_seconds: float,
    retry_delayed_report: bool,
) -> int:
    deadline = time.monotonic() + max_wait_seconds
    polls = 0
    retried = False
    path = f"/api/interview-sessions/{quote(session_id, safe='')}"
    while True:
        polls += 1
        status, payload, _ = await _request(
            requester,
            method="GET",
            url=_api_url(origin, path),
            token=token,
            max_response_bytes=_MAX_JSON_BYTES,
        )
        if status != 200:
            raise VerificationError("session_status_failed", "Session status lookup failed.")
        snapshot = _json_object(payload, code="invalid_session_status")
        if snapshot.get("session_id") != session_id:
            raise VerificationError(
                "report_identity_mismatch", "The session status identity changed."
            )
        report_status = snapshot.get("report_status")
        if snapshot.get("report_ready") is True and report_status == "ready":
            return polls
        if report_status == "failed" or snapshot.get("status") == "failed":
            raise VerificationError("report_failed", "The report entered a failed state.")
        if report_status == "delayed" and retry_delayed_report and not retried:
            retry_path = f"/api/reports/{quote(session_id, safe='')}/retry"
            retry_status, _, _ = await _request(
                requester,
                method="POST",
                url=_api_url(origin, retry_path),
                token=token,
                max_response_bytes=_MAX_JSON_BYTES,
                body=b"{}",
            )
            if retry_status not in {200, 202, 409}:
                raise VerificationError("report_retry_failed", "The delayed report retry failed.")
            retried = True
        if time.monotonic() >= deadline:
            raise VerificationError("report_timeout", "The report did not become ready in time.")
        await sleeper(poll_interval_seconds)


async def _fetch_ready_report(
    *,
    origin: str,
    session_id: str,
    token: str,
    requester: HttpRequester,
    sleeper: AsyncSleeper,
) -> dict[str, Any]:
    path = f"/api/reports/{quote(session_id, safe='')}"
    for attempt in range(3):
        status, payload, _ = await _request(
            requester,
            method="GET",
            url=_api_url(origin, path),
            token=token,
            max_response_bytes=_MAX_JSON_BYTES,
        )
        if status == 200:
            return _json_object(payload, code="invalid_report_response")
        if status not in {409, 429, 500, 502, 503, 504} or attempt == 2:
            raise VerificationError("report_endpoint_failed", "The ready report endpoint failed.")
        await sleeper(0.25)
    raise AssertionError("unreachable")


def _asyncpg_url(database_url: str) -> str:
    return database_url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _nonnegative_db_integer(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise VerificationError("invalid_database_evidence", "Database evidence is invalid.")
    return value


async def load_database_evidence(
    database_url: str,
    *,
    session_id: str,
    identity: AuthIdentity,
    connector: Callable[[str], Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    """Load tenant- and owner-scoped report evidence without returning identity data."""

    if connector is None:
        try:
            import asyncpg
        except ModuleNotFoundError:
            raise VerificationError(
                "database_dependency_missing",
                "asyncpg is required for database evidence.",
            ) from None
        connector = asyncpg.connect
    try:
        connection = await connector(_asyncpg_url(database_url))
        try:
            session = await connection.fetchrow(
                """
                SELECT id, status, ended_at
                FROM interview_sessions
                WHERE id = $1 AND org_id = $2 AND user_id = $3
                """,
                session_id,
                identity.org_id,
                identity.user_id,
            )
            report = await connection.fetchrow(
                """
                SELECT status, schema_version, ready_at
                FROM reports
                WHERE session_id = $1 AND org_id = $2 AND user_id = $3
                """,
                session_id,
                identity.org_id,
                identity.user_id,
            )
            invocations = await connection.fetch(
                """
                SELECT provider, model_id, status, latency_ms,
                       input_tokens, output_tokens, cost_microusd
                FROM ai_invocations
                WHERE session_id = $1 AND org_id = $2 AND user_id = $3 AND role = 'judge'
                ORDER BY created_at, id
                """,
                session_id,
                identity.org_id,
                identity.user_id,
            )
        finally:
            await connection.close()
    except VerificationError:
        raise
    except Exception:
        raise VerificationError(
            "database_query_failed", "Persisted evidence lookup failed."
        ) from None
    if session is None or report is None:
        raise VerificationError(
            "database_evidence_missing", "Tenant-scoped report evidence is missing."
        )
    session_row = dict(session)
    report_row = dict(report)
    if (
        session_row.get("status") not in {"completed", "partial"}
        or report_row.get("status") != "ready"
    ):
        raise VerificationError("database_status_mismatch", "Persisted report status is not ready.")
    if report_row.get("schema_version") != "report.v1":
        raise VerificationError(
            "database_status_mismatch", "Persisted report schema is unsupported."
        )
    ended_at = session_row.get("ended_at")
    ready_at = report_row.get("ready_at")
    latency_ms: int | None = None
    if isinstance(ended_at, datetime) and isinstance(ready_at, datetime):
        latency_ms = round((ready_at - ended_at).total_seconds() * 1_000)
        if latency_ms < 0:
            raise VerificationError(
                "invalid_database_evidence", "Persisted report latency is invalid."
            )
        if latency_ms > 180_000:
            raise VerificationError(
                "report_latency_exceeded",
                "Persisted end-to-ready report latency exceeded 180 seconds.",
            )
    invocation_summaries: list[dict[str, Any]] = []
    for raw in invocations:
        row = dict(raw)
        invocation_summaries.append(
            {
                "provider": _safe_label(row.get("provider"), field_name="provider", max_length=64),
                "model": _safe_label(row.get("model_id"), field_name="model", max_length=255),
                "status": _safe_label(row.get("status"), field_name="status", max_length=32),
                "latency_ms": _nonnegative_db_integer(row.get("latency_ms")),
                "input_tokens": _nonnegative_db_integer(row.get("input_tokens")),
                "output_tokens": _nonnegative_db_integer(row.get("output_tokens")),
                "cost_microusd": _nonnegative_db_integer(row.get("cost_microusd")),
            }
        )
    if not invocation_summaries or not any(
        item["status"] == "succeeded" for item in invocation_summaries
    ):
        raise VerificationError(
            "database_invocation_missing",
            "No successful tenant-scoped judge invocation was found.",
        )
    return {
        "session_status": session_row["status"],
        "report_status": report_row["status"],
        "end_to_ready_ms": latency_ms,
        "judge_invocation_count": len(invocation_summaries),
        "judge_invocations": invocation_summaries,
    }


def _secret_values(environment: Mapping[str, str], token_override: str | None) -> tuple[str, ...]:
    values = [
        value
        for name, value in environment.items()
        if value and len(value) >= 4 and any(part in name.upper() for part in _SECRET_NAME_PARTS)
    ]
    if token_override and len(token_override.strip()) >= 4:
        values.append(token_override.strip())
    return tuple(dict.fromkeys(values))


def render_safe_json(payload: Mapping[str, object], *, secrets: Sequence[str] = ()) -> str:
    rendered = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    if "\n" in rendered or any(secret and secret in rendered for secret in secrets):
        raise VerificationError(
            "unsafe_output", "Structured output failed the secret-safety check."
        )
    return rendered


async def verify_m3_report(
    *,
    base_url: str,
    session_id: str,
    environment: Mapping[str, str],
    token_override: str | None = None,
    requester: HttpRequester | None = None,
    sleeper: AsyncSleeper = asyncio.sleep,
    poll_interval_seconds: float = 1.0,
    max_wait_seconds: float = 90.0,
    duration_tolerance_ms: int = 75,
    retry_delayed_report: bool = True,
    database_connector: Callable[[str], Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    """Run the complete authenticated M3 gate and return an allow-listed summary."""

    if _SESSION_ID_RE.fullmatch(session_id.strip()) is None:
        raise VerificationError("invalid_session_id", "The session ID is invalid.")
    session_id = session_id.strip()
    if poll_interval_seconds < 0 or max_wait_seconds <= 0 or duration_tolerance_ms < 0:
        raise VerificationError("invalid_options", "Verifier timing options are invalid.")
    origin = _safe_origin(base_url)
    try:
        token = await resolve_harness_id_token(environment, token_override=token_override)
    except Exception:
        raise VerificationError(
            "authentication_failed", "Firebase authentication failed."
        ) from None
    http = requester or _request_endpoint
    identity = await _load_identity(origin=origin, token=token, requester=http)
    poll_count = await _wait_for_report(
        origin=origin,
        session_id=session_id,
        token=token,
        requester=http,
        sleeper=sleeper,
        poll_interval_seconds=poll_interval_seconds,
        max_wait_seconds=max_wait_seconds,
        retry_delayed_report=retry_delayed_report,
    )
    report = await _fetch_ready_report(
        origin=origin,
        session_id=session_id,
        token=token,
        requester=http,
        sleeper=sleeper,
    )
    contract = validate_report_document(report, expected_session_id=session_id)
    audio = await verify_audio_references(
        origin=origin,
        token=token,
        audio_refs=contract.audio_refs,
        requester=http,
        duration_tolerance_ms=duration_tolerance_ms,
    )
    summary: dict[str, Any] = {
        "event": "m3_report_verified",
        "session_id": session_id,
        "report_status": "ready",
        "schema_version": contract.schema_version,
        "readiness_score": contract.readiness_score,
        "band": contract.band,
        "verdict_outcome": contract.verdict_outcome,
        "dimension_count": contract.dimensions,
        "finding_count": contract.findings,
        "trap_count": contract.traps,
        "key_moment_count": contract.key_moments,
        "audio": {
            "reference_count": audio.count,
            "total_duration_ms": audio.total_duration_ms,
            "sample_rates_hz": list(audio.sample_rates_hz),
            "mono_pcm16": True,
            "all_non_silent": True,
        },
        "status_poll_count": poll_count,
    }
    database_url = environment.get("DATABASE_URL", "").strip()
    if database_url:
        summary["database"] = await load_database_evidence(
            database_url,
            session_id=session_id,
            identity=identity,
            connector=database_connector,
        )
    render_safe_json(summary, secrets=_secret_values(environment, token_override))
    return summary


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=(
            "Authentication uses VISAVOICE_TEST_EMAIL, VISAVOICE_TEST_PASSWORD, and "
            "FIREBASE_WEB_API_KEY. Programmatic callers may pass token_override; tokens are "
            "intentionally not accepted as CLI arguments."
        ),
    )
    parser.add_argument("session_id")
    parser.add_argument("--base-url", default=os.environ.get("PUBLIC_BASE_URL", ""))
    parser.add_argument("--poll-interval-seconds", type=float, default=1.0)
    parser.add_argument("--max-wait-seconds", type=float, default=90.0)
    parser.add_argument("--duration-tolerance-ms", type=int, default=75)
    parser.add_argument("--no-retry-delayed", action="store_true")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)
    secrets = _secret_values(os.environ, None)
    try:
        result = asyncio.run(
            verify_m3_report(
                base_url=args.base_url,
                session_id=args.session_id,
                environment=os.environ,
                poll_interval_seconds=args.poll_interval_seconds,
                max_wait_seconds=args.max_wait_seconds,
                duration_tolerance_ms=args.duration_tolerance_ms,
                retry_delayed_report=not args.no_retry_delayed,
            )
        )
        print(render_safe_json(result, secrets=secrets))
    except Exception as exc:
        code = exc.code if isinstance(exc, VerificationError) else "unexpected_failure"
        failure = {"event": "m3_report_verification_failed", "error_code": code}
        print(render_safe_json(failure, secrets=secrets), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
