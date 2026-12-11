#!/usr/bin/env python3
"""Measure provider connect and first-audio latency from a Cloud Run job.

Only deployment names, timings, and sanitized provider errors are emitted.
Credentials stay in environment variables populated from Secret Manager.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

DEFAULT_GEMINI_MODEL = "gemini-3.1-flash-live-preview"
AZURE_REALTIME_ROLES = (
    "realtime_default",
    "realtime_mini",
    "realtime_alternate",
)


@dataclass(frozen=True)
class ProbeResult:
    provider: str
    deployment: str
    attempt: int
    status: str
    connect_ms: float | None = None
    first_audio_ms: float | None = None
    total_to_first_audio_ms: float | None = None
    error_code: str | None = None
    error_message: str | None = None


class ProviderProbeError(RuntimeError):
    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


def resolve_azure_realtime_deployments(value: str | Mapping[str, Any]) -> tuple[str, ...]:
    payload: Any = json.loads(value) if isinstance(value, str) else value
    if not isinstance(payload, Mapping):
        raise ValueError("Azure deployment mapping must be an object")
    roles = payload.get("roles")
    if not isinstance(roles, Mapping):
        roles = payload
    deployments: list[str] = []
    for role in AZURE_REALTIME_ROLES:
        deployment = roles.get(role)
        if not isinstance(deployment, str) or not deployment.strip():
            raise ValueError(f"Azure deployment mapping is missing {role}")
        normalized = deployment.strip()
        if normalized not in deployments:
            deployments.append(normalized)
    return tuple(deployments)


def _azure_url(endpoint: str, deployment: str) -> str:
    parsed = urlsplit(endpoint.strip())
    if parsed.scheme not in {"https", "wss"} or not parsed.netloc:
        raise ValueError("AZURE_OPENAI_ENDPOINT must be an https or wss URL")
    return urlunsplit(
        (
            "wss",
            parsed.netloc,
            "/openai/v1/realtime",
            f"model={quote(deployment, safe='')}",
            "",
        )
    )


def _sanitize_error(message: str, *secret_values: str) -> str:
    sanitized = message.replace("\n", " ").replace("\r", " ")
    for value in secret_values:
        if value:
            sanitized = sanitized.replace(value, "[redacted]")
    return " ".join(sanitized.split())[:500]


def describe_probe_error(exc: BaseException) -> tuple[str | None, str]:
    code = exc.code if isinstance(exc, ProviderProbeError) else None
    message = str(exc)
    response = getattr(exc, "response", None)
    body = getattr(response, "body", None)
    if isinstance(body, (bytes, bytearray)):
        body = bytes(body).decode("utf-8", errors="replace")
    if isinstance(body, str) and body.strip():
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, Mapping):
            error = payload.get("error")
            if isinstance(error, Mapping):
                raw_code = error.get("code")
                raw_message = error.get("message")
                if isinstance(raw_code, str) and raw_code:
                    code = raw_code
                if isinstance(raw_message, str) and raw_message:
                    message = raw_message
    return code, message


def _error_result(
    *,
    provider: str,
    deployment: str,
    attempt: int,
    exc: BaseException,
    secrets: tuple[str, ...],
) -> ProbeResult:
    code, raw_message = describe_probe_error(exc)
    message = _sanitize_error(raw_message, *secrets)
    unsupported = "operationnotsupported" in f"{code or ''} {message}".replace(" ", "").lower()
    return ProbeResult(
        provider=provider,
        deployment=deployment,
        attempt=attempt,
        status="unsupported" if unsupported else "error",
        error_code=code,
        error_message=message or exc.__class__.__name__,
    )


async def probe_gemini(
    *,
    api_key: str,
    model: str,
    attempt: int,
    timeout_seconds: float,
) -> ProbeResult:
    try:
        from google import genai
    except ModuleNotFoundError as exc:  # pragma: no cover - container dependency gate
        return _error_result(
            provider="gemini",
            deployment=model,
            attempt=attempt,
            exc=exc,
            secrets=(api_key,),
        )

    client = genai.Client(api_key=api_key)
    context_manager = client.aio.live.connect(
        model=model,
        config={
            "response_modalities": ["AUDIO"],
            "system_instruction": {"parts": [{"text": "Return one short spoken response."}]},
            "speech_config": {"voice_config": {"prebuilt_voice_config": {"voice_name": "Kore"}}},
            "realtime_input_config": {
                "automatic_activity_detection": {"disabled": True},
                "turn_coverage": "TURN_INCLUDES_ONLY_ACTIVITY",
            },
        },
    )
    session: Any | None = None
    connect_started = time.perf_counter()
    try:
        async with asyncio.timeout(timeout_seconds):
            session = await context_manager.__aenter__()
            connected_at = time.perf_counter()
            request_started = time.perf_counter()
            await session.send_client_content(
                turns={"role": "user", "parts": [{"text": "Say only: ready."}]},
                turn_complete=True,
            )
            first_audio_at: float | None = None
            async for message in session.receive():
                server_content = getattr(message, "server_content", None)
                model_turn = getattr(server_content, "model_turn", None)
                for part in getattr(model_turn, "parts", None) or ():
                    inline_data = getattr(part, "inline_data", None)
                    if getattr(inline_data, "data", None):
                        first_audio_at = time.perf_counter()
                        break
                if first_audio_at is not None:
                    break
            if first_audio_at is None:
                raise ProviderProbeError("Gemini response completed without audio")
        return ProbeResult(
            provider="gemini",
            deployment=model,
            attempt=attempt,
            status="ok",
            connect_ms=round((connected_at - connect_started) * 1_000, 1),
            first_audio_ms=round((first_audio_at - request_started) * 1_000, 1),
            total_to_first_audio_ms=round((first_audio_at - connect_started) * 1_000, 1),
        )
    except BaseException as exc:
        return _error_result(
            provider="gemini",
            deployment=model,
            attempt=attempt,
            exc=exc,
            secrets=(api_key,),
        )
    finally:
        if session is not None:
            try:
                await context_manager.__aexit__(None, None, None)
            except Exception:
                pass
        close = getattr(client, "close", None)
        if callable(close):
            close()


async def _azure_receive(connection: Any) -> Mapping[str, Any]:
    raw = await connection.recv()
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    payload = json.loads(raw)
    if not isinstance(payload, Mapping):
        raise ProviderProbeError("Azure returned a non-object event")
    if payload.get("type") == "error":
        error = payload.get("error")
        error_payload = error if isinstance(error, Mapping) else {}
        raise ProviderProbeError(
            str(error_payload.get("message") or "Azure realtime error"),
            code=str(error_payload.get("code") or "") or None,
        )
    return payload


async def probe_azure(
    *,
    endpoint: str,
    api_key: str,
    deployment: str,
    attempt: int,
    timeout_seconds: float,
) -> ProbeResult:
    try:
        import websockets
    except ModuleNotFoundError as exc:  # pragma: no cover - container dependency gate
        return _error_result(
            provider="azure",
            deployment=deployment,
            attempt=attempt,
            exc=exc,
            secrets=(api_key, endpoint),
        )

    connection: Any | None = None
    connect_started = time.perf_counter()
    try:
        async with asyncio.timeout(timeout_seconds):
            connection = await websockets.connect(
                _azure_url(endpoint, deployment),
                additional_headers={"api-key": api_key},
                max_size=None,
                open_timeout=timeout_seconds,
                close_timeout=5,
                ping_interval=20,
                ping_timeout=20,
            )
            created = await _azure_receive(connection)
            if created.get("type") != "session.created":
                raise ProviderProbeError("Azure did not create a realtime session")
            await connection.send(
                json.dumps(
                    {
                        "type": "session.update",
                        "session": {
                            "type": "realtime",
                            "instructions": "Return one short spoken response.",
                            "output_modalities": ["audio"],
                            "audio": {
                                "input": {
                                    "format": {"type": "audio/pcm", "rate": 24_000},
                                    "turn_detection": None,
                                },
                                "output": {
                                    "format": {"type": "audio/pcm", "rate": 24_000},
                                    "voice": "alloy",
                                },
                            },
                        },
                    },
                    separators=(",", ":"),
                )
            )
            while True:
                updated = await _azure_receive(connection)
                if updated.get("type") == "session.updated":
                    break
            connected_at = time.perf_counter()
            await connection.send(
                json.dumps(
                    {
                        "type": "conversation.item.create",
                        "item": {
                            "type": "message",
                            "role": "user",
                            "content": [{"type": "input_text", "text": "Say only: ready."}],
                        },
                    },
                    separators=(",", ":"),
                )
            )
            request_started = time.perf_counter()
            await connection.send('{"type":"response.create"}')
            while True:
                event = await _azure_receive(connection)
                if event.get("type") == "response.output_audio.delta" and event.get("delta"):
                    first_audio_at = time.perf_counter()
                    break
        return ProbeResult(
            provider="azure",
            deployment=deployment,
            attempt=attempt,
            status="ok",
            connect_ms=round((connected_at - connect_started) * 1_000, 1),
            first_audio_ms=round((first_audio_at - request_started) * 1_000, 1),
            total_to_first_audio_ms=round((first_audio_at - connect_started) * 1_000, 1),
        )
    except BaseException as exc:
        return _error_result(
            provider="azure",
            deployment=deployment,
            attempt=attempt,
            exc=exc,
            secrets=(api_key, endpoint),
        )
    finally:
        if connection is not None:
            try:
                await connection.close()
            except Exception:
                pass


async def run_probes() -> dict[str, Any]:
    google_api_key = os.environ.get("GOOGLE_API_KEY", "")
    azure_endpoint = os.environ.get("AZURE_OPENAI_ENDPOINT", "")
    azure_api_key = os.environ.get("AZURE_OPENAI_API_KEY", "")
    azure_mapping = os.environ.get("AZURE_OPENAI_DEPLOYMENTS", "")
    missing = [
        name
        for name, value in (
            ("GOOGLE_API_KEY", google_api_key),
            ("AZURE_OPENAI_ENDPOINT", azure_endpoint),
            ("AZURE_OPENAI_API_KEY", azure_api_key),
            ("AZURE_OPENAI_DEPLOYMENTS", azure_mapping),
        )
        if not value
    ]
    if missing:
        raise RuntimeError(f"Missing required latency probe environment: {', '.join(missing)}")

    attempts = int(os.environ.get("LATENCY_PROBE_ATTEMPTS", "3"))
    timeout_seconds = float(os.environ.get("LATENCY_PROBE_TIMEOUT_SECONDS", "35"))
    gemini_model = os.environ.get("GEMINI_LIVE_MODEL", DEFAULT_GEMINI_MODEL)
    azure_deployments = resolve_azure_realtime_deployments(azure_mapping)
    results: list[ProbeResult] = []
    for attempt in range(1, attempts + 1):
        results.append(
            await probe_gemini(
                api_key=google_api_key,
                model=gemini_model,
                attempt=attempt,
                timeout_seconds=timeout_seconds,
            )
        )
        for deployment in azure_deployments:
            results.append(
                await probe_azure(
                    endpoint=azure_endpoint,
                    api_key=azure_api_key,
                    deployment=deployment,
                    attempt=attempt,
                    timeout_seconds=timeout_seconds,
                )
            )
    return {
        "schema_version": 1,
        "measured_at": datetime.now(UTC).isoformat(),
        "source_region": os.environ.get("GCP_REGION", "asia-south1"),
        "results": [asdict(result) for result in results],
    }


def main() -> None:
    payload = asyncio.run(run_probes())
    print(json.dumps(payload, separators=(",", ":"), sort_keys=True))


if __name__ == "__main__":
    main()
