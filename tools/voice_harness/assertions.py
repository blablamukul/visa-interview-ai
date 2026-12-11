"""Behavior-level assertions for realtime voice scenarios."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from .protocol import EventRecord


class HarnessAssertionError(AssertionError):
    """Raised when a voice scenario violates a product-level contract."""


def assert_canonical_transcript_integrity(
    evidence: Mapping[str, Any],
    *,
    max_unplanned_overlap_ms: int = 250,
    require_spoken_verdict: bool = False,
    require_cancelled_turn: bool = False,
    usd_to_inr_evidence_rate: float = 90.0,
) -> dict[str, Any]:
    session = evidence.get("session")
    transcript = evidence.get("canonical_transcript")
    if not isinstance(session, Mapping) or session.get("transcript_status") != "ready":
        raise HarnessAssertionError("Canonical transcript is not ready")
    if session.get("transcript_model") != "gemini-3.6-flash":
        raise HarnessAssertionError("Canonical transcript did not use gemini-3.6-flash")
    if not isinstance(transcript, Mapping):
        raise HarnessAssertionError("Canonical transcript document is missing")
    if transcript.get("schema_version") != "canonical_transcript.v1":
        raise HarnessAssertionError("Canonical transcript schema version is invalid")
    engine = transcript.get("engine")
    if (
        not isinstance(engine, Mapping)
        or engine.get("provider") != "gemini"
        or engine.get("model") != "gemini-3.6-flash"
        or engine.get("operation") != "interactions.create"
    ):
        raise HarnessAssertionError(
            "Canonical transcript did not use synchronous Gemini Interactions"
        )
    latency_ms = engine.get("latency_ms")
    input_tokens = engine.get("input_tokens")
    output_tokens = engine.get("output_tokens")
    estimated_cost_microusd = engine.get("estimated_cost_microusd")
    for field, value in (
        ("latency_ms", latency_ms),
        ("input_tokens", input_tokens),
        ("output_tokens", output_tokens),
        ("estimated_cost_microusd", estimated_cost_microusd),
    ):
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise HarnessAssertionError(f"Canonical transcript engine has invalid {field}")
    if latency_ms > 60_000:
        raise HarnessAssertionError("Canonical transcript exceeded the 60-second deadline")
    estimated_cost_inr = estimated_cost_microusd / 1_000_000 * usd_to_inr_evidence_rate
    if estimated_cost_inr >= 5:
        raise HarnessAssertionError(
            f"Canonical transcript estimated cost was INR {estimated_cost_inr:.2f}; maximum is 5"
        )
    turns = transcript.get("turns")
    if not isinstance(turns, list) or not turns:
        raise HarnessAssertionError("Canonical transcript has no spoken turns")
    if any(not isinstance(turn, Mapping) for turn in turns):
        raise HarnessAssertionError("Canonical transcript contains malformed turns")
    fingerprints: set[tuple[str, str]] = set()
    observed_roles: set[str] = set()
    word_anchor_count = 0
    segment_anchor_count = 0
    for turn in turns:
        role = str(turn.get("role") or "")
        text = " ".join(str(turn.get("transcript") or "").casefold().split())
        if role not in {"user", "officer"} or not text:
            raise HarnessAssertionError("Canonical transcript contains an empty spoken turn")
        observed_roles.add(role)
        start_ms = turn.get("start_ms")
        end_ms = turn.get("end_ms")
        sequence = turn.get("sequence")
        expected_track = "caller" if role == "user" else "officer"
        if (
            not isinstance(sequence, int)
            or isinstance(sequence, bool)
            or not isinstance(start_ms, int)
            or isinstance(start_ms, bool)
            or not isinstance(end_ms, int)
            or isinstance(end_ms, bool)
            or start_ms < 0
            or end_ms <= start_ms
        ):
            raise HarnessAssertionError("Canonical transcript turn timestamps are invalid")
        if turn.get("audio_track") != expected_track:
            raise HarnessAssertionError("Canonical transcript turn references the wrong channel")
        byte_start = turn.get("audio_byte_start")
        byte_end = turn.get("audio_byte_end")
        if (
            not isinstance(byte_start, int)
            or isinstance(byte_start, bool)
            or not isinstance(byte_end, int)
            or isinstance(byte_end, bool)
            or byte_end <= byte_start
        ):
            raise HarnessAssertionError("Canonical transcript turn has invalid audio offsets")
        metadata = turn.get("metadata")
        words = metadata.get("words") if isinstance(metadata, Mapping) else None
        if isinstance(words, list) and words:
            for word in words:
                if not isinstance(word, Mapping):
                    raise HarnessAssertionError("Canonical transcript word anchor is malformed")
                word_start = word.get("start_ms")
                word_end = word.get("end_ms")
                if (
                    not isinstance(word_start, int)
                    or isinstance(word_start, bool)
                    or not isinstance(word_end, int)
                    or isinstance(word_end, bool)
                    or word_start < start_ms
                    or word_end > end_ms
                    or word_end <= word_start
                ):
                    raise HarnessAssertionError("Canonical transcript word anchor is invalid")
                word_anchor_count += 1
        else:
            segment_anchor_count += 1
        if role == "officer" and (role, text) in fingerprints:
            raise HarnessAssertionError("Officer repeated a prior question verbatim")
        fingerprints.add((role, text))
    if observed_roles != {"user", "officer"}:
        raise HarnessAssertionError("Canonical transcript must contain both labeled channels")
    overlaps = transcript.get("overlap_segments")
    if not isinstance(overlaps, list):
        raise HarnessAssertionError("Canonical transcript overlap data is missing")
    overlap_engine = transcript.get("overlap_engine")
    if (
        not isinstance(overlap_engine, Mapping)
        or overlap_engine.get("source") != "separated_audio_vad"
        or overlap_engine.get("model") != "silero-vad-v5"
    ):
        raise HarnessAssertionError(
            "Canonical overlap gate did not use separated-channel audio VAD"
        )
    unplanned_overlap_ms = sum(
        int(item.get("duration_ms") or 0)
        for item in overlaps
        if isinstance(item, Mapping) and item.get("cause") == "unplanned"
    )
    if unplanned_overlap_ms > max_unplanned_overlap_ms:
        raise HarnessAssertionError(
            f"Unplanned overlap was {unplanned_overlap_ms}ms; "
            f"maximum is {max_unplanned_overlap_ms}ms"
        )
    announced = transcript.get("announced_verdict")
    if require_spoken_verdict:
        if not isinstance(announced, Mapping) or announced.get("outcome") not in {
            "approved",
            "refused_214b",
        }:
            raise HarnessAssertionError("Completed interview has no spoken verdict")
        if session.get("announced_verdict") != announced.get("outcome"):
            raise HarnessAssertionError("Persisted spoken verdict does not match transcript")

    live_turns = evidence.get("turns")
    cancelled_sequences: list[int] = []
    if isinstance(live_turns, list):
        canonical_text = {
            " ".join(str(turn.get("transcript") or "").casefold().split()) for turn in turns
        }
        for turn in live_turns:
            if not isinstance(turn, Mapping):
                continue
            metadata = turn.get("metadata_json")
            if not isinstance(metadata, Mapping):
                continue
            if turn.get("role") == "officer" and (
                metadata.get("playback_status") == "cancelled" or metadata.get("cancelled") is True
            ):
                sequence = turn.get("sequence")
                if isinstance(sequence, int) and not isinstance(sequence, bool):
                    cancelled_sequences.append(sequence)
            if metadata.get("unplayed_text") is not True:
                continue
            unplayed = " ".join(str(turn.get("transcript") or "").casefold().split())
            if unplayed and unplayed in canonical_text:
                raise HarnessAssertionError(
                    "Unplayed cancelled officer text leaked into the canonical transcript"
                )
    if require_cancelled_turn and not cancelled_sequences:
        raise HarnessAssertionError("Barge-in session has no persisted cancelled officer turn")
    return {
        "canonical_transcript_verified": True,
        "canonical_transcript_schema_version": transcript.get("schema_version"),
        "canonical_transcript_turn_count": len(turns),
        "canonical_caller_turn_count": sum(1 for turn in turns if turn.get("role") == "user"),
        "canonical_officer_turn_count": sum(1 for turn in turns if turn.get("role") == "officer"),
        "canonical_word_anchor_count": word_anchor_count,
        "canonical_segment_anchor_count": segment_anchor_count,
        "canonical_transcript_latency_ms": latency_ms,
        "canonical_transcript_input_tokens": input_tokens,
        "canonical_transcript_output_tokens": output_tokens,
        "canonical_transcript_estimated_cost_microusd": estimated_cost_microusd,
        "canonical_transcript_estimated_cost_inr": round(estimated_cost_inr, 4),
        "unplanned_overlap_ms": unplanned_overlap_ms,
        "overlap_engine_source": overlap_engine.get("source"),
        "overlap_engine_model": overlap_engine.get("model"),
        "cancelled_officer_turn_sequences": cancelled_sequences,
        "spoken_verdict": announced.get("outcome") if isinstance(announced, Mapping) else None,
    }


def assert_report_matches_canonical_transcript(evidence: Mapping[str, Any]) -> dict[str, Any]:
    transcript = evidence.get("canonical_transcript")
    report_row = evidence.get("report")
    if not isinstance(transcript, Mapping):
        raise HarnessAssertionError("Canonical transcript document is missing")
    if not isinstance(report_row, Mapping) or report_row.get("status") != "ready":
        raise HarnessAssertionError("Judgment report is not ready")
    ready_latency_ms = report_row.get("ready_latency_ms")
    if (
        not isinstance(ready_latency_ms, int)
        or isinstance(ready_latency_ms, bool)
        or ready_latency_ms < 0
        or ready_latency_ms > 60_000
    ):
        raise HarnessAssertionError("Judgment report was not ready within 60 seconds")
    report = report_row.get("report_json")
    if not isinstance(report, Mapping):
        raise HarnessAssertionError("Judgment report document is missing")
    announced = transcript.get("announced_verdict")
    spoken_outcome = announced.get("outcome") if isinstance(announced, Mapping) else None
    verdict = report.get("verdict")
    report_outcome = verdict.get("outcome") if isinstance(verdict, Mapping) else None
    if spoken_outcome not in {"approved", "refused_214b"} or report_outcome != spoken_outcome:
        raise HarnessAssertionError("Report verdict does not match the spoken verdict")

    canonical_turns = transcript.get("turns")
    report_turns = report.get("transcript")
    if not isinstance(canonical_turns, list) or not isinstance(report_turns, list):
        raise HarnessAssertionError("Canonical or report transcript is missing")
    canonical_by_id = {
        str(turn.get("id")): turn
        for turn in canonical_turns
        if isinstance(turn, Mapping) and turn.get("id")
    }
    report_turn_ids = {
        str(turn.get("turn_id"))
        for turn in report_turns
        if isinstance(turn, Mapping) and turn.get("turn_id")
    }
    if report_turn_ids != set(canonical_by_id):
        raise HarnessAssertionError("Report transcript is not the canonical transcript of record")

    references = list(_report_references(report))
    if not references:
        raise HarnessAssertionError("Report has no transcript-pinned references")
    audio_refs = report.get("audio_refs")
    if not isinstance(audio_refs, Mapping):
        raise HarnessAssertionError("Report audio references are missing")
    for reference in references:
        turn_id = str(reference.get("turn_id") or "")
        canonical_turn = canonical_by_id.get(turn_id)
        if canonical_turn is None:
            raise HarnessAssertionError("Report reference points outside the canonical transcript")
        start_ms = reference.get("start_ms")
        end_ms = reference.get("end_ms")
        if (
            not isinstance(start_ms, int)
            or isinstance(start_ms, bool)
            or not isinstance(end_ms, int)
            or isinstance(end_ms, bool)
            or start_ms < int(canonical_turn["start_ms"])
            or end_ms > int(canonical_turn["end_ms"])
            or end_ms <= start_ms
        ):
            raise HarnessAssertionError("Report reference exceeds its canonical transcript turn")
        audio_ref_id = reference.get("audio_ref_id")
        audio_ref = audio_refs.get(audio_ref_id) if isinstance(audio_ref_id, str) else None
        if not isinstance(audio_ref, Mapping) or audio_ref.get("turn_id") != turn_id:
            raise HarnessAssertionError("Report reference does not resolve to canonical audio")
    return {
        "report_id": report_row.get("id"),
        "report_verdict": report_outcome,
        "report_ready_latency_ms": ready_latency_ms,
        "report_canonical_transcript_verified": True,
        "report_canonical_reference_count": len(references),
    }


def _report_references(report: Mapping[str, Any]) -> Iterable[Mapping[str, Any]]:
    verdict = report.get("verdict")
    if isinstance(verdict, Mapping):
        reference = verdict.get("turning_point_ref")
        if isinstance(reference, Mapping):
            yield reference
    dimensions = report.get("dimensions")
    if isinstance(dimensions, list):
        for dimension in dimensions:
            findings = dimension.get("findings") if isinstance(dimension, Mapping) else None
            if not isinstance(findings, list):
                continue
            for finding in findings:
                refs = finding.get("refs") if isinstance(finding, Mapping) else None
                if isinstance(refs, list):
                    yield from (ref for ref in refs if isinstance(ref, Mapping))
    traps = report.get("traps")
    if isinstance(traps, list):
        for trap in traps:
            refs = trap.get("refs") if isinstance(trap, Mapping) else None
            if isinstance(refs, list):
                yield from (ref for ref in refs if isinstance(ref, Mapping))
    key_moments = report.get("key_moments")
    if isinstance(key_moments, list):
        for moment in key_moments:
            reference = moment.get("ref") if isinstance(moment, Mapping) else None
            if isinstance(reference, Mapping):
                yield reference


def assert_distinct_case_plan_contexts(
    first: Mapping[str, Any],
    second: Mapping[str, Any],
) -> dict[str, bool]:
    """Prove two sessions were grounded in different cases and question sets."""

    first_plan = first.get("persisted_plan_id")
    second_plan = second.get("persisted_plan_id")
    if not first_plan or not second_plan or first_plan == second_plan:
        raise HarnessAssertionError("Profile runs did not persist distinct interview plans")
    first_case = first.get("case_file_id")
    second_case = second.get("case_file_id")
    if not first_case or not second_case or first_case == second_case:
        raise HarnessAssertionError("Profile runs did not use distinct case files")
    first_questions = first.get("plan_question_fingerprint")
    second_questions = second.get("plan_question_fingerprint")
    if not first_questions or not second_questions or first_questions == second_questions:
        raise HarnessAssertionError("Profile runs did not have distinct question context")
    for result in (first, second):
        if (
            not result.get("spoken_question_fingerprint")
            or not result.get("spoken_question_samples")
            or not isinstance(result.get("spoken_question_count"), int)
            or int(result["spoken_question_count"]) < 2
            or not isinstance(result.get("spoken_plan_match_count"), int)
            or int(result["spoken_plan_match_count"]) < 2
        ):
            raise HarnessAssertionError(
                "Profile run did not prove case-linked spoken officer questions"
            )
    if first["spoken_question_fingerprint"] == second["spoken_question_fingerprint"]:
        raise HarnessAssertionError(
            "Profile runs did not receive distinct spoken officer questions"
        )
    semantic_sets: list[tuple[set[str], set[str]]] = []
    for result in (first, second):
        plan_tokens = result.get("plan_question_semantic_tokens")
        spoken_tokens = result.get("spoken_question_semantic_tokens")
        if (
            not isinstance(plan_tokens, list)
            or not all(isinstance(token, str) for token in plan_tokens)
            or not isinstance(spoken_tokens, list)
            or not all(isinstance(token, str) for token in spoken_tokens)
        ):
            raise HarnessAssertionError(
                "Profile run did not expose semantic spoken-question evidence"
            )
        semantic_sets.append((set(plan_tokens), set(spoken_tokens)))
    first_unique_plan = semantic_sets[0][0] - semantic_sets[1][0]
    second_unique_plan = semantic_sets[1][0] - semantic_sets[0][0]
    first_spoken_case_tokens = semantic_sets[0][1] & first_unique_plan
    second_spoken_case_tokens = semantic_sets[1][1] & second_unique_plan
    if len(first_spoken_case_tokens) < 2 or len(second_spoken_case_tokens) < 2:
        raise HarnessAssertionError(
            "Profile runs did not prove case-specific spoken officer questions"
        )
    arjun_spoken_tokens = semantic_sets[0][1]
    arjun_case_linked = (
        "loan" in arjun_spoken_tokens
        and bool(arjun_spoken_tokens & {"amount", "bank", "letter", "sanction"})
    ) or (
        "father" in arjun_spoken_tokens
        and bool(arjun_spoken_tokens & {"income", "pharmacist", "pharmacy"})
    )
    if not arjun_case_linked:
        raise HarnessAssertionError(
            "Arjun spoken questions did not reach a canonical case-specific fact"
        )
    priya_spoken_tokens = semantic_sets[1][1]
    priya_case_linked = (
        "scholarship" in priya_spoken_tokens
        or "biology" in priya_spoken_tokens
        or ("us" in priya_spoken_tokens and bool(priya_spoken_tokens & {"family", "sister"}))
    )
    if not priya_case_linked:
        raise HarnessAssertionError(
            "Priya spoken questions did not reach a canonical case-specific fact"
        )
    return {
        "distinct_case_files": True,
        "distinct_question_context": True,
        "distinct_spoken_question_context": True,
        "case_specific_spoken_questions": True,
    }


def first_event(events: Iterable[EventRecord], event_type: str) -> EventRecord:
    for event in events:
        if event.type == event_type:
            return event
    raise HarnessAssertionError(f"Expected event was not observed: {event_type}")


def assert_event_order(events: Iterable[EventRecord], *event_types: str) -> None:
    event_list = list(events)
    positions: list[int] = []
    cursor = 0
    for event_type in event_types:
        for index in range(cursor, len(event_list)):
            if event_list[index].type == event_type:
                positions.append(index)
                cursor = index + 1
                break
        else:
            observed = [event.type for event in event_list]
            raise HarnessAssertionError(
                f"Expected ordered event {event_type!r}; observed {observed}"
            )
    if positions != sorted(positions):
        raise HarnessAssertionError(f"Events were not ordered as required: {event_types}")


def assert_opener_precedes_microphone(events: Iterable[EventRecord]) -> None:
    event_list = list(events)
    try:
        assert_event_order(
            event_list,
            "assistant_audio_start",
            "assistant_audio_end",
            "microphone_accepted",
        )
    except HarnessAssertionError as exc:
        raise HarnessAssertionError(
            "Microphone audio was accepted before the officer opener finished"
        ) from exc


def assert_interruption_event(
    event: EventRecord,
    *,
    patience_budget_ms: int,
    expected_reason: str | None = None,
) -> None:
    if event.type != "officer_interruption":
        raise HarnessAssertionError(f"Expected officer_interruption, got {event.type}")
    duration = event.payload.get("user_speech_duration_ms")
    if not isinstance(duration, (int, float)):
        raise HarnessAssertionError("Interruption event is missing user_speech_duration_ms")
    tolerance_ms = 750
    if duration > patience_budget_ms + tolerance_ms:
        raise HarnessAssertionError(
            f"Officer interruption fired at {duration}ms, beyond {patience_budget_ms}ms budget"
        )
    if duration < patience_budget_ms - tolerance_ms:
        raise HarnessAssertionError(
            f"Officer interruption fired at {duration}ms, before the {patience_budget_ms}ms budget"
        )
    if expected_reason is not None and event.payload.get("reason") != expected_reason:
        raise HarnessAssertionError(
            f"Expected interruption reason {expected_reason!r}, got {event.payload.get('reason')!r}"
        )
    for field in ("question_context", "reason"):
        if not event.payload.get(field):
            raise HarnessAssertionError(f"Interruption event is missing {field}")


def assert_plan_want_interruption_event(
    event: EventRecord,
    *,
    patience_budget_ms: int,
    expected_reason: str = "missing_plan_want",
) -> None:
    """Prove a case-plan demand was preserved without shortening persona patience."""

    if expected_reason not in {"missing_plan_want", "patience_budget"}:
        raise ValueError("plan-want reason must honor the current patience policy")
    assert_interruption_event(
        event,
        patience_budget_ms=patience_budget_ms,
        expected_reason=expected_reason,
    )
    transcript_available = event.payload.get("transcript_available_at_trigger")
    if not isinstance(transcript_available, bool):
        raise HarnessAssertionError("Plan-want interruption is missing transcript timing evidence")
    if expected_reason == "missing_plan_want" and not transcript_available:
        raise HarnessAssertionError(
            "missing_plan_want requires transcript evidence at the cutoff instant"
        )
    if not event.payload.get("required_want"):
        raise HarnessAssertionError("Plan-want interruption is missing the required fact")


def assert_barge_in_cleared_audio(events: Iterable[EventRecord]) -> None:
    assert_event_order(events, "assistant_audio_start", "assistant_audio_clear", "barge_in")
    barge_in = first_event(events, "barge_in")
    fade_ms = barge_in.payload.get("fade_ms")
    if fade_ms is not None and not 25 <= float(fade_ms) <= 50:
        raise HarnessAssertionError(f"Barge-in fade must be approximately 35ms, got {fade_ms}")


def assert_turn_committed_after_speech(events: Iterable[EventRecord]) -> EventRecord:
    event_list = list(events)
    speech_start_index = next(
        (
            index
            for index, event in enumerate(event_list)
            if event.type == "vad_state" and event.payload.get("active") is True
        ),
        None,
    )
    if speech_start_index is None:
        raise HarnessAssertionError("No user speech-start boundary was observed")
    speech_end_index = next(
        (
            index
            for index in range(speech_start_index + 1, len(event_list))
            if event_list[index].type == "vad_state"
            and event_list[index].payload.get("active") is False
        ),
        None,
    )
    if speech_end_index is None:
        raise HarnessAssertionError("No user speech-end boundary was observed")
    for event in event_list[speech_end_index + 1 :]:
        if event.type == "turn_committed":
            return event
    raise HarnessAssertionError("User turn was not committed after the speech-end boundary")


def assert_recording_manifest(manifest: dict[str, Any]) -> None:
    tracks = manifest.get("tracks", manifest)
    if not isinstance(tracks, dict):
        raise HarnessAssertionError("Recording manifest tracks must be an object")
    for leg, expected_rate in (("caller", 16_000), ("officer", 24_000)):
        item = tracks.get(leg)
        if not isinstance(item, dict):
            raise HarnessAssertionError(f"Recording manifest is missing {leg} leg")
        if item.get("sample_rate_hz") != expected_rate:
            raise HarnessAssertionError(
                f"Recording {leg} rate must be {expected_rate}, got {item.get('sample_rate_hz')}"
            )
        if item.get("channels") != 1 or item.get("sample_width_bytes") != 2:
            raise HarnessAssertionError(f"Recording {leg} must be mono PCM16")
        checksum = item.get("checksum_sha256") or item.get("sha256")
        if not item.get("uri") or not checksum:
            raise HarnessAssertionError(f"Recording {leg} leg is missing URI or checksum")
        if not isinstance(item.get("duration_ms"), int) or item["duration_ms"] <= 0:
            raise HarnessAssertionError(f"Recording {leg} leg has invalid duration")
        if not isinstance(item.get("size_bytes"), int) or item["size_bytes"] <= 44:
            raise HarnessAssertionError(f"Recording {leg} leg has invalid byte size")


def assert_turn_offsets_resolve(turns: Iterable[dict[str, Any]], manifest: dict[str, Any]) -> None:
    tracks = manifest.get("tracks", manifest)
    role_tracks = {
        "user": "caller",
        "caller": "caller",
        "assistant": "officer",
        "officer": "officer",
    }
    observed = 0
    for turn in turns:
        role = turn.get("role")
        if role not in role_tracks:
            continue
        track_name = role_tracks[role]
        track = tracks[track_name]
        start_ms = turn.get("start_ms")
        end_ms = turn.get("end_ms")
        if not isinstance(start_ms, int) or not isinstance(end_ms, int):
            raise HarnessAssertionError("Turn is missing integer start_ms/end_ms")
        if not 0 <= start_ms < end_ms <= int(track["duration_ms"]):
            raise HarnessAssertionError(
                f"Turn offsets do not resolve inside {role} recording: {start_ms}-{end_ms}"
            )
        if turn.get("audio_track") != track_name:
            raise HarnessAssertionError(
                f"Turn role {role} must reference the {track_name} recording leg"
            )
        byte_start = turn.get("audio_byte_start")
        byte_end = turn.get("audio_byte_end")
        if not isinstance(byte_start, int) or not isinstance(byte_end, int):
            raise HarnessAssertionError("Turn is missing integer audio byte offsets")
        data_offset = int(track.get("data_offset_bytes", 44))
        if not data_offset <= byte_start < byte_end <= int(track["size_bytes"]):
            raise HarnessAssertionError(
                f"Turn byte offsets do not resolve inside {track_name} WAV: {byte_start}-{byte_end}"
            )
        sample_rate_hz = int(track["sample_rate_hz"])
        frame_bytes = int(track["channels"]) * int(track["sample_width_bytes"])
        pcm_byte_start = byte_start - data_offset
        pcm_byte_end = byte_end - data_offset
        if pcm_byte_start % frame_bytes or pcm_byte_end % frame_bytes:
            raise HarnessAssertionError(
                f"Turn byte offsets are not frame-aligned inside {track_name} WAV"
            )
        expected_start_ms = round((pcm_byte_start // frame_bytes) * 1_000 / sample_rate_hz)
        expected_end_ms = round((pcm_byte_end // frame_bytes) * 1_000 / sample_rate_hz)
        tolerance_ms = 1
        if (
            abs(start_ms - expected_start_ms) > tolerance_ms
            or abs(end_ms - expected_end_ms) > tolerance_ms
        ):
            raise HarnessAssertionError(
                f"Turn {role} time range {start_ms}-{end_ms}ms does not match "
                f"its {track_name} WAV bytes {byte_start}-{byte_end} "
                f"({expected_start_ms}-{expected_end_ms}ms)"
            )
        observed += 1
    if observed == 0:
        raise HarnessAssertionError("No playable caller or officer turn offsets were observed")


def assert_session_evidence(
    evidence: dict[str, Any],
    *,
    allow_partial: bool = False,
) -> None:
    session = evidence.get("session")
    manifest = evidence.get("recording_manifest") or evidence.get("manifest")
    turns = evidence.get("turns")
    events = evidence.get("events")
    allowed_statuses = {"completed", "partial"} if allow_partial else {"completed"}
    if not isinstance(session, dict) or session.get("status") not in allowed_statuses:
        raise HarnessAssertionError("Persisted harness session has an invalid completion status")
    if not isinstance(manifest, dict):
        raise HarnessAssertionError("Session evidence is missing recording_manifest")
    if not isinstance(turns, list):
        raise HarnessAssertionError("Session evidence is missing turns")
    if not isinstance(events, list) or not events:
        raise HarnessAssertionError("Session evidence is missing timeline events")
    assert_recording_manifest(manifest)
    assert_turn_offsets_resolve(turns, manifest)
