"""Silero VAD v5 ONNX wrapper with per-session recurrent state."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Protocol

import numpy as np

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
CHUNK_SAMPLES = 512
_CONTEXT_SAMPLES = 64


class _SileroRunner(Protocol):
    def run(
        self,
        audio_with_context: np.ndarray,
        state: np.ndarray,
    ) -> tuple[float, np.ndarray]: ...


class SileroModel:
    """Process-wide ONNX session shared safely by all realtime sessions."""

    def __init__(self, model_path: Path) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.inter_op_num_threads = 1
        options.intra_op_num_threads = 1
        self._session = ort.InferenceSession(
            str(model_path),
            providers=["CPUExecutionProvider"],
            sess_options=options,
        )
        self._sample_rate = np.array(SAMPLE_RATE, dtype=np.int64)

    def run(
        self,
        audio_with_context: np.ndarray,
        state: np.ndarray,
    ) -> tuple[float, np.ndarray]:
        probability, next_state = self._session.run(
            None,
            {
                "input": audio_with_context,
                "state": state,
                "sr": self._sample_rate,
            },
        )
        return float(probability[0][0]), next_state

    def new_stream(self) -> SileroStream:
        return SileroStream(self)


class SileroStream:
    """Per-session stateful stream accepting one 512-sample PCM16 frame."""

    def __init__(self, model: _SileroRunner) -> None:
        self._model = model
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, _CONTEXT_SAMPLES), dtype=np.float32)

    def probability(self, frame_pcm16: bytes) -> float:
        samples = np.frombuffer(frame_pcm16, dtype=np.int16)
        if samples.size != CHUNK_SAMPLES:
            raise ValueError(
                f"SileroStream expects {CHUNK_SAMPLES}-sample frames, got {samples.size}"
            )
        audio = (samples.astype(np.float32) / 32768.0).reshape(1, -1)
        audio_with_context = np.concatenate([self._context, audio], axis=1)
        probability, self._state = self._model.run(audio_with_context, self._state)
        self._context = audio_with_context[:, -_CONTEXT_SAMPLES:]
        return probability


_load_lock = threading.Lock()
_shared_model: SileroModel | None = None
_shared_model_path: Path | None = None


def load_silero_model(model_path: Path) -> SileroModel:
    """Load the process-wide model once and return its shared ONNX session."""

    global _shared_model, _shared_model_path
    resolved = model_path.resolve()
    with _load_lock:
        if _shared_model is None:
            _shared_model = SileroModel(resolved)
            _shared_model_path = resolved
            logger.info("turn_taking: Silero VAD model loaded from %s", resolved)
        elif _shared_model_path != resolved:
            raise RuntimeError(
                "Silero VAD is already loaded from a different path; "
                "restart the process to change it"
            )
        return _shared_model
