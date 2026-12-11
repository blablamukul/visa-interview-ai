from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.auth.types import AuthPrincipal
from backend.app.models import Organization, User
from backend.app.models.base import new_id


@dataclass(frozen=True, slots=True)
class IdentityRecord:
    user_id: str
    org_id: str
    firebase_uid: str
    email: str | None
    display_name: str | None
    role: str


@dataclass(frozen=True, slots=True)
class AuthenticatedIdentity:
    principal: AuthPrincipal
    user: IdentityRecord


@dataclass(frozen=True, slots=True)
class NewPersonalIdentity:
    user_id: str
    org_id: str
    org_name: str
    org_slug: str
    firebase_uid: str
    email: str | None
    display_name: str | None


class IdentityRepository(Protocol):
    async def find_by_firebase_uid(self, firebase_uid: str) -> IdentityRecord | None: ...

    async def create_personal_identity(self, identity: NewPersonalIdentity) -> IdentityRecord: ...

    async def update_profile(
        self,
        identity: IdentityRecord,
        *,
        email: str | None,
        display_name: str | None,
    ) -> IdentityRecord: ...


class IdentityProvisioningService:
    """Resolve a Firebase UID to one tenant-scoped application user."""

    def __init__(self, repository: IdentityRepository) -> None:
        self._repository = repository

    async def provision(self, principal: AuthPrincipal) -> IdentityRecord:
        existing = await self._repository.find_by_firebase_uid(principal.uid)
        if existing is not None:
            return await self._repository.update_profile(
                existing,
                email=principal.email,
                display_name=principal.display_name,
            )

        workspace_name = principal.display_name or principal.email or "VisaVoice applicant"
        digest = hashlib.sha256(principal.uid.encode("utf-8")).hexdigest()[:20]
        return await self._repository.create_personal_identity(
            NewPersonalIdentity(
                user_id=new_id(),
                org_id=new_id(),
                org_name=f"{workspace_name} workspace",
                org_slug=f"personal-{digest}",
                firebase_uid=principal.uid,
                email=principal.email,
                display_name=principal.display_name,
            )
        )


class SqlAlchemyIdentityRepository:
    """Persist Firebase identities in the existing tenant/user schema."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_by_firebase_uid(self, firebase_uid: str) -> IdentityRecord | None:
        user = await self._session.scalar(select(User).where(User.firebase_uid == firebase_uid))
        return _record_from_user(user) if user is not None else None

    async def create_personal_identity(self, identity: NewPersonalIdentity) -> IdentityRecord:
        organization = Organization(
            id=identity.org_id,
            name=identity.org_name,
            slug=identity.org_slug,
            settings={"workspace_type": "personal"},
        )
        user = User(
            id=identity.user_id,
            org_id=identity.org_id,
            firebase_uid=identity.firebase_uid,
            email=identity.email,
            display_name=identity.display_name,
            role="member",
            quotas={},
        )
        self._session.add_all([organization, user])
        try:
            await self._session.commit()
        except IntegrityError:
            await self._session.rollback()
            concurrent = await self.find_by_firebase_uid(identity.firebase_uid)
            if concurrent is None:
                raise
            return concurrent
        return _record_from_user(user)

    async def update_profile(
        self,
        identity: IdentityRecord,
        *,
        email: str | None,
        display_name: str | None,
    ) -> IdentityRecord:
        user = await self._session.scalar(
            select(User).where(User.firebase_uid == identity.firebase_uid)
        )
        if user is None:
            raise RuntimeError("Provisioned Firebase user disappeared during profile refresh")
        if user.email != email or user.display_name != display_name:
            user.email = email
            user.display_name = display_name
            await self._session.commit()
        return _record_from_user(user)


async def provision_firebase_identity(
    session: AsyncSession,
    principal: AuthPrincipal,
) -> IdentityRecord:
    """Integration helper for HTTP and WebSocket entrypoints."""

    return await IdentityProvisioningService(SqlAlchemyIdentityRepository(session)).provision(
        principal
    )


def _record_from_user(user: User) -> IdentityRecord:
    return IdentityRecord(
        user_id=user.id,
        org_id=user.org_id,
        firebase_uid=user.firebase_uid,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
    )
