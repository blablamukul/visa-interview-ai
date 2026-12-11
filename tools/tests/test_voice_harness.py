from __future__ import annotations

import asyncio
import gc
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import numpy as np
from tools.voice_harness.assertions import (
    HarnessAssertionError,
    assert_barge_in_cleared_audio,
    assert_canonical_transcript_integrity,
    assert_interruption_event,
    assert_opener_precedes_microphone,
    assert_plan_want_interruption_event,
    assert_recording_manifest,
    assert_report_matches_canonical_transcript,
    assert_turn_committed_after_speech,
    assert_turn_offsets_resolve,
)
from tools.voice_harness.audio import load_pcm16_wav, validate_fixture_library
from tools.voice_harness.client import VoiceHarnessClient
from tools.voice_harness.protocol import EventRecord, parse_event
from tools.voice_harness.scenarios import HarnessScenarioRunner
from tools.voice_harness.spectral import (
    assert_glass_spectral_attenuation,
    assert_production_glass_spectral_attenuation,
)
from websockets.exceptions import ConnectionClosedError, ConnectionClosedOK
from websockets.frames import Close

from backend.app.planner.schemas import InterviewPlan, ProbeArea

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = REPO_ROOT / "assets" / "test-audio"


def event(sequence: int, event_type: str, **payload: object) -> EventRecord:
    return EventRecord(
        sequence=sequence,
        received_monotonic=float(sequence),
        type=event_type,
        payload={"type": event_type, **payload},
    )


