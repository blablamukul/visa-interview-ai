from __future__ import annotations

import json
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.app.app_factory import create_realtime_app
from backend.app.auth import (
    WEBSOCKET_AUTH_TIMEOUT_SECONDS,
    AuthPrincipal,
    IdentityRecord,
    IdTokenVerificationError,
)
from backend.app.config import Settings
from backend.app.models import Organization, User
from backend.app.realtime.router import RealtimeSessionRequest

TEST_PLAN_ID = "plan_0123456789abcdef01234567"


def test_realtime_authentication_default_deadline_is_five_seconds() -> None:
    assert WEBSOCKET_AUTH_TIMEOUT_SECONDS == 5.0


class RecordingVerifier:
    def __init__(self, *, reject: bool = False) -> None:
        self.reject = reject
        self.tokens: list[str] = []

    async def verify(self, id_token: str) -> AuthPrincipal:
        self.tokens.append(id_token)
        if self.reject:
            raise IdTokenVerificationError("invalid_token")
        return AuthPrincipal(
            uid="firebase-user-1",
            email="arjun.test@visavoice.invalid",
            email_verified=True,
            display_name="Arjun Mehta",
            phone_number=None,
        )


class RecordingProvisioner:
    def __init__(self) -> None:
        self.principals: list[AuthPrincipal] = []

    async def __call__(self, principal: AuthPrincipal) -> IdentityRecord:
        self.principals.append(principal)
        return IdentityRecord(
            user_id="user-from-firebase",
            org_id="org-from-firebase",
            firebase_uid=principal.uid,
            email=principal.email,
            display_name=principal.display_name,
            role="member",
        )


def _auth_app(
    *,
    verifier: RecordingVerifier,
    provisioner: RecordingProvisioner,
    timeout_seconds: float | None = None,
    max_frame_bytes: int | None = None,
):
    app = create_realtime_app(settings=Settings(app_env="test", database_url="", redis_url=""))
    app.state.firebase_id_token_verifier = verifier
    app.state.realtime_identity_provisioner = provisioner
    if timeout_seconds is not None:
        app.state.realtime_auth_timeout_seconds = timeout_seconds
    if max_frame_bytes is not None:
        app.state.realtime_auth_max_frame_bytes = max_frame_bytes
    return app


def _assert_generic_auth_rejection(websocket, *, expected_close_code: int = 1008) -> None:
    error = websocket.receive_json()
    assert error == {
        "type": "error",
        "code": "authentication_failed",
        "message": "The interview connection could not be authenticated.",
        "fatal": True,
    }
    with pytest.raises(WebSocketDisconnect) as disconnected:
        websocket.receive_json()
    assert disconnected.value.code == expected_close_code
    assert disconnected.value.reason == "authentication failed"


@pytest.mark.parametrize(
    "first_frame",
    [
        {"type": "client_ready", "session_id": "session-1"},
        {"type": "authenticate", "id_token": ""},
    ],
)
def test_unauthenticated_first_frame_has_no_provisioning_or_runner_side_effects(
    first_frame: dict[str, str],
) -> None:
    verifier = RecordingVerifier()
    provisioner = RecordingProvisioner()
    app = _auth_app(verifier=verifier, provisioner=provisioner)
    runner_calls: list[RealtimeSessionRequest] = []

    async def runner(websocket, request: RealtimeSessionRequest) -> None:
        runner_calls.append(request)
        await websocket.close(code=1000)

    app.state.realtime_session_runner = runner

    with TestClient(app) as client:
        with client.websocket_connect("/ws/browser/session-1") as websocket:
            websocket.send_json(first_frame)
            _assert_generic_auth_rejection(websocket)

    assert provisioner.principals == []
    assert runner_calls == []


def test_authentication_precedes_session_request_validation() -> None:
    verifier = RecordingVerifier()
    provisioner = RecordingProvisioner()
    app = _auth_app(verifier=verifier, provisioner=provisioner)

    with TestClient(app) as client:
        with client.websocket_connect("/ws/browser/session.bad") as websocket:
            websocket.send_json({"type": "client_ready", "session_id": "session.bad"})
            _assert_generic_auth_rejection(websocket)

    assert verifier.tokens == []
    assert provisioner.principals == []


def test_invalid_firebase_token_has_no_provisioning_or_runner_side_effects() -> None:
    verifier = RecordingVerifier(reject=True)
    provisioner = RecordingProvisioner()
    app = _auth_app(verifier=verifier, provisioner=provisioner)
    runner_calls: list[RealtimeSessionRequest] = []

    async def runner(websocket, request: RealtimeSessionRequest) -> None:
        runner_calls.append(request)
        await websocket.close(code=1000)

    app.state.realtime_session_runner = runner

    with TestClient(app) as client:
        with client.websocket_connect("/ws/browser/session-1") as websocket:
            websocket.send_json({"type": "authenticate", "id_token": "invalid-secret-token"})
            _assert_generic_auth_rejection(websocket)

    assert verifier.tokens == ["invalid-secret-token"]
    assert provisioner.principals == []
    assert runner_calls == []


def test_authentication_timeout_has_no_verifier_or_session_side_effects() -> None:
    verifier = RecordingVerifier()
    provisioner = RecordingProvisioner()
    app = _auth_app(
        verifier=verifier,
        provisioner=provisioner,
        timeout_seconds=0.001,
    )
    runner_calls: list[RealtimeSessionRequest] = []

    async def runner(websocket, request: RealtimeSessionRequest) -> None:
        runner_calls.append(request)
        await websocket.close(code=1000)

    app.state.realtime_session_runner = runner

    with TestClient(app) as client:
        with client.websocket_connect("/ws/browser/session-1") as websocket:
            _assert_generic_auth_rejection(websocket)

    assert verifier.tokens == []
    assert provisioner.principals == []
    assert runner_calls == []


