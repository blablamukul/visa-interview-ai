from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def test_alembic_has_one_short_m35_head() -> None:
    config = Config(BACKEND_ROOT / "alembic.ini")
    script = ScriptDirectory.from_config(config)

    assert script.get_heads() == ["0008_m35_ds160"]
    assert len(script.get_current_head() or "") <= 32
    assert script.get_revision("0008_m35_ds160").down_revision == ("0007_m35_conflict_exposure")
