from __future__ import annotations

import pytest

from backend.app.auth import AuthPrincipal
from backend.app.auth.admin import AdminAccessPolicy, AdminAuthorizationError
from backend.app.auth.identity import IdentityRecord


def test_superadmin_requires_verified_allowlisted_email_and_database_role() -> None:
    policy = AdminAccessPolicy.from_csv(" owner@visavoice.invalid, SECOND@visavoice.invalid ")
    principal = AuthPrincipal(
        uid="firebase-admin-1",
        email="OWNER@visavoice.invalid",
        email_verified=True,
        display_name="Owner",
        phone_number=None,
    )
    identity = IdentityRecord(
        user_id="admin-user",
        org_id="admin-org",
        firebase_uid="firebase-admin-1",
        email="owner@visavoice.invalid",
        display_name="Owner",
        role="superadmin",
    )

    assert policy.authorize(principal, identity) is identity


@pytest.mark.parametrize(
    ("email", "email_verified", "role", "firebase_uid"),
    [
        ("owner@visavoice.invalid", False, "superadmin", "firebase-admin-1"),
        ("other@visavoice.invalid", True, "superadmin", "firebase-admin-1"),
        ("owner@visavoice.invalid", True, "member", "firebase-admin-1"),
        ("owner@visavoice.invalid", True, "superadmin", "different-firebase-user"),
        (None, True, "superadmin", "firebase-admin-1"),
    ],
)
def test_superadmin_denies_when_any_gate_is_missing(
    email: str | None,
    email_verified: bool,
    role: str,
    firebase_uid: str,
) -> None:
    policy = AdminAccessPolicy.from_csv("owner@visavoice.invalid")
    principal = AuthPrincipal(
        uid="firebase-admin-1",
        email=email,
        email_verified=email_verified,
        display_name="Owner",
        phone_number=None,
    )
    identity = IdentityRecord(
        user_id="admin-user",
        org_id="admin-org",
        firebase_uid=firebase_uid,
        email=email,
        display_name="Owner",
        role=role,
    )

    with pytest.raises(AdminAuthorizationError, match="Superadmin access denied"):
        policy.authorize(principal, identity)
