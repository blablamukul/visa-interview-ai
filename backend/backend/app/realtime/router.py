from __future__ import annotations

import contextlib
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy.exc import IntegrityError

from backend.app.audio_config import audio_config_for_realism
from backend.app.auth import (
    MAX_WEBSOCKET_AUTH_FRAME_BYTES,
    WEBSOCKET_AUTH_TIMEOUT_SECONDS,
    AuthPrincipal,
    IdentityRecord,
    IdTokenVerifier,
    WebSocketAuthenticationError,
    authenticate_websocket_first_frame,
    provision_firebase_identity,
)
from backend.app.realtime.audio_effects import OfficerAudioPipeline
from backend.app.realtime.bridges import (
    AzureDeploymentMapping,
    AzureRealtimeBridge,
    AzureRealtimeCredentials,
    GeminiLiveBridge,
    GoogleGenAILiveSessionFactory,
    ProviderSessionConfig,
)
from backend.app.realtime.persistence import RealtimeRepository
from backend.app.realtime.plan_context import (
    RealtimePlanContext,
    RealtimePlanContextError,
    RealtimePlanContextLoader,
    SqlAlchemyRealtimePlanContextLoader,
)
from backend.app.realtime.protocol import encode_server_event
from backend.app.realtime.recording import SessionRecorder
from backend.app.realtime.session_runtime import (
    AssistantPlaybackState,
    BrowserMessage,
    RealtimeSessionRuntime,
    SessionRuntimeConfig,
)
from backend.app.realtime.turn_taking import (
    TurnTakingConfig,
    create_local_turn_engine,
)

router = APIRouter(prefix="/ws", tags=["realtime"])
logger = logging.getLogger(__name__)

M1_DEMO_USER_ID = "m1-demo-user"
M1_DEMO_ORG_ID = "m1-demo-org"
_SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
_PLAN_ID_PATTERN = re.compile(r"^plan_[a-f0-9]{24}$")
_SUPPORTED_PROVIDERS = frozenset({"gemini", "azure"})
_SUPPORTED_AZURE_ROLES = frozenset({"realtime_default", "realtime_mini", "realtime_alternate"})
_REALISM_ALIASES = {
    "clean": "clean",
    "standard": "standard",
    "full": "full_consulate",
    "full_consulate": "full_consulate",
}

NEUTRAL_OFFICER_INSTRUCTION = """You are a simulated F1 visa interview officer.
Stay in character as a neutral, professional, efficient officer. Ask one concise
question at a time and use one or two sentences per turn. Probe vague answers,
but never coach, encourage, or give feedback. When the runtime explicitly tells
you the interview is complete, choose and announce exactly one simulated verdict:
either approval or refusal under section 214(b). Never claim real government
authority. If asked for feedback, say: I ask the questions here. Continue questioning
until the runtime explicitly ends the session. Never dismiss the applicant on your own.
Begin with: Pass your passport. Why are you going to the United States?"""


@dataclass(frozen=True, slots=True)
class RealtimeSessionRequest:
    session_id: str
    provider: str
    realism: str
    user_id: str
    org_id: str
    azure_role: str | None = None
    plan_id: str | None = None


SessionRunner = Callable[[WebSocket, RealtimeSessionRequest], Awaitable[None]]
RealtimeIdentityProvisioner = Callable[[AuthPrincipal], Awaitable[IdentityRecord]]


