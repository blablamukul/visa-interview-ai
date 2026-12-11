"""Scenario orchestration for the M1 voice tracer bullet."""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass
from itertools import cycle
from pathlib import Path

from websockets.exceptions import ConnectionClosedOK

from backend.app.planner.schemas import InterviewPlan, ProbeArea

from .assertions import (
    HarnessAssertionError,
    assert_barge_in_cleared_audio,
    assert_interruption_event,
    assert_opener_precedes_microphone,
    assert_plan_want_interruption_event,
    assert_turn_committed_after_speech,
)
from .audio import validate_fixture_library
from .client import VoiceHarnessClient
from .protocol import EventRecord


def _maximum_case_plan_questions() -> int:
    plan_schema = InterviewPlan.model_json_schema()
    area_schema = ProbeArea.model_json_schema()
    max_areas = plan_schema["properties"]["probe_areas"].get("maxItems")
    max_questions_per_area = area_schema["properties"]["questions"].get("maxItems")
    if not isinstance(max_areas, int) or not isinstance(max_questions_per_area, int):
        raise RuntimeError("Interview-plan schema must bound probe areas and questions")
    return max_areas * max_questions_per_area


_CASE_PLAN_QUESTION_LIMIT = _maximum_case_plan_questions()
_M35_CASE_PLAN_EXTRA_TURN_LIMIT = 8
_NORMAL_CLOSE_EVENT_GRACE_SECONDS = 2.0
_CASE_PLAN_TAIL_RELEASE_SILENCE_MS = 800


@dataclass(frozen=True)
class ScenarioResult:
    name: str
    duration_seconds: float
    event_count: int
    officer_audio_bytes: int
    sent_audio_bytes: int
    session_id: str | None
    interruption_reason: str | None = None
    interruption_duration_ms: int | None = None


