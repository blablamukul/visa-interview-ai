from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from starlette.websockets import WebSocketDisconnect

import backend.app.realtime.router as realtime_router_module
from backend.app.app_factory import create_realtime_app
from backend.app.auth import AuthPrincipal, IdentityRecord
from backend.app.config import Settings
from backend.app.planner import InterviewPlan
from backend.app.realtime.plan_context import RealtimePlanContext, RealtimePlanContextError
from backend.app.realtime.router import (
    M1_DEMO_ORG_ID,
    M1_DEMO_USER_ID,
    RealtimeSessionRequest,
    _load_realtime_plan_context,
    _provider_session,
    run_default_realtime_session,
)


class TestVerifier:
    async def verify(self, id_token: str) -> AuthPrincipal:
        assert id_token == "m1-test-token"
        return AuthPrincipal(
            uid="m1-test-firebase-user",
            email="m1.test@visavoice.invalid",
            email_verified=True,
            display_name="M1 Test Applicant",
            phone_number=None,
        )


def _authenticated_realtime_app(
    *,
    user_id: str = M1_DEMO_USER_ID,
    org_id: str = M1_DEMO_ORG_ID,
):
    app = create_realtime_app(settings=Settings(app_env="test", database_url="", redis_url=""))
    app.state.firebase_id_token_verifier = TestVerifier()

    async def provision(principal: AuthPrincipal) -> IdentityRecord:
        return IdentityRecord(
            user_id=user_id,
            org_id=org_id,
            firebase_uid=principal.uid,
            email=principal.email,
            display_name=principal.display_name,
            role="member",
        )

    app.state.realtime_identity_provisioner = provision
    return app


def _send_authentication(websocket) -> None:
    websocket.send_json({"type": "authenticate", "id_token": "m1-test-token"})


def test_browser_websocket_routes_into_injected_session_runner() -> None:
    app = _authenticated_realtime_app()
    observed: list[RealtimeSessionRequest] = []

    async def runner(websocket, request: RealtimeSessionRequest) -> None:
        observed.append(request)
        await websocket.send_json({"type": "session_ready", "session_id": request.session_id})
        await websocket.close(code=1000)

    app.state.realtime_session_runner = runner

    with TestClient(app) as client:
        with client.websocket_connect(
            "/ws/browser/session-1?provider=AZURE&realism=full"
            "&user_id=attacker-user&org_id=attacker-org&azure_role=realtime_alternate"
            "&plan=plan_0123456789abcdef01234567"
        ) as websocket:
            _send_authentication(websocket)
            assert websocket.receive_json() == {
                "type": "session_ready",
                "session_id": "session-1",
            }

    assert len(observed) == 1
    assert observed[0].session_id == "session-1"
    assert observed[0].provider == "azure"
    assert observed[0].realism == "full_consulate"
    assert observed[0].user_id == M1_DEMO_USER_ID
    assert observed[0].org_id == M1_DEMO_ORG_ID
    assert observed[0].azure_role == "realtime_alternate"
    assert observed[0].plan_id == "plan_0123456789abcdef01234567"


def test_browser_websocket_uses_provisioned_identity_over_query_values() -> None:
    app = _authenticated_realtime_app(user_id="server-user", org_id="server-org")
    observed: list[RealtimeSessionRequest] = []

    async def runner(websocket, request: RealtimeSessionRequest) -> None:
        observed.append(request)
        await websocket.close(code=1000)

    app.state.realtime_session_runner = runner

    with TestClient(app) as client:
        with client.websocket_connect(
            "/ws/browser/opaque_01?user_id=other-user&org_id=other-org"
            "&plan=plan_0123456789abcdef01234567"
        ) as websocket:
            _send_authentication(websocket)

    assert observed[0].user_id == "server-user"
    assert observed[0].org_id == "server-org"


def test_non_harness_user_must_supply_a_reserved_plan() -> None:
    app = _authenticated_realtime_app(user_id="user-arjun", org_id="org-arjun")
    called = False

    async def runner(websocket, request: RealtimeSessionRequest) -> None:
        nonlocal called
        del websocket, request
        called = True

    app.state.realtime_session_runner = runner

    with TestClient(app) as client:
        with client.websocket_connect("/ws/browser/session-arjun") as websocket:
            _send_authentication(websocket)
            error = websocket.receive_json()
            assert error["type"] == "error"
            assert error["code"] == "plan_required"
            with pytest.raises(WebSocketDisconnect) as disconnected:
                websocket.receive_json()

    assert disconnected.value.code == 1008
    assert called is False


