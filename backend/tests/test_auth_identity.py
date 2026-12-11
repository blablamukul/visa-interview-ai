from __future__ import annotations

from sqlalchemy.exc import IntegrityError

from backend.app.auth import AuthPrincipal
from backend.app.auth.identity import (
    IdentityProvisioningService,
    IdentityRecord,
    NewPersonalIdentity,
    provision_firebase_identity,
)
from backend.app.models import Organization, User


class InMemoryIdentityRepository:
    def __init__(self) -> None:
        self.by_uid: dict[str, IdentityRecord] = {}

    async def find_by_firebase_uid(self, firebase_uid: str) -> IdentityRecord | None:
        return self.by_uid.get(firebase_uid)

    async def create_personal_identity(self, identity: NewPersonalIdentity) -> IdentityRecord:
        record = IdentityRecord(
            user_id=identity.user_id,
            org_id=identity.org_id,
            firebase_uid=identity.firebase_uid,
            email=identity.email,
            display_name=identity.display_name,
            role="member",
        )
        self.by_uid[record.firebase_uid] = record
        return record

    async def update_profile(
        self,
        identity: IdentityRecord,
        *,
        email: str | None,
        display_name: str | None,
    ) -> IdentityRecord:
        updated = IdentityRecord(
            user_id=identity.user_id,
            org_id=identity.org_id,
            firebase_uid=identity.firebase_uid,
            email=email,
            display_name=display_name,
            role=identity.role,
        )
        self.by_uid[identity.firebase_uid] = updated
        return updated


async def test_first_verified_identity_gets_one_personal_member_workspace() -> None:
    repository = InMemoryIdentityRepository()
    service = IdentityProvisioningService(repository)

    identity = await service.provision(
        AuthPrincipal(
            uid="firebase-user-1",
            email="arjun.test@visavoice.invalid",
            email_verified=True,
            display_name="Arjun Mehta",
            phone_number=None,
        )
    )

    assert identity.firebase_uid == "firebase-user-1"
    assert identity.email == "arjun.test@visavoice.invalid"
    assert identity.display_name == "Arjun Mehta"
    assert identity.role == "member"
    assert identity.user_id
    assert identity.org_id
    assert len(repository.by_uid) == 1


async def test_returning_identity_preserves_tenant_and_refreshes_firebase_profile() -> None:
    repository = InMemoryIdentityRepository()
    service = IdentityProvisioningService(repository)
    first = await service.provision(
        AuthPrincipal(
            uid="firebase-user-1",
            email="old.test@visavoice.invalid",
            email_verified=True,
            display_name="Old Name",
            phone_number=None,
        )
    )

    returning = await service.provision(
        AuthPrincipal(
            uid="firebase-user-1",
            email="arjun.test@visavoice.invalid",
            email_verified=True,
            display_name="Arjun Mehta",
            phone_number=None,
        )
    )

    assert returning.user_id == first.user_id
    assert returning.org_id == first.org_id
    assert returning.email == "arjun.test@visavoice.invalid"
    assert returning.display_name == "Arjun Mehta"
    assert len(repository.by_uid) == 1


class EmptySqlAlchemySession:
    def __init__(self) -> None:
        self.added: list[object] = []
        self.commits = 0

    async def scalar(self, statement: object) -> object | None:
        del statement
        return None

    def add_all(self, instances: list[object]) -> None:
        self.added.extend(instances)

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        raise AssertionError("A non-conflicting provision must not roll back")


async def test_sqlalchemy_integration_creates_linked_org_and_user_rows() -> None:
    session = EmptySqlAlchemySession()

    identity = await provision_firebase_identity(
        session,  # type: ignore[arg-type]
        AuthPrincipal(
            uid="firebase-user-2",
            email=None,
            email_verified=False,
            display_name=None,
            phone_number="+919999000001",
        ),
    )

    organization = next(row for row in session.added if isinstance(row, Organization))
    user = next(row for row in session.added if isinstance(row, User))
    assert user.org_id == organization.id == identity.org_id
    assert user.id == identity.user_id
    assert user.firebase_uid == "firebase-user-2"
    assert user.role == "member"
    assert session.commits == 1


class ConcurrentProvisionSession:
    def __init__(self) -> None:
        self.scalar_calls = 0
        self.rollbacks = 0
        self.concurrent_user = User(
            id="concurrent-user",
            org_id="concurrent-org",
            firebase_uid="firebase-user-3",
            email="priya.test@visavoice.invalid",
            display_name="Priya Nair",
            role="member",
            quotas={},
        )

    async def scalar(self, statement: object) -> object | None:
        del statement
        self.scalar_calls += 1
        return None if self.scalar_calls == 1 else self.concurrent_user

    def add_all(self, instances: list[object]) -> None:
        del instances

    async def commit(self) -> None:
        raise IntegrityError("INSERT", {}, RuntimeError("unique firebase uid"))

    async def rollback(self) -> None:
        self.rollbacks += 1


async def test_concurrent_first_login_recovers_the_uid_linked_user() -> None:
    session = ConcurrentProvisionSession()

    identity = await provision_firebase_identity(
        session,  # type: ignore[arg-type]
        AuthPrincipal(
            uid="firebase-user-3",
            email="priya.test@visavoice.invalid",
            email_verified=True,
            display_name="Priya Nair",
            phone_number=None,
        ),
    )

    assert identity.user_id == "concurrent-user"
    assert identity.org_id == "concurrent-org"
    assert session.rollbacks == 1
