# 0012 - Derive turn times from recorded audio spans

Date: 2026-07-18
Status: accepted

## Context

The realtime runtime stores separate caller and officer WAV legs. The officer
leg also contains the five-second pre-roll, ambience, and browser playback
queue, so provider event-arrival time is not the time at which the matching
audio appears in that WAV. Persisting provider wall-clock boundaries alongside
the actual WAV byte slice produced multi-second transcript/audio skew and made
report deep-links start at the wrong sound.

## Decision

- Treat each `SessionRecorder.append()` `AudioSpan` as the source of truth for
  a turn's playable boundaries. The runtime accumulates the first and last
  span for the user or officer turn and persists both its track-relative
  `start_ms`/`end_ms` and exact WAV byte range together.
- Include pre-roll, ambience, silence padding, and queued playback in the
  officer leg timeline. Officer speech timestamps therefore point to where the
  speech is actually stored and heard, not when provider events reached the
  server.
- Keep `session_events.occurred_ms` as the wall-clock session timeline for VAD,
  latency, interruption, and debugging analysis. Use turn `sequence` and event
  chronology when correlating the two audio legs; overlapping caller/officer
  ranges are valid during barge-in and officer interruption.
- Make the voice harness independently derive expected milliseconds from the
  manifest's sample rate, channel count, sample width, data offset, and each
  turn's WAV byte range. A difference greater than one millisecond fails the
  session evidence gate.

## Consequences

- Every transcript reference resolves to the exact audio users hear, including
  the pre-roll and ambience displacement that previously caused skew.
- Provider/network timing remains observable without being confused with
  playback timing.
- Any future recording format or channel-layout change must update the manifest
  metadata and harness conversion together; silently inconsistent offsets are
  rejected.
