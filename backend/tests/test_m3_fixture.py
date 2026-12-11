from __future__ import annotations

import json
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.scripts import m3_fixture as m3_fixture_module
from backend.scripts.m3_fixture import (
    CompletionSnapshot,
    FirebaseAdminDirectory,
    FirebaseUserSnapshot,
    FreshFixture,
    IdentityScope,
    ObjectRef,
    SeedCanonicalFreshRestorer,
    StateFile,
    _resolve_cleanup_session_id,
    cleanup_fixture,
    load_fresh_fixture,
    prepare_fixture,
    provision_email_fixture,
    record_completion,
    record_identity,
    record_reservation,
)


class FakeFirebase:
    def __init__(self, *, phone: str, user: FirebaseUserSnapshot) -> None:
        self.phone = phone
        self.users = {user.uid: user}
        self.phone_uid: str | None = user.uid
        self.unbound: list[str] = []
        self.deleted: list[str] = []
        self.events: list[str] = []

    async def get_by_phone(self, phone_number: str) -> FirebaseUserSnapshot | None:
        assert phone_number == self.phone
        return self.users.get(self.phone_uid) if self.phone_uid else None

    async def get_by_uid(self, uid: str) -> FirebaseUserSnapshot | None:
        return self.users.get(uid)

    async def unbind_phone(self, uid: str) -> None:
        if uid not in self.users:
            raise RuntimeError("cannot unbind a missing Firebase user")
        self.unbound.append(uid)
        self.events.append(f"unbind:{uid}")
        if self.phone_uid == uid:
            self.phone_uid = None

    async def delete_uid(self, uid: str) -> None:
        self.deleted.append(uid)
        self.events.append(f"delete:{uid}")
        self.users.pop(uid)
        if self.phone_uid == uid:
            self.phone_uid = None


class FakeRestorer:
    def __init__(
        self,
        *,
        firebase: FakeFirebase | None = None,
        fixture: FreshFixture | None = None,
        repository: FakeRepository | None = None,
    ) -> None:
        self.calls = 0
        self.firebase = firebase
        self.fixture = fixture
        self.repository = repository

    async def restore_and_verify(self) -> None:
        self.calls += 1
        if self.firebase is None or self.fixture is None:
            return
        if self.fixture.canonical_uid not in self.firebase.users:
            self.firebase.users[self.fixture.canonical_uid] = FirebaseUserSnapshot(
                self.fixture.canonical_uid,
                100,
            )
        self.firebase.phone_uid = self.fixture.canonical_uid
        if self.repository is not None and self.repository.canonical_identity is None:
            self.repository.canonical_identity = IdentityScope(
                uid=self.fixture.canonical_uid,
                user_id=self.fixture.canonical_user_id,
                org_id=self.fixture.canonical_org_id,
                org_slug="seed-fresh-account",
                workspace_type=None,
            )


class FakeRepository:
    def __init__(self) -> None:
        self.identity: IdentityScope | None = None
        self.canonical_identity: IdentityScope | None = None
        self.reservation = False
        self.completion: CompletionSnapshot | None = None
        self.objects = (
            ObjectRef("gs://docs/exact/document.pdf", "7", "case_document"),
            ObjectRef("gs://audio/exact/caller.wav", "8", "session_audio"),
        )
        self.deleted_orgs: list[str] = []

    async def identity_for_uid(self, uid: str) -> IdentityScope | None:
        if self.identity and self.identity.uid == uid:
            return self.identity
        if self.canonical_identity and self.canonical_identity.uid == uid:
            return self.canonical_identity
        return None

    async def reservation_owned(self, **_: str) -> bool:
        return self.reservation

    async def completion_for_session(self, **_: str) -> CompletionSnapshot | None:
        return self.completion

    async def cleanup_objects(self, **_: str | None) -> tuple[ObjectRef, ...]:
        return self.objects

    async def delete_org(self, org_id: str) -> None:
        self.deleted_orgs.append(org_id)
        if self.identity is not None and self.identity.org_id == org_id:
            self.identity = None
        if self.canonical_identity is not None and self.canonical_identity.org_id == org_id:
            self.canonical_identity = None

    async def org_exists(self, org_id: str) -> bool:
        return any(
            identity is not None and identity.org_id == org_id
            for identity in (self.identity, self.canonical_identity)
        )

    async def restore_canonical_identity(
        self,
        account: object,
        *,
        manifest_version: str,
    ) -> None:
        del account, manifest_version


class FakeCleaner:
    def __init__(self, objects: tuple[ObjectRef, ...]) -> None:
        self.remaining = {(item.uri, item.generation) for item in objects}
        self.deleted: list[ObjectRef] = []

    async def delete_exact(self, reference: ObjectRef) -> None:
        self.deleted.append(reference)
        self.remaining.discard((reference.uri, reference.generation))

    async def exists(self, reference: ObjectRef) -> bool:
        return (reference.uri, reference.generation) in self.remaining


