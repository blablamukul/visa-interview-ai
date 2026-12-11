"""Async factory for verified, shared local turn-taking models."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

from backend.app.realtime.turn_taking.engine import LocalTurnEngine
from backend.app.realtime.turn_taking.model_files import (
    SILERO_MODEL,
    SMART_TURN_MODEL,
    ensure_model_files,
)
from backend.app.realtime.turn_taking.silero import load_silero_model
from backend.app.realtime.turn_taking.smart_turn import load_smart_turn_model


def _load_shared_models(
    *,
    include_smart_turn: bool,
    allow_download: bool,
) -> tuple[Any, Any | None]:
    paths = ensure_model_files(
        include_smart_turn=include_smart_turn,
        allow_download=allow_download,
    )
    silero_model = load_silero_model(paths[SILERO_MODEL.filename])
    smart_turn_model = (
        load_smart_turn_model(paths[SMART_TURN_MODEL.filename]) if include_smart_turn else None
    )
    return silero_model, smart_turn_model


async def preload_turn_taking_models(
    *,
    include_smart_turn: bool = True,
    allow_download: bool = False,
) -> dict[str, Any]:
    """Verify and load both process-wide ONNX sessions before serving."""

    started = time.monotonic()
    await asyncio.to_thread(
        _load_shared_models,
        include_smart_turn=include_smart_turn,
        allow_download=allow_download,
    )
    return {
        "load_ms": int((time.monotonic() - started) * 1000),
        "silero_loaded": True,
        "smart_turn_loaded": include_smart_turn,
        "local_mode_required": True,
    }


async def create_local_turn_engine(
    config: Any,
    *,
    is_assistant_speaking: Callable[[], bool],
    allow_download: bool = False,
) -> tuple[LocalTurnEngine, dict[str, Any]]:
    """Build isolated policy/VAD state around shared verified sessions."""

    if config.mode != "local":
        raise ValueError("turn-taking local mode is required")
    started = time.monotonic()
    use_smart_turn = bool(config.smart_turn.enabled)
    silero_model, smart_turn_model = await asyncio.to_thread(
        _load_shared_models,
        include_smart_turn=use_smart_turn,
        allow_download=allow_download,
    )
    engine = LocalTurnEngine(
        config,
        silero_model.new_stream(),
        smart_turn_model.predict if smart_turn_model is not None else None,
        is_assistant_speaking=is_assistant_speaking,
    )
    return engine, {
        "load_ms": int((time.monotonic() - started) * 1000),
        "smart_turn_enabled": use_smart_turn,
        "local_mode_required": True,
    }
