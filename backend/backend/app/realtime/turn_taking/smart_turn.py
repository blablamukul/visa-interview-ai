"""Smart Turn v3.2 semantic endpointing over ONNX Runtime."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

import numpy as np

from backend.app.realtime.turn_taking.whisper_features import (
    compute_whisper_log_mel_features,
)

logger = logging.getLogger(__name__)

_MAX_SAMPLES = 16_000 * 8


class SmartTurnModel:
    def __init__(self, model_path: Path, *, cpu_count: int = 1) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.inter_op_num_threads = 1
        options.intra_op_num_threads = cpu_count
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self._session = ort.InferenceSession(
            str(model_path),
            providers=["CPUExecutionProvider"],
            sess_options=options,
        )

    def predict(self, audio_pcm16: bytes) -> tuple[float, int]:
        """Return completion probability and blocking inference time in ms."""

        started = time.monotonic()
        samples = np.frombuffer(audio_pcm16, dtype=np.int16).astype(np.float32) / 32768.0
        if samples.size > _MAX_SAMPLES:
            samples = samples[-_MAX_SAMPLES:]
        elif samples.size < _MAX_SAMPLES:
            samples = np.pad(samples, (_MAX_SAMPLES - samples.size, 0), mode="constant")
        log_mel = compute_whisper_log_mel_features(samples, do_normalize=True)
        input_features = np.expand_dims(log_mel, axis=0)
        outputs = self._session.run(None, {"input_features": input_features})
        probability = float(outputs[0][0].item())
        return probability, int((time.monotonic() - started) * 1000)


_load_lock = threading.Lock()
_shared_model: SmartTurnModel | None = None
_shared_model_path: Path | None = None


def load_smart_turn_model(model_path: Path) -> SmartTurnModel:
    """Load the process-wide Smart Turn ONNX session once."""

    global _shared_model, _shared_model_path
    resolved = model_path.resolve()
    with _load_lock:
        if _shared_model is None:
            _shared_model = SmartTurnModel(resolved)
            _shared_model_path = resolved
            logger.info("turn_taking: Smart Turn v3.2 model loaded from %s", resolved)
        elif _shared_model_path != resolved:
            raise RuntimeError(
                "Smart Turn is already loaded from a different path; "
                "restart the process to change it"
            )
        return _shared_model