def test_oversized_authentication_frame_has_no_verifier_or_session_side_effects() -> None:
    verifier = RecordingVerifier()
    provisioner = RecordingProvisioner()
    app = _auth_app(
        verifier=verifier,
        provisioner=provisioner,
        max_frame_bytes=64,
    )
    runner_calls: list[RealtimeSessionRequest] = []

    async def runner(websocket, request: RealtimeSessionRequest) -> None:
        runner_calls.append(request)
        await websocket.close(code=1000)

    app.state.realtime_session_runner = runner

    first_frame = json.dumps({"type": "authenticate", "id_token": "x" * 256})
    with TestClient(app) as client:
        with client.websocket_connect("/ws/browser/session-1") as websocket:
            websocket.send_text(first_frame)
            _assert_generic_auth_rejection(websocket)

    assert verifier.tokens == []
    assert provisioner.principals == []
    assert runner_calls == []


def test_verified_firebase_identity_is_the_only_session_identity_source() -> None:
    verifier = RecordingVerifier()
    provisioner = RecordingProvisioner()
    app = _auth_app(verifier=verifier, provisioner=provisioner)
    observed: list[RealtimeSessionRequest] = []

    async def runner(websocket, request: RealtimeSessionRequest) -> None:
        observed.append(request)
        await websocket.close(code=1000)

    app.state.realtime_session_runner = runner

    with TestClient(app) as client:
        with client.websocket_connect(
            f"/ws/browser/session-1?user_id=attacker&org_id=attacker-org&plan={TEST_PLAN_ID}"
        ) as websocket:
            websocket.send_json({"type": "authenticate", "id_token": "valid-firebase-token"})

    assert verifier.tokens == ["valid-firebase-token"]
    assert [principal.uid for principal in provisioner.principals] == ["firebase-user-1"]
    assert len(observed) == 1
    assert observed[0].user_id == "user-from-firebase"
    assert observed[0].org_id == "org-from-firebase"


def test_auth_frame_is_consumed_and_client_ready_remains_for_session_runtime() -> None:
    verifier = RecordingVerifier()
    provisioner = RecordingProvisioner()
    app = _auth_app(verifier=verifier, provisioner=provisioner)
    runtime_frames: list[dict[str, object]] = []

    async def runner(websocket, request: RealtimeSessionRequest) -> None:
        del request
        runtime_frames.append(await websocket.receive_json())
        await websocket.close(code=1000)

    app.state.realtime_session_runner = runner

    with TestClient(app) as client:
        with client.websocket_connect(
            f"/ws/browser/session-frames?plan={TEST_PLAN_ID}"
        ) as websocket:
            websocket.send_json({"type": "authenticate", "id_token": "valid-firebase-token"})
            websocket.send_json(
                {"type": "client_ready", "session_id": "session-frames", "muted": False}
            )

    assert runtime_frames == [
        {"type": "client_ready", "session_id": "session-frames", "muted": False}
    ]


class RecordingIdentitySession:
    def __init__(self, trace: list[str]) -> None:
        self.trace = trace
        self.added: list[object] = []

    async def scalar(self, statement: object) -> object | None:
        del statement
        return None

    def add_all(self, instances: list[object]) -> None:
        self.trace.append("identity_rows_added")
        self.added.extend(instances)

    async def commit(self) -> None:
        self.trace.append("identity_transaction_committed")

    async def rollback(self) -> None:
        raise AssertionError("Successful identity provisioning must not roll back")


class RecordingDatabase:
    def __init__(self, trace: list[str]) -> None:
        self.trace = trace
        self.identity_session = RecordingIdentitySession(trace)

    @asynccontextmanager
    async def session(self):
        self.trace.append("identity_transaction_entered")
        try:
            yield self.identity_session
        finally:
            self.trace.append("identity_transaction_exited")


class RecordingResources:
    def __init__(self, trace: list[str]) -> None:
        self.database = RecordingDatabase(trace)


def test_verified_uid_is_provisioned_in_database_before_session_runner() -> None:
    verifier = RecordingVerifier()
    app = create_realtime_app(settings=Settings(app_env="test", database_url="", redis_url=""))
    app.state.firebase_id_token_verifier = verifier
    trace: list[str] = []
    observed: list[RealtimeSessionRequest] = []

    async def runner(websocket, request: RealtimeSessionRequest) -> None:
        trace.append("runner_started")
        observed.append(request)
        await websocket.close(code=1000)

    app.state.realtime_session_runner = runner

    with TestClient(app) as client:
        resources = RecordingResources(trace)
        app.state.resources = resources
        with client.websocket_connect(
            f"/ws/browser/session-transaction?plan={TEST_PLAN_ID}"
        ) as websocket:
            websocket.send_json({"type": "authenticate", "id_token": "valid-firebase-token"})

    user = next(row for row in resources.database.identity_session.added if isinstance(row, User))
    organization = next(
        row for row in resources.database.identity_session.added if isinstance(row, Organization)
    )
    assert observed[0].user_id == user.id
    assert observed[0].org_id == user.org_id == organization.id
    assert trace == [
        "identity_transaction_entered",
        "identity_rows_added",
        "identity_transaction_committed",
        "identity_transaction_exited",
        "runner_started",
    ]
