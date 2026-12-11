"""Guarded lifecycle for the disposable M3 acceptance fixture.

The module deliberately has no force mode.  It only operates on the one
``kind=fresh`` account in the checked-in fixture manifest and persists a
sanitized, owner-only state file before the browser is allowed to sign up.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import stat
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import unquote, urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import Settings
from backend.app.database import Database
from backend.app.models import (
    CaseDocument,
    InterviewPlan,
    InterviewSession,
    Organization,
    Report,
    SessionTurn,
    User,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_MANIFEST = REPO_ROOT / "assets" / "mock-profiles" / "manifest.json"
STATE_VERSION = 1
MAX_TOTAL_MONOTONIC_MS = 20 * 60 * 1_000
MAX_REPORT_READY_AFTER_VOICE_MS = 180 * 1_000
_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_LABEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_FORBIDDEN_KEY_PARTS = (
    "authorization",
    "credential",
    "otp",
    "password",
    "phone",
    "secret",
    "token",
)


@dataclass(frozen=True, slots=True)
class FreshFixture:
    canonical_uid: str
    canonical_org_id: str
    canonical_user_id: str
    phone_number: str
    manifest_sha256: str
    manifest_version: str
    all_manifest_uids: frozenset[str]


@dataclass(frozen=True, slots=True)
class FirebaseUserSnapshot:
    uid: str
    creation_timestamp_ms: int


@dataclass(frozen=True, slots=True)
class IdentityScope:
    uid: str
    user_id: str
    org_id: str
    org_slug: str
    workspace_type: str | None


@dataclass(frozen=True, slots=True)
class ObjectRef:
    uri: str
    generation: str | None
    category: str


@dataclass(frozen=True, slots=True)
class CompletionSnapshot:
    session_status: str
    report_status: str | None
    document_count: int
    report_ready_after_session_ms: int | None
    judge_provider: str | None
    judge_model: str | None
    judge_attempts: int | None
    judge_latency_ms: int | None
    judge_cost_microusd: int | None


class FirebaseDirectory(Protocol):
    async def get_by_phone(self, phone_number: str) -> FirebaseUserSnapshot | None: ...

    async def get_by_uid(self, uid: str) -> FirebaseUserSnapshot | None: ...

    async def provision_email_user(
        self,
        uid: str,
        email: str,
        password: str,
        phone_number: str,
    ) -> FirebaseUserSnapshot: ...

    async def unbind_phone(self, uid: str) -> None: ...

    async def delete_uid(self, uid: str) -> None: ...


class FixtureRepository(Protocol):
    async def identity_for_uid(self, uid: str) -> IdentityScope | None: ...

    async def reservation_owned(
        self,
        *,
        org_id: str,
        user_id: str,
        plan_id: str,
        session_id: str,
    ) -> bool: ...

    async def completion_for_session(
        self,
        *,
        org_id: str,
        user_id: str,
        session_id: str,
    ) -> CompletionSnapshot | None: ...

    async def cleanup_objects(
        self,
        *,
        org_id: str,
        user_id: str,
        session_id: str | None,
    ) -> tuple[ObjectRef, ...]: ...

    async def delete_org(self, org_id: str) -> None: ...

    async def org_exists(self, org_id: str) -> bool: ...

    async def restore_canonical_identity(
        self,
        account: Any,
        *,
        manifest_version: str,
    ) -> None: ...


class ObjectCleaner(Protocol):
    async def delete_exact(self, reference: ObjectRef) -> None: ...

    async def exists(self, reference: ObjectRef) -> bool: ...


class CanonicalFreshRestorer(Protocol):
    async def restore_and_verify(self) -> None: ...


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _epoch_ms(value: datetime) -> int:
    return round(value.timestamp() * 1_000)


def load_fresh_fixture(path: Path = DEFAULT_MANIFEST) -> FreshFixture:
    raw = path.read_bytes()
    payload = json.loads(raw)
    accounts = payload.get("authentication_fixtures", {}).get("accounts")
    if not isinstance(accounts, list):
        raise RuntimeError("fixture manifest authentication accounts are missing")
    fresh_accounts = [account for account in accounts if account.get("kind") == "fresh"]
    if len(fresh_accounts) != 1:
        raise RuntimeError("fixture manifest must contain exactly one Fresh account")
    fresh = fresh_accounts[0]
    phone_fixture = fresh.get("phone_test_fixture")
    phone_number = phone_fixture.get("number") if isinstance(phone_fixture, dict) else None
    required = {
        "canonical_uid": fresh.get("firebase_uid"),
        "canonical_org_id": fresh.get("organization_id"),
        "canonical_user_id": fresh.get("user_id"),
        "phone_number": phone_number,
        "manifest_version": payload.get("manifest_version"),
    }
    if any(not isinstance(value, str) or not value.strip() for value in required.values()):
        raise RuntimeError("Fresh fixture manifest fields are incomplete")
    all_uids = frozenset(
        account["firebase_uid"]
        for account in accounts
        if isinstance(account, dict) and isinstance(account.get("firebase_uid"), str)
    )
    if required["canonical_uid"] not in all_uids:
        raise RuntimeError("Fresh fixture UID is not in the manifest UID set")
    return FreshFixture(
        canonical_uid=str(required["canonical_uid"]),
        canonical_org_id=str(required["canonical_org_id"]),
        canonical_user_id=str(required["canonical_user_id"]),
        phone_number=str(required["phone_number"]),
        manifest_sha256=hashlib.sha256(raw).hexdigest(),
        manifest_version=str(required["manifest_version"]),
        all_manifest_uids=all_uids,
    )


def _assert_sanitized(value: object, *, path: str = "root") -> None:
    if isinstance(value, Mapping):
        for key, nested in value.items():
            normalized = str(key).casefold()
            if any(part in normalized for part in _FORBIDDEN_KEY_PARTS):
                raise ValueError(f"sanitized state contains forbidden key at {path}")
            _assert_sanitized(nested, path=f"{path}.{key}")
    elif isinstance(value, list | tuple):
        for index, nested in enumerate(value):
            _assert_sanitized(nested, path=f"{path}[{index}]")


class StateFile:
    def __init__(self, path: Path) -> None:
        self.path = Path(os.path.abspath(path))

    def create(self, payload: Mapping[str, object]) -> None:
        if self.path.exists() or self.path.is_symlink():
            raise RuntimeError("M3 fixture state already exists; refusing to overwrite it")
        self._write(payload, exclusive=True)

    def replace(self, payload: Mapping[str, object]) -> None:
        if not self.path.exists() or self.path.is_symlink():
            raise RuntimeError("M3 fixture state is missing or unsafe")
        self._write(payload, exclusive=False)

    def read(self) -> dict[str, Any]:
        metadata = self.path.lstat()
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
            raise RuntimeError("M3 fixture state must be a regular file")
        if stat.S_IMODE(metadata.st_mode) != 0o600:
            raise RuntimeError("M3 fixture state permissions must be 0600")
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or payload.get("state_version") != STATE_VERSION:
            raise RuntimeError("M3 fixture state version is invalid")
        _assert_sanitized(payload)
        return payload

    def discard(self) -> None:
        metadata = self.path.lstat()
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
            raise RuntimeError("M3 fixture state must be a regular file")
        if stat.S_IMODE(metadata.st_mode) != 0o600:
            raise RuntimeError("M3 fixture state permissions must be 0600")
        self.path.unlink()

    def _write(self, payload: Mapping[str, object], *, exclusive: bool) -> None:
        _assert_sanitized(payload)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW
        flags |= os.O_EXCL if exclusive else os.O_TRUNC
        descriptor = os.open(self.path, flags, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
            os.write(descriptor, encoded)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _base_state(fixture: FreshFixture, *, environment: str, started_at: datetime) -> dict[str, Any]:
    run_id = hashlib.sha256(
        f"{fixture.manifest_sha256}:{started_at.isoformat()}:{os.getpid()}".encode()
    ).hexdigest()[:24]
    return {
        "state_version": STATE_VERSION,
        "phase": "prepared",
        "run_id": run_id,
        "environment": environment,
        "run_started_at": started_at.isoformat(),
        "run_started_epoch_ms": _epoch_ms(started_at),
        "manifest_sha256": fixture.manifest_sha256,
        "manifest_version": fixture.manifest_version,
        "canonical": {
            "uid": fixture.canonical_uid,
            "org_id": fixture.canonical_org_id,
            "user_id": fixture.canonical_user_id,
        },
        "cleanup": {
            "objects_deleted": False,
            "db_deleted": False,
            "firebase_released": False,
            "firebase_deleted": False,
            "canonical_restored": False,
            "absence_verified": False,
        },
    }


async def _canonical_identity(
    *,
    fixture: FreshFixture,
    repository: FixtureRepository,
) -> IdentityScope:
    identity = await repository.identity_for_uid(fixture.canonical_uid)
    if (
        identity is None
        or identity.uid != fixture.canonical_uid
        or identity.user_id != fixture.canonical_user_id
        or identity.org_id != fixture.canonical_org_id
    ):
        raise RuntimeError("canonical Fresh DB identity does not match the fixture manifest")
    return identity


async def _unbind_and_verify(
    *,
    firebase: FirebaseDirectory,
    uid: str,
    phone_number: str,
    creation_timestamp_ms: int,
) -> None:
    await firebase.unbind_phone(uid)
    current = await firebase.get_by_uid(uid)
    if (
        current is None
        or current.uid != uid
        or current.creation_timestamp_ms != creation_timestamp_ms
        or await firebase.get_by_phone(phone_number) is not None
    ):
        raise RuntimeError("Firebase phone release did not preserve the expected user")


async def _restore_after_released_cleanup_failure(
    *,
    restorer: CanonicalFreshRestorer,
    state_file: StateFile,
    state: dict[str, Any],
) -> None:
    try:
        await restorer.restore_and_verify()
        state["cleanup"]["canonical_restored"] = True
        state_file.replace(state)
    except Exception as restoration_error:
        raise RuntimeError(
            "M3 cleanup failed and canonical Fresh state restoration did not complete"
        ) from restoration_error


async def prepare_fixture(
    *,
    fixture: FreshFixture,
    state_file: StateFile,
    firebase: FirebaseDirectory,
    repository: FixtureRepository,
    restorer: CanonicalFreshRestorer,
    environment: str,
    started_at: datetime | None = None,
    propagation_wait_seconds: float = 0.0,
) -> dict[str, Any]:
    if environment not in {"local", "deployed"}:
        raise ValueError("environment must be local or deployed")
    resolved = await firebase.get_by_phone(fixture.phone_number)
    if resolved is None or resolved.uid != fixture.canonical_uid:
        raise RuntimeError("Fresh phone lookup did not resolve the canonical manifest UID")
    canonical = await firebase.get_by_uid(fixture.canonical_uid)
    if (
        canonical is None
        or canonical.uid != fixture.canonical_uid
        or canonical.creation_timestamp_ms != resolved.creation_timestamp_ms
    ):
        raise RuntimeError("canonical Fresh Firebase UID does not match the phone fixture")
    await _canonical_identity(fixture=fixture, repository=repository)
    state = _base_state(fixture, environment=environment, started_at=started_at or _utc_now())
    state_file.create(state)
    release_attempted = False
    try:
        release_attempted = True
        await _unbind_and_verify(
            firebase=firebase,
            uid=fixture.canonical_uid,
            phone_number=fixture.phone_number,
            creation_timestamp_ms=canonical.creation_timestamp_ms,
        )
        await _canonical_identity(fixture=fixture, repository=repository)
        if propagation_wait_seconds > 0:
            await asyncio.sleep(propagation_wait_seconds)
    except Exception:
        if release_attempted:
            try:
                await restorer.restore_and_verify()
                state_file.discard()
            except Exception as restoration_error:
                raise RuntimeError(
                    "M3 prepare failed and canonical Fresh state restoration did not complete"
                ) from restoration_error
        raise
    return state


async def provision_email_fixture(
    *,
    fixture: FreshFixture,
    state_file: StateFile,
    firebase: FirebaseDirectory,
    uid: str,
    email: str,
    password: str,
) -> dict[str, Any]:
    state = state_file.read()
    if state.get("phase") != "prepared" or "disposable" in state:
        raise RuntimeError("M3 fixture is not ready to provision an email identity")
    uid = _required_id({"uid": uid}, "uid")
    if uid in fixture.all_manifest_uids:
        raise RuntimeError("email provisioning refuses a manifest Firebase UID")
    if await firebase.get_by_uid(uid) is not None:
        raise RuntimeError("email provisioning refuses a preexisting Firebase UID")
    canonical = await firebase.get_by_uid(fixture.canonical_uid)
    if canonical is None or canonical.uid != fixture.canonical_uid:
        raise RuntimeError("canonical Fresh Firebase UID disappeared during the M3 run")
    if await firebase.get_by_phone(fixture.phone_number) is not None:
        raise RuntimeError("Fresh phone fixture was not released before email provisioning")
    try:
        user = await firebase.provision_email_user(
            uid,
            email,
            password,
            fixture.phone_number,
        )
    except Exception:
        raise RuntimeError("disposable email Firebase provisioning failed") from None
    finally:
        email = ""
        password = ""
    phone_user = await firebase.get_by_phone(fixture.phone_number)
    if (
        user.uid != uid
        or phone_user is None
        or phone_user.uid != uid
        or phone_user.creation_timestamp_ms != user.creation_timestamp_ms
        or user.creation_timestamp_ms < int(state["run_started_epoch_ms"])
    ):
        raise RuntimeError("disposable email Firebase provisioning failed verification")
    state["disposable"] = {
        "uid": uid,
        "created_epoch_ms": user.creation_timestamp_ms,
    }
    state_file.replace(state)
    return state


def _required_id(payload: Mapping[str, object], name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or _ID_PATTERN.fullmatch(value) is None:
        raise ValueError(f"{name} is invalid")
    return value


def _required_label(payload: Mapping[str, object], name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or _LABEL_PATTERN.fullmatch(value) is None:
        raise ValueError(f"{name} is invalid")
    return value


def _assert_run_identity(state: Mapping[str, object], payload: Mapping[str, object]) -> str:
    uid = _required_id(payload, "uid")
    disposable = state.get("disposable")
    if isinstance(disposable, dict) and disposable.get("uid") != uid:
        raise RuntimeError("disposable Firebase UID changed during the M3 run")
    return uid


async def record_identity(
    *,
    fixture: FreshFixture,
    state_file: StateFile,
    firebase: FirebaseDirectory,
    repository: FixtureRepository,
    payload: Mapping[str, object],
) -> dict[str, Any]:
    state = state_file.read()
    if state.get("phase") not in {"prepared", "identity_recorded"}:
        raise RuntimeError("M3 fixture is not ready to record a signup identity")
    uid = _assert_run_identity(state, payload)
    user_id = _required_id(payload, "user_id")
    org_id = _required_id(payload, "org_id")
    if uid in fixture.all_manifest_uids:
        raise RuntimeError("literal signup reused a manifest Firebase UID")
    user = await firebase.get_by_uid(uid)
    if user is None or user.uid != uid:
        raise RuntimeError("literal signup Firebase user does not exist")
    started_ms = int(state["run_started_epoch_ms"])
    if user.creation_timestamp_ms < started_ms:
        raise RuntimeError("literal signup Firebase user predates the M3 run")
    recorded_disposable = state.get("disposable")
    recorded_created_ms = (
        recorded_disposable.get("created_epoch_ms")
        if isinstance(recorded_disposable, dict)
        else None
    )
    if recorded_created_ms is not None and (
        not isinstance(recorded_created_ms, int)
        or isinstance(recorded_created_ms, bool)
        or user.creation_timestamp_ms != recorded_created_ms
    ):
        raise RuntimeError("disposable Firebase creation time changed during the M3 run")
    identity = await repository.identity_for_uid(uid)
    expected_slug = f"personal-{hashlib.sha256(uid.encode()).hexdigest()[:20]}"
    if (
        identity is None
        or identity.user_id != user_id
        or identity.org_id != org_id
        or identity.org_slug != expected_slug
        or identity.workspace_type != "personal"
    ):
        raise RuntimeError("literal signup DB identity is not the expected personal tenant")
    state["phase"] = "identity_recorded"
    state["disposable"] = {
        "uid": uid,
        "user_id": user_id,
        "org_id": org_id,
        "created_epoch_ms": (
            recorded_created_ms
            if isinstance(recorded_created_ms, int)
            else user.creation_timestamp_ms
        ),
    }
    state_file.replace(state)
    return state


async def record_reservation(
    *,
    state_file: StateFile,
    repository: FixtureRepository,
    payload: Mapping[str, object],
) -> dict[str, Any]:
    state = state_file.read()
    if state.get("phase") not in {"identity_recorded", "reservation_recorded"}:
        raise RuntimeError("M3 fixture identity must be recorded before the reservation")
    uid = _assert_run_identity(state, payload)
    plan_id = _required_id(payload, "plan_id")
    session_id = _required_id(payload, "session_id")
    disposable = state["disposable"]
    if not await repository.reservation_owned(
        org_id=disposable["org_id"],
        user_id=disposable["user_id"],
        plan_id=plan_id,
        session_id=session_id,
    ):
        raise RuntimeError("UI reservation is not owned by the disposable M3 identity")
    state["phase"] = "reservation_recorded"
    state["reservation"] = {"uid": uid, "plan_id": plan_id, "session_id": session_id}
    state_file.replace(state)
    return state


async def record_completion(
    *,
    state_file: StateFile,
    repository: FixtureRepository,
    payload: Mapping[str, object],
) -> dict[str, Any]:
    state = state_file.read()
    if state.get("phase") not in {"reservation_recorded", "completed"}:
        raise RuntimeError("M3 reservation must be recorded before completion")
    _assert_run_identity(state, payload)
    total_ms = payload.get("total_monotonic_ms")
    report_ms = payload.get("report_ready_after_voice_ms")
    finding_count = payload.get("finding_count")
    unique_audio_count = payload.get("unique_audio_count")
    judge_provider = _required_label(payload, "judge_provider")
    judge_model = _required_label(payload, "judge_model")
    judge_attempts = payload.get("judge_attempts")
    judge_latency_ms = payload.get("judge_latency_ms")
    judge_cost_microusd = payload.get("judge_cost_microusd")
    for name, value in (
        ("total_monotonic_ms", total_ms),
        ("report_ready_after_voice_ms", report_ms),
        ("finding_count", finding_count),
        ("unique_audio_count", unique_audio_count),
        ("judge_attempts", judge_attempts),
        ("judge_latency_ms", judge_latency_ms),
    ):
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ValueError(f"{name} must be a positive integer")
    if total_ms >= MAX_TOTAL_MONOTONIC_MS:
        raise RuntimeError("M3 signup-to-report exceeded 20 minutes")
    if report_ms >= MAX_REPORT_READY_AFTER_VOICE_MS:
        raise RuntimeError("M3 report readiness exceeded 180 seconds after voice completion")
    if (
        not isinstance(judge_cost_microusd, int)
        or isinstance(judge_cost_microusd, bool)
        or judge_cost_microusd < 0
    ):
        raise ValueError("judge_cost_microusd must be a nonnegative integer")
    disposable = state["disposable"]
    reservation = state["reservation"]
    completion = await repository.completion_for_session(
        org_id=disposable["org_id"],
        user_id=disposable["user_id"],
        session_id=reservation["session_id"],
    )
    if (
        completion is None
        or completion.session_status != "completed"
        or completion.report_status != "ready"
        or completion.document_count != 5
        or completion.report_ready_after_session_ms is None
        or completion.report_ready_after_session_ms < 0
        or completion.report_ready_after_session_ms >= MAX_REPORT_READY_AFTER_VOICE_MS
        or completion.judge_provider != judge_provider
        or completion.judge_model != judge_model
        or completion.judge_attempts != judge_attempts
        or completion.judge_latency_ms != judge_latency_ms
        or completion.judge_cost_microusd != judge_cost_microusd
    ):
        raise RuntimeError("M3 persisted completion is not a five-document completed report")
    state["phase"] = "completed"
    state["evidence"] = {
        "total_monotonic_ms": total_ms,
        "report_ready_after_voice_ms": report_ms,
        "finding_count": finding_count,
        "unique_audio_count": unique_audio_count,
        "session_status": completion.session_status,
        "report_status": completion.report_status,
        "document_count": completion.document_count,
        "server_report_ready_after_session_ms": completion.report_ready_after_session_ms,
        "judge_provider": judge_provider,
        "judge_model": judge_model,
        "judge_attempts": judge_attempts,
        "judge_latency_ms": judge_latency_ms,
        "judge_cost_microusd": judge_cost_microusd,
    }
    state_file.replace(state)
    return state


async def cleanup_fixture(
    *,
    fixture: FreshFixture,
    state_file: StateFile,
    firebase: FirebaseDirectory,
    repository: FixtureRepository,
    object_cleaner: ObjectCleaner,
    restorer: CanonicalFreshRestorer,
) -> dict[str, Any]:
    state = state_file.read()
    if state.get("manifest_sha256") != fixture.manifest_sha256:
        raise RuntimeError("fixture manifest changed after M3 prepare")
    cleanup_phases = {
        "prepared",
        "identity_recorded",
        "reservation_recorded",
        "completed",
        "cleaned",
    }
    if state.get("phase") not in cleanup_phases:
        raise RuntimeError("cleanup requires a recorded disposable M3 identity")
    cleanup = state["cleanup"]
    cleanup.setdefault("firebase_released", False)
    cleanup.setdefault("canonical_restored", False)
    if state.get("phase") == "cleaned":
        await restorer.restore_and_verify()
        cleanup["canonical_restored"] = True
        cleanup["absence_verified"] = True
        state_file.replace(state)
        return state
    if state.get("phase") == "prepared":
        recorded = state.get("disposable")
        discovered = await firebase.get_by_phone(fixture.phone_number)
        if not isinstance(recorded, dict) and discovered is None:
            canonical = await firebase.get_by_uid(fixture.canonical_uid)
            if canonical is None:
                raise RuntimeError("canonical Fresh Firebase UID disappeared during the M3 run")
            await _canonical_identity(fixture=fixture, repository=repository)
            await restorer.restore_and_verify()
            cleanup.update(
                objects_deleted=True,
                db_deleted=True,
                firebase_released=True,
                firebase_deleted=True,
                canonical_restored=True,
                absence_verified=True,
            )
            state["phase"] = "cleaned"
            state_file.replace(state)
            return state
        if not isinstance(recorded, dict):
            assert discovered is not None
            if (
                discovered.uid in fixture.all_manifest_uids
                or discovered.creation_timestamp_ms < int(state["run_started_epoch_ms"])
            ):
                raise RuntimeError("cleanup discovered an unsafe unrecorded Firebase identity")
            if await firebase.get_by_uid(fixture.canonical_uid) is None:
                raise RuntimeError("canonical Fresh Firebase UID disappeared during the M3 run")
            await _canonical_identity(fixture=fixture, repository=repository)
            identity = await repository.identity_for_uid(discovered.uid)
            recorded = {
                "uid": discovered.uid,
                "created_epoch_ms": discovered.creation_timestamp_ms,
            }
            state["disposable"] = recorded
            if identity is not None:
                recorded.update(user_id=identity.user_id, org_id=identity.org_id)
                state["phase"] = "identity_recorded"
            state_file.replace(state)

        if "user_id" not in recorded or "org_id" not in recorded:
            uid = _required_id(recorded, "uid")
            identity = await repository.identity_for_uid(uid)
            expected_slug = f"personal-{hashlib.sha256(uid.encode()).hexdigest()[:20]}"
            if identity is not None:
                if (
                    identity.uid != uid
                    or identity.org_slug != expected_slug
                    or identity.workspace_type != "personal"
                ):
                    raise RuntimeError("cleanup refuses an unexpected disposable DB identity")
                recorded.update(user_id=identity.user_id, org_id=identity.org_id)
                state["phase"] = "identity_recorded"
                state_file.replace(state)

        if "user_id" not in recorded or "org_id" not in recorded:
            uid = _required_id(recorded, "uid")
            created_ms = recorded.get("created_epoch_ms")
            if not isinstance(created_ms, int) or isinstance(created_ms, bool):
                raise RuntimeError("cleanup state has an invalid disposable creation time")
            current = await firebase.get_by_uid(uid)
            if current is None or current.creation_timestamp_ms != created_ms:
                raise RuntimeError("unprovisioned disposable Firebase user changed")
            if not cleanup["firebase_released"]:
                await _unbind_and_verify(
                    firebase=firebase,
                    uid=uid,
                    phone_number=fixture.phone_number,
                    creation_timestamp_ms=created_ms,
                )
                cleanup["firebase_released"] = True
                state_file.replace(state)
            if not cleanup["firebase_deleted"]:
                phone_user = await firebase.get_by_phone(fixture.phone_number)
                if phone_user is not None and phone_user.uid != fixture.canonical_uid:
                    raise RuntimeError("disposable Firebase phone remained bound before deletion")
                current = await firebase.get_by_uid(uid)
                if current is not None:
                    try:
                        await firebase.delete_uid(uid)
                        if await firebase.get_by_uid(uid) is not None:
                            raise RuntimeError(
                                "unprovisioned disposable Firebase user still exists"
                            )
                    except Exception:
                        await _restore_after_released_cleanup_failure(
                            restorer=restorer,
                            state_file=state_file,
                            state=state,
                        )
                        raise
                cleanup["firebase_deleted"] = True
                state_file.replace(state)
            await restorer.restore_and_verify()
            cleanup.update(
                objects_deleted=True,
                db_deleted=True,
                canonical_restored=True,
                absence_verified=True,
            )
            state["phase"] = "cleaned"
            state_file.replace(state)
            return state
    disposable = state.get("disposable")
    if not isinstance(disposable, dict):
        raise RuntimeError("cleanup state is missing the disposable identity")
    uid = _required_id(disposable, "uid")
    user_id = _required_id(disposable, "user_id")
    org_id = _required_id(disposable, "org_id")
    if uid in fixture.all_manifest_uids:
        raise RuntimeError("cleanup refuses to delete a manifest Firebase UID")
    reservation = state.get("reservation")
    session_id = reservation.get("session_id") if isinstance(reservation, dict) else None
    if session_id is not None and not isinstance(session_id, str):
        raise RuntimeError("cleanup state has an invalid reserved session")

    if not cleanup["db_deleted"]:
        identity = await repository.identity_for_uid(uid)
        firebase_user = await firebase.get_by_uid(uid)
        phone_user = await firebase.get_by_phone(fixture.phone_number)
        if (
            identity is None
            or identity.user_id != user_id
            or identity.org_id != org_id
            or firebase_user is None
            or firebase_user.uid != uid
            or firebase_user.creation_timestamp_ms != disposable["created_epoch_ms"]
            or (not cleanup["firebase_released"] and (phone_user is None or phone_user.uid != uid))
            or (
                cleanup["firebase_released"]
                and phone_user is not None
                and phone_user.uid != fixture.canonical_uid
            )
        ):
            raise RuntimeError(
                "cleanup identity does not exact-match the recorded disposable state"
            )

    references = (
        await repository.cleanup_objects(
            org_id=org_id,
            user_id=user_id,
            session_id=session_id,
        )
        if not cleanup["db_deleted"]
        else ()
    )
    if not cleanup["objects_deleted"]:
        for reference in references:
            await object_cleaner.delete_exact(reference)
        for reference in references:
            if await object_cleaner.exists(reference):
                raise RuntimeError("a scoped M3 storage object still exists after deletion")
        cleanup["objects_deleted"] = True
        state_file.replace(state)

    if not cleanup["db_deleted"]:
        await repository.delete_org(org_id)
        if await repository.org_exists(org_id):
            raise RuntimeError("disposable M3 DB organization still exists after deletion")
        cleanup["db_deleted"] = True
        state_file.replace(state)

    if not cleanup["firebase_released"]:
        current = await firebase.get_by_uid(uid)
        if current is None or current.creation_timestamp_ms != disposable["created_epoch_ms"]:
            raise RuntimeError("disposable Firebase user changed before cleanup")
        await _unbind_and_verify(
            firebase=firebase,
            uid=uid,
            phone_number=fixture.phone_number,
            creation_timestamp_ms=current.creation_timestamp_ms,
        )
        cleanup["firebase_released"] = True
        state_file.replace(state)

    if not cleanup["firebase_deleted"]:
        current = await firebase.get_by_uid(uid)
        if current is not None and current.creation_timestamp_ms != disposable["created_epoch_ms"]:
            raise RuntimeError("disposable Firebase user changed before cleanup")
        phone_user = await firebase.get_by_phone(fixture.phone_number)
        if phone_user is not None and phone_user.uid != fixture.canonical_uid:
            raise RuntimeError("disposable Firebase phone remained bound before deletion")
        if current is not None:
            try:
                await firebase.delete_uid(uid)
                if await firebase.get_by_uid(uid) is not None:
                    raise RuntimeError("disposable Firebase user still exists after deletion")
            except Exception:
                await _restore_after_released_cleanup_failure(
                    restorer=restorer,
                    state_file=state_file,
                    state=state,
                )
                raise
        cleanup["firebase_deleted"] = True
        state_file.replace(state)

    if await firebase.get_by_uid(uid) is not None or await repository.org_exists(org_id):
        raise RuntimeError("disposable M3 identity remains after cleanup")
    if not cleanup["canonical_restored"]:
        await restorer.restore_and_verify()
        cleanup["canonical_restored"] = True
        state_file.replace(state)
    else:
        canonical = await firebase.get_by_phone(fixture.phone_number)
        if canonical is None or canonical.uid != fixture.canonical_uid:
            raise RuntimeError("canonical Fresh phone fixture was not restored")
        await _canonical_identity(fixture=fixture, repository=repository)
    cleanup["absence_verified"] = True
    state["phase"] = "cleaned"
    state_file.replace(state)
    return state


class FirebaseAdminDirectory:
    def __init__(self, *, project_id: str, credentials_json: str | None = None) -> None:
        import firebase_admin
        from firebase_admin import credentials

        app_name = "visavoice-m3-fixture"
        try:
            app = firebase_admin.get_app(app_name)
        except ValueError:
            credential = (
                credentials.Certificate(json.loads(credentials_json))
                if credentials_json and credentials_json.strip()
                else credentials.ApplicationDefault()
            )
            app = firebase_admin.initialize_app(
                credential,
                options={"projectId": project_id},
                name=app_name,
            )
        if app.project_id != project_id:
            raise RuntimeError("Firebase app belongs to a different project")
        self._app = app

    async def get_by_phone(self, phone_number: str) -> FirebaseUserSnapshot | None:
        from firebase_admin import auth

        def lookup() -> FirebaseUserSnapshot | None:
            try:
                user = auth.get_user_by_phone_number(phone_number, app=self._app)
            except auth.UserNotFoundError:
                return None
            return FirebaseUserSnapshot(user.uid, int(user.user_metadata.creation_timestamp))

        return await asyncio.to_thread(lookup)

    async def get_by_uid(self, uid: str) -> FirebaseUserSnapshot | None:
        from firebase_admin import auth

        def lookup() -> FirebaseUserSnapshot | None:
            try:
                user = auth.get_user(uid, app=self._app)
            except auth.UserNotFoundError:
                return None
            return FirebaseUserSnapshot(user.uid, int(user.user_metadata.creation_timestamp))

        return await asyncio.to_thread(lookup)

    async def unbind_phone(self, uid: str) -> None:
        from firebase_admin import auth

        await asyncio.to_thread(
            auth.update_user,
            uid,
            phone_number=auth.DELETE_ATTRIBUTE,
            app=self._app,
        )

    async def provision_email_user(
        self,
        uid: str,
        email: str,
        password: str,
        phone_number: str,
    ) -> FirebaseUserSnapshot:
        from firebase_admin import auth

        try:
            await asyncio.to_thread(
                auth.create_user,
                uid=uid,
                email=email,
                password=password,
                phone_number=phone_number,
                email_verified=True,
                app=self._app,
            )
            by_uid = await self.get_by_uid(uid)
            by_phone = await self.get_by_phone(phone_number)
        except Exception:
            raise RuntimeError("disposable email Firebase provisioning failed") from None
        finally:
            password = ""
        if (
            by_uid is None
            or by_phone is None
            or by_uid.uid != uid
            or by_phone.uid != uid
            or by_uid.creation_timestamp_ms != by_phone.creation_timestamp_ms
        ):
            raise RuntimeError("disposable email Firebase provisioning failed verification")
        return by_uid

    async def delete_uid(self, uid: str) -> None:
        from firebase_admin import auth

        await asyncio.to_thread(auth.delete_user, uid, app=self._app)


class SeedCanonicalFreshRestorer:
    """Compensate a failed prepare without exposing the fixture password."""

    def __init__(
        self,
        *,
        fixture: FreshFixture,
        account: Any,
        firebase: FirebaseDirectory,
        firebase_provisioner: Any,
        secret_reader: Any,
        repository: FixtureRepository,
    ) -> None:
        self._fixture = fixture
        self._account = account
        self._firebase = firebase
        self._firebase_provisioner = firebase_provisioner
        self._secret_reader = secret_reader
        self._repository = repository

    async def restore_and_verify(self) -> None:
        try:
            password = await self._secret_reader.read(self._account.password_secret_ref)
            await self._repository.restore_canonical_identity(
                self._account,
                manifest_version=self._fixture.manifest_version,
            )
            await self._firebase_provisioner.upsert(self._account, password=password)
            by_uid = await self._firebase.get_by_uid(self._fixture.canonical_uid)
            by_phone = await self._firebase.get_by_phone(self._fixture.phone_number)
            identity = await self._repository.identity_for_uid(self._fixture.canonical_uid)
        except Exception:
            raise RuntimeError("canonical Fresh fixture restoration failed") from None
        finally:
            password = ""
        if (
            by_uid is None
            or by_phone is None
            or by_uid.uid != self._fixture.canonical_uid
            or by_phone.uid != self._fixture.canonical_uid
            or identity is None
            or identity.uid != self._fixture.canonical_uid
            or identity.user_id != self._fixture.canonical_user_id
            or identity.org_id != self._fixture.canonical_org_id
        ):
            raise RuntimeError("canonical Fresh fixture restoration failed verification")


class SqlAlchemyFixtureRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def identity_for_uid(self, uid: str) -> IdentityScope | None:
        row = await self._session.scalar(select(User).where(User.firebase_uid == uid))
        if row is None:
            return None
        org = await self._session.get(Organization, row.org_id)
        if org is None:
            return None
        return IdentityScope(
            uid=row.firebase_uid,
            user_id=row.id,
            org_id=row.org_id,
            org_slug=org.slug,
            workspace_type=(org.settings or {}).get("workspace_type"),
        )

    async def reservation_owned(
        self,
        *,
        org_id: str,
        user_id: str,
        plan_id: str,
        session_id: str,
    ) -> bool:
        plan = await self._session.scalar(
            select(InterviewPlan).where(
                InterviewPlan.id == plan_id,
                InterviewPlan.org_id == org_id,
                InterviewPlan.user_id == user_id,
                InterviewPlan.reserved_session_id == session_id,
                InterviewPlan.status == "ready",
            )
        )
        return plan is not None

    async def completion_for_session(
        self,
        *,
        org_id: str,
        user_id: str,
        session_id: str,
    ) -> CompletionSnapshot | None:
        session = await self._session.scalar(
            select(InterviewSession).where(
                InterviewSession.id == session_id,
                InterviewSession.org_id == org_id,
                InterviewSession.user_id == user_id,
            )
        )
        if session is None:
            return None
        report = await self._session.scalar(
            select(Report).where(
                Report.session_id == session_id,
                Report.org_id == org_id,
                Report.user_id == user_id,
            )
        )
        documents = (
            await self._session.scalars(select(CaseDocument).where(CaseDocument.org_id == org_id))
        ).all()
        ready_after_session_ms = None
        judge_meta = (
            report.report_json.get("judge_meta")
            if report is not None and isinstance(report.report_json, dict)
            else None
        )
        if report is not None and report.ready_at is not None and session.ended_at is not None:
            ready_after_session_ms = round(
                (report.ready_at - session.ended_at).total_seconds() * 1_000
            )
        return CompletionSnapshot(
            session_status=session.status,
            report_status=report.status if report is not None else None,
            document_count=len(documents),
            report_ready_after_session_ms=ready_after_session_ms,
            judge_provider=(
                str(judge_meta.get("provider")) if isinstance(judge_meta, dict) else None
            ),
            judge_model=(str(judge_meta.get("model")) if isinstance(judge_meta, dict) else None),
            judge_attempts=(judge_meta.get("attempts") if isinstance(judge_meta, dict) else None),
            judge_latency_ms=(
                judge_meta.get("latency_ms") if isinstance(judge_meta, dict) else None
            ),
            judge_cost_microusd=(
                judge_meta.get("cost_microusd") if isinstance(judge_meta, dict) else None
            ),
        )

    async def cleanup_objects(
        self,
        *,
        org_id: str,
        user_id: str,
        session_id: str | None,
    ) -> tuple[ObjectRef, ...]:
        users = (await self._session.scalars(select(User).where(User.org_id == org_id))).all()
        sessions = (
            await self._session.scalars(
                select(InterviewSession).where(InterviewSession.org_id == org_id)
            )
        ).all()
        plans = (
            await self._session.scalars(select(InterviewPlan).where(InterviewPlan.org_id == org_id))
        ).all()
        if len(users) != 1 or users[0].id != user_id:
            raise RuntimeError("cleanup refuses a DB organization with unexpected users")
        session_id = _resolve_cleanup_session_id(
            sessions=sessions,
            plans=plans,
            recorded_session_id=session_id,
        )
        references: dict[tuple[str, str | None], ObjectRef] = {}
        documents = (
            await self._session.scalars(select(CaseDocument).where(CaseDocument.org_id == org_id))
        ).all()
        for document in documents:
            reference = ObjectRef(document.gcs_uri, document.object_generation, "case_document")
            references[(reference.uri, reference.generation)] = reference
        if sessions:
            session = sessions[0]
            if session.recording_manifest_uri:
                reference = ObjectRef(session.recording_manifest_uri, None, "session_manifest")
                references[(reference.uri, reference.generation)] = reference
            manifest = (
                session.recording_manifest if isinstance(session.recording_manifest, dict) else {}
            )
            tracks = manifest.get("tracks") if isinstance(manifest, dict) else {}
            if isinstance(tracks, dict):
                for track in tracks.values():
                    if not isinstance(track, dict) or not isinstance(track.get("uri"), str):
                        continue
                    generation = (
                        str(track["generation"]) if track.get("generation") is not None else None
                    )
                    reference = ObjectRef(track["uri"], generation, "session_audio")
                    references[(reference.uri, reference.generation)] = reference
            turns = (
                await self._session.scalars(
                    select(SessionTurn).where(
                        SessionTurn.org_id == org_id,
                        SessionTurn.session_id == session_id,
                    )
                )
            ).all()
            for turn in turns:
                if turn.audio_uri:
                    reference = ObjectRef(turn.audio_uri, None, "session_audio")
                    references[(reference.uri, reference.generation)] = reference
        return tuple(
            sorted(references.values(), key=lambda item: (item.uri, item.generation or ""))
        )

    async def delete_org(self, org_id: str) -> None:
        org = await self._session.get(Organization, org_id)
        if org is None:
            raise RuntimeError("disposable M3 DB organization is missing")
        await self._session.delete(org)
        await self._session.commit()

    async def org_exists(self, org_id: str) -> bool:
        return await self._session.get(Organization, org_id) is not None

    async def restore_canonical_identity(
        self,
        account: Any,
        *,
        manifest_version: str,
    ) -> None:
        organization_settings = {
            "seed_manifest_version": manifest_version,
            "seed_profile": account.metadata.get("profile_slug", account.kind),
            "purpose": "m2_test_fixture",
            "auth_fixture": {
                "kind": account.kind,
                "password_secret_ref": account.password_secret_ref,
                **account.metadata,
            },
        }
        organization = await self._session.get(Organization, account.organization_id)
        if organization is None:
            organization = Organization(
                id=account.organization_id,
                name=f"VisaVoice {account.display_name}",
                slug=account.organization_slug,
                settings=organization_settings,
            )
            self._session.add(organization)
        else:
            organization.name = f"VisaVoice {account.display_name}"
            organization.slug = account.organization_slug
            organization.settings = {
                **(organization.settings or {}),
                **organization_settings,
            }
        await self._session.flush()

        user = await self._session.get(User, account.user_id)
        if user is None:
            user = User(
                id=account.user_id,
                org_id=account.organization_id,
                firebase_uid=account.firebase_uid,
                email=account.email,
                display_name=account.display_name,
                role=account.role,
                quotas={"interviews_per_day": 3, "drills_per_day": 10},
            )
            self._session.add(user)
        else:
            user.org_id = account.organization_id
            user.firebase_uid = account.firebase_uid
            user.email = account.email
            user.display_name = account.display_name
            user.role = account.role
            user.quotas = {
                "interviews_per_day": 3,
                "drills_per_day": 10,
                **(user.quotas or {}),
            }
        await self._session.commit()


def _resolve_cleanup_session_id(
    *,
    sessions: Sequence[InterviewSession],
    plans: Sequence[InterviewPlan],
    recorded_session_id: str | None,
) -> str | None:
    if not sessions and not plans:
        return None
    if len(plans) != 1 or len(sessions) > 1:
        raise RuntimeError("cleanup refuses a DB organization with unexpected reservations")
    session_id = plans[0].reserved_session_id
    if not isinstance(session_id, str) or not session_id:
        raise RuntimeError("cleanup refuses a plan without a reserved session")
    if sessions and sessions[0].id != session_id:
        raise RuntimeError("cleanup refuses a mismatched DB reservation")
    if recorded_session_id is not None and recorded_session_id != session_id:
        raise RuntimeError("cleanup state does not match the DB reservation")
    return session_id


class ExactObjectCleaner:
    def __init__(self, *, settings: Settings) -> None:
        self._project_id = settings.gcp_project_id
        self._allowed_local_roots = (
            Path(settings.local_user_docs_dir).resolve(),
            Path(settings.local_recording_dir).resolve(),
        )

    async def delete_exact(self, reference: ObjectRef) -> None:
        parsed = urlsplit(reference.uri)
        if parsed.scheme == "gs":
            await asyncio.to_thread(self._delete_gcs, reference)
            return
        if parsed.scheme == "file":
            path = self._validated_local_path(parsed.path)
            await asyncio.to_thread(path.unlink, missing_ok=True)
            return
        raise RuntimeError("cleanup refuses a non-GCS/non-local object URI")

    async def exists(self, reference: ObjectRef) -> bool:
        parsed = urlsplit(reference.uri)
        if parsed.scheme == "gs":
            return await asyncio.to_thread(self._gcs_exists, reference)
        if parsed.scheme == "file":
            return self._validated_local_path(parsed.path).exists()
        raise RuntimeError("cleanup refuses a non-GCS/non-local object URI")

    def _validated_local_path(self, encoded_path: str) -> Path:
        path = Path(unquote(encoded_path)).resolve()
        if not any(path.is_relative_to(root) for root in self._allowed_local_roots):
            raise RuntimeError("cleanup local object escapes the configured storage roots")
        return path

    def _blob(self, reference: ObjectRef) -> Any:
        from google.cloud import storage

        parsed = urlsplit(reference.uri)
        if not parsed.netloc or not parsed.path.lstrip("/"):
            raise RuntimeError("cleanup GCS URI is incomplete")
        client = storage.Client(project=self._project_id)
        return client.bucket(parsed.netloc).blob(
            unquote(parsed.path.lstrip("/")),
            generation=reference.generation,
        )

    def _delete_gcs(self, reference: ObjectRef) -> None:
        blob = self._blob(reference)
        if not blob.exists():
            return
        blob.reload()
        generation = reference.generation or str(blob.generation)
        if reference.generation is not None and str(blob.generation) != reference.generation:
            raise RuntimeError("cleanup GCS object generation changed")
        blob.delete(if_generation_match=int(generation))

    def _gcs_exists(self, reference: ObjectRef) -> bool:
        return bool(self._blob(reference).exists())


def _state_file_from_environment(environment: Mapping[str, str]) -> StateFile:
    raw = environment.get("VISAVOICE_M3_STATE_FILE", "").strip()
    if not raw:
        raise RuntimeError("VISAVOICE_M3_STATE_FILE is required")
    return StateFile(Path(raw))


def _read_stdin_payload() -> dict[str, object]:
    payload = json.load(sys.stdin)
    if not isinstance(payload, dict):
        raise ValueError("M3 lifecycle input must be a JSON object")
    _assert_sanitized(payload)
    return payload


def _required_environment_value(
    environment: Mapping[str, str],
    name: str,
    *,
    strip: bool = True,
) -> str:
    raw = environment.get(name, "")
    value = raw.strip() if strip else raw
    if not value or (not strip and not value.strip()):
        raise RuntimeError(f"{name} is required")
    return value


async def _run_command(command: str, environment: Mapping[str, str]) -> dict[str, Any]:
    settings = Settings()
    fixture = load_fresh_fixture()
    state_file = _state_file_from_environment(environment)
    firebase = FirebaseAdminDirectory(
        project_id=settings.firebase_project_id,
        credentials_json=settings.firebase_admin_credentials_json or None,
    )
    lifecycle_environment = environment.get("VISAVOICE_M3_ENVIRONMENT", "").strip()
    if command == "prepare":
        from backend.scripts.seed import (
            FirebaseAdminAccountProvisioner,
            GoogleSecretManagerRestReader,
            load_m2_seed_bundle,
        )

        bundle = load_m2_seed_bundle()
        fresh_accounts = tuple(account for account in bundle.accounts if account.kind == "fresh")
        if len(fresh_accounts) != 1:
            raise RuntimeError("M2 seed bundle must contain exactly one Fresh account")
        database = Database(settings.database_url)
        try:
            async with database.session() as session:
                repository = SqlAlchemyFixtureRepository(session)
                restorer = SeedCanonicalFreshRestorer(
                    fixture=fixture,
                    account=fresh_accounts[0],
                    firebase=firebase,
                    firebase_provisioner=FirebaseAdminAccountProvisioner(
                        project_id=settings.firebase_project_id,
                        credentials_json=settings.firebase_admin_credentials_json or None,
                        app_name="visavoice-m3-fixture-restore",
                    ),
                    secret_reader=GoogleSecretManagerRestReader(),
                    repository=repository,
                )
                return await prepare_fixture(
                    fixture=fixture,
                    state_file=state_file,
                    firebase=firebase,
                    repository=repository,
                    restorer=restorer,
                    environment=lifecycle_environment,
                    propagation_wait_seconds=5.0,
                )
        finally:
            await database.close()

    if command == "provision-email":
        uid = _required_environment_value(environment, "VISAVOICE_M3_EMAIL_UID")
        email = _required_environment_value(environment, "VISAVOICE_M3_EMAIL")
        password = _required_environment_value(
            environment,
            "VISAVOICE_M3_EMAIL_PASSWORD",
            strip=False,
        )
        try:
            return await provision_email_fixture(
                fixture=fixture,
                state_file=state_file,
                firebase=firebase,
                uid=uid,
                email=email,
                password=password,
            )
        finally:
            email = ""
            password = ""

    database = Database(settings.database_url)
    try:
        async with database.session() as session:
            repository = SqlAlchemyFixtureRepository(session)
            if command == "record-identity":
                return await record_identity(
                    fixture=fixture,
                    state_file=state_file,
                    firebase=firebase,
                    repository=repository,
                    payload=_read_stdin_payload(),
                )
            if command == "record-reservation":
                return await record_reservation(
                    state_file=state_file,
                    repository=repository,
                    payload=_read_stdin_payload(),
                )
            if command == "record-completion":
                return await record_completion(
                    state_file=state_file,
                    repository=repository,
                    payload=_read_stdin_payload(),
                )
            if command == "cleanup":
                from backend.scripts.seed import (
                    FirebaseAdminAccountProvisioner,
                    GoogleSecretManagerRestReader,
                    load_m2_seed_bundle,
                )

                bundle = load_m2_seed_bundle()
                fresh_accounts = tuple(
                    account for account in bundle.accounts if account.kind == "fresh"
                )
                if len(fresh_accounts) != 1:
                    raise RuntimeError("M2 seed bundle must contain exactly one Fresh account")
                restorer = SeedCanonicalFreshRestorer(
                    fixture=fixture,
                    account=fresh_accounts[0],
                    firebase=firebase,
                    firebase_provisioner=FirebaseAdminAccountProvisioner(
                        project_id=settings.firebase_project_id,
                        credentials_json=settings.firebase_admin_credentials_json or None,
                        app_name="visavoice-m3-fixture-restore",
                    ),
                    secret_reader=GoogleSecretManagerRestReader(),
                    repository=repository,
                )
                return await cleanup_fixture(
                    fixture=fixture,
                    state_file=state_file,
                    firebase=firebase,
                    repository=repository,
                    object_cleaner=ExactObjectCleaner(settings=settings),
                    restorer=restorer,
                )
    finally:
        await database.close()
    raise ValueError("unsupported M3 fixture command")


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=(
            "prepare",
            "provision-email",
            "record-identity",
            "record-reservation",
            "record-completion",
            "cleanup",
        ),
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        result = asyncio.run(_run_command(args.command, os.environ))
    except Exception:
        print(
            json.dumps(
                {
                    "command": args.command,
                    "status": "failed",
                    "message": "M3 fixture lifecycle failed",
                },
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1
    print(
        json.dumps(
            {
                "command": args.command,
                "status": "ok",
                "phase": result["phase"],
                "run_id": result["run_id"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