class FixtureContractTests(unittest.TestCase):
    def test_checked_in_voice_fixtures_match_manifest_and_audio_contract(self) -> None:
        manifest = json.loads((FIXTURE_DIR / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(len(manifest["fixtures"]), 12)
        fixtures = {item["filename"]: item for item in manifest["fixtures"]}
        for filename, item in fixtures.items():
            fixture = load_pcm16_wav(FIXTURE_DIR / filename)
            self.assertEqual(fixture.duration_ms, item["duration_ms"])
            self.assertEqual(fixture.sample_rate_hz, 16_000)
            self.assertEqual(fixture.channels, 1)
            self.assertEqual(fixture.sample_width_bytes, 2)
            self.assertTrue(fixture.frames(20))
        self.assertEqual(fixtures["ramble_30s.wav"]["duration_ms"], 30_000)
        self.assertEqual(fixtures["silence_6s.wav"]["duration_ms"], 6_000)
        self.assertLess(fixtures["arjun_purpose_answer.wav"]["duration_ms"], 8_000)
        self.assertLess(fixtures["priya_purpose_answer.wav"]["duration_ms"], 8_000)
        self.assertGreater(fixtures["evasive_answer.wav"]["duration_ms"], 11_000)
        self.assertIn(
            "forty lakh rupees",
            fixtures["arjun_self_reported_finance_answer.wav"]["text"].casefold(),
        )

    def test_fixture_library_rejects_a_wav_that_does_not_match_its_checksum(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            copied = Path(directory) / "fixtures"
            shutil.copytree(FIXTURE_DIR, copied)
            fixture = copied / "arjun_finance_answer.wav"
            data = bytearray(fixture.read_bytes())
            data[-1] ^= 0x01
            fixture.write_bytes(data)

            with self.assertRaisesRegex(ValueError, "checksum"):
                validate_fixture_library(copied)

    def test_quiet_fixture_is_materially_lower_amplitude_than_source(self) -> None:
        source = np.frombuffer(
            load_pcm16_wav(FIXTURE_DIR / "arjun_finance_answer.wav").pcm,
            dtype="<i2",
        ).astype(np.float64)
        quiet = np.frombuffer(
            load_pcm16_wav(FIXTURE_DIR / "quiet_answer.wav").pcm,
            dtype="<i2",
        ).astype(np.float64)
        source_rms = math.sqrt(float(np.mean(np.square(source))))
        quiet_rms = math.sqrt(float(np.mean(np.square(quiet))))
        self.assertLess(quiet_rms / source_rms, 0.1)


class CanonicalTranscriptAssertionTests(unittest.TestCase):
    def test_report_verdict_and_references_must_use_canonical_turns(self) -> None:
        evidence = {
            "canonical_transcript": {
                "announced_verdict": {"outcome": "approved"},
                "turns": [
                    {
                        "id": "officer-verdict",
                        "start_ms": 1_000,
                        "end_ms": 1_800,
                    },
                    {
                        "id": "user-answer",
                        "start_ms": 200,
                        "end_ms": 900,
                    },
                ],
            },
            "report": {
                "id": "report-1",
                "status": "ready",
                "ready_latency_ms": 55_000,
                "report_json": {
                    "verdict": {
                        "outcome": "approved",
                        "turning_point_ref": {
                            "turn_id": "user-answer",
                            "start_ms": 250,
                            "end_ms": 850,
                            "audio_ref_id": "audio-user-answer",
                        },
                    },
                    "transcript": [
                        {"turn_id": "officer-verdict"},
                        {"turn_id": "user-answer"},
                    ],
                    "dimensions": [],
                    "traps": [],
                    "key_moments": [],
                    "audio_refs": {
                        "audio-user-answer": {"turn_id": "user-answer"},
                    },
                },
            },
        }

        result = assert_report_matches_canonical_transcript(evidence)

        self.assertEqual(result["report_verdict"], "approved")
        self.assertEqual(result["report_ready_latency_ms"], 55_000)
        self.assertTrue(result["report_canonical_transcript_verified"])
        self.assertEqual(result["report_canonical_reference_count"], 1)

        evidence["report"]["report_json"]["verdict"]["outcome"] = "refused_214b"
        with self.assertRaisesRegex(HarnessAssertionError, "spoken verdict"):
            assert_report_matches_canonical_transcript(evidence)

    def test_rejects_unplanned_overlap_beyond_human_tolerance(self) -> None:
        evidence = {
            "session": {
                "transcript_status": "ready",
                "transcript_model": "gemini-3.6-flash",
                "announced_verdict": "approved",
            },
            "canonical_transcript": {
                "schema_version": "canonical_transcript.v1",
                "engine": {
                    "provider": "gemini",
                    "model": "gemini-3.6-flash",
                    "operation": "interactions.create",
                    "latency_ms": 1_200,
                    "input_tokens": 1_000,
                    "output_tokens": 500,
                    "estimated_cost_microusd": 5_250,
                },
                "turns": [
                    {
                        "id": "officer-1",
                        "sequence": 1,
                        "role": "officer",
                        "transcript": "Why this university?",
                        "start_ms": 0,
                        "end_ms": 800,
                        "audio_track": "officer",
                        "audio_byte_start": 44,
                        "audio_byte_end": 38_444,
                        "metadata": {"words": []},
                    },
                    {
                        "id": "user-1",
                        "sequence": 2,
                        "role": "user",
                        "transcript": "The program fits my background.",
                        "start_ms": 900,
                        "end_ms": 1_900,
                        "audio_track": "caller",
                        "audio_byte_start": 28_844,
                        "audio_byte_end": 60_844,
                        "metadata": {"words": []},
                    },
                    {
                        "id": "officer-2",
                        "sequence": 3,
                        "role": "officer",
                        "transcript": "Your visa is approved.",
                        "start_ms": 2_000,
                        "end_ms": 2_800,
                        "audio_track": "officer",
                        "audio_byte_start": 96_044,
                        "audio_byte_end": 134_444,
                        "metadata": {"words": []},
                    },
                ],
                "overlap_segments": [
                    {"duration_ms": 900, "cause": "unplanned"},
                ],
                "overlap_engine": {
                    "source": "separated_audio_vad",
                    "model": "silero-vad-v5",
                },
                "announced_verdict": {"outcome": "approved"},
            },
            "turns": [],
        }

        with self.assertRaisesRegex(HarnessAssertionError, "Unplanned overlap was 900ms"):
            assert_canonical_transcript_integrity(
                evidence,
                require_spoken_verdict=True,
            )

    def test_accepts_small_incidental_and_deliberate_overlap(self) -> None:
        evidence = {
            "session": {
                "transcript_status": "ready",
                "transcript_model": "gemini-3.6-flash",
                "announced_verdict": "approved",
            },
            "canonical_transcript": {
                "schema_version": "canonical_transcript.v1",
                "engine": {
                    "provider": "gemini",
                    "model": "gemini-3.6-flash",
                    "operation": "interactions.create",
                    "latency_ms": 1_200,
                    "input_tokens": 1_000,
                    "output_tokens": 500,
                    "estimated_cost_microusd": 5_250,
                },
                "turns": [
                    {
                        "id": "officer-1",
                        "sequence": 1,
                        "role": "officer",
                        "transcript": "Why this university?",
                        "start_ms": 0,
                        "end_ms": 800,
                        "audio_track": "officer",
                        "audio_byte_start": 44,
                        "audio_byte_end": 38_444,
                        "metadata": {"words": []},
                    },
                    {
                        "id": "user-1",
                        "sequence": 2,
                        "role": "user",
                        "transcript": "The program fits my background.",
                        "start_ms": 900,
                        "end_ms": 1_900,
                        "audio_track": "caller",
                        "audio_byte_start": 28_844,
                        "audio_byte_end": 60_844,
                        "metadata": {"words": []},
                    },
                    {
                        "id": "officer-2",
                        "sequence": 3,
                        "role": "officer",
                        "transcript": "What specific course matters?",
                        "start_ms": 2_000,
                        "end_ms": 2_800,
                        "audio_track": "officer",
                        "audio_byte_start": 96_044,
                        "audio_byte_end": 134_444,
                        "metadata": {"words": []},
                    },
                    {
                        "id": "officer-3",
                        "sequence": 4,
                        "role": "officer",
                        "transcript": "Your visa is approved.",
                        "start_ms": 3_000,
                        "end_ms": 3_800,
                        "audio_track": "officer",
                        "audio_byte_start": 144_044,
                        "audio_byte_end": 182_444,
                        "metadata": {"words": []},
                    },
                ],
                "overlap_segments": [
                    {"duration_ms": 180, "cause": "unplanned"},
                    {"duration_ms": 1_200, "cause": "forced_officer_interruption"},
                ],
                "overlap_engine": {
                    "source": "separated_audio_vad",
                    "model": "silero-vad-v5",
                },
                "announced_verdict": {"outcome": "approved"},
            },
            "turns": [],
        }

        result = assert_canonical_transcript_integrity(
            evidence,
            require_spoken_verdict=True,
        )

        self.assertEqual(result["unplanned_overlap_ms"], 180)
        self.assertEqual(result["spoken_verdict"], "approved")


class CasePlanScenarioTests(unittest.IsolatedAsyncioTestCase):
    async def test_arjun_case_plan_exercises_40l_setup_then_38l_probe(self) -> None:
        class RecordingRunner(HarnessScenarioRunner):
            def __init__(self) -> None:
                self.answer_fixtures: list[str] = []

            async def wait_for_opener(self) -> EventRecord:
                return event(1, "assistant_audio_end")

            async def _answer_and_wait_for_officer(self, fixture_name: str) -> bool:
                self.answer_fixtures.append(fixture_name)
                return True

        runner = RecordingRunner()

        await runner.case_plan_interview("arjun")

        max_areas = InterviewPlan.model_json_schema()["properties"]["probe_areas"]["maxItems"]
        max_questions = ProbeArea.model_json_schema()["properties"]["questions"]["maxItems"]
        self.assertEqual(len(runner.answer_fixtures), 1 + (max_areas * max_questions))
        self.assertEqual(runner.answer_fixtures[0], "arjun_purpose_answer.wav")
        self.assertEqual(runner.answer_fixtures[1], "arjun_self_reported_finance_answer.wav")
        self.assertEqual(runner.answer_fixtures[12], "arjun_finance_answer.wav")
        self.assertEqual(runner.answer_fixtures.count("arjun_self_reported_finance_answer.wav"), 1)
        self.assertEqual(runner.answer_fixtures.count("arjun_finance_answer.wav"), 1)

    async def test_plan_want_pressure_interrupts_while_evasive_audio_is_still_streaming(
        self,
    ) -> None:
        class PressureClient:
            def __init__(self) -> None:
                self.stream_started = asyncio.Event()
                self.stream_cancelled = False
                self.events: list[EventRecord] = []
                self.waits: list[tuple[frozenset[str], int]] = []

            def event_cursor(self) -> int:
                return len(self.events)

            async def stream_wav(self, path: Path) -> None:
                assert path.name == "evasive_answer.wav"
                self.stream_started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    self.stream_cancelled = True
                    raise

            async def wait_for_event(
                self,
                event_types: str | set[str],
                *,
                after: int = 0,
                timeout_seconds: float = 15.0,
            ) -> EventRecord:
                del timeout_seconds
                await self.stream_started.wait()
                requested = {event_types} if isinstance(event_types, str) else event_types
                self.waits.append((frozenset(requested), after))
                if "officer_interruption" in requested:
                    record = event(
                        len(self.events),
                        "officer_interruption",
                        reason="patience_budget",
                        question_context="What does your scholarship cover?",
                        required_want="exact scholarship coverage",
                        user_speech_duration_ms=11_000,
                        transcript_available_at_trigger=False,
                    )
                elif "assistant_audio_start" in requested:
                    assert not self.stream_cancelled
                    record = event(len(self.events), "assistant_audio_start")
                elif "turn_committed" in requested:
                    record = event(len(self.events), "turn_committed")
                else:
                    record = event(len(self.events), "assistant_audio_end")
                self.events.append(record)
                return record

        class PressureRunner(HarnessScenarioRunner):
            def __init__(self) -> None:
                self.client = PressureClient()  # type: ignore[assignment]
                self.fixture_dir = FIXTURE_DIR
                self.answer_fixtures: list[str] = []

            async def wait_for_opener(self) -> EventRecord:
                return event(0, "assistant_audio_end")

            async def _answer_and_wait_for_officer(self, fixture_name: str) -> bool:
                self.answer_fixtures.append(fixture_name)
                return True

        runner = PressureRunner()

        await runner.plan_want_interruption(
            "priya",
            patience_budget_ms=11_000,
            expected_interruption_reason="patience_budget",
        )

        self.assertEqual(
            runner.answer_fixtures,
            ["priya_purpose_answer.wav", "priya_purpose_answer.wav"],
        )
        self.assertTrue(runner.client.stream_cancelled)
        self.assertIn(
            (frozenset({"assistant_audio_start", "session_ended"}), 1),
            runner.client.waits,
        )

    async def test_case_plan_treats_normal_close_after_session_end_as_completion(
        self,
    ) -> None:
        class ClosingClient:
            def __init__(self) -> None:
                self.events = [event(0, "session_ended", reason="officer_completed")]

            def event_cursor(self) -> int:
                return len(self.events)

            async def stream_wav(self, path: Path) -> None:
                del path
                close = Close(1000, "session ended")
                raise ConnectionClosedOK(close, close, True)

            async def wait_for_event(
                self,
                event_types: str | set[str],
                *,
                after: int = 0,
                timeout_seconds: float = 15.0,
            ) -> EventRecord:
                del timeout_seconds
                accepted = {event_types} if isinstance(event_types, str) else event_types
                for record in self.events[after:]:
                    if record.type in accepted:
                        return record
                raise TimeoutError("event not observed")

        runner = object.__new__(HarnessScenarioRunner)
        runner.client = ClosingClient()  # type: ignore[assignment]
        runner.fixture_dir = Path("/fixtures")

        continued = await runner._answer_and_wait_for_officer("answer.wav")

        self.assertFalse(continued)

    async def test_case_plan_treats_normal_close_without_session_end_as_completion(
        self,
    ) -> None:
        class ClosingClient:
            def __init__(self) -> None:
                self.events: list[EventRecord] = []

            def event_cursor(self) -> int:
                return 0

            async def stream_wav(self, path: Path) -> None:
                del path
                close = Close(1000, "closed without lifecycle event")
                raise ConnectionClosedOK(close, close, True)

            async def wait_for_event(
                self,
                event_types: str | set[str],
                *,
                after: int = 0,
                timeout_seconds: float = 15.0,
            ) -> EventRecord:
                del event_types, after, timeout_seconds
                raise TimeoutError("event not observed")

        runner = object.__new__(HarnessScenarioRunner)
        runner.client = ClosingClient()  # type: ignore[assignment]
        runner.fixture_dir = Path("/fixtures")

        self.assertFalse(await runner._answer_and_wait_for_officer("answer.wav"))

    async def test_case_plan_waits_for_delayed_session_end_after_normal_close(
        self,
    ) -> None:
        class ClosingClient:
            def __init__(self) -> None:
                self.events: list[EventRecord] = []
                self.publish_task: asyncio.Task[None] | None = None

            def event_cursor(self) -> int:
                return len(self.events)

            async def _publish_session_end(self) -> None:
                await asyncio.sleep(0)
                self.events.append(event(0, "session_ended", reason="officer_completed"))

            async def stream_wav(self, path: Path) -> None:
                del path
                self.publish_task = asyncio.create_task(self._publish_session_end())
                close = Close(1000, "session ended")
                raise ConnectionClosedOK(close, close, True)

            async def wait_for_event(
                self,
                event_types: str | set[str],
                *,
                after: int = 0,
                timeout_seconds: float = 15.0,
            ) -> EventRecord:
                accepted = {event_types} if isinstance(event_types, str) else event_types
                async with asyncio.timeout(timeout_seconds):
                    while True:
                        for record in self.events[after:]:
                            if record.type in accepted:
                                return record
                        await asyncio.sleep(0)

        runner = object.__new__(HarnessScenarioRunner)
        runner.client = ClosingClient()  # type: ignore[assignment]
        runner.fixture_dir = Path("/fixtures")

        self.assertFalse(await runner._answer_and_wait_for_officer("answer.wav"))

    async def test_case_plan_handles_normal_close_while_waiting_for_turn_commit(
        self,
    ) -> None:
        class ClosingClient:
            def __init__(self) -> None:
                self.events: list[EventRecord] = []

            def event_cursor(self) -> int:
                return 0

            async def stream_wav(self, path: Path) -> None:
                del path

            async def wait_for_event(
                self,
                event_types: str | set[str],
                *,
                after: int = 0,
                timeout_seconds: float = 15.0,
            ) -> EventRecord:
                del after, timeout_seconds
                accepted = {event_types} if isinstance(event_types, str) else event_types
                if "assistant_audio_start" in accepted:
                    await asyncio.Event().wait()
                    raise AssertionError("unreachable")
                close = Close(1000, "session ended while waiting for commit")
                raise ConnectionClosedOK(close, close, True)

        runner = object.__new__(HarnessScenarioRunner)
        runner.client = ClosingClient()  # type: ignore[assignment]
        runner.fixture_dir = Path("/fixtures")

        self.assertFalse(await runner._answer_and_wait_for_officer("answer.wav"))

    async def test_case_plan_propagates_abnormal_connection_close(self) -> None:
        class ClosingClient:
            def __init__(self) -> None:
                self.events: list[EventRecord] = []

            def event_cursor(self) -> int:
                return 0

            async def stream_wav(self, path: Path) -> None:
                del path
                close = Close(1011, "provider failed")
                raise ConnectionClosedError(close, None, None)

            async def wait_for_event(
                self,
                event_types: str | set[str],
                *,
                after: int = 0,
                timeout_seconds: float = 15.0,
            ) -> EventRecord:
                del event_types, after, timeout_seconds
                await asyncio.Event().wait()
                raise AssertionError("unreachable")

        runner = object.__new__(HarnessScenarioRunner)
        runner.client = ClosingClient()  # type: ignore[assignment]
        runner.fixture_dir = Path("/fixtures")

        with self.assertRaises(ConnectionClosedError):
            await runner._answer_and_wait_for_officer("answer.wav")

    async def test_case_plan_drains_child_task_failures_when_cancelled(self) -> None:
        class FailingCancellationClient:
            def __init__(self) -> None:
                self.events: list[EventRecord] = []
                self.stream_started = asyncio.Event()
                self.wait_started = asyncio.Event()

            def event_cursor(self) -> int:
                return 0

            async def stream_wav(self, path: Path) -> None:
                del path
                self.stream_started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    raise RuntimeError("stream cancellation failed") from None

            async def wait_for_event(
                self,
                event_types: str | set[str],
                *,
                after: int = 0,
                timeout_seconds: float = 15.0,
            ) -> EventRecord:
                del event_types, after, timeout_seconds
                self.wait_started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    raise RuntimeError("wait cancellation failed") from None
                raise AssertionError("unreachable")

        client = FailingCancellationClient()
        runner = object.__new__(HarnessScenarioRunner)
        runner.client = client  # type: ignore[assignment]
        runner.fixture_dir = Path("/fixtures")
        leaked: list[dict[str, object]] = []
        loop = asyncio.get_running_loop()
        previous_handler = loop.get_exception_handler()
        loop.set_exception_handler(lambda _loop, context: leaked.append(context))
        try:
            scenario = asyncio.create_task(runner._answer_and_wait_for_officer("answer.wav"))
            await asyncio.gather(client.stream_started.wait(), client.wait_started.wait())
            scenario.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await scenario
            del scenario
            gc.collect()
            await asyncio.sleep(0)
        finally:
            loop.set_exception_handler(previous_handler)

        self.assertEqual(leaked, [])

    async def test_case_plan_stops_endpoint_silence_when_the_officer_starts(
        self,
    ) -> None:
        class InterruptingClient:
            def __init__(self) -> None:
                self.events: list[EventRecord] = []
                self.silence_started = asyncio.Event()
                self.stream_cancelled = False
                self.response_published = False
                self.tail_release_silence_ms: list[int] = []

            def event_cursor(self) -> int:
                return len(self.events)

            async def stream_wav(self, path: Path) -> None:
                if path.name != "silence_6s.wav":
                    return
                self.silence_started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    self.stream_cancelled = True
                    raise

            async def stream_silence(self, duration_ms: int) -> None:
                self.tail_release_silence_ms.append(duration_ms)

            async def wait_for_event(
                self,
                event_types: str | set[str],
                *,
                after: int = 0,
                timeout_seconds: float = 15.0,
            ) -> EventRecord:
                del timeout_seconds
                accepted = {event_types} if isinstance(event_types, str) else event_types
                await self.silence_started.wait()
                if not self.response_published:
                    self.response_published = True
                    self.events.extend(
                        [
                            event(0, "vad_state", active=True),
                            event(1, "vad_state", active=False),
                            event(2, "turn_committed"),
                            event(3, "assistant_audio_start"),
                            event(4, "assistant_audio_end"),
                        ]
                    )
                for record in self.events[after:]:
                    if record.type in accepted:
                        return record
                raise TimeoutError("event not observed")

        client = InterruptingClient()
        runner = object.__new__(HarnessScenarioRunner)
        runner.client = client  # type: ignore[assignment]
        runner.fixture_dir = Path("/fixtures")

        continued = await asyncio.wait_for(
            runner._answer_and_wait_for_officer("answer.wav"),
            timeout=0.1,
        )

        self.assertTrue(continued)
        self.assertTrue(client.stream_cancelled)
        self.assertEqual(client.tail_release_silence_ms, [800])

    async def test_case_plan_run_accepts_normal_close_during_final_cleanup(
        self,
    ) -> None:
        class ClosingClient:
            def __init__(self) -> None:
                self.events: list[EventRecord] = []
                self.officer_audio = bytearray()
                self.sent_audio_bytes = 0
                self.session_id = "case-plan-session"

            async def end_interview(self) -> None:
                close = Close(1000, "server already completed")
                raise ConnectionClosedOK(close, close, True)

            async def wait_for_event(
                self,
                event_types: str | set[str],
                *,
                after: int = 0,
                timeout_seconds: float = 15.0,
            ) -> EventRecord:
                del event_types, after, timeout_seconds
                raise TimeoutError("event not observed")

        class NoopRunner(HarnessScenarioRunner):
            def __init__(self) -> None:
                self.client = ClosingClient()  # type: ignore[assignment]
                self._case_plan_closed_normally = False

            async def case_plan_interview(self, profile: str) -> None:
                del profile

        result = await NoopRunner().run("case-plan", case_profile="arjun")

        self.assertEqual(result.name, "case-plan")
        self.assertEqual(result.session_id, "case-plan-session")

    async def test_case_plan_run_waits_for_delayed_session_end_after_normal_close(
        self,
    ) -> None:
        class ClosingClient:
            def __init__(self) -> None:
                self.events: list[EventRecord] = []
                self.officer_audio = bytearray()
                self.sent_audio_bytes = 0
                self.session_id = "case-plan-session"
                self.publish_task: asyncio.Task[None] | None = None

            async def _publish_session_end(self) -> None:
                await asyncio.sleep(0)
                self.events.append(event(0, "session_ended", reason="officer_completed"))

            async def end_interview(self) -> None:
                self.publish_task = asyncio.create_task(self._publish_session_end())
                close = Close(1000, "server completed")
                raise ConnectionClosedOK(close, close, True)

            async def wait_for_event(
                self,
                event_types: str | set[str],
                *,
                after: int = 0,
                timeout_seconds: float = 15.0,
            ) -> EventRecord:
                accepted = {event_types} if isinstance(event_types, str) else event_types
                async with asyncio.timeout(timeout_seconds):
                    while True:
                        for record in self.events[after:]:
                            if record.type in accepted:
                                return record
                        await asyncio.sleep(0)

        class NoopRunner(HarnessScenarioRunner):
            def __init__(self) -> None:
                self.client = ClosingClient()  # type: ignore[assignment]
                self._case_plan_closed_normally = False

            async def case_plan_interview(self, profile: str) -> None:
                del profile

        result = await NoopRunner().run("case-plan", case_profile="arjun")

        self.assertEqual(result.event_count, 1)

    async def test_case_plan_run_propagates_abnormal_close_during_final_cleanup(
        self,
    ) -> None:
        class ClosingClient:
            def __init__(self) -> None:
                self.events: list[EventRecord] = []

            async def end_interview(self) -> None:
                close = Close(1011, "provider failed")
                raise ConnectionClosedError(close, None, None)

        class NoopRunner(HarnessScenarioRunner):
            def __init__(self) -> None:
                self.client = ClosingClient()  # type: ignore[assignment]
                self._case_plan_closed_normally = False

            async def case_plan_interview(self, profile: str) -> None:
                del profile

        with self.assertRaises(ConnectionClosedError):
            await NoopRunner().run("case-plan", case_profile="arjun")

    async def test_ramble_run_does_not_swallow_normal_close_during_final_cleanup(
        self,
    ) -> None:
        class ClosingClient:
            def __init__(self) -> None:
                self.events: list[EventRecord] = []

            async def end_interview(self) -> None:
                close = Close(1000, "server already completed")
                raise ConnectionClosedOK(close, close, True)

        class NoopRunner(HarnessScenarioRunner):
            def __init__(self) -> None:
                self.client = ClosingClient()  # type: ignore[assignment]

            async def ramble_interruption(
                self,
                *,
                patience_budget_ms: int = 18_000,
                expected_reason: str = "patience_budget",
            ) -> EventRecord:
                del patience_budget_ms, expected_reason
                return event(0, "officer_interruption")

        with self.assertRaises(ConnectionClosedOK):
            await NoopRunner().run("ramble-interruption")


class ProtocolTests(unittest.TestCase):
    def test_aliases_are_normalized_without_losing_payload(self) -> None:
        record = parse_event(
            json.dumps({"event": "user-speech-started", "turn_id": "turn-1"}),
            sequence=3,
        )
        self.assertEqual(record.sequence, 3)
        self.assertEqual(record.type, "vad_state")
        self.assertTrue(record.payload["active"])
        self.assertEqual(record.payload["turn_id"], "turn-1")

    def test_client_builds_session_query_without_exposing_authentication(self) -> None:
        url = VoiceHarnessClient._with_query(
            "wss://example.test/ws/browser?existing=1&token=secret-token&id_token=secret-id-token&user_id=spoofed-user&org_id=spoofed-org",
            session_id="session-7",
            plan_id="plan_0123456789abcdef01234567",
            realism="standard",
            provider="azure",
            azure_role="realtime_mini",
        )
        self.assertIn("existing=1", url)
        self.assertIn("realism=standard", url)
        self.assertIn("provider=azure", url)
        self.assertIn("azure_role=realtime_mini", url)
        self.assertNotIn("secret-token", url)
        self.assertNotIn("secret-id-token", url)
        query = parse_qs(urlsplit(url).query)
        self.assertNotIn("token", query)
        self.assertNotIn("id_token", query)
        self.assertNotIn("user_id", query)
        self.assertNotIn("org_id", query)
        self.assertEqual(query["plan"], ["plan_0123456789abcdef01234567"])
        self.assertEqual(urlsplit(url).path, "/ws/browser/session-7")

    def test_client_generates_a_session_id_and_places_it_in_the_route(self) -> None:
        client = VoiceHarnessClient("ws://127.0.0.1:8000/ws/browser")

        self.assertIsNotNone(client.session_id)
        self.assertTrue(client.session_id.startswith("harness-"))
        self.assertLessEqual(len(client.session_id), 32)
        self.assertRegex(client.session_id, r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
        self.assertTrue(urlsplit(client.url).path.endswith(f"/{client.session_id}"))
        self.assertNotIn("session_id", parse_qs(urlsplit(client.url).query))


class _FakeHarnessConnection:
    def __init__(self) -> None:
        self.sent: list[str | bytes] = []
        self.incoming: asyncio.Queue[str | bytes | None] = asyncio.Queue()

    async def send(self, message: str | bytes) -> None:
        self.sent.append(message)

    async def close(self) -> None:
        await self.incoming.put(None)

    async def __aiter__(self):
        while (message := await self.incoming.get()) is not None:
            yield message


class ClientLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_open_announces_browser_audio_contract_before_scenarios_run(
        self,
    ) -> None:
        connection = _FakeHarnessConnection()

        async def connector(*args: object, **kwargs: object) -> _FakeHarnessConnection:
            del args, kwargs
            return connection

        client = VoiceHarnessClient(
            "ws://example.test/ws/browser",
            token="secret-token",
            session_id="session-7",
            connector=connector,
        )
        await client.open()
        try:
            self.assertEqual(len(connection.sent), 2)
            authentication = json.loads(str(connection.sent[0]))
            self.assertEqual(
                authentication,
                {"type": "authenticate", "id_token": "secret-token"},
            )
            ready = json.loads(str(connection.sent[1]))
            self.assertEqual(ready["type"], "client_ready")
            self.assertEqual(ready["session_id"], "session-7")
            self.assertEqual(ready["input_audio"]["sample_rate_hz"], 16_000)
            self.assertEqual(ready["input_audio"]["encoding"], "pcm_s16le")
            self.assertNotIn("secret-token", client.url)
        finally:
            await client.close()

    async def test_open_rejects_a_missing_token_before_connecting(self) -> None:
        connector_called = False

        async def connector(*args: object, **kwargs: object) -> _FakeHarnessConnection:
            nonlocal connector_called
            del args, kwargs
            connector_called = True
            return _FakeHarnessConnection()

        client = VoiceHarnessClient(
            "ws://example.test/ws/browser",
            token="   ",
            connector=connector,
        )

        with self.assertRaisesRegex(
            RuntimeError,
            "^Voice harness authentication is required$",
        ) as raised:
            await client.open()

        self.assertFalse(connector_called)
        self.assertNotIn("token", str(raised.exception).lower())

    async def test_harness_end_command_marks_a_synthetic_run_partial(self) -> None:
        connection = _FakeHarnessConnection()

        async def connector(*args: object, **kwargs: object) -> _FakeHarnessConnection:
            del args, kwargs
            return connection

        client = VoiceHarnessClient(
            "ws://example.test/ws/browser",
            token="secret-token",
            connector=connector,
        )
        await client.open()
        try:
            await client.end_interview()
            message = json.loads(str(connection.sent[-1]))
            self.assertEqual(
                message,
                {"type": "end_interview", "reason": "harness_scenario_finished"},
            )
        finally:
            await client.close()

    async def test_tail_release_silence_uses_browser_pcm_contract(self) -> None:
        connection = _FakeHarnessConnection()

        async def connector(*args: object, **kwargs: object) -> _FakeHarnessConnection:
            del args, kwargs
            return connection

        client = VoiceHarnessClient(
            "ws://example.test/ws/browser",
            token="secret-token",
            connector=connector,
        )
        await client.open()
        try:
            connection.sent.clear()
            await client.stream_silence(80, pace_realtime=False)
            self.assertEqual(len(connection.sent), 4)
            self.assertTrue(all(message == bytes(640) for message in connection.sent))
            self.assertEqual(client.sent_audio_bytes, 2_560)
        finally:
            await client.close()

    def test_voice_client_is_directly_runnable_from_the_repository_root(self) -> None:
        environment = os.environ.copy()
        environment.pop("PYTHONPATH", None)
        result = subprocess.run(
            [sys.executable, "tools/voice_client.py", "--help"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
            env=environment,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ramble-interruption", result.stdout)
        self.assertIn("VISAVOICE_TEST_EMAIL", result.stdout)
        self.assertIn("FIREBASE_WEB_API_KEY", result.stdout)
        self.assertNotIn("--token-env", result.stdout)
        self.assertNotIn("--user-id", result.stdout)
        self.assertNotIn("--org-id", result.stdout)


class BehaviorAssertionTests(unittest.TestCase):
    def test_microphone_is_not_accepted_until_the_opener_finishes(self) -> None:
        assert_opener_precedes_microphone(
            [
                event(0, "assistant_audio_start"),
                event(1, "assistant_audio_end"),
                event(2, "microphone_accepted"),
            ]
        )
        with self.assertRaises(HarnessAssertionError):
            assert_opener_precedes_microphone(
                [
                    event(0, "assistant_audio_start"),
                    event(1, "microphone_accepted"),
                    event(2, "assistant_audio_end"),
                ]
            )

    def test_interruption_must_fit_budget_and_include_context(self) -> None:
        record = event(
            4,
            "officer_interruption",
            reason="patience_budget",
            question_context="How will you fund your first year?",
            user_speech_duration_ms=18_300,
        )
        assert_interruption_event(
            record,
            patience_budget_ms=18_000,
            expected_reason="patience_budget",
        )
        with self.assertRaises(HarnessAssertionError):
            assert_interruption_event(
                event(
                    4,
                    "officer_interruption",
                    reason="patience_budget",
                    question_context="funding",
                    user_speech_duration_ms=20_000,
                ),
                patience_budget_ms=18_000,
            )
        with self.assertRaisesRegex(HarnessAssertionError, "before"):
            assert_interruption_event(
                event(
                    4,
                    "officer_interruption",
                    reason="patience_budget",
                    question_context="funding",
                    user_speech_duration_ms=5_000,
                ),
                patience_budget_ms=18_000,
                expected_reason="patience_budget",
            )

    def test_plan_want_cutoff_honors_patience_and_names_the_missing_fact(self) -> None:
        assert_plan_want_interruption_event(
            event(
                4,
                "officer_interruption",
                reason="missing_plan_want",
                question_context="What does your scholarship cover?",
                required_want="exact scholarship coverage",
                user_speech_duration_ms=11_000,
                transcript_available_at_trigger=True,
            ),
            patience_budget_ms=11_000,
        )
        with self.assertRaisesRegex(HarnessAssertionError, "before"):
            assert_plan_want_interruption_event(
                event(
                    4,
                    "officer_interruption",
                    reason="missing_plan_want",
                    question_context="What does your scholarship cover?",
                    required_want="exact scholarship coverage",
                    user_speech_duration_ms=9_000,
                    transcript_available_at_trigger=True,
                ),
                patience_budget_ms=11_000,
            )
        with self.assertRaisesRegex(HarnessAssertionError, "required fact"):
            assert_plan_want_interruption_event(
                event(
                    4,
                    "officer_interruption",
                    reason="missing_plan_want",
                    question_context="What does your scholarship cover?",
                    user_speech_duration_ms=11_000,
                    transcript_available_at_trigger=True,
                ),
                patience_budget_ms=11_000,
            )

    def test_transcriptless_plan_want_waits_for_full_patience(self) -> None:
        assert_plan_want_interruption_event(
            event(
                4,
                "officer_interruption",
                reason="patience_budget",
                question_context="What does your scholarship cover?",
                required_want="exact scholarship coverage",
                user_speech_duration_ms=11_000,
                transcript_available_at_trigger=False,
            ),
            patience_budget_ms=11_000,
            expected_reason="patience_budget",
        )
        with self.assertRaisesRegex(HarnessAssertionError, "before"):
            assert_plan_want_interruption_event(
                event(
                    4,
                    "officer_interruption",
                    reason="patience_budget",
                    question_context="What does your scholarship cover?",
                    required_want="exact scholarship coverage",
                    user_speech_duration_ms=9_000,
                    transcript_available_at_trigger=False,
                ),
                patience_budget_ms=11_000,
                expected_reason="patience_budget",
            )

    def test_barge_in_requires_queue_clear_after_detection(self) -> None:
        valid = [
            event(0, "assistant_audio_start"),
            event(1, "assistant_audio_clear"),
            event(2, "barge_in", fade_ms=35),
        ]
        assert_barge_in_cleared_audio(valid)
        with self.assertRaises(HarnessAssertionError):
            assert_barge_in_cleared_audio(valid[:2])

    def test_turn_commit_follows_the_observed_speech_boundary(self) -> None:
        valid = [
            event(0, "vad_state", active=True),
            event(1, "vad_state", active=False),
            event(2, "turn_committed", reason="silence_timeout"),
        ]
        assert_turn_committed_after_speech(valid)
        with self.assertRaises(HarnessAssertionError):
            assert_turn_committed_after_speech([valid[0], valid[2], valid[1]])

    def test_recording_offsets_must_resolve_to_matching_leg(self) -> None:
        manifest = {
            "tracks": {
                "caller": {
                    "sample_rate_hz": 16_000,
                    "channels": 1,
                    "sample_width_bytes": 2,
                    "duration_ms": 12_000,
                    "uri": "gs://audio/caller.wav#1",
                    "checksum_sha256": "a" * 64,
                    "size_bytes": 384_044,
                    "data_offset_bytes": 44,
                },
                "officer": {
                    "sample_rate_hz": 24_000,
                    "channels": 1,
                    "sample_width_bytes": 2,
                    "duration_ms": 13_000,
                    "uri": "gs://audio/officer.wav#1",
                    "checksum_sha256": "b" * 64,
                    "size_bytes": 624_044,
                    "data_offset_bytes": 44,
                },
            },
        }
        assert_recording_manifest(manifest)
        assert_turn_offsets_resolve(
            [
                {
                    "role": "officer",
                    "start_ms": 0,
                    "end_ms": 1_500,
                    "audio_track": "officer",
                    "audio_byte_start": 44,
                    "audio_byte_end": 72_044,
                },
                {
                    "role": "user",
                    "start_ms": 1_700,
                    "end_ms": 8_200,
                    "audio_track": "caller",
                    "audio_byte_start": 54_444,
                    "audio_byte_end": 262_444,
                },
            ],
            manifest,
        )
        assert_turn_offsets_resolve(
            [
                {
                    "role": "officer",
                    "start_ms": 0,
                    "end_ms": 1_500,
                    "audio_track": "officer",
                    "audio_byte_start": 44,
                    "audio_byte_end": 72_044,
                }
            ],
            manifest,
        )
        with self.assertRaises(HarnessAssertionError):
            assert_turn_offsets_resolve(
                [
                    {
                        "role": "user",
                        "start_ms": 11_000,
                        "end_ms": 13_000,
                        "audio_track": "caller",
                        "audio_byte_start": 352_044,
                        "audio_byte_end": 416_044,
                    }
                ],
                manifest,
            )
        with self.assertRaisesRegex(HarnessAssertionError, "does not match"):
            assert_turn_offsets_resolve(
                [
                    {
                        "role": "officer",
                        "start_ms": 1_000,
                        "end_ms": 2_500,
                        "audio_track": "officer",
                        "audio_byte_start": 44,
                        "audio_byte_end": 72_044,
                    }
                ],
                manifest,
            )


class SpectralAssertionTests(unittest.TestCase):
    def test_glass_assertion_detects_out_of_band_attenuation(self) -> None:
        sample_rate = 24_000
        seconds = 1.0
        times = np.arange(round(sample_rate * seconds)) / sample_rate
        clean = (
            0.35 * np.sin(2 * np.pi * 120 * times)
            + 0.35 * np.sin(2 * np.pi * 1_000 * times)
            + 0.35 * np.sin(2 * np.pi * 5_500 * times)
        )
        processed = 0.35 * np.sin(2 * np.pi * 1_000 * times)

        def pcm(signal: np.ndarray) -> bytes:
            clipped = np.clip(signal * 20_000, -32768, 32767).astype("<i2")
            return clipped.tobytes()

        attenuation = assert_glass_spectral_attenuation(
            pcm(clean),
            pcm(processed),
            sample_rate_hz=sample_rate,
            minimum_attenuation_db=20,
        )
        self.assertLess(attenuation, -20)

    def test_production_glass_dsp_is_verified_against_the_exact_same_pcm(self) -> None:
        sample_rate = 24_000
        times = np.arange(sample_rate) / sample_rate
        clean = (
            0.25 * np.sin(2 * np.pi * 120 * times)
            + 0.25 * np.sin(2 * np.pi * 1_000 * times)
            + 0.25 * np.sin(2 * np.pi * 5_500 * times)
        )
        pcm = np.clip(clean * 20_000, -32768, 32767).astype("<i2").tobytes()

        attenuation = assert_production_glass_spectral_attenuation(
            pcm,
            sample_rate_hz=sample_rate,
            minimum_attenuation_db=10,
        )

        self.assertLessEqual(attenuation, -10)

    def test_spectral_stopband_guard_excludes_filter_transition_bins(self) -> None:
        sample_rate = 24_000
        times = np.arange(sample_rate) / sample_rate
        clean = (
            0.25 * np.sin(2 * np.pi * 275 * times)
            + 0.25 * np.sin(2 * np.pi * 1_000 * times)
            + 0.25 * np.sin(2 * np.pi * 3_700 * times)
        )
        processed = 0.25 * np.sin(2 * np.pi * 1_000 * times)

        def pcm(signal: np.ndarray) -> bytes:
            return np.clip(signal * 20_000, -32768, 32767).astype("<i2").tobytes()

        attenuation = assert_glass_spectral_attenuation(
            pcm(clean),
            pcm(processed),
            sample_rate_hz=sample_rate,
            minimum_attenuation_db=15,
            stop_low_hz=250,
            stop_high_hz=4_000,
        )

        self.assertLessEqual(attenuation, -15)

    def test_pcm_fixture_rejects_non_wav_data(self) -> None:
        invalid = FIXTURE_DIR / "invalid-test.wav"
        invalid.write_bytes(struct.pack("<h", 1))
        try:
            with self.assertRaises((ValueError, EOFError)):
                load_pcm16_wav(invalid)
        finally:
            invalid.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
