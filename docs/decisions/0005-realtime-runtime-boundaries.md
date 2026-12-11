# 0005 - Provider-neutral realtime session runtime

Date: 2026-07-18
Status: accepted

## Context

M1 must support Gemini Live and Azure realtime models while keeping local turn-taking, officer interruptions, glass processing, ambience, recording, monitoring, and browser behavior identical across providers. Talenoa's Gemini browser bridge proves the two-loop flow but also contains product-specific bot, CRM, tool, and prompt-registry behavior that does not belong in VisaVoice.

## Decision

- Keep `LocalTurnEngine`, ambience mixing, and monitoring as ported product-agnostic modules.
- Put browser protocol handling, local-turn events, interruption policy, audio ordering, recording, persistence, and lifecycle gates in one provider-neutral session runtime.
- Limit provider bridges to connection setup and normalized commands/events: configure, begin, append audio, commit explicit turn, inject instruction, cancel response, receive audio, receive transcripts, and close.
- Require local VAD and model preload. A missing Silero or Smart Turn model fails realtime startup rather than falling back to provider VAD.
- Order officer audio as model PCM -> glass DSP -> ambience mix/duck -> recording -> monitor -> browser. Caller audio is recorded clean and sent clean to the model.
- Record separate synchronized caller 16 kHz and audience 24 kHz PCM legs plus an immutable manifest. Audience monitoring uses 24 kHz; caller monitor frames carry their sample rate explicitly until a later monitor client chooses to resample.
- Run a 3-5 second ambience pre-roll after provider connection and before `BEGIN_CALL`; microphone frames remain gated until the opener finishes.

## Consequences

- Gemini and Azure can be swapped without changing interruption, recording, or browser behavior.
- Provider event churn is isolated to two small bridge modules.
- The harness can assert one normalized event contract across both providers.
- The audience recording and live monitor hear the same post-DSP, post-ambience audio as the applicant.