@pytest.mark.asyncio
async def test_runtime_uses_injected_tenant_scoped_plan_loader() -> None:
    observed: list[dict[str, str]] = []
    expected_context = object()

    class Loader:
        async def load(self, **kwargs):
            observed.append(kwargs)
            return expected_context

    websocket = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(realtime_plan_context_loader=Loader()))
    )
    request = RealtimeSessionRequest(
        session_id="session-arjun",
        provider="gemini",
        realism="standard",
        user_id="user-arjun",
        org_id="org-arjun",
        plan_id="plan_0123456789abcdef01234567",
    )

    context = await _load_realtime_plan_context(websocket, request, db=object())

    assert context is expected_context
    assert observed == [
        {
            "plan_id": "plan_0123456789abcdef01234567",
            "session_id": "session-arjun",
            "org_id": "org-arjun",
            "user_id": "user-arjun",
        }
    ]


@pytest.mark.asyncio
async def test_default_runtime_consumes_plan_prompt_voice_and_exact_versions(monkeypatch) -> None:
    plan = InterviewPlan.model_construct(
        schema_version=1,
        plan_id="plan_0123456789abcdef01234567",
        case_file_id="case-arjun",
        case_file_version=2,
        visa_type="F1",
        persona_id="strict",
        time_budget_sec=240,
        opening="Pass your passport.",
        probe_areas=(),
        traps=(),
        interruption_policy=SimpleNamespace(patience_sec=11, style="terse direct re-ask"),
        closing_behavior="End abruptly.",
        history_notes="No history.",
        archetypes=("loan_funded",),
        selected_bank_entry_ids=(),
    )
    context = RealtimePlanContext(
        plan=plan,
        session_kind="interview",
        case_file_id="case-arjun",
        case_file_version=2,
        case_snapshot={"resolved_data": {"identity": {"full_name": "Arjun Mehta"}}},
        persona_id="strict",
        persona_version=1,
        persona_snapshot={"patience_ms": 11_000, "want_grace_ms": 7_000},
        provider_voices={"gemini-3.1-flash-live-preview": "Charon"},
        system_instruction="strict persona plus compact plan",
        prompt_snapshot={"sha256": "a" * 64},
        prompt_snapshot_sha256="a" * 64,
    )

    class Loader:
        async def load(self, **kwargs):
            del kwargs
            return context

    class Database:
        def session(self):
            class Context:
                async def __aenter__(self):
                    return object()

                async def __aexit__(self, exc_type, exc, traceback):
                    del exc_type, exc, traceback

            return Context()

    resources = SimpleNamespace(database=Database(), recording_storage=object())
    settings = SimpleNamespace(
        realtime_hard_limit_seconds=480,
        gemini_live_model="gemini-3.1-flash-live-preview",
    )
    websocket = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                settings=settings,
                resources=resources,
                realtime_plan_context_loader=Loader(),
            )
        )
    )
    request = RealtimeSessionRequest(
        session_id="session-arjun",
        provider="gemini",
        realism="standard",
        user_id="user-arjun",
        org_id="org-arjun",
        plan_id=plan.plan_id,
    )
    provider_calls = []
    runtime_configs = []

    def provider_session(settings, provider, **kwargs):
        del settings
        provider_calls.append((provider, kwargs))
        return object(), object(), {"provider": provider, "model": "gemini-live"}

    async def create_turn_engine(*args, **kwargs):
        del args, kwargs
        return object(), {"mode": "local"}

    class Runtime:
        def __init__(self, *, config, **kwargs):
            del kwargs
            runtime_configs.append(config)

        async def run(self):
            return None

    monkeypatch.setattr(realtime_router_module, "_provider_session", provider_session)
    monkeypatch.setattr(realtime_router_module, "create_local_turn_engine", create_turn_engine)
    monkeypatch.setattr(realtime_router_module, "OfficerAudioPipeline", lambda config: object())
    monkeypatch.setattr(realtime_router_module, "audio_config_for_realism", lambda value: value)
    monkeypatch.setattr(realtime_router_module, "SessionRecorder", lambda **kwargs: object())
    monkeypatch.setattr(realtime_router_module, "RealtimeSessionRuntime", Runtime)

    await run_default_realtime_session(websocket, request)

    assert provider_calls == [
        (
            "gemini",
            {
                "azure_role": None,
                "system_instruction": "strict persona plus compact plan",
                "voice": "Charon",
            },
        )
    ]
    assert len(runtime_configs) == 1
    runtime_config = runtime_configs[0]
    assert runtime_config.plan is plan
    assert runtime_config.case_file_id == "case-arjun"
    assert runtime_config.case_file_version == 2
    assert runtime_config.persona_id == "strict"
    assert runtime_config.persona_version == 1
    assert runtime_config.hard_limit_seconds == 240