@pytest.mark.asyncio
async def test_firebase_admin_provisions_email_user_with_exact_uid_and_phone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = object()
    created: dict[str, object] = {}

    class Auth:
        class UserNotFoundError(Exception):
            pass

        @staticmethod
        def create_user(**kwargs: object) -> None:
            created.update(kwargs)

        @staticmethod
        def get_user(uid: str, *, app: object) -> SimpleNamespace:
            assert app is created["app"]
            assert uid == created["uid"]
            return SimpleNamespace(
                uid=uid,
                user_metadata=SimpleNamespace(creation_timestamp=1234),
            )

        @staticmethod
        def get_user_by_phone_number(phone_number: str, *, app: object) -> SimpleNamespace:
            assert app is created["app"]
            assert phone_number == created["phone_number"]
            return SimpleNamespace(
                uid=created["uid"],
                user_metadata=SimpleNamespace(creation_timestamp=1234),
            )

    monkeypatch.setitem(sys.modules, "firebase_admin", SimpleNamespace(auth=Auth))
    directory = object.__new__(FirebaseAdminDirectory)
    directory._app = app

    snapshot = await directory.provision_email_user(
        "new-firebase-uid",
        "disposable@example.test",
        "fixture-password",
        "+919999990104",
    )

    assert snapshot == FirebaseUserSnapshot("new-firebase-uid", 1234)
    assert created == {
        "uid": "new-firebase-uid",
        "email": "disposable@example.test",
        "password": "fixture-password",
        "phone_number": "+919999990104",
        "email_verified": True,
        "app": app,
    }


@pytest.mark.asyncio
async def test_firebase_admin_redacts_email_provisioning_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    email = "must-not-leak@example.test"
    password = "password-must-not-leak"

    class Auth:
        @staticmethod
        def create_user(**kwargs: object) -> None:
            raise RuntimeError(f"provider rejected {kwargs['email']} {kwargs['password']}")

    monkeypatch.setitem(sys.modules, "firebase_admin", SimpleNamespace(auth=Auth))
    directory = object.__new__(FirebaseAdminDirectory)
    directory._app = object()

    with pytest.raises(RuntimeError) as raised:
        await directory.provision_email_user(
            "new-firebase-uid",
            email,
            password,
            "+919999990104",
        )

    assert str(raised.value) == "disposable email Firebase provisioning failed"
    assert email not in str(raised.value)
    assert password not in str(raised.value)


@pytest.mark.asyncio
async def test_provision_email_records_only_new_uid_and_creation_time(
    tmp_path: Path,
    fixture: FreshFixture,
) -> None:
    started = datetime(2026, 7, 21, tzinfo=UTC)
    created_ms = round(started.timestamp() * 1_000) + 1

    class ProvisioningFirebase(FakeFirebase):
        async def provision_email_user(
            self,
            uid: str,
            email: str,
            password: str,
            phone_number: str,
        ) -> FirebaseUserSnapshot:
            assert email == "disposable@example.test"
            assert password == "fixture-password-must-not-persist"
            assert phone_number == self.phone
            user = FirebaseUserSnapshot(uid, created_ms)
            self.users[uid] = user
            self.phone_uid = uid
            return user

    firebase = ProvisioningFirebase(
        phone=fixture.phone_number,
        user=FirebaseUserSnapshot(fixture.canonical_uid, 100),
    )
    repository = _canonical_repository(fixture)
    state_file = StateFile(tmp_path / "state.json")
    await prepare_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        restorer=_restorer(firebase, fixture, repository),
        environment="deployed",
        started_at=started,
    )

    state = await provision_email_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        uid="new-signup-uid",
        email="disposable@example.test",
        password="fixture-password-must-not-persist",
    )

    assert state["phase"] == "prepared"
    assert state["disposable"] == {
        "uid": "new-signup-uid",
        "created_epoch_ms": created_ms,
    }
    serialized = state_file.path.read_text(encoding="utf-8").casefold()
    for forbidden in (
        "disposable@example.test",
        "fixture-password-must-not-persist",
        "email",
        "password",
        "phone",
        "secret",
        "token",
    ):
        assert forbidden not in serialized


