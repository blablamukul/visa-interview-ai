# 0039 - M3.5 turn integrity and overlap gate

Date: 2026-07-22
Status: accepted
Milestone: M3.5 - Runtime and truth

## Context

The first real-user recordings contained repeated multi-second officer/applicant overlap. Smart
Turn could classify an answer at roughly 224 ms of silence, while an open answer still needed a
longer stable endpoint. The interruption path also used a shorter legacy deadline than the
persona's advertised patience.

The first exact-SHA production reruns later exposed a second endpoint class: the closed-question
floor was only 384 ms, so Smart Turn committed Priya's answer during a natural 710 ms clause pause
and let the officer begin while 6.6 seconds of the recorded answer remained.

Long-file Gemini timestamps were not reliable enough to gate overlap. In local session
`40d2a5b4ac42442d9182349d13d08ab3`, Gemini segment timestamps and overlap annotations claimed
16.2 seconds of overlap even though a Silero pass over the synchronized caller/officer WAVs found
zero simultaneous speech. Persisted turn envelopes were also unsuitable because they include
leading and trailing silence.

## Decision

- Smart Turn may evaluate at its normal cadence, but a turn cannot commit before the
  reply-class stable-silence floor: 960 ms for closed answers and by default, and 1,216 ms for
  open questions. These floors cover the measured 640-710 ms internal pauses while remaining
  below the 1,800 ms maximum hold.
- Smart Turn failures are counted consecutively, reset after a valid inference and at the next
  applicant turn, and disable model-assisted endpointing only after two consecutive failures. In
  that degraded state the ordinary reply-class floors remain authoritative; the legacy 672 ms
  degraded minimum cannot lower the 960 ms default or the explicit 960/1,216 ms floors.
- Persona patience is a floor. The strict persona's 11,000 ms budget is accepted within a
  750 ms measurement tolerance; it cannot fall back to the retired roughly six-second deadline.
- Canonical overlap is computed from the time-aligned caller and officer WAVs with the pinned
  local Silero VAD v5 model at 32 ms frames and a 0.5 speech threshold. Two-frame boundary
  dilation makes the gate conservative. Gemini overlap annotations remain advisory metadata.
- Cumulative unplanned speech overlap may not exceed 250 ms per session. Only overlap correlated
  with a persisted `officer_interruption` or `barge_in` event is classified as deliberate.
- Normalized verbatim officer-question repeats are forbidden by the harness.
- A barge-in must clear queued officer audio, persist the cancelled officer turn and unplayed
  text, and exclude that unplayed text from the canonical transcript.

## Consequences

- The gate measures speech in the actual recordings rather than model timestamp drift or
  transport envelopes.
- The same local VAD dependency used for endpointing now provides deterministic overlap evidence;
  it adds no paid API and runs inside the existing service image.
- Phase A evidence must include overlap-engine metadata, unplanned-overlap milliseconds,
  interruption reason and duration, and cancelled-turn sequences.
- The 2026-07-22 local Priya gate session `5897c36691804e4cb12b7928904aff3e`
  measured zero unplanned overlap. Strict session `3318e569d4354f668ede0c72b527857f`
  interrupted at 11,008 ms for `patience_budget`, and partial barge-in session
  `4adff0562f6c423aa565ea1f88aa01c9` persisted cancelled officer turn sequence 3.
- Real-fixture replay located a 640 ms pause immediately after “Bank of Ashwapur”; the former
  degraded 550 ms fallback committed at 576 ms (utterance clock 4,064 ms), roughly 29–43 ms before
  speech resumed. Regressions now prove that two inference failures do not split that answer, a
  resumed answer remains one turn, successful inference clears the failure count, and the next
  turn rearms Smart Turn.
- A real-time ONNX/Silero replay of `assets/test-audio/priya_family_answer.wav` measured the file at
  10,135 ms and committed at 10,464 ms, 329 ms after the audio ended, with 960 ms stable silence
  and Smart Turn probability 0.9801. The focused turn-taking and session-runtime target passes 59
  tests, including the deterministic 710 ms internal-pause regression.
- The guarded fresh-account closeout added two production-shaped recordings: Strict session
  `33df8929f6a7494fa2c9c1d532c28ead` and Neutral session
  `bdecc6b0e872460186c8ae3cf27f0ad2` each measured 0 ms unplanned overlap under the separated-audio
  Silero gate, with zero near-duplicate spoken questions across the pair.
