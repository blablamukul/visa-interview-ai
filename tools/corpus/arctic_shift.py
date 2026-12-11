"""Resumable, polite Arctic Shift harvesting for the VisaVoice corpus."""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .filtering import classify_post
from .pii import sanitize_record

ARCTIC_SHIFT_BASE_URL = "https://arctic-shift.photon-reddit.com"
DEFAULT_SUBREDDITS = ("f1visa", "usvisascheduling", "visas")
REDDIT_EPOCH = datetime(2005, 6, 23, tzinfo=UTC)
DEFAULT_CACHE_ROOT = Path(__file__).resolve().parent / "data"
_USER_AGENT = "VisaVoice-corpus-research/1.0 (public-interest, rate-limited)"
_MAX_RESPONSE_BYTES = 64 * 1024 * 1024
_CACHE_STATE_VERSION = 2

Requester = Callable[[str, Mapping[str, str], float], Mapping[str, Any]]


class ArcticShiftError(RuntimeError):
    """Raised when Arctic Shift cannot return a valid response after retries."""


class ArcticShiftHTTPError(ArcticShiftError):
    def __init__(self, status: int, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after

    @property
    def retryable(self) -> bool:
        # Arctic Shift occasionally emits a transient 422 for an otherwise
        # valid cursor request; replaying the identical request succeeds. Keep
        # the retry bounded by ``max_attempts`` so genuinely invalid requests
        # still fail quickly with the original status.
        return self.status in {422, 429} or 500 <= self.status < 600


@dataclass(frozen=True, slots=True)
class HarvestWindow:
    subreddit: str
    start: datetime
    end: datetime
    natural_month_end: datetime

    @property
    def key(self) -> str:
        return self.start.strftime("%Y-%m")

    @property
    def is_closed_month(self) -> bool:
        return self.end >= self.natural_month_end


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _next_month(value: datetime) -> datetime:
    if value.month == 12:
        return datetime(value.year + 1, 1, 1, tzinfo=UTC)
    return datetime(value.year, value.month + 1, 1, tzinfo=UTC)


def iter_month_windows(
    subreddit: str,
    *,
    start: datetime,
    end: datetime,
) -> Iterator[HarvestWindow]:
    """Split a time range into independently resumable calendar-month windows."""

    cursor = _as_utc(start)
    boundary = _as_utc(end)
    if boundary < cursor:
        raise ValueError("harvest end must not precede start")
    while cursor < boundary:
        month_end = _next_month(cursor)
        window_end = min(month_end, boundary)
        yield HarvestWindow(
            subreddit=subreddit,
            start=cursor,
            end=window_end,
            natural_month_end=month_end,
        )
        cursor = window_end


def _default_requester(
    url: str,
    params: Mapping[str, str],
    timeout_seconds: float,
) -> Mapping[str, Any]:
    request_url = f"{url}?{urlencode(params)}" if params else url
    request = Request(
        request_url,
        headers={"Accept": "application/json", "User-Agent": _USER_AGENT},
    )
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            payload = response.read(_MAX_RESPONSE_BYTES + 1)
    except HTTPError as error:
        retry_after: float | None = None
        raw_retry_after = error.headers.get("Retry-After") if error.headers else None
        if raw_retry_after:
            try:
                retry_after = max(float(raw_retry_after), 0.0)
            except ValueError:
                retry_after = None
        error.close()
        raise ArcticShiftHTTPError(
            error.code,
            f"Arctic Shift returned HTTP {error.code}",
            retry_after=retry_after,
        ) from error
    except (TimeoutError, URLError) as error:
        raise ArcticShiftError(f"Arctic Shift request failed: {error}") from error
    if len(payload) > _MAX_RESPONSE_BYTES:
        raise ArcticShiftError("Arctic Shift response exceeded the safety limit")
    try:
        decoded = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ArcticShiftError("Arctic Shift returned invalid JSON") from error
    if not isinstance(decoded, Mapping):
        raise ArcticShiftError("Arctic Shift response was not a JSON object")
    return decoded


class ArcticShiftClient:
    """Small synchronous client with retry/backoff and a global request cadence."""

    def __init__(
        self,
        *,
        base_url: str = ARCTIC_SHIFT_BASE_URL,
        timeout_seconds: float = 45.0,
        minimum_interval_seconds: float = 0.75,
        max_attempts: int = 5,
        initial_backoff_seconds: float = 1.0,
        maximum_backoff_seconds: float = 30.0,
        requester: Requester | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if minimum_interval_seconds < 0:
            raise ValueError("minimum_interval_seconds must be non-negative")
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.minimum_interval_seconds = minimum_interval_seconds
        self.max_attempts = max_attempts
        self.initial_backoff_seconds = initial_backoff_seconds
        self.maximum_backoff_seconds = maximum_backoff_seconds
        self._requester = requester or _default_requester
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_request_started: float | None = None
        self._rate_limit_lock = Lock()

    def _respect_rate_limit(self) -> None:
        now = self._monotonic()
        if self._last_request_started is not None:
            wait_seconds = self.minimum_interval_seconds - (now - self._last_request_started)
            if wait_seconds > 0:
                self._sleep(wait_seconds)
        self._last_request_started = self._monotonic()

    def get(self, path: str, params: Mapping[str, Any]) -> Mapping[str, Any]:
        encoded_params = {key: str(value) for key, value in params.items() if value is not None}
        last_error: BaseException | None = None
        for attempt in range(self.max_attempts):
            with self._rate_limit_lock:
                self._respect_rate_limit()
            try:
                return self._requester(
                    f"{self.base_url}/{path.lstrip('/')}",
                    encoded_params,
                    self.timeout_seconds,
                )
            except ArcticShiftHTTPError as error:
                if not error.retryable:
                    raise
                last_error = error
                requested_delay = error.retry_after
            except (ArcticShiftError, TimeoutError, URLError, OSError) as error:
                last_error = error
                requested_delay = None
            if attempt + 1 >= self.max_attempts:
                break
            exponential_delay = min(
                self.initial_backoff_seconds * (2**attempt), self.maximum_backoff_seconds
            )
            self._sleep(max(exponential_delay, requested_delay or 0.0))
        raise ArcticShiftError(
            f"Arctic Shift request failed after {self.max_attempts} attempts"
        ) from last_error

    @staticmethod
    def _data_list(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        data = payload.get("data")
        if not isinstance(data, list):
            raise ArcticShiftError("Arctic Shift response is missing a data list")
        if not all(isinstance(item, Mapping) for item in data):
            raise ArcticShiftError("Arctic Shift data list contains a non-object")
        return data

    def _get_data(self, path: str, params: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        last_error: ArcticShiftError | None = None
        for attempt in range(self.max_attempts):
            payload = self.get(path, params)
            try:
                return self._data_list(payload)
            except ArcticShiftError as error:
                last_error = error
            if attempt + 1 < self.max_attempts:
                delay = min(
                    self.initial_backoff_seconds * (2**attempt),
                    self.maximum_backoff_seconds,
                )
                self._sleep(delay)
        raise ArcticShiftError(
            f"Arctic Shift returned an invalid schema after {self.max_attempts} attempts"
        ) from last_error

    def search_posts(
        self,
        *,
        subreddit: str,
        after: int,
        before: int,
        limit: int | str = 100,
    ) -> list[Mapping[str, Any]]:
        return self._get_data(
            "/api/posts/search",
            {
                "subreddit": subreddit,
                "after": after,
                "before": before,
                "limit": limit,
                "sort": "asc",
            },
        )

    def comments_tree(self, post_id: str, *, limit: int = 25_000) -> list[Mapping[str, Any]]:
        return self._get_data(
            "/api/comments/tree",
            {"link_id": f"t3_{post_id.removeprefix('t3_')}", "limit": limit},
        )

    def comments_by_ids(self, comment_ids: Iterable[str]) -> list[Mapping[str, Any]]:
        normalized = [str(value).removeprefix("t1_") for value in comment_ids]
        if not normalized:
            return []
        if len(normalized) > 500:
            raise ValueError("Arctic Shift accepts at most 500 comment IDs per request")
        return self._get_data("/api/comments/ids", {"ids": ",".join(normalized)})


def _safe_subreddit(value: str) -> str:
    normalized = value.strip().removeprefix("r/")
    if not normalized or re.fullmatch(r"[A-Za-z0-9_]{1,64}", normalized) is None:
        raise ValueError(f"invalid subreddit name: {value!r}")
    return normalized


def _json_lines(path: Path) -> Iterator[dict[str, Any]]:
    if not path.exists():
        return
    raw_text = path.read_text(encoding="utf-8")
    lines = raw_text.splitlines()
    records: list[dict[str, Any]] = []
    torn_tail = False
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as error:
            if line_number == len(lines) and not raw_text.endswith("\n"):
                torn_tail = True
                break
            raise ArcticShiftError(f"invalid JSONL cache at {path}:{line_number}") from error
        if not isinstance(item, dict):
            raise ArcticShiftError(f"non-object JSONL cache entry at {path}:{line_number}")
        records.append(item)
    if torn_tail:
        _replace_json_lines(path, records)
    yield from records


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("w", encoding="utf-8") as output_file:
        json.dump(payload, output_file, ensure_ascii=False, sort_keys=True)
        output_file.write("\n")
        output_file.flush()
    temporary.replace(path)


def _replace_json_lines(path: Path, records: Iterable[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("w", encoding="utf-8") as output_file:
        for record in records:
            json.dump(record, output_file, ensure_ascii=False, sort_keys=True)
            output_file.write("\n")
        output_file.flush()
    temporary.replace(path)


def _load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ArcticShiftError(f"invalid harvest state file: {path}") from error
    if not isinstance(payload, dict):
        raise ArcticShiftError(f"harvest state is not an object: {path}")
    return payload


def _created_utc(record: Mapping[str, Any]) -> int:
    try:
        return max(int(float(record.get("created_utc") or 0)), 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def _post_created_utc(record: Mapping[str, Any]) -> int:
    created = _created_utc(record)
    if created:
        return created
    source_created = record.get("source_created_at")
    if isinstance(source_created, datetime):
        return math.floor(_as_utc(source_created).timestamp())
    if isinstance(source_created, str) and source_created.strip():
        try:
            parsed = datetime.fromisoformat(source_created.replace("Z", "+00:00"))
            return math.floor(_as_utc(parsed).timestamp())
        except ValueError:
            return 0
    return 0


def _flatten_comment_nodes(
    nodes: Iterable[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    flattened: list[dict[str, Any]] = []
    collapsed_ids: list[str] = []
    stack = list(reversed(list(nodes)))
    while stack:
        node = stack.pop()
        if node.get("kind") == "more":
            data = node.get("data")
            if isinstance(data, Mapping):
                children = data.get("children")
                if isinstance(children, list):
                    collapsed_ids.extend(
                        str(child).removeprefix("t1_") for child in children if str(child).strip()
                    )
            continue
        data = node.get("data")
        if not isinstance(data, Mapping):
            continue
        replies = data.get("replies")
        if isinstance(replies, Mapping):
            listing = replies.get("data")
            if isinstance(listing, Mapping):
                children = listing.get("children")
                if isinstance(children, list):
                    stack.extend(
                        reversed([child for child in children if isinstance(child, Mapping)])
                    )
        without_replies = {key: value for key, value in data.items() if key != "replies"}
        sanitized = sanitize_record(without_replies)
        if isinstance(sanitized, dict) and sanitized.get("id"):
            flattened.append(sanitized)
    flattened.sort(key=lambda item: (_created_utc(item), str(item.get("id") or "")))
    return flattened, list(dict.fromkeys(collapsed_ids))


class ArcticShiftHarvester:
    """Windowed post harvester whose cache is the durable resume boundary."""

    def __init__(
        self,
        client: ArcticShiftClient,
        *,
        cache_root: str | Path = DEFAULT_CACHE_ROOT,
        page_size: int = 100,
        refresh_recent_comments_days: int = 45,
        comment_recheck_interval_days: int = 30,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if not 1 <= page_size <= 100:
            raise ValueError("page_size must be between 1 and 100")
        if refresh_recent_comments_days < 0:
            raise ValueError("refresh_recent_comments_days must be non-negative")
        if comment_recheck_interval_days < 0:
            raise ValueError("comment_recheck_interval_days must be non-negative")
        self.client = client
        self.cache_root = Path(cache_root)
        self.page_size = page_size
        self.refresh_recent_comments_days = refresh_recent_comments_days
        self.comment_recheck_interval_days = comment_recheck_interval_days
        self._now = now

    def _post_paths(self, window: HarvestWindow) -> tuple[Path, Path]:
        directory = self.cache_root / "raw" / "posts" / _safe_subreddit(window.subreddit)
        return directory / f"{window.key}.jsonl", directory / f"{window.key}.state.json"

    def _comment_paths(self, subreddit: str, post_id: str) -> tuple[Path, Path]:
        safe_post_id = post_id.removeprefix("t3_")
        if re.fullmatch(r"[A-Za-z0-9_]{1,32}", safe_post_id) is None:
            raise ValueError(f"invalid Reddit post ID: {post_id!r}")
        directory = self.cache_root / "raw" / "comments" / _safe_subreddit(subreddit)
        return directory / f"{safe_post_id}.jsonl", directory / f"{safe_post_id}.state.json"

    def _harvest_window(self, window: HarvestWindow) -> list[dict[str, Any]]:
        cache_path, state_path = self._post_paths(window)
        cached = list(_json_lines(cache_path))
        cached_ids = {str(item.get("id")) for item in cached if item.get("id")}
        requested_start_epoch = math.floor(window.start.timestamp())
        month_start = datetime(window.start.year, window.start.month, 1, tzinfo=UTC)
        start_epoch = math.floor(month_start.timestamp())
        end_epoch = math.ceil(window.end.timestamp())
        cached_cursor = max((_created_utc(item) for item in cached), default=start_epoch - 1)
        state = _load_state(state_path)
        state_record_count = int(state.get("record_count") or 0)
        cache_integrity_ok = (
            cache_path.exists()
            and state.get("version") == _CACHE_STATE_VERSION
            and state_record_count == len(cached)
            and len(cached_ids) == len(cached)
        )
        state_starts_at_month = int(state.get("window_start_epoch") or 0) == start_epoch
        covered_until = int(state.get("window_end_epoch") or 0)
        if (
            state.get("complete") is True
            and state_starts_at_month
            and covered_until >= end_epoch
            and cache_integrity_ok
        ):
            return [
                item for item in cached if requested_start_epoch <= _created_utc(item) < end_epoch
            ]

        resumable_state = bool(state) and state_starts_at_month and cache_integrity_ok
        resumable_orphan_cache = not state and bool(cached)
        if resumable_state or resumable_orphan_cache:
            cursor = max(start_epoch - 1, cached_cursor, int(state.get("cursor") or 0))
        else:
            # A mismatched/truncated cache is repaired from the month boundary;
            # IDs already present are still deduplicated during the replay.
            cursor = start_epoch - 1
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        exhausted = False
        after_override: int | None = None
        while cursor < end_epoch:
            request_after = after_override if after_override is not None else cursor
            after_override = None
            request_before = end_epoch * 1_000 if request_after >= 1_000_000_000_000 else end_epoch
            base_page = self.client.search_posts(
                subreddit=window.subreddit,
                after=request_after,
                before=request_before,
                limit=self.page_size,
            )
            if not base_page:
                exhausted = True
                break
            page = list(base_page)
            maximum_base_time = max(_created_utc(item) for item in base_page)
            if len(base_page) >= self.page_size:
                # The API cursors only by second.  Fetch the page-boundary second
                # with its larger automatic limit before advancing, otherwise a
                # busy second split at the page edge could be silently skipped.
                boundary_page = self.client.search_posts(
                    subreddit=window.subreddit,
                    after=maximum_base_time - 1,
                    before=min(maximum_base_time + 1, end_epoch),
                    limit="auto",
                )
                page.extend(
                    item for item in boundary_page if _created_utc(item) == maximum_base_time
                )
            ordered_page = sorted(
                page,
                key=lambda item: (_created_utc(item), str(item.get("id") or "")),
            )
            maximum_page_time = cursor
            additions: list[dict[str, Any]] = []
            for raw_record in ordered_page:
                created_utc = _created_utc(raw_record)
                maximum_page_time = max(maximum_page_time, created_utc)
                source_id = str(raw_record.get("id") or "").strip()
                if not source_id or source_id in cached_ids:
                    continue
                if not start_epoch <= created_utc < end_epoch:
                    continue
                sanitized = sanitize_record(raw_record)
                if not isinstance(sanitized, dict):
                    continue
                additions.append(sanitized)
                cached_ids.add(source_id)
            if additions:
                with cache_path.open("a", encoding="utf-8") as output_file:
                    for record in additions:
                        json.dump(record, output_file, ensure_ascii=False, sort_keys=True)
                        output_file.write("\n")
                    output_file.flush()
                cached.extend(additions)

            next_cursor = maximum_page_time
            if next_cursor <= cursor:
                if len(base_page) < self.page_size:
                    exhausted = True
                    break
                if request_after != cursor:
                    raise ArcticShiftError(
                        f"post cursor did not advance for r/{window.subreddit} at {cursor}"
                    )
                # The boundary query captured the whole second.  Arctic Shift
                # accepts epoch milliseconds, which advances an inclusive cursor
                # without skipping records created during the following second.
                after_override = (cursor * 1_000) + 1
                next_cursor = cursor
            cursor = next_cursor
            _write_json_atomic(
                state_path,
                {
                    "version": _CACHE_STATE_VERSION,
                    "subreddit": window.subreddit,
                    "window_start_epoch": start_epoch,
                    "window_end_epoch": end_epoch,
                    "cursor": cursor,
                    "record_count": len(cached_ids),
                    "complete": False,
                },
            )
            if len(base_page) < self.page_size:
                exhausted = True
                break

        cached.sort(key=lambda item: (_created_utc(item), str(item.get("id") or "")))
        _replace_json_lines(cache_path, cached)
        _write_json_atomic(
            state_path,
            {
                "version": _CACHE_STATE_VERSION,
                "subreddit": window.subreddit,
                "window_start_epoch": start_epoch,
                "window_end_epoch": end_epoch,
                "cursor": cursor,
                "record_count": len(cached_ids),
                # The current, still-open month remains resumable so a later run
                # performs a delta request instead of treating it as immutable.
                "complete": bool(exhausted and window.is_closed_month),
            },
        )
        return [item for item in cached if requested_start_epoch <= _created_utc(item) < end_epoch]

    def harvest_subreddit(
        self,
        subreddit: str,
        *,
        start: datetime = REDDIT_EPOCH,
        end: datetime | None = None,
    ) -> Iterator[dict[str, Any]]:
        subreddit = _safe_subreddit(subreddit)
        current_time = _as_utc(self._now())
        boundary = min(_as_utc(end), current_time) if end is not None else current_time
        for window in iter_month_windows(subreddit, start=_as_utc(start), end=boundary):
            yield from self._harvest_window(window)

    def harvest_posts(
        self,
        subreddits: Iterable[str] = DEFAULT_SUBREDDITS,
        *,
        start: datetime = REDDIT_EPOCH,
        end: datetime | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Refresh only uncached API deltas, then stream the deduplicated snapshot."""

        current_time = _as_utc(self._now())
        boundary = min(_as_utc(end), current_time) if end is not None else current_time
        for subreddit in subreddits:
            yield from self.harvest_subreddit(subreddit, start=start, end=boundary)

    def harvest_comments_for_post(
        self,
        post: Mapping[str, Any],
        *,
        force: bool = False,
    ) -> list[dict[str, Any]]:
        post_id = str(post.get("source_id") or post.get("id") or "").removeprefix("reddit_")
        subreddit = str(post.get("subreddit") or "")
        cache_path, state_path = self._comment_paths(subreddit, post_id)
        state = _load_state(state_path)
        expected_count = max(int(post.get("num_comments") or post.get("comment_count") or 0), 0)
        cached_comments = list(_json_lines(cache_path))
        cached_count = state.get("cached_comment_count")
        cache_integrity_ok = (
            cache_path.exists()
            and isinstance(cached_count, int)
            and cached_count == len(cached_comments)
            and state.get("version") == _CACHE_STATE_VERSION
        )
        created_utc = _post_created_utc(post)
        current_time = _as_utc(self._now())
        current_epoch = math.floor(current_time.timestamp())
        recent_cutoff = current_epoch - (self.refresh_recent_comments_days * 86_400)
        recent_post = bool(created_utc and created_utc >= recent_cutoff)
        checked_at = state.get("checked_at")
        try:
            checked_epoch = math.floor(
                _as_utc(datetime.fromisoformat(str(checked_at).replace("Z", "+00:00"))).timestamp()
            )
        except (TypeError, ValueError):
            checked_epoch = 0
        stale_check = checked_epoch < current_epoch - (self.comment_recheck_interval_days * 86_400)
        if (
            not force
            and not recent_post
            and not stale_check
            and state.get("complete") is True
            and int(state.get("source_comment_count") or 0) >= expected_count
            and cache_integrity_ok
        ):
            return cached_comments

        tree = self.client.comments_tree(post_id)
        flattened, collapsed_ids = _flatten_comment_nodes(tree)
        records_by_id = {str(item.get("id")): item for item in flattened if item.get("id")}
        unresolved_ids = set(collapsed_ids) - records_by_id.keys()
        for offset in range(0, len(collapsed_ids), 500):
            batch = collapsed_ids[offset : offset + 500]
            fetched = self.client.comments_by_ids(batch)
            for raw_record in fetched:
                without_replies = {
                    key: value for key, value in raw_record.items() if key != "replies"
                }
                sanitized = sanitize_record(without_replies)
                if not isinstance(sanitized, dict):
                    continue
                source_id = str(sanitized.get("id") or "")
                if source_id:
                    records_by_id[source_id] = sanitized
                    unresolved_ids.discard(source_id)
        flattened = sorted(
            records_by_id.values(),
            key=lambda item: (_created_utc(item), str(item.get("id") or "")),
        )
        complete = (
            not unresolved_ids
            and (expected_count == 0 or len(flattened) >= expected_count)
            and len(flattened) < 25_000
        )
        _replace_json_lines(cache_path, flattened)
        _write_json_atomic(
            state_path,
            {
                "version": _CACHE_STATE_VERSION,
                "post_id": post_id,
                "subreddit": _safe_subreddit(subreddit),
                "source_comment_count": expected_count,
                "cached_comment_count": len(flattened),
                "unresolved_comment_ids": sorted(unresolved_ids),
                "checked_at": current_time.isoformat(),
                "complete": complete,
            },
        )
        return flattened

    def harvest_selected_comments(
        self,
        posts: Iterable[Mapping[str, Any]],
        *,
        force: bool = False,
    ) -> dict[str, list[dict[str, Any]]]:
        """Fetch trees only for posts explicitly or deterministically selected."""

        harvested: dict[str, list[dict[str, Any]]] = {}
        for post in posts:
            explicit_selected = post.get("selected")
            selected = (
                explicit_selected
                if isinstance(explicit_selected, bool)
                else classify_post(post).selected
            )
            if not selected:
                continue
            post_id = str(post.get("source_id") or post.get("id") or "").removeprefix("reddit_")
            harvested[post_id] = self.harvest_comments_for_post(post, force=force)
        return harvested