@pytest.mark.asyncio
async def test_provision_email_command_reads_credentials_from_environment_only(
    tmp_path: Path,
    fixture: FreshFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = datetime(2026, 7, 21, tzinfo=UTC)
    created_ms = round(started.timestamp() * 1_000) + 1
    captured: dict[str, str] = {}

    class ProvisioningFirebase(FakeFirebase):
        async def provision_email_user(
            self,
            uid: str,
            email: str,
            password: str,
            phone_number: str,
        ) -> FirebaseUserSnapshot:
            captured.update(uid=uid, email=email, password=password)
            assert phone_number == self.phone
            user = FirebaseUserSnapshot(uid, created_ms)
            self.users[uid] = user
            self.phone_uid = uid
            return user

    firebase = ProvisioningFirebase(
        phone=fixture.phone_number,
        user=FirebaseUserSnapshot(fixture.canonical_uid, 100),
    )
    repository = _canonical_repository(fixture)
    state_file = StateFile(tmp_path / "state.json")
    await prepare_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        restorer=_restorer(firebase, fixture, repository),
        environment="deployed",
        started_at=started,
    )
    monkeypatch.setattr(
        m3_fixture_module,
        "Settings",
        lambda: SimpleNamespace(
            firebase_project_id="fixture-project",
            firebase_admin_credentials_json="",
        ),
    )
    monkeypatch.setattr(
        m3_fixture_module,
        "FirebaseAdminDirectory",
        lambda **_: firebase,
    )
    environment = {
        "VISAVOICE_M3_STATE_FILE": str(state_file.path),
        "VISAVOICE_M3_EMAIL_UID": "env-signup-uid",
        "VISAVOICE_M3_EMAIL": "env-disposable@example.test",
        "VISAVOICE_M3_EMAIL_PASSWORD": "env-password-must-not-persist",
    }

    result = await m3_fixture_module._run_command("provision-email", environment)

    assert captured == {
        "uid": "env-signup-uid",
        "email": "env-disposable@example.test",
        "password": "env-password-must-not-persist",
    }
    assert result["disposable"] == {
        "uid": "env-signup-uid",
        "created_epoch_ms": created_ms,
    }
    serialized = state_file.path.read_text(encoding="utf-8")
    assert environment["VISAVOICE_M3_EMAIL"] not in serialized
    assert environment["VISAVOICE_M3_EMAIL_PASSWORD"] not in serialized


def test_provision_email_cli_output_never_prints_credentials(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    email = "cli-must-not-leak@example.test"
    password = "cli-password-must-not-leak"
    monkeypatch.setenv("VISAVOICE_M3_EMAIL", email)
    monkeypatch.setenv("VISAVOICE_M3_EMAIL_PASSWORD", password)

    async def run_command(command: str, environment: object) -> dict[str, str]:
        del environment
        assert command == "provision-email"
        return {"phase": "prepared", "run_id": "safe-run-id"}

    monkeypatch.setattr(m3_fixture_module, "_run_command", run_command)

    assert m3_fixture_module.main(["provision-email"]) == 0
    output = "\n".join(capsys.readouterr()).casefold()
    assert email.casefold() not in output
    assert password.casefold() not in output


@pytest.mark.asyncio
async def test_record_identity_preserves_pre_recorded_firebase_uid_and_creation_time(
    tmp_path: Path,
    fixture: FreshFixture,
) -> None:
    started = datetime(2026, 7, 21, tzinfo=UTC)
    created_ms = round(started.timestamp() * 1_000) + 1
    firebase = FakeFirebase(
        phone=fixture.phone_number,
        user=FirebaseUserSnapshot(fixture.canonical_uid, 100),
    )
    repository = _canonical_repository(fixture)
    state_file = StateFile(tmp_path / "state.json")
    await prepare_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        restorer=_restorer(firebase, fixture, repository),
        environment="deployed",
        started_at=started,
    )
    uid = "pre-recorded-uid"
    firebase.users[uid] = FirebaseUserSnapshot(uid, created_ms)
    firebase.phone_uid = uid
    state = state_file.read()
    state["disposable"] = {"uid": uid, "created_epoch_ms": created_ms}
    state_file.replace(state)

    changed_uid = "changed-uid"
    firebase.users[changed_uid] = FirebaseUserSnapshot(changed_uid, created_ms)
    repository.identity = IdentityScope(
        uid=changed_uid,
        user_id="changed-user",
        org_id="changed-org",
        org_slug="personal-" + __import__("hashlib").sha256(changed_uid.encode()).hexdigest()[:20],
        workspace_type="personal",
    )
    with pytest.raises(RuntimeError, match="changed during the M3 run"):
        await record_identity(
            fixture=fixture,
            state_file=state_file,
            firebase=firebase,
            repository=repository,
            payload={"uid": changed_uid, "user_id": "changed-user", "org_id": "changed-org"},
        )

    repository.identity = IdentityScope(
        uid=uid,
        user_id="recorded-user",
        org_id="recorded-org",
        org_slug="personal-" + __import__("hashlib").sha256(uid.encode()).hexdigest()[:20],
        workspace_type="personal",
    )
    recorded = await record_identity(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        payload={"uid": uid, "user_id": "recorded-user", "org_id": "recorded-org"},
    )

    assert recorded["disposable"]["created_epoch_ms"] == created_ms