class HarnessScenarioRunner:
    def __init__(self, client: VoiceHarnessClient, fixture_dir: str | Path) -> None:
        self.client = client
        self.fixture_dir = Path(fixture_dir).resolve()
        self.fixtures = validate_fixture_library(self.fixture_dir)
        self._case_plan_closed_normally = False
        self._case_plan_patience_budget_ms = 18_000

    async def run(
        self,
        name: str,
        *,
        target_seconds: float = 180.0,
        patience_budget_ms: int = 18_000,
        expected_interruption_reason: str = "patience_budget",
        case_profile: str | None = None,
    ) -> ScenarioResult:
        started = time.monotonic()
        interruption: EventRecord | None = None
        if name == "ramble-interruption":
            interruption = await self.ramble_interruption(
                patience_budget_ms=patience_budget_ms,
                expected_reason=expected_interruption_reason,
            )
        elif name in {"barge-in", "barge-in-partial"}:
            await self.barge_in()
        elif name == "three-minute":
            await self.three_minute_interview(target_seconds=target_seconds)
        elif name == "long-silence-endpoint":
            await self.answer_with_endpoint("arjun_finance_answer.wav")
        elif name == "quiet-speech":
            await self.answer_with_endpoint("quiet_answer.wav")
        elif name == "case-plan":
            if case_profile not in {"arjun", "priya", "rohit"}:
                raise ValueError("case-plan scenario requires the arjun, priya, or rohit profile")
            self._case_plan_patience_budget_ms = patience_budget_ms
            await self.case_plan_interview(case_profile)
        elif name == "plan-want-interruption":
            if case_profile != "priya":
                raise ValueError("plan-want-interruption requires the priya profile")
            await self.plan_want_interruption(
                case_profile,
                patience_budget_ms=patience_budget_ms,
                expected_interruption_reason=expected_interruption_reason,
            )
        else:
            raise ValueError(f"Unknown voice harness scenario: {name}")
        await self._finish_run(name)
        return ScenarioResult(
            name=name,
            duration_seconds=time.monotonic() - started,
            event_count=len(self.client.events),
            officer_audio_bytes=len(self.client.officer_audio),
            sent_audio_bytes=self.client.sent_audio_bytes,
            session_id=self.client.session_id,
            interruption_reason=(
                str(interruption.payload.get("reason") or "") or None
                if interruption is not None
                else None
            ),
            interruption_duration_ms=(
                int(
                    interruption.payload.get("user_speech_duration_ms")
                    or interruption.payload.get("duration_ms")
                    or 0
                )
                if interruption is not None
                else None
            ),
        )

    async def _finish_run(self, name: str) -> None:
        if any(event.type == "session_ended" for event in self.client.events):
            return
        if name == "case-plan" and getattr(self, "_case_plan_closed_normally", False):
            return
        try:
            if name == "barge-in-partial":
                await self.client.end_interview(reason="harness_barge_in_partial")
            else:
                await self.client.end_interview()
            await self.client.wait_for_event("session_ended", timeout_seconds=30)
        except ConnectionClosedOK:
            if name != "case-plan":
                raise
            await self._settle_normal_case_plan_close()

    async def wait_for_opener(self) -> EventRecord:
        await self.client.wait_for_event("session_ready", timeout_seconds=30)
        await self.client.wait_for_event("assistant_audio_start", timeout_seconds=30)
        opener_end = await self.client.wait_for_event("assistant_audio_end", timeout_seconds=45)
        await self.client.wait_for_event("microphone_accepted", timeout_seconds=10)
        assert_opener_precedes_microphone(self.client.events)
        return opener_end

    async def ramble_interruption(
        self,
        *,
        patience_budget_ms: int = 18_000,
        expected_reason: str = "patience_budget",
    ) -> EventRecord:
        await self.wait_for_opener()
        cursor = self.client.event_cursor()
        stream = asyncio.create_task(
            self.client.stream_wav(self.fixture_dir / "ramble_30s.wav"),
            name="stream-ramble",
        )
        interruption = await self.client.wait_for_event(
            "officer_interruption",
            after=cursor,
            timeout_seconds=(patience_budget_ms / 1000) + 5,
        )
        await stream
        reaction = await self.client.wait_for_event(
            {"assistant_audio_end", "session_ended"},
            after=interruption.sequence + 1,
            timeout_seconds=45,
        )
        if reaction.type == "session_ended":
            raise HarnessAssertionError(
                "Ramble interruption ended before the officer's contextual reaction"
            )
        assert_interruption_event(
            interruption,
            patience_budget_ms=patience_budget_ms,
            expected_reason=expected_reason,
        )
        return interruption

    async def barge_in(self) -> None:
        await self.wait_for_opener()
        turn_cursor = self.client.event_cursor()
        await self.client.stream_wav(self.fixture_dir / "arjun_university_answer.wav")
        silence = asyncio.create_task(
            self.client.stream_wav(self.fixture_dir / "silence_6s.wav"),
            name="stream-barge-in-endpoint-silence",
        )
        try:
            await self.client.wait_for_event(
                "turn_committed",
                after=turn_cursor,
                timeout_seconds=15,
            )
            assert_turn_committed_after_speech(self.client.events[turn_cursor:])
            # The provider can emit assistant_audio_start in the same scheduling
            # turn as turn_committed. Search from the applicant-turn cursor so a
            # fast response cannot be lost between two event_cursor snapshots.
            response_cursor = turn_cursor
            await self.client.wait_for_event(
                "assistant_audio_start",
                after=response_cursor,
                timeout_seconds=30,
            )
        finally:
            if not silence.done():
                silence.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await silence

        await self.client.stream_wav(self.fixture_dir / "barge_in_answer.wav")
        await self.client.wait_for_event(
            "assistant_audio_clear",
            after=response_cursor,
            timeout_seconds=10,
        )
        assert_barge_in_cleared_audio(self.client.events[response_cursor:])

    async def answer_with_endpoint(self, fixture_name: str) -> EventRecord:
        await self.wait_for_opener()
        cursor = self.client.event_cursor()
        await self.client.stream_wav(self.fixture_dir / fixture_name)
        await self.client.stream_wav(self.fixture_dir / "silence_6s.wav")
        committed = await self.client.wait_for_event(
            "turn_committed",
            after=cursor,
            timeout_seconds=15,
        )
        assert_turn_committed_after_speech(self.client.events[cursor:])
        await self.client.wait_for_event(
            "assistant_audio_start",
            after=cursor,
            timeout_seconds=30,
        )
        return committed

    async def case_plan_interview(self, profile: str) -> None:
        """Drive every current planner question so setup/probe evidence can persist."""

        await self.wait_for_opener()
        opening_clip = {
            "arjun": "arjun_purpose_answer.wav",
            "priya": "priya_purpose_answer.wav",
            "rohit": "rohit_refusal_answer.wav",
        }[profile]
        if not await self._answer_and_wait_for_officer(opening_clip):
            raise AssertionError("Case-plan interview ended before the first planned question")

        # Drive the full schema-bounded plan without relying on model phrasing or
        # transcript inspection. The server ends shorter plans before this limit.
        # M3.5-E can add answer-conditioned follow-ups plus trap setup/probe turns
        # beyond the primary probe-area schema cap. Keep a finite safety bound,
        # while allowing Rohit's plan to reach its final discrepancy probe.
        turn_limit = _CASE_PLAN_QUESTION_LIMIT + (
            _M35_CASE_PLAN_EXTRA_TURN_LIMIT if profile == "rohit" else 0
        )
        for answer_index in range(turn_limit):
            if profile == "arjun" and answer_index == 0:
                fixture_name = "arjun_self_reported_finance_answer.wav"
            elif profile == "arjun" and answer_index == 11:
                fixture_name = "arjun_finance_answer.wav"
            elif profile == "priya" and answer_index == 0:
                fixture_name = "priya_family_answer.wav"
            elif profile == "rohit" and answer_index == 0:
                fixture_name = "rohit_refusal_answer.wav"
            else:
                fixture_name = "barge_in_answer.wav"
            continued = await self._answer_and_wait_for_officer(fixture_name)
            if not continued:
                break

    async def plan_want_interruption(
        self,
        profile: str,
        *,
        patience_budget_ms: int,
        expected_interruption_reason: str,
    ) -> None:
        """Reach a normal planned question, then omit its required fact mid-speech."""

        await self.wait_for_opener()
        purpose_clip = (
            "arjun_purpose_answer.wav" if profile == "arjun" else "priya_purpose_answer.wav"
        )
        if not await self._answer_and_wait_for_officer(purpose_clip):
            raise AssertionError("Pressure scenario ended before the trap setup question")
        if not await self._answer_and_wait_for_officer(purpose_clip):
            raise AssertionError("Pressure scenario ended before the first planned question")
        if not await self._stream_plan_want_omission(
            patience_budget_ms=patience_budget_ms,
            expected_interruption_reason=expected_interruption_reason,
        ):
            raise AssertionError("Pressure scenario ended before the plan-want cutoff")

    async def _stream_plan_want_omission(
        self,
        *,
        patience_budget_ms: int,
        expected_interruption_reason: str,
    ) -> bool:
        cursor = self.client.event_cursor()
        stream = asyncio.create_task(
            self.client.stream_wav(self.fixture_dir / "evasive_answer.wav"),
            name="stream-plan-want-omission",
        )
        try:
            interruption = await self.client.wait_for_event(
                {"officer_interruption", "session_ended"},
                after=cursor,
                timeout_seconds=(patience_budget_ms / 1_000) + 5,
            )
            if interruption.type == "session_ended":
                return False
            if stream.done():
                raise AssertionError(
                    "Plan-want interruption arrived only after the omission clip completed"
                )
            assert_plan_want_interruption_event(
                interruption,
                patience_budget_ms=patience_budget_ms,
                expected_reason=expected_interruption_reason,
            )

            officer_started = asyncio.create_task(
                self.client.wait_for_event(
                    {"assistant_audio_start", "session_ended"},
                    after=interruption.sequence + 1,
                    timeout_seconds=30,
                ),
                name="wait-plan-want-officer-audio",
            )
            done, _ = await asyncio.wait(
                {stream, officer_started},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if stream in done:
                await stream
                raise AssertionError(
                    "Officer audio did not begin before the omission clip completed"
                )
            started = await officer_started
            if started.type == "session_ended":
                return False

            committed = await self.client.wait_for_event(
                {"turn_committed", "session_ended"},
                after=cursor,
                timeout_seconds=10,
            )
            if committed.type == "session_ended":
                return False
            stream.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await stream
            completed = await self.client.wait_for_event(
                {"assistant_audio_end", "session_ended"},
                after=cursor,
                timeout_seconds=45,
            )
            return completed.type != "session_ended"
        except ConnectionClosedOK:
            return False
        finally:
            if not stream.done():
                stream.cancel()
            await asyncio.gather(stream, return_exceptions=True)

    async def _answer_and_wait_for_officer(self, fixture_name: str) -> bool:
        cursor = self.client.event_cursor()
        answer_complete = asyncio.Event()

        async def stream_applicant_turn() -> None:
            await self.client.stream_wav(self.fixture_dir / fixture_name)
            answer_complete.set()
            await self.client.stream_wav(self.fixture_dir / "silence_6s.wav")

        stream = asyncio.create_task(
            stream_applicant_turn(),
            name=f"stream-case-plan-{fixture_name}",
        )
        officer_started = asyncio.create_task(
            self.client.wait_for_event(
                {"assistant_audio_start", "session_ended"},
                after=cursor,
                timeout_seconds=45,
            ),
            name="wait-case-plan-officer-start",
        )
        try:
            done, _ = await asyncio.wait(
                {stream, officer_started},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if stream in done:
                await stream
            if officer_started in done:
                started = await officer_started
                if started.type != "session_ended" and not answer_complete.is_set():
                    raise HarnessAssertionError(
                        f"Officer audio started before {fixture_name} finished streaming"
                    )
                if not stream.done():
                    stream.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await stream
                if started.type == "session_ended":
                    return False
                await self.client.stream_silence(_CASE_PLAN_TAIL_RELEASE_SILENCE_MS)
            else:
                officer_started.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await officer_started

            committed = await self.client.wait_for_event(
                {"turn_committed", "session_ended"},
                after=cursor,
                timeout_seconds=20,
            )
            if committed.type == "session_ended":
                return False
            assert_turn_committed_after_speech(self.client.events[cursor:])
            officer = await self.client.wait_for_event(
                {"assistant_audio_end", "session_ended"},
                after=cursor,
                timeout_seconds=45,
            )
            return officer.type != "session_ended"
        except ConnectionClosedOK:
            await self._settle_normal_case_plan_close()
            return False
        finally:
            for task in (stream, officer_started):
                if not task.done():
                    task.cancel()
            await asyncio.gather(stream, officer_started, return_exceptions=True)

    async def _settle_normal_case_plan_close(self) -> None:
        self._case_plan_closed_normally = True
        if any(event.type == "session_ended" for event in self.client.events):
            return
        with contextlib.suppress(ConnectionClosedOK, TimeoutError):
            await self.client.wait_for_event(
                "session_ended",
                after=0,
                timeout_seconds=_NORMAL_CLOSE_EVENT_GRACE_SECONDS,
            )

    async def three_minute_interview(self, *, target_seconds: float = 180.0) -> None:
        await self.wait_for_opener()
        clips = cycle(
            (
                "arjun_university_answer.wav",
                "arjun_finance_answer.wav",
                "priya_family_answer.wav",
                "rohit_refusal_answer.wav",
                "quiet_answer.wav",
            )
        )
        started = time.monotonic()
        completed_turns = 0
        while time.monotonic() - started < target_seconds:
            cursor = self.client.event_cursor()
            await self.client.stream_wav(self.fixture_dir / next(clips))
            await self.client.stream_wav(self.fixture_dir / "silence_6s.wav")
            remaining = target_seconds - (time.monotonic() - started)
            if remaining <= 0:
                break
            try:
                committed = await self.client.wait_for_event(
                    {"turn_committed", "session_ended"},
                    after=cursor,
                    timeout_seconds=min(45.0, max(remaining, 1.0)),
                )
            except TimeoutError:
                break
            if committed.type == "session_ended":
                elapsed = time.monotonic() - started
                if elapsed < target_seconds * 0.9:
                    raise AssertionError(f"Three-minute scenario ended early after {elapsed:.1f}s")
                break
            assert_turn_committed_after_speech(self.client.events[cursor:])
            completed_turns += 1
            event = await self.client.wait_for_event(
                {"assistant_audio_end", "session_ended"},
                after=cursor,
                timeout_seconds=min(45.0, max(remaining, 1.0)),
            )
            if event.type == "session_ended":
                elapsed = time.monotonic() - started
                if elapsed < target_seconds * 0.9:
                    raise AssertionError(f"Three-minute scenario ended early after {elapsed:.1f}s")
                break
        if completed_turns < 3:
            raise AssertionError(
                f"Three-minute scenario completed only {completed_turns} applicant turns"
            )
        if not any(event.type == "session_ended" for event in self.client.events):
            await self.client.end_interview()
            await self.client.wait_for_event("session_ended", timeout_seconds=30)
