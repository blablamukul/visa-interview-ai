# 0032 - Deterministic judge metrics and event compaction

Date: 2026-07-21
Status: accepted
Milestone: M3 - Judgment and results

## Context

PRD section 8 requires delivery metrics to be code-derived and the full decision-bearing runtime
timeline to reach the judge. A normal recorded interview also contains hundreds of raw audio and
incremental transcript delta rows whose final content is already represented by persisted turns and
`*_transcript_done` events. Sending every repetitive delta verbatim spends latency without adding a
scoring decision.

## Decision

- Answer duration is `max(0, end_ms - start_ms)` from persisted user turns.
- Per-answer WPM is rounded `word_count * 60,000 / duration_ms`; aggregate WPM uses total words and
  total answer duration. Means use normal integer rounding; maxima remain exact integers.
- Response latency uses `vad_speech_start.occurred_ms - onset_ms - prefix_ms` minus the linked
  `officer_playback_end.occurred_ms`. The recording timeline is a compatibility fallback only when
  the playback-end event is absent.
- Dead air is a response latency of at least 3,000 ms. This threshold is conspicuous at a consular
  window without classifying ordinary turn-taking pauses as hesitation.
- Fillers are counted conservatively and case-insensitively: `um`, `uh`, `like`, `you know`,
  `basically`, and `actually`. Indian-English words such as `only` and `itself` are not counted in
  V1 because they are often semantic rather than filler.
- Interruption and barge-in counts come only from their persisted runtime events. Longest monologue
  is the maximum persisted user-turn duration.
- VAD, Smart Turn, commits, interruptions, barge-ins, latency, lifecycle, trap, usage, configuration,
  and failure events remain verbatim and ordered in the judge input.
- Repetitive `audio_delta`, `input_transcript_delta`, and `output_transcript_delta` rows are replaced
  by per-type count, first/last timestamp, source list, canonical payload byte count, and SHA-256.
  Persisted turns and final transcript events remain the readable content source.
- The active versioned rubric supplies the validated five weights. The server recomputes the score
  and band; provider-calculated totals are ignored.

## Consequences

- Repeated metric computation is deterministic and independently testable.
- The judge retains the complete decision timeline and cryptographic accounting for omitted raw
  transport deltas while receiving a smaller prompt.
- Rubric weight changes take effect through the registry without a deploy and remain frozen on the
  report snapshot.