@pytest.mark.asyncio
async def test_cleanup_promotes_pre_recorded_firebase_user_when_db_identity_exists(
    tmp_path: Path,
    fixture: FreshFixture,
) -> None:
    started = datetime(2026, 7, 21, tzinfo=UTC)
    created_ms = round(started.timestamp() * 1_000) + 1

    class ProvisioningFirebase(FakeFirebase):
        async def provision_email_user(
            self,
            uid: str,
            email: str,
            password: str,
            phone_number: str,
        ) -> FirebaseUserSnapshot:
            del email, password
            assert phone_number == self.phone
            user = FirebaseUserSnapshot(uid, created_ms)
            self.users[uid] = user
            self.phone_uid = uid
            return user

    firebase = ProvisioningFirebase(
        phone=fixture.phone_number,
        user=FirebaseUserSnapshot(fixture.canonical_uid, 100),
    )
    repository = _canonical_repository(fixture)
    restorer = _restorer(firebase, fixture, repository)
    state_file = StateFile(tmp_path / "state.json")
    await prepare_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        restorer=restorer,
        environment="deployed",
        started_at=started,
    )
    uid = "signup-before-identity-record"
    await provision_email_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        uid=uid,
        email="disposable@example.test",
        password="fixture-password",
    )
    repository.identity = IdentityScope(
        uid=uid,
        user_id="provisioned-user",
        org_id="provisioned-org",
        org_slug="personal-" + __import__("hashlib").sha256(uid.encode()).hexdigest()[:20],
        workspace_type="personal",
    )
    cleaner = FakeCleaner(repository.objects)

    cleaned = await cleanup_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        object_cleaner=cleaner,
        restorer=restorer,
    )

    assert cleaned["phase"] == "cleaned"
    assert cleaned["disposable"] == {
        "uid": uid,
        "created_epoch_ms": created_ms,
        "user_id": "provisioned-user",
        "org_id": "provisioned-org",
    }
    assert repository.deleted_orgs == ["provisioned-org"]
    assert cleaner.deleted == list(repository.objects)
    assert firebase.deleted == [uid]
    assert all(cleaned["cleanup"].values())


@pytest.fixture
def fixture() -> FreshFixture:
    return load_fresh_fixture()


def _canonical_repository(fixture: FreshFixture) -> FakeRepository:
    repository = FakeRepository()
    repository.canonical_identity = IdentityScope(
        uid=fixture.canonical_uid,
        user_id=fixture.canonical_user_id,
        org_id=fixture.canonical_org_id,
        org_slug="seed-fresh-account",
        workspace_type=None,
    )
    return repository


def _restorer(
    firebase: FakeFirebase,
    fixture: FreshFixture,
    repository: FakeRepository,
) -> FakeRestorer:
    return FakeRestorer(firebase=firebase, fixture=fixture, repository=repository)


@pytest.mark.asyncio
async def test_prepare_unbinds_phone_but_preserves_canonical_uid_db_and_0600_state(
    tmp_path: Path,
    fixture: FreshFixture,
) -> None:
    firebase = FakeFirebase(
        phone=fixture.phone_number,
        user=FirebaseUserSnapshot(fixture.canonical_uid, 100),
    )
    repository = _canonical_repository(fixture)
    state_file = StateFile(tmp_path / "state.json")
    state = await prepare_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        restorer=_restorer(firebase, fixture, repository),
        environment="local",
        started_at=datetime(2026, 7, 21, tzinfo=UTC),
    )

    assert firebase.unbound == [fixture.canonical_uid]
    assert firebase.deleted == []
    assert await firebase.get_by_uid(fixture.canonical_uid) is not None
    assert await firebase.get_by_phone(fixture.phone_number) is None
    assert await repository.identity_for_uid(fixture.canonical_uid) is not None
    assert state["phase"] == "prepared"
    assert stat.S_IMODE(state_file.path.stat().st_mode) == 0o600
    serialized = state_file.path.read_text(encoding="utf-8").casefold()
    for forbidden in ("phone", "otp", "token", "password", "secret"):
        assert forbidden not in serialized


@pytest.mark.asyncio
async def test_prepare_refuses_mismatched_phone_lookup_before_any_delete(
    tmp_path: Path,
    fixture: FreshFixture,
) -> None:
    firebase = FakeFirebase(
        phone=fixture.phone_number,
        user=FirebaseUserSnapshot("unexpected-user", 100),
    )
    with pytest.raises(RuntimeError, match="canonical manifest UID"):
        await prepare_fixture(
            fixture=fixture,
            state_file=StateFile(tmp_path / "state.json"),
            firebase=firebase,
            repository=_canonical_repository(fixture),
            restorer=FakeRestorer(),
            environment="deployed",
        )
    assert firebase.deleted == []


@pytest.mark.asyncio
async def test_prepare_restores_canonical_binding_and_removes_state_after_release_failure(
    tmp_path: Path,
    fixture: FreshFixture,
) -> None:
    class FailingVerificationFirebase(FakeFirebase):
        failed = False

        async def get_by_uid(self, uid: str) -> FirebaseUserSnapshot | None:
            if self.unbound and not self.failed:
                self.failed = True
                raise ConnectionError("verification transport failed")
            return await super().get_by_uid(uid)

    firebase = FailingVerificationFirebase(
        phone=fixture.phone_number,
        user=FirebaseUserSnapshot(fixture.canonical_uid, 100),
    )

    repository = _canonical_repository(fixture)
    restorer = _restorer(firebase, fixture, repository)
    state_file = StateFile(tmp_path / "state.json")

    with pytest.raises(ConnectionError, match="verification transport failed"):
        await prepare_fixture(
            fixture=fixture,
            state_file=state_file,
            firebase=firebase,
            repository=repository,
            restorer=restorer,
            environment="deployed",
        )

    assert restorer.calls == 1
    assert not state_file.path.exists()
    assert (await firebase.get_by_phone(fixture.phone_number)).uid == fixture.canonical_uid
    assert (await firebase.get_by_uid(fixture.canonical_uid)).creation_timestamp_ms == 100


