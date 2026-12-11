from __future__ import annotations

from types import SimpleNamespace

from backend.app.judge.evaluator import JudgeAttempt, JudgeModelSelection
from backend.app.judge.repository import SqlAlchemyJudgeRepository


class _RecordingSession:
    def __init__(self) -> None:
        self.added: list[object] = []

    def add(self, value: object) -> None:
        self.added.append(value)


async def test_record_attempt_persists_exact_provider_payload_fingerprint(
    monkeypatch,
) -> None:
    session = _RecordingSession()
    repository = SqlAlchemyJudgeRepository(session)  # type: ignore[arg-type]

    async def commit() -> None:
        return None

    monkeypatch.setattr(repository, "_commit", commit)
    report = SimpleNamespace(
        org_id="org-1",
        user_id="user-1",
        session_id="session-1",
        input_sha256="a" * 64,
        provider_attempts=0,
        cost_microusd=0,
        updated_at=None,
    )
    bundle = SimpleNamespace(
        session=SimpleNamespace(
            plan_id="plan-1",
            case_file_id="case-1",
            case_file_version=1,
        ),
        model=SimpleNamespace(provider="azure", model_id="gpt-5.6-sol"),
        prompt=SimpleNamespace(
            prompt_key="judge.f1",
            version=5,
            content_sha256="b" * 64,
        ),
    )
    attempt = JudgeAttempt(
        selection=JudgeModelSelection(
            provider="gemini",
            model_id="gemini-3.1-pro-preview",
            params={"thinking_level": "LOW"},
            pricing={},
        ),
        attempt_number=3,
        status="succeeded",
        input_sha256="c" * 64,
    )

    await repository.record_attempt(
        report=report,
        bundle=bundle,
        attempt=attempt,
    )

    assert len(session.added) == 1
    invocation = session.added[0]
    assert invocation.input_sha256 == "c" * 64
    assert invocation.input_sha256 != report.input_sha256
    assert invocation.operation == "judge_attempt_3"
