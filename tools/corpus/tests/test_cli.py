from __future__ import annotations

from unittest.mock import patch

import pytest
from tools.corpus.cli import _validate_refresh_preflight, build_parser, run_refresh


def test_rescrub_parser_accepts_database_url() -> None:
    parsed = build_parser().parse_args(
        ["rescrub", "--database-url", "postgresql+asyncpg://localhost/visavoice"]
    )

    assert parsed.command == "rescrub"
    assert parsed.database_url == "postgresql+asyncpg://localhost/visavoice"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--max-extractions", "1"],
        ["--concurrency", "1"],
        ["--max-extractions", "2", "--concurrency", "1"],
        ["--max-extractions", "1", "--concurrency", "2"],
        ["--cached-content-name", "   "],
    ],
)
async def test_run_refresh_rejects_scaled_extraction_without_cached_content(
    arguments: list[str],
) -> None:
    parsed = build_parser().parse_args(["refresh", *arguments])

    with patch("tools.corpus.cli.Settings") as settings:
        with pytest.raises(
            RuntimeError,
            match=r"--cached-content-name.*--max-extractions 1 --concurrency 1",
        ):
            await run_refresh(parsed)

    settings.assert_not_called()


@pytest.mark.parametrize(
    "arguments",
    [
        ["--max-extractions", "1", "--concurrency", "1"],
        ["--cached-content-name", "cachedContents/corpus-shared"],
        ["--cached-content-name", "cachedContents/corpus-shared", "--concurrency", "64"],
        ["--skip-extraction"],
    ],
)
def test_refresh_preflight_allows_smoke_cached_and_skip_modes(arguments: list[str]) -> None:
    parsed = build_parser().parse_args(["refresh", *arguments])

    _validate_refresh_preflight(parsed)