@pytest.mark.asyncio
async def test_canonical_restorer_redacts_secret_bearing_provider_failures(
    fixture: FreshFixture,
) -> None:
    secret = "fixture-password-must-not-leak"
    firebase = FakeFirebase(
        phone=fixture.phone_number,
        user=FirebaseUserSnapshot(fixture.canonical_uid, 100),
    )
    repository = FakeRepository()

    class SecretReader:
        async def read(self, _: str) -> str:
            return secret

    class FailingProvisioner:
        async def upsert(self, account: object, *, password: str) -> bool:
            del account
            raise RuntimeError(f"provider rejected password={password}")

    restorer = SeedCanonicalFreshRestorer(
        fixture=fixture,
        account=SimpleNamespace(
            password_secret_ref="projects/example/secrets/test/versions/latest"
        ),
        firebase=firebase,
        firebase_provisioner=FailingProvisioner(),
        secret_reader=SecretReader(),
        repository=repository,
    )

    with pytest.raises(RuntimeError) as raised:
        await restorer.restore_and_verify()

    assert str(raised.value) == "canonical Fresh fixture restoration failed"
    assert secret not in str(raised.value)


@pytest.mark.asyncio
async def test_canonical_restorer_rebinds_exact_uid_and_tenant(
    fixture: FreshFixture,
) -> None:
    firebase = FakeFirebase(
        phone=fixture.phone_number,
        user=FirebaseUserSnapshot(fixture.canonical_uid, 100),
    )
    await firebase.unbind_phone(fixture.canonical_uid)
    repository = _canonical_repository(fixture)
    account = SimpleNamespace(
        password_secret_ref="projects/example/secrets/test/versions/latest",
        firebase_uid=fixture.canonical_uid,
    )

    class SecretReader:
        async def read(self, _: str) -> str:
            return "in-memory-only"

    class Provisioner:
        async def upsert(self, candidate: object, *, password: str) -> bool:
            assert candidate is account
            assert password == "in-memory-only"
            firebase.phone_uid = fixture.canonical_uid
            return False

    restorer = SeedCanonicalFreshRestorer(
        fixture=fixture,
        account=account,
        firebase=firebase,
        firebase_provisioner=Provisioner(),
        secret_reader=SecretReader(),
        repository=repository,
    )

    await restorer.restore_and_verify()

    assert (await firebase.get_by_phone(fixture.phone_number)).uid == fixture.canonical_uid
    identity = await repository.identity_for_uid(fixture.canonical_uid)
    assert identity is not None
    assert (identity.user_id, identity.org_id) == (
        fixture.canonical_user_id,
        fixture.canonical_org_id,
    )


@pytest.mark.asyncio
async def test_cleanup_without_signup_rebinds_canonical_fixture(
    tmp_path: Path,
    fixture: FreshFixture,
) -> None:
    firebase = FakeFirebase(
        phone=fixture.phone_number,
        user=FirebaseUserSnapshot(fixture.canonical_uid, 100),
    )
    repository = _canonical_repository(fixture)
    restorer = _restorer(firebase, fixture, repository)
    state_file = StateFile(tmp_path / "state.json")
    await prepare_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        restorer=restorer,
        environment="local",
    )

    cleaned = await cleanup_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        object_cleaner=FakeCleaner(()),
        restorer=restorer,
    )

    assert cleaned["phase"] == "cleaned"
    assert restorer.calls == 1
    assert firebase.deleted == []
    assert (await firebase.get_by_phone(fixture.phone_number)).uid == fixture.canonical_uid
    assert await repository.identity_for_uid(fixture.canonical_uid) is not None


@pytest.mark.asyncio
async def test_cleanup_resumes_after_disposable_phone_release_precedes_failed_delete(
    tmp_path: Path,
    fixture: FreshFixture,
) -> None:
    class FailOnceDeleteFirebase(FakeFirebase):
        failed = False

        async def delete_uid(self, uid: str) -> None:
            if uid != fixture.canonical_uid and not self.failed:
                self.failed = True
                raise ConnectionError("delete transport failed")
            await super().delete_uid(uid)

    started = datetime(2026, 7, 21, tzinfo=UTC)
    firebase = FailOnceDeleteFirebase(
        phone=fixture.phone_number,
        user=FirebaseUserSnapshot(fixture.canonical_uid, 100),
    )
    repository = _canonical_repository(fixture)
    restorer = _restorer(firebase, fixture, repository)
    state_file = StateFile(tmp_path / "state.json")
    await prepare_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        restorer=restorer,
        environment="local",
        started_at=started,
    )
    uid = "signup-delete-retry"
    created_ms = round(started.timestamp() * 1_000) + 1
    firebase.users[uid] = FirebaseUserSnapshot(uid, created_ms)
    firebase.phone_uid = uid
    repository.identity = IdentityScope(
        uid=uid,
        user_id="delete-retry-user",
        org_id="delete-retry-org",
        org_slug="personal-" + __import__("hashlib").sha256(uid.encode()).hexdigest()[:20],
        workspace_type="personal",
    )
    await record_identity(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        payload={"uid": uid, "user_id": "delete-retry-user", "org_id": "delete-retry-org"},
    )
    cleaner = FakeCleaner(repository.objects)

    with pytest.raises(ConnectionError, match="delete transport failed"):
        await cleanup_fixture(
            fixture=fixture,
            state_file=state_file,
            firebase=firebase,
            repository=repository,
            object_cleaner=cleaner,
            restorer=restorer,
        )

    interrupted = state_file.read()
    assert interrupted["cleanup"]["firebase_released"] is True
    assert interrupted["cleanup"]["firebase_deleted"] is False
    assert interrupted["cleanup"]["canonical_restored"] is True
    assert await firebase.get_by_uid(uid) is not None
    assert (await firebase.get_by_phone(fixture.phone_number)).uid == fixture.canonical_uid

    cleaned = await cleanup_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        object_cleaner=cleaner,
        restorer=restorer,
    )

    assert cleaned["phase"] == "cleaned"
    assert firebase.deleted == [uid]
    assert firebase.events.index(f"unbind:{uid}") < firebase.events.index(f"delete:{uid}")
    assert (await firebase.get_by_phone(fixture.phone_number)).uid == fixture.canonical_uid


