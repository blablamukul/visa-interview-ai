from backend.app.auth.admin import (
    AdminAccessPolicy,
    AdminAuthorizationError,
)
from backend.app.auth.dependencies import (
    get_admin_access_policy,
    get_authenticated_identity,
    require_superadmin,
)
from backend.app.auth.firebase_admin import (
    FirebaseAdminIdTokenVerifier,
    create_firebase_admin_verifier,
)
from backend.app.auth.http import require_firebase_principal
from backend.app.auth.identity import (
    AuthenticatedIdentity,
    IdentityProvisioningService,
    IdentityRecord,
    provision_firebase_identity,
)
from backend.app.auth.setup import (
    configure_authentication,
    configure_firebase_authentication,
)
from backend.app.auth.types import AuthPrincipal
from backend.app.auth.verifier import (
    IdTokenVerificationError,
    IdTokenVerifier,
    IdTokenVerifierUnavailableError,
)
from backend.app.auth.websocket import (
    MAX_WEBSOCKET_AUTH_FRAME_BYTES,
    WEBSOCKET_AUTH_TIMEOUT_SECONDS,
    WebSocketAuthenticationError,
    authenticate_websocket_first_frame,
)

__all__ = [
    "MAX_WEBSOCKET_AUTH_FRAME_BYTES",
    "WEBSOCKET_AUTH_TIMEOUT_SECONDS",
    "AdminAccessPolicy",
    "AdminAuthorizationError",
    "AuthPrincipal",
    "AuthenticatedIdentity",
    "FirebaseAdminIdTokenVerifier",
    "IdTokenVerificationError",
    "IdTokenVerifier",
    "IdTokenVerifierUnavailableError",
    "IdentityProvisioningService",
    "IdentityRecord",
    "WebSocketAuthenticationError",
    "authenticate_websocket_first_frame",
    "configure_authentication",
    "configure_firebase_authentication",
    "create_firebase_admin_verifier",
    "get_admin_access_policy",
    "get_authenticated_identity",
    "provision_firebase_identity",
    "require_firebase_principal",
    "require_superadmin",
]
