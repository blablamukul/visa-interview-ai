"""Checksum-pinned ONNX model resolution for mandatory local turn-taking."""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ModelSpec:
    filename: str
    url: str
    sha256: str
    size_bytes: int


SILERO_MODEL = ModelSpec(
    filename="silero_vad.onnx",
    url=(
        "https://raw.githubusercontent.com/snakers4/silero-vad/"
        "76e3dc408eb2a5c655c34e230d2d5459b4439daa/"
        "src/silero_vad/data/silero_vad.onnx"
    ),
    sha256="1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3",
    size_bytes=2_327_524,
)
SMART_TURN_MODEL = ModelSpec(
    filename="smart-turn-v3.2-cpu.onnx",
    url=(
        "https://huggingface.co/pipecat-ai/smart-turn-v3/resolve/"
        "f766f81d3cfdf7737ac64aad813d91bbfd56bf93/"
        "smart-turn-v3.2-cpu.onnx"
    ),
    sha256="2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f",
    size_bytes=8_679_182,
)

_DEFAULT_MODEL_DIR = Path(__file__).resolve().parent / "data"
_download_lock = threading.Lock()


class ModelIntegrityError(RuntimeError):
    pass


def resolve_model_dir() -> Path:
    configured = os.environ.get("TURN_TAKING_MODEL_DIR", "").strip()
    return Path(configured) if configured else _DEFAULT_MODEL_DIR


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_model_file(path: Path, spec: ModelSpec) -> None:
    """Reject missing, truncated, or substituted model weights."""

    if not path.is_file():
        raise FileNotFoundError(f"turn-taking model missing: {path}")
    actual_size = path.stat().st_size
    if actual_size != spec.size_bytes:
        raise ModelIntegrityError(
            f"{spec.filename} size mismatch: expected {spec.size_bytes}, got {actual_size}"
        )
    actual_sha256 = _sha256(path)
    if actual_sha256 != spec.sha256:
        raise ModelIntegrityError(
            f"{spec.filename} SHA-256 mismatch: expected {spec.sha256}, got {actual_sha256}"
        )


def _download_verified(spec: ModelSpec, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(
        spec.url,
        headers={"User-Agent": "visavoice-turn-taking-model-fetch/1"},
    )
    temporary_path: Path | None = None
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            with tempfile.NamedTemporaryFile(
                dir=destination.parent,
                prefix=f".{spec.filename}.",
                delete=False,
            ) as temporary:
                temporary_path = Path(temporary.name)
                while chunk := response.read(1 << 20):
                    temporary.write(chunk)
        assert temporary_path is not None
        verify_model_file(temporary_path, spec)
        temporary_path.replace(destination)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def ensure_model_files(
    *,
    include_smart_turn: bool,
    allow_download: bool = False,
) -> dict[str, Path]:
    """Return verified model paths, optionally fetching pinned artifacts."""

    specs = [SILERO_MODEL]
    if include_smart_turn:
        specs.append(SMART_TURN_MODEL)
    model_dir = resolve_model_dir()
    paths: dict[str, Path] = {}

    with _download_lock:
        for spec in specs:
            path = model_dir / spec.filename
            try:
                verify_model_file(path, spec)
            except (FileNotFoundError, ModelIntegrityError):
                if not allow_download:
                    raise
                logger.info("turn_taking: fetching pinned model %s", spec.filename)
                _download_verified(spec, path)
            paths[spec.filename] = path
    return paths