@pytest.mark.asyncio
async def test_recorded_literal_signup_reservation_completion_and_exact_cleanup(
    tmp_path: Path,
    fixture: FreshFixture,
) -> None:
    started = datetime(2026, 7, 21, tzinfo=UTC)
    firebase = FakeFirebase(
        phone=fixture.phone_number,
        user=FirebaseUserSnapshot(fixture.canonical_uid, 100),
    )
    repository = _canonical_repository(fixture)
    state_file = StateFile(tmp_path / "state.json")
    await prepare_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        restorer=_restorer(firebase, fixture, repository),
        environment="local",
        started_at=started,
    )
    uid = "literal-signup-uid"
    created_ms = round(started.timestamp() * 1_000) + 1
    firebase.users[uid] = FirebaseUserSnapshot(uid, created_ms)
    firebase.phone_uid = uid
    repository.identity = IdentityScope(
        uid=uid,
        user_id="disposable-user",
        org_id="disposable-org",
        org_slug="personal-" + __import__("hashlib").sha256(uid.encode()).hexdigest()[:20],
        workspace_type="personal",
    )
    await record_identity(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        payload={"uid": uid, "user_id": "disposable-user", "org_id": "disposable-org"},
    )
    repository.reservation = True
    await record_reservation(
        state_file=state_file,
        repository=repository,
        payload={
            "uid": uid,
            "plan_id": "plan_0123456789abcdef01234567",
            "session_id": "session-m3",
        },
    )
    repository.completion = CompletionSnapshot(
        "completed",
        "ready",
        5,
        42_000,
        "gemini",
        "gemini-3.1-pro-preview",
        2,
        44_000,
        75_000,
    )
    completed = await record_completion(
        state_file=state_file,
        repository=repository,
        payload={
            "uid": uid,
            "total_monotonic_ms": 900_000,
            "report_ready_after_voice_ms": 179_999,
            "finding_count": 7,
            "unique_audio_count": 9,
            "judge_provider": "gemini",
            "judge_model": "gemini-3.1-pro-preview",
            "judge_attempts": 2,
            "judge_latency_ms": 44_000,
            "judge_cost_microusd": 75_000,
        },
    )
    assert completed["evidence"]["document_count"] == 5

    cleaner = FakeCleaner(repository.objects)
    cleaned = await cleanup_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        object_cleaner=cleaner,
        restorer=_restorer(firebase, fixture, repository),
    )
    assert cleaned["phase"] == "cleaned"
    assert cleaner.deleted == list(repository.objects)
    assert repository.deleted_orgs == ["disposable-org"]
    assert firebase.unbound == [fixture.canonical_uid, uid]
    assert firebase.deleted == [uid]
    assert firebase.events.index(f"unbind:{uid}") < firebase.events.index(f"delete:{uid}")
    assert (await firebase.get_by_phone(fixture.phone_number)).uid == fixture.canonical_uid
    assert await firebase.get_by_uid(fixture.canonical_uid) is not None
    assert all(cleaned["cleanup"].values())


@pytest.mark.asyncio
async def test_cleanup_can_recover_after_identity_recording_before_reservation(
    tmp_path: Path,
    fixture: FreshFixture,
) -> None:
    started = datetime(2026, 7, 21, tzinfo=UTC)
    firebase = FakeFirebase(
        phone=fixture.phone_number,
        user=FirebaseUserSnapshot(fixture.canonical_uid, 100),
    )
    repository = _canonical_repository(fixture)
    state_file = StateFile(tmp_path / "state.json")
    await prepare_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        restorer=_restorer(firebase, fixture, repository),
        environment="local",
        started_at=started,
    )
    uid = "signup-before-reservation"
    created_ms = round(started.timestamp() * 1_000) + 1
    firebase.users[uid] = FirebaseUserSnapshot(uid, created_ms)
    firebase.phone_uid = uid
    repository.identity = IdentityScope(
        uid=uid,
        user_id="user-before-reservation",
        org_id="org-before-reservation",
        org_slug="personal-" + __import__("hashlib").sha256(uid.encode()).hexdigest()[:20],
        workspace_type="personal",
    )
    await record_identity(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        payload={
            "uid": uid,
            "user_id": "user-before-reservation",
            "org_id": "org-before-reservation",
        },
    )
    cleaner = FakeCleaner(repository.objects)
    cleaned = await cleanup_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        object_cleaner=cleaner,
        restorer=_restorer(firebase, fixture, repository),
    )
    assert cleaned["phase"] == "cleaned"
    assert firebase.deleted[-1] == uid