class RealtimeRequestError(ValueError):
    def __init__(self, *, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class WebSocketBrowserTransport:
    def __init__(self, websocket: WebSocket) -> None:
        self.websocket = websocket
        self.disconnected = False

    async def receive(self) -> BrowserMessage:
        if self.disconnected:
            return BrowserMessage.disconnect()
        try:
            message = await self.websocket.receive()
        except WebSocketDisconnect:
            self.disconnected = True
            return BrowserMessage.disconnect()
        message_type = message.get("type")
        if message_type == "websocket.disconnect":
            self.disconnected = True
            return BrowserMessage.disconnect()
        if (audio := message.get("bytes")) is not None:
            return BrowserMessage.audio(audio)
        if (text := message.get("text")) is not None:
            return BrowserMessage.text(text)
        return BrowserMessage.text("{}")

    async def send_text(self, message: str) -> None:
        await self.websocket.send_text(message)

    async def send_bytes(self, audio: bytes) -> None:
        await self.websocket.send_bytes(audio)

    async def close(self, *, code: int = 1000, reason: str = "") -> None:
        if self.disconnected:
            return
        self.disconnected = True
        await self.websocket.close(code=code, reason=reason)


async def _load_realtime_plan_context(
    websocket: WebSocket,
    request: RealtimeSessionRequest,
    *,
    db: Any,
) -> RealtimePlanContext | None:
    if request.plan_id is None:
        return None
    injected: RealtimePlanContextLoader | None = getattr(
        websocket.app.state,
        "realtime_plan_context_loader",
        None,
    )
    loader = injected or SqlAlchemyRealtimePlanContextLoader(db)
    return await loader.load(
        plan_id=request.plan_id,
        session_id=request.session_id,
        org_id=request.org_id,
        user_id=request.user_id,
    )


@router.get("", summary="Realtime service information")
async def realtime_root() -> dict[str, str]:
    return {"service": "realtime", "status": "ok"}


@router.websocket("/browser/{session_id}")
async def browser_interview(websocket: WebSocket, session_id: str) -> None:
    await websocket.accept()
    try:
        identity = await _authenticate_realtime_identity(websocket)
    except WebSocketAuthenticationError as exc:
        logger.info("Realtime authentication rejected code=%s", exc.code)
        await _reject_websocket_authentication(websocket, close_code=exc.close_code)
        return
    except Exception:
        logger.exception("Realtime identity provisioning failed")
        await _reject_websocket_authentication(websocket, close_code=1011)
        return
    try:
        request = _build_session_request(websocket, session_id, identity=identity)
    except RealtimeRequestError as exc:
        await _reject_websocket_request(
            websocket,
            code=exc.code,
            message=exc.message,
        )
        return
    runner: SessionRunner = getattr(
        websocket.app.state,
        "realtime_session_runner",
        run_default_realtime_session,
    )
    try:
        await runner(websocket, request)
    except RealtimePlanContextError as exc:
        await _reject_websocket_request(
            websocket,
            code=exc.code,
            message=exc.message,
        )
    except IntegrityError as exc:
        if _is_reused_session_violation(exc):
            logger.info("Realtime session ID was already used session_id=%s", session_id)
            await _reject_websocket_request(
                websocket,
                code="session_already_exists",
                message="This interview session has already started.",
            )
            return
        await _send_session_start_failure(websocket, session_id)
    except Exception:
        await _send_session_start_failure(websocket, session_id)


async def _authenticate_realtime_identity(websocket: WebSocket) -> IdentityRecord:
    verifier: IdTokenVerifier | None = getattr(
        websocket.app.state,
        "firebase_id_token_verifier",
        None,
    )
    if verifier is None:
        raise WebSocketAuthenticationError(
            "authentication_unavailable",
            "Authentication is temporarily unavailable.",
            close_code=1011,
        )
    timeout_seconds = getattr(
        websocket.app.state,
        "realtime_auth_timeout_seconds",
        WEBSOCKET_AUTH_TIMEOUT_SECONDS,
    )
    max_frame_bytes = getattr(
        websocket.app.state,
        "realtime_auth_max_frame_bytes",
        MAX_WEBSOCKET_AUTH_FRAME_BYTES,
    )
    principal = await authenticate_websocket_first_frame(
        websocket,
        verifier,
        timeout_seconds=timeout_seconds,
        max_frame_bytes=max_frame_bytes,
    )
    injected: RealtimeIdentityProvisioner | None = getattr(
        websocket.app.state,
        "realtime_identity_provisioner",
        None,
    )
    if injected is not None:
        identity = await injected(principal)
    else:
        resources = websocket.app.state.resources
        async with resources.database.session() as db:
            identity = await provision_firebase_identity(db, principal)
    if identity.firebase_uid != principal.uid:
        raise WebSocketAuthenticationError(
            "identity_mismatch",
            "Authentication is temporarily unavailable.",
            close_code=1011,
        )
    return identity


def _build_session_request(
    websocket: WebSocket,
    session_id: str,
    *,
    identity: IdentityRecord,
) -> RealtimeSessionRequest:
    if not _SESSION_ID_PATTERN.fullmatch(session_id):
        raise RealtimeRequestError(
            code="invalid_session_id",
            message=(
                "The interview session identifier must be 1 to 32 characters and use "
                "only letters, numbers, hyphens, or underscores."
            ),
        )

    settings = websocket.app.state.settings
    provider = websocket.query_params.get("provider", settings.realtime_provider).strip().lower()
    if provider not in _SUPPORTED_PROVIDERS:
        raise RealtimeRequestError(
            code="unsupported_provider",
            message="The selected realtime provider is not available.",
        )

    raw_realism = websocket.query_params.get("realism", "standard")
    normalized_realism = raw_realism.strip().lower().replace("-", "_").replace(" ", "_")
    realism = _REALISM_ALIASES.get(normalized_realism)
    if realism is None:
        raise RealtimeRequestError(
            code="unsupported_realism",
            message="The selected realism level is not available.",
        )

    raw_azure_role = websocket.query_params.get("azure_role")
    azure_role = raw_azure_role.strip().lower() if raw_azure_role else None
    if azure_role is not None and azure_role not in _SUPPORTED_AZURE_ROLES:
        raise RealtimeRequestError(
            code="unsupported_azure_role",
            message="The selected Azure realtime deployment role is not available.",
        )

    raw_plan_id = websocket.query_params.get("plan")
    plan_id = raw_plan_id.strip() if raw_plan_id else None
    if plan_id is not None and not _PLAN_ID_PATTERN.fullmatch(plan_id):
        raise RealtimeRequestError(
            code="invalid_plan_id",
            message="The selected interview plan identifier is invalid.",
        )
    if plan_id is None and identity.user_id != M1_DEMO_USER_ID:
        raise RealtimeRequestError(
            code="plan_required",
            message="A prepared interview plan is required.",
        )

    return RealtimeSessionRequest(
        session_id=session_id,
        provider=provider,
        realism=realism,
        user_id=identity.user_id,
        org_id=identity.org_id,
        azure_role=azure_role,
        plan_id=plan_id,
    )


async def _reject_websocket_request(
    websocket: WebSocket,
    *,
    code: str,
    message: str,
) -> None:
    with contextlib.suppress(Exception):
        await websocket.send_text(
            encode_server_event(
                "error",
                code=code,
                message=message,
                fatal=True,
            )
        )
    with contextlib.suppress(Exception):
        await websocket.close(code=1008, reason=code)


async def _reject_websocket_authentication(
    websocket: WebSocket,
    *,
    close_code: int,
) -> None:
    with contextlib.suppress(Exception):
        await websocket.send_text(
            encode_server_event(
                "error",
                code="authentication_failed",
                message="The interview connection could not be authenticated.",
                fatal=True,
            )
        )
    with contextlib.suppress(Exception):
        await websocket.close(code=close_code, reason="authentication failed")


async def _send_session_start_failure(websocket: WebSocket, session_id: str) -> None:
    logger.exception("Realtime session failed to start session_id=%s", session_id)
    with contextlib.suppress(Exception):
        await websocket.send_text(
            encode_server_event(
                "error",
                code="session_start_failed",
                message="The interview session could not start.",
                fatal=True,
            )
        )
    with contextlib.suppress(Exception):
        await websocket.close(code=1011, reason="session start failed")


def _is_reused_session_violation(exc: IntegrityError) -> bool:
    originals = tuple(
        item for item in (exc.orig, getattr(exc.orig, "__cause__", None)) if item is not None
    )
    if not any(
        getattr(item, "sqlstate", None) == "23505" or getattr(item, "pgcode", None) == "23505"
        for item in originals
    ):
        return False
    session_constraints = {"interview_sessions_pkey", "uq_interview_sessions_id_org"}
    constraint_names = {
        str(name)
        for item in originals
        if (name := getattr(item, "constraint_name", None)) is not None
    }
    if constraint_names:
        return bool(constraint_names & session_constraints)
    detail = " ".join(str(item) for item in originals)
    return any(constraint in detail for constraint in session_constraints)


async def run_default_realtime_session(
    websocket: WebSocket,
    request: RealtimeSessionRequest,
) -> None:
    settings = websocket.app.state.settings
    resources = websocket.app.state.resources
    playback_state = AssistantPlaybackState()
    turn_engine, turn_info = await create_local_turn_engine(
        TurnTakingConfig(),
        is_assistant_speaking=lambda: playback_state.speaking,
        allow_download=False,
    )
    audio_pipeline = OfficerAudioPipeline(audio_config_for_realism(request.realism))
    transport = WebSocketBrowserTransport(websocket)

    async with resources.database.session() as db:
        plan_context = await _load_realtime_plan_context(websocket, request, db=db)
        selected_model = _provider_model_id(
            settings,
            request.provider,
            azure_role=request.azure_role,
        )
        selected_voice = plan_context.voice_for(selected_model) if plan_context else None
        bridge, provider_config, model_snapshot = _provider_session(
            settings,
            request.provider,
            azure_role=request.azure_role,
            system_instruction=(plan_context.system_instruction if plan_context else None),
            voice=selected_voice,
        )
        model_snapshot = {**model_snapshot, "turn_taking": turn_info}
        repository = RealtimeRepository(db, org_id=request.org_id)
        judge_runtime = getattr(websocket.app.state, "judge_runtime", None)
        judgment_finalizer = judge_runtime.finalizer(db) if judge_runtime is not None else None
        recorder = SessionRecorder(
            session_id=request.session_id,
            storage=resources.recording_storage,
        )
        runtime = RealtimeSessionRuntime(
            config=SessionRuntimeConfig(
                session_id=request.session_id,
                user_id=request.user_id,
                org_id=request.org_id,
                provider=request.provider,
                model_snapshot=model_snapshot,
                bridge_config=provider_config,
                session_kind=plan_context.session_kind if plan_context else "interview",
                case_file_id=plan_context.case_file_id if plan_context else None,
                case_file_version=plan_context.case_file_version if plan_context else None,
                case_snapshot=plan_context.case_snapshot if plan_context else {},
                persona_id=plan_context.persona_id if plan_context else "neutral",
                persona_version=plan_context.persona_version if plan_context else 1,
                persona_snapshot=plan_context.persona_snapshot if plan_context else {},
                plan=plan_context.plan if plan_context else None,
                prompt_snapshot=plan_context.prompt_snapshot if plan_context else {},
                prompt_snapshot_sha256=(
                    plan_context.prompt_snapshot_sha256 if plan_context else None
                ),
                realism_level=request.realism,
                hard_limit_seconds=min(
                    settings.realtime_hard_limit_seconds,
                    plan_context.plan.time_budget_sec
                    if plan_context is not None
                    else settings.realtime_hard_limit_seconds,
                ),
            ),
            transport=transport,
            bridge=bridge,
            turn_engine=turn_engine,
            audio_pipeline=audio_pipeline,
            repository=repository,
            recorder=recorder,
            playback_state=playback_state,
            judgment_finalizer=judgment_finalizer,
        )
        await runtime.run()


def _provider_model_id(settings: Any, provider: str, *, azure_role: str | None = None) -> str:
    normalized = provider.strip().lower()
    if normalized == "gemini":
        return settings.gemini_live_model
    if normalized == "azure":
        mapping = AzureDeploymentMapping.parse(settings.azure_openai_deployments)
        selected_role = (azure_role or settings.azure_realtime_role).strip().lower()
        if selected_role not in _SUPPORTED_AZURE_ROLES:
            raise ValueError("Unsupported Azure realtime role")
        return str(getattr(mapping, selected_role))
    raise ValueError(f"Unsupported realtime provider: {provider}")


def _provider_session(
    settings: Any,
    provider: str,
    *,
    azure_role: str | None = None,
    system_instruction: str | None = None,
    voice: str | None = None,
):
    normalized = provider.strip().lower()
    rendered_instruction = system_instruction or NEUTRAL_OFFICER_INSTRUCTION
    if normalized == "gemini":
        selected_voice = voice or settings.gemini_live_voice
        bridge = GeminiLiveBridge(GoogleGenAILiveSessionFactory(api_key=settings.google_api_key))
        provider_config = ProviderSessionConfig(
            model=settings.gemini_live_model,
            system_instruction=rendered_instruction,
            voice=selected_voice,
        )
        return (
            bridge,
            provider_config,
            {
                "provider": "gemini",
                "model": settings.gemini_live_model,
                "voice": selected_voice,
                "automatic_vad": False,
            },
        )
    if normalized == "azure":
        mapping = AzureDeploymentMapping.parse(settings.azure_openai_deployments)
        selected_role = (azure_role or settings.azure_realtime_role).strip().lower()
        if selected_role not in {
            "realtime_default",
            "realtime_mini",
            "realtime_alternate",
        }:
            raise ValueError("Unsupported Azure realtime role")
        deployment = getattr(mapping, selected_role)
        selected_voice = voice or settings.azure_realtime_voice
        bridge = AzureRealtimeBridge(
            AzureRealtimeCredentials(
                endpoint=settings.azure_openai_endpoint,
                api_key=settings.azure_openai_api_key,
            )
        )
        provider_config = ProviderSessionConfig(
            model=deployment,
            system_instruction=rendered_instruction,
            voice=selected_voice,
        )
        return (
            bridge,
            provider_config,
            {
                "provider": "azure",
                "model": deployment,
                "deployment_role": selected_role,
                "voice": selected_voice,
                "automatic_vad": False,
            },
        )
    raise ValueError(f"Unsupported realtime provider: {provider}")