@pytest.mark.parametrize(
    ("path", "expected_code"),
    (
        (f"/ws/browser/{'a' * 33}", "invalid_session_id"),
        ("/ws/browser/session.bad", "invalid_session_id"),
        ("/ws/browser/session-2?provider=openai", "unsupported_provider"),
        ("/ws/browser/session-3?realism=cinematic", "unsupported_realism"),
        (
            "/ws/browser/session-4?provider=azure&azure_role=unmapped",
            "unsupported_azure_role",
        ),
        ("/ws/browser/session-5?plan=not-a-plan", "invalid_plan_id"),
    ),
)
def test_browser_websocket_rejects_invalid_request_before_runner(
    path: str,
    expected_code: str,
) -> None:
    app = _authenticated_realtime_app()
    called = False

    async def runner(websocket, request: RealtimeSessionRequest) -> None:
        nonlocal called
        called = True

    app.state.realtime_session_runner = runner

    with TestClient(app) as client:
        with client.websocket_connect(path) as websocket:
            _send_authentication(websocket)
            error = websocket.receive_json()
            assert error["type"] == "error"
            assert error["code"] == expected_code
            assert error["fatal"] is True
            assert error["message"]
            with pytest.raises(WebSocketDisconnect) as disconnected:
                websocket.receive_json()

    assert disconnected.value.code == 1008
    assert called is False


def test_browser_websocket_reports_reused_session_id_cleanly() -> None:
    app = _authenticated_realtime_app()

    class DuplicateSessionError(Exception):
        sqlstate = "23505"
        constraint_name = "interview_sessions_pkey"

    async def runner(websocket, request: RealtimeSessionRequest) -> None:
        raise IntegrityError("INSERT", {}, DuplicateSessionError())

    app.state.realtime_session_runner = runner

    with TestClient(app) as client:
        with client.websocket_connect("/ws/browser/already-used") as websocket:
            _send_authentication(websocket)
            error = websocket.receive_json()
            assert error["type"] == "error"
            assert error["code"] == "session_already_exists"
            assert error["fatal"] is True
            with pytest.raises(WebSocketDisconnect) as disconnected:
                websocket.receive_json()

    assert disconnected.value.code == 1008


def test_browser_websocket_reports_unavailable_plan_without_starting_session() -> None:
    app = _authenticated_realtime_app()

    async def runner(websocket, request: RealtimeSessionRequest) -> None:
        del websocket, request
        raise RealtimePlanContextError(
            "plan_not_found",
            "The selected interview plan is unavailable for this session.",
        )

    app.state.realtime_session_runner = runner

    with TestClient(app) as client:
        with client.websocket_connect(
            "/ws/browser/session-arjun?plan=plan_0123456789abcdef01234567"
        ) as websocket:
            _send_authentication(websocket)
            assert websocket.receive_json() == {
                "type": "error",
                "code": "plan_not_found",
                "message": "The selected interview plan is unavailable for this session.",
                "fatal": True,
            }
            with pytest.raises(WebSocketDisconnect) as disconnected:
                websocket.receive_json()

    assert disconnected.value.code == 1008


def test_azure_provider_session_uses_validated_operational_role() -> None:
    settings = Settings(
        azure_openai_endpoint="https://example.openai.azure.com",
        azure_openai_api_key="secret",
        azure_realtime_role="realtime_mini",
    )

    _bridge, provider_config, snapshot = _provider_session(settings, "azure")

    assert provider_config.model == "gpt-realtime-2.1-mini"
    assert snapshot["model"] == "gpt-realtime-2.1-mini"
    assert snapshot["deployment_role"] == "realtime_mini"


def test_azure_provider_session_allows_explicit_mapped_role() -> None:
    settings = Settings(
        azure_openai_endpoint="https://example.openai.azure.com",
        azure_openai_api_key="secret",
        google_api_key="secret",
    )

    _bridge, provider_config, snapshot = _provider_session(
        settings,
        "azure",
        azure_role="realtime_alternate",
    )

    assert provider_config.model == "gpt-realtime-2"
    assert snapshot["deployment_role"] == "realtime_alternate"


@pytest.mark.parametrize(
    ("provider", "voice"),
    (("gemini", "Charon"), ("azure", "cedar")),
)
def test_provider_session_uses_plan_prompt_and_persona_voice(
    provider: str,
    voice: str,
) -> None:
    settings = Settings(
        azure_openai_endpoint="https://example.openai.azure.com",
        azure_openai_api_key="secret",
        google_api_key="secret",
    )

    _bridge, provider_config, snapshot = _provider_session(
        settings,
        provider,
        system_instruction="strict persona plus compact plan",
        voice=voice,
    )

    assert provider_config.system_instruction == "strict persona plus compact plan"
    assert provider_config.voice == voice
    assert snapshot["voice"] == voice


def test_officer_closes_only_with_the_runtime_owned_verdict_instruction() -> None:
    settings = Settings(
        azure_openai_endpoint="https://example.openai.azure.com",
        azure_openai_api_key="secret",
    )

    _bridge, provider_config, _snapshot = _provider_session(settings, "azure")

    assert "until the runtime explicitly ends the session" in provider_config.system_instruction
    assert "choose and announce exactly one simulated verdict" in (
        provider_config.system_instruction
    )
    assert "Never dismiss the applicant on your own" in provider_config.system_instruction