@pytest.mark.asyncio
async def test_cleanup_recovers_a_signup_created_before_identity_recording(
    tmp_path: Path,
    fixture: FreshFixture,
) -> None:
    started = datetime(2026, 7, 21, tzinfo=UTC)
    firebase = FakeFirebase(
        phone=fixture.phone_number,
        user=FirebaseUserSnapshot(fixture.canonical_uid, 100),
    )
    repository = _canonical_repository(fixture)
    state_file = StateFile(tmp_path / "state.json")
    await prepare_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        restorer=_restorer(firebase, fixture, repository),
        environment="local",
        started_at=started,
    )
    uid = "signup-before-auth-me"
    firebase.users[uid] = FirebaseUserSnapshot(uid, round(started.timestamp() * 1_000) + 1)
    firebase.phone_uid = uid
    cleaned = await cleanup_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        object_cleaner=FakeCleaner(()),
        restorer=_restorer(firebase, fixture, repository),
    )
    assert cleaned["phase"] == "cleaned"
    assert cleaned["disposable"]["uid"] == uid
    assert firebase.deleted[-1] == uid
    assert firebase.unbound[-1] == uid
    assert (await firebase.get_by_phone(fixture.phone_number)).uid == fixture.canonical_uid


@pytest.mark.asyncio
async def test_record_identity_refuses_manifest_uid_or_preexisting_user(
    tmp_path: Path,
    fixture: FreshFixture,
) -> None:
    started = datetime(2026, 7, 21, tzinfo=UTC)
    firebase = FakeFirebase(
        phone=fixture.phone_number,
        user=FirebaseUserSnapshot(fixture.canonical_uid, 100),
    )
    repository = _canonical_repository(fixture)
    state_file = StateFile(tmp_path / "state.json")
    await prepare_fixture(
        fixture=fixture,
        state_file=state_file,
        firebase=firebase,
        repository=repository,
        restorer=_restorer(firebase, fixture, repository),
        environment="local",
        started_at=started,
    )
    firebase.users[fixture.canonical_uid] = FirebaseUserSnapshot(
        fixture.canonical_uid,
        round(started.timestamp() * 1_000) + 1,
    )
    with pytest.raises(RuntimeError, match="manifest Firebase UID"):
        await record_identity(
            fixture=fixture,
            state_file=state_file,
            firebase=firebase,
            repository=FakeRepository(),
            payload={"uid": fixture.canonical_uid, "user_id": "user", "org_id": "org"},
        )

    old_uid = "old-disposable"
    firebase.users[old_uid] = FirebaseUserSnapshot(old_uid, round(started.timestamp() * 1_000) - 1)
    with pytest.raises(RuntimeError, match="predates"):
        await record_identity(
            fixture=fixture,
            state_file=state_file,
            firebase=firebase,
            repository=FakeRepository(),
            payload={"uid": old_uid, "user_id": "user", "org_id": "org"},
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("total_ms", "report_ms", "message"),
    [
        (1_200_000, 1, "20 minutes"),
        (1, 180_000, "180 seconds"),
    ],
)
async def test_completion_time_limits_are_strict(
    tmp_path: Path,
    fixture: FreshFixture,
    total_ms: int,
    report_ms: int,
    message: str,
) -> None:
    state = {
        "state_version": 1,
        "phase": "reservation_recorded",
        "run_id": "run",
        "environment": "local",
        "run_started_at": "2026-07-21T00:00:00+00:00",
        "run_started_epoch_ms": 1,
        "manifest_sha256": fixture.manifest_sha256,
        "manifest_version": fixture.manifest_version,
        "canonical": {
            "uid": fixture.canonical_uid,
            "org_id": "canonical-org",
            "user_id": "canonical-user",
        },
        "disposable": {"uid": "uid", "user_id": "user", "org_id": "org", "created_epoch_ms": 2},
        "reservation": {"uid": "uid", "plan_id": "plan", "session_id": "session"},
        "cleanup": {
            "objects_deleted": False,
            "db_deleted": False,
            "firebase_deleted": False,
            "absence_verified": False,
        },
    }
    state_file = StateFile(tmp_path / f"{message}.json")
    state_file.create(state)
    repository = FakeRepository()
    repository.completion = CompletionSnapshot(
        "completed",
        "ready",
        5,
        42_000,
        "gemini",
        "gemini-3.1-pro-preview",
        2,
        44_000,
        75_000,
    )
    with pytest.raises(RuntimeError, match=message):
        await record_completion(
            state_file=state_file,
            repository=repository,
            payload={
                "uid": "uid",
                "total_monotonic_ms": total_ms,
                "report_ready_after_voice_ms": report_ms,
                "finding_count": 1,
                "unique_audio_count": 1,
                "judge_provider": "gemini",
                "judge_model": "gemini-3.1-pro-preview",
                "judge_attempts": 2,
                "judge_latency_ms": 44_000,
                "judge_cost_microusd": 75_000,
            },
        )


