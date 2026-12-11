# 0008 - Glass DSP and consulate ambience

Date: 2026-07-18
Status: accepted

## Context

M1 requires the audience leg to sound like a visa-counter speaker while the
model continues to receive clean applicant audio. The same post-processed
officer audio must reach the browser, recording, and live monitor, with the
combined glass and ambience path adding less than 10 ms.

## Decision

- Use one stateful `OfficerAudioPipeline` per session. Provider PCM passes
  through a fourth-order 300-3,400 Hz Butterworth band limit, gentle blended
  saturation, soft-knee-style compression, and a 14 ms reflection before the
  ambience layer is mixed.
- Keep the realtime implementation dependency-free on Python 3.12. The
  biquads run sample-by-sample and Talenoa's proven PCM16 `audioop` mixing and
  resampling pattern remains in place while Python is pinned below 3.13.
- Preserve three exact realism profiles: Clean bypasses both layers; Standard
  uses glass plus a -46 dBFS continuous hall bed with no environmental
  one-shots; Full Consulate raises the bed to -41 dBFS and enables occasional
  keyboard, paper, passport-counter, and stamp events.
- Reuse Talenoa's process-level asset cache, sample-position clock, 300 ms
  duck attack, 600 ms hold, 1.8 s recovery, silence-only event starts, and
  fresh composed typing sequences. Ambience remains separate from assistant
  playback-state accounting.
- Commit deterministic mono PCM16 24 kHz assets under `assets/ambience/`.
  The 35-second hall loop contains low crowd murmur, distant counter voices,
  and one quiet token announcement. Session pre-roll is five seconds and
  overlays a separately levelled, muffled "proceed to window seven" PA call.

## Consequences

- Both realtime providers share one tested audio path and cannot accidentally
  contaminate model input with realism effects.
- The voice harness can compare Clean and processed audio spectrally without
  human listening, and a focused benchmark guards the sub-10 ms contract.
- Service startup must preload the cache, and the backend image must copy
  `assets/ambience` to `/app/assets/ambience`.
