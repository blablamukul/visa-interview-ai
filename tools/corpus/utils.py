from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    )


def stable_sha256(value: Any) -> str:
    payload = value if isinstance(value, str) else canonical_json(value)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def stable_id(prefix: str, *parts: Any, digest_length: int = 32) -> str:
    digest = stable_sha256(parts)[:digest_length]
    value = f"{prefix}{digest}"
    if len(value) > 64:
        raise ValueError("Stable corpus IDs must fit in varchar(64).")
    return value


def parse_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, (int, float)):
        parsed = datetime.fromtimestamp(float(value), tz=UTC)
    elif isinstance(value, str):
        candidate = value.strip().replace("Z", "+00:00")
        parsed = datetime.fromisoformat(candidate)
    else:
        raise TypeError(f"Unsupported datetime value: {type(value).__name__}")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def parse_date(value: Any) -> date:
    if isinstance(value, datetime):
        return parse_datetime(value).date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        candidate = value.strip()
        if len(candidate) >= 10:
            return date.fromisoformat(candidate[:10])
    raise TypeError(f"Unsupported date value: {value!r}")


def slugify(value: str, *, max_length: int = 48) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return normalized[:max_length].rstrip("-") or "item"


def _json_default(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"Cannot serialize {type(value).__name__}")
