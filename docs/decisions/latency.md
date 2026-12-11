# M1 realtime provider latency from asia-south1

Date: 2026-07-18 IST
Status: measured

## Method

The dedicated `visavoice-provider-latency` Cloud Run job ran in
`asia-south1`. Every attempt created a fresh provider session and requested
the same short spoken response. Secrets were mounted directly from Secret
Manager; the probe output contains only deployment names, timings, and
sanitized provider errors.

- `connect_ms`: WebSocket/session creation through completed session
  configuration.
- `first_audio_ms`: prompt/`response.create` through the first provider audio
  delta. This is the closest isolated proxy for normal per-turn provider
  latency after the session is already connected.
- `total_to_first_audio_ms`: fresh connection start through first audio.

Command:

```bash
infra/gcp/latency-probe.sh --apply --attempts 3 --timeout 35
```

Cloud Run execution: `visavoice-provider-latency-dbgwt`
Measured at: `2026-07-17T21:38:25Z`

Error-code confirmation execution: `visavoice-provider-latency-4fzzd`

## Results

All values are milliseconds. The p50 is the middle of three attempts; the
range shows the observed minimum and maximum.

| Provider deployment | Status | Connect p50 (range) | First audio p50 (range) | Total p50 (range) |
| --- | --- | ---: | ---: | ---: |
| `gemini-3.1-flash-live-preview` | usable | 548.6 (357.6-646.1) | 516.5 (516.1-562.7) | 1,065.2 (873.7-1,208.7) |
| `gpt-realtime-2.1` | unusable for realtime | - | - | - |
| `gpt-realtime-2.1-mini` | usable | 1,429.7 (1,426.4-1,437.9) | 910.3 (903.0-966.3) | 2,348.4 (2,329.6-2,396.1) |
| `gpt-realtime-2` | usable, slower | 1,468.1 (1,424.2-1,490.2) | 1,565.6 (1,543.7-1,611.8) | 3,033.8 (2,968.0-3,102.2) |

`gpt-5.6-sol` was not sent to the realtime endpoint because it is the judge
deployment, not an officer-audio deployment.

## Azure gpt-realtime-2.1 limitation

All three regional attempts were rejected during WebSocket upgrade with HTTP
400. A credential-safe reproduction parsed the response body as:

```text
code: OperationNotSupported
message: The realtime operation does not work with the specified model. Please choose different model and try again.
```

The deployment exists in the Foundry resource, but that deployment/model
combination does not currently accept the realtime operation. This is a
provider capability result, not an authentication failure.

## Decision

- Keep Gemini Live as the launch default. Its connected-session first-audio
  p50 was about 0.52 seconds from Mumbai-region compute.
- Keep `gpt-realtime-2.1-mini` as the preferred usable Azure realtime option.
  Its one-time connection setup is slower, but its connected-session
  first-audio p50 remained below one second in this spike.
- Retain `gpt-realtime-2` as a testable alternate; its observed first-audio
  p50 was about 1.57 seconds.
- Keep the exact `gpt-realtime-2.1` mapping configured as requested, but mark
  it unavailable at runtime until a future probe succeeds. Do not silently
  redirect that deployment name to another model.

Connection setup is masked by the mandatory 3-5 second consulate pre-roll.
These provider-only measurements do not replace the harness end-to-end
user-speech-end to browser-audio latency metric.
