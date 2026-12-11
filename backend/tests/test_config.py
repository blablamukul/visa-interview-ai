from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.app.config import Settings


@pytest.mark.parametrize("scheme", ["postgres://", "postgresql://"])
def test_settings_normalize_postgres_urls_to_asyncpg(scheme: str) -> None:
    settings = Settings(database_url=f"{scheme}user:pass@db/visavoice")

    assert settings.database_url == "postgresql+asyncpg://user:pass@db/visavoice"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("database_url", "sqlite:///visavoice.db"),
        ("database_url", "postgresql+psycopg://user:pass@db/visavoice"),
        ("redis_url", "http://redis:6379"),
    ],
)
def test_settings_reject_unsupported_dependency_urls(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        Settings(**{field: value})


def test_settings_default_to_operational_azure_mini_role() -> None:
    assert Settings().azure_realtime_role == "realtime_mini"


def test_settings_reject_unknown_azure_realtime_role() -> None:
    with pytest.raises(ValidationError):
        Settings(azure_realtime_role="unknown")
