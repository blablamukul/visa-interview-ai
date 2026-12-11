#!/usr/bin/env python3
"""Fetch and verify the pinned Silero and Smart Turn ONNX weights."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.app.realtime.turn_taking import ensure_model_files

logging.basicConfig(level=logging.INFO, format="%(message)s")


def main() -> int:
    paths = ensure_model_files(include_smart_turn=True, allow_download=True)
    for filename, path in sorted(paths.items()):
        print(f"verified {filename} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
