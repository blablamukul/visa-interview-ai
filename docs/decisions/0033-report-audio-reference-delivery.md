# 0033 - Report audio reference delivery

Date: 2026-07-21
Status: accepted
Milestone: M3 - Judgment and results

## Context

Every verdict turning point, finding, trap, and key moment must play the exact cited audio. Session
recordings are private and stored as synchronized caller and officer PCM16 WAV tracks with persisted
per-turn byte and time bounds. Exposing storage URIs or accepting client-selected ranges would break
tenant isolation.

## Decision

- The judge may cite only a persisted turn ID and a start/end range inside that turn. Validation
  rejects unknown, out-of-range, or non-playable references before report construction.
- Normal findings cite caller turns. An interview that ends before an applicant answer may cite the
  playable officer question left unanswered so the required early-end finding remains grounded.
- The server derives a stable audio-reference ID from session, turn, and range. The report stores no
  GCS or filesystem URI.
- An authenticated owner-scoped API resolves that ID back through the validated report, session,
  turn, and recording manifest, reads only the derived PCM byte range, wraps it as a mono WAV, and
  returns it with private caching and `nosniff` headers.
- Waveform peaks are computed server-side from the same PCM slice used for playback. A report is
  invalid unless its cited reference set exactly matches its audio-reference map.
- The results client has one playback singleton. Starting a second reference fades and stops the
  first before playback changes.

## Consequences

- Every displayed judgment has a tenant-scoped, decode-valid, inexpensive audio path without
  granting browser access to private recording objects.
- Officer and caller evidence share one contract, including zero-answer partial sessions.
- Waveform, timestamp, transcript annotation, and returned WAV are all derived from the same
  validated range.