@pytest.mark.asyncio
async def test_completion_rejects_server_report_latency_at_three_minutes(
    tmp_path: Path,
    fixture: FreshFixture,
) -> None:
    state_file = StateFile(tmp_path / "state.json")
    state_file.create(
        {
            "state_version": 1,
            "phase": "reservation_recorded",
            "run_id": "run",
            "environment": "local",
            "run_started_at": "2026-07-21T00:00:00+00:00",
            "run_started_epoch_ms": 1,
            "manifest_sha256": fixture.manifest_sha256,
            "manifest_version": fixture.manifest_version,
            "canonical": {"uid": fixture.canonical_uid},
            "disposable": {
                "uid": "uid",
                "user_id": "user",
                "org_id": "org",
                "created_epoch_ms": 2,
            },
            "reservation": {"uid": "uid", "plan_id": "plan", "session_id": "session"},
            "cleanup": {
                "objects_deleted": False,
                "db_deleted": False,
                "firebase_deleted": False,
                "absence_verified": False,
            },
        }
    )
    repository = FakeRepository()
    repository.completion = CompletionSnapshot(
        "completed",
        "ready",
        5,
        180_000,
        "gemini",
        "gemini-3.1-pro-preview",
        2,
        44_000,
        75_000,
    )
    with pytest.raises(RuntimeError, match="persisted completion"):
        await record_completion(
            state_file=state_file,
            repository=repository,
            payload={
                "uid": "uid",
                "total_monotonic_ms": 100,
                "report_ready_after_voice_ms": 100,
                "finding_count": 1,
                "unique_audio_count": 1,
                "judge_provider": "gemini",
                "judge_model": "gemini-3.1-pro-preview",
                "judge_attempts": 2,
                "judge_latency_ms": 44_000,
                "judge_cost_microusd": 75_000,
            },
        )


def test_state_file_rejects_sensitive_keys_and_overwrite(tmp_path: Path) -> None:
    state_file = StateFile(tmp_path / "state.json")
    with pytest.raises(ValueError, match="forbidden key"):
        state_file.create({"state_version": 1, "id_token": "never"})
    state_file.create({"state_version": 1, "phase": "safe"})
    with pytest.raises(RuntimeError, match="refusing to overwrite"):
        state_file.create({"state_version": 1, "phase": "other"})


def test_cleanup_can_discover_one_unrecorded_ui_reservation() -> None:
    assert (
        _resolve_cleanup_session_id(
            sessions=[SimpleNamespace(id="session-1")],
            plans=[SimpleNamespace(reserved_session_id="session-1")],
            recorded_session_id=None,
        )
        == "session-1"
    )
    assert (
        _resolve_cleanup_session_id(
            sessions=[],
            plans=[SimpleNamespace(reserved_session_id="session-reserved")],
            recorded_session_id=None,
        )
        == "session-reserved"
    )


def test_cleanup_refuses_ambiguous_or_mismatched_ui_reservations() -> None:
    with pytest.raises(RuntimeError, match="unexpected reservations"):
        _resolve_cleanup_session_id(
            sessions=[SimpleNamespace(id="session-1"), SimpleNamespace(id="session-2")],
            plans=[SimpleNamespace(reserved_session_id="session-1")],
            recorded_session_id=None,
        )
    with pytest.raises(RuntimeError, match="state does not match"):
        _resolve_cleanup_session_id(
            sessions=[SimpleNamespace(id="session-1")],
            plans=[SimpleNamespace(reserved_session_id="session-1")],
            recorded_session_id="session-other",
        )


def test_state_file_rejects_symlink_targets(tmp_path: Path) -> None:
    target = tmp_path / "target.json"
    target.write_text("do not replace", encoding="utf-8")
    symlink = tmp_path / "state.json"
    symlink.symlink_to(target)
    with pytest.raises(RuntimeError, match="refusing to overwrite"):
        StateFile(symlink).create({"state_version": 1, "phase": "safe"})
    assert target.read_text(encoding="utf-8") == "do not replace"


def test_manifest_requires_exactly_one_fresh_account(tmp_path: Path) -> None:
    manifest_path = Path(__file__).parents[2] / "assets/mock-profiles/manifest.json"
    original = json.loads(manifest_path.read_text())
    fresh = next(
        account
        for account in original["authentication_fixtures"]["accounts"]
        if account["kind"] == "fresh"
    )
    original["authentication_fixtures"]["accounts"].append(dict(fresh))
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(original), encoding="utf-8")
    with pytest.raises(RuntimeError, match="exactly one Fresh"):
        load_fresh_fixture(path)
