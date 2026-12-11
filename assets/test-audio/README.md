# Voice harness applicant fixtures

All WAV files in this directory are generated test inputs, not recordings of real applicants. They are mono PCM16 at 16 kHz and are checked into the repository so the voice harness can run without microphone access.

Regenerate them with an authenticated `gcloud` account that can use Cloud Text-to-Speech in `visavoice-gcp-project`:

```bash
backend/.venv/bin/python scripts/regenerate_voice_test_audio.py
```

`manifest.json` records the duration, audio contract, source text, purpose, and SHA-256 checksum for every fixture. The harness uses:

- `ramble_30s.wav` for the officer-interruption assertion.
- `evasive_answer.wav` for the persona patience-budget interruption assertion.
- `silence_6s.wav` for endpoint and dead-air behavior.
- `barge_in_answer.wav` for applicant-over-officer playback clearing.
- `quiet_answer.wav` for low-amplitude speech handling.
- `arjun_self_reported_finance_answer.wav` for the 40-lakh trap setup, followed by
  `arjun_finance_answer.wav` for the conflicting 38-lakh probe.
- `arjun_purpose_answer.wav` and `priya_purpose_answer.wav` as short, atomic
  opening answers for case-plan scenarios so officer speech can cleanly take the turn.
- the Arjun, Priya, and Rohit clips for profile-grounded scripted scenarios.

Run the canonical local ramble assertion:

```bash
backend/.venv/bin/python tools/voice_client.py \
  --url ws://127.0.0.1:8000/ws/browser \
  --scenario ramble-interruption \
  --provider gemini \
  --realism standard
```

The client generates a session id when one is not supplied, appends it safely
to `/ws/browser/{session_id}`, sends `client_ready`, and ends successful
scenarios with `officer_completed`. When `DATABASE_URL` is exported, it also
loads and validates the persisted recording manifest, turns, events, and
playable byte offsets.

Additional pathological scenarios are `barge-in`, `long-silence-endpoint`,
and `quiet-speech`. Run the full tracer bullet with `three-minute`.

For a deterministic glass assertion, capture a live Clean run and pass that exact
PCM through the shipped production `GlassWindowDsp`. The spectral comparison uses
a one-third-octave guard around the Butterworth cutoff transition and measures the stopbands.
Keep a separate live Standard run to verify the deployed realism selection and
persisted config snapshot:

```bash
backend/.venv/bin/python tools/voice_client.py \
  --scenario quiet-speech --realism clean --verify-production-glass \
  --capture /tmp/clean.wav
backend/.venv/bin/python tools/voice_client.py \
  --scenario quiet-speech --realism standard --capture /tmp/standard.wav
```
