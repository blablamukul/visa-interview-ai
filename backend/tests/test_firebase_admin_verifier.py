from __future__ import annotations

import pytest
from firebase_admin import auth

from backend.app.auth import IdTokenVerificationError, IdTokenVerifierUnavailableError
from backend.app.auth.firebase_admin import FirebaseAdminIdTokenVerifier


async def test_firebase_admin_verifier_maps_verified_claims_and_checks_revocation() -> None:
    calls: list[tuple[str, object, bool]] = []
    firebase_app = object()

    def verify_id_token(
        token: str,
        *,
        app: object,
        check_revoked: bool,
    ) -> dict[str, object]:
        calls.append((token, app, check_revoked))
        return {
            "uid": "firebase-user-1",
            "email": "arjun.test@visavoice.invalid",
            "email_verified": True,
            "name": "Arjun Mehta",
            "phone_number": "+919999000001",
        }

    verifier = FirebaseAdminIdTokenVerifier(
        firebase_app,
        verify_function=verify_id_token,
    )

    principal = await verifier.verify("fresh-id-token")

    assert principal.uid == "firebase-user-1"
    assert principal.email == "arjun.test@visavoice.invalid"
    assert principal.email_verified is True
    assert principal.display_name == "Arjun Mehta"
    assert principal.phone_number == "+919999000001"
    assert calls == [("fresh-id-token", firebase_app, True)]


@pytest.mark.parametrize(
    "verify_result",
    [ValueError("bad token"), {"email": "missing.uid@visavoice.invalid"}],
)
async def test_firebase_admin_verifier_normalizes_invalid_tokens(
    verify_result: Exception | dict[str, object],
) -> None:
    def verify_id_token(
        token: str,
        *,
        app: object,
        check_revoked: bool,
    ) -> dict[str, object]:
        del token, app, check_revoked
        if isinstance(verify_result, Exception):
            raise verify_result
        return verify_result

    verifier = FirebaseAdminIdTokenVerifier(
        object(),
        verify_function=verify_id_token,
    )

    with pytest.raises(IdTokenVerificationError) as rejected:
        await verifier.verify("untrusted-token")

    assert rejected.value.code == "invalid_token"
    assert "untrusted-token" not in str(rejected.value)


async def test_firebase_certificate_outage_is_not_reported_as_bad_credentials() -> None:
    def verify_id_token(
        token: str,
        *,
        app: object,
        check_revoked: bool,
    ) -> dict[str, object]:
        del token, app, check_revoked
        raise auth.CertificateFetchError("certificate endpoint unavailable", RuntimeError())

    verifier = FirebaseAdminIdTokenVerifier(
        object(),
        verify_function=verify_id_token,
    )

    with pytest.raises(IdTokenVerifierUnavailableError):
        await verifier.verify("valid-shape-token")


async def test_deleted_firebase_user_cannot_reuse_an_old_token() -> None:
    def verify_id_token(
        token: str,
        *,
        app: object,
        check_revoked: bool,
    ) -> dict[str, object]:
        del token, app, check_revoked
        raise auth.UserNotFoundError("user was deleted")

    verifier = FirebaseAdminIdTokenVerifier(
        object(),
        verify_function=verify_id_token,
    )

    with pytest.raises(IdTokenVerificationError) as rejected:
        await verifier.verify("old-id-token")

    assert rejected.value.code == "user_not_found"
