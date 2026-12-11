# 0034 - Results motion, accessibility, and drill boundary

Date: 2026-07-21
Status: accepted
Milestone: M3 - Judgment and results

## Context

The results page is the M3 hero, but it must remain usable on a 375px phone, preserve a single
playback source, honor reduced motion, and stop before M4 drill execution. Processing progress also
has to reflect persisted judge state rather than a decorative timer.

## Decision

- The processing route polls the owner-scoped session status and reveals only completed persisted
  stages. If the server moves to a delayed or failed state, any optimistic-looking later checks are
  removed. The 75-second slow state permits returning home and an authenticated manual retry.
- Verdict choreography uses the centralized motion durations and confident-settle easing. The
  artifact enters first, the 270-degree score dial sweeps once, and the officer note reveals within
  1.2 seconds. `prefers-reduced-motion` collapses the sequence to fades of at most 120ms.
- Report sections reveal once on viewport entry. Dimension fills use a maximum six-item, 60ms
  stagger; mobile body copy remains 16px.
- One report-level playback provider owns one `HTMLAudioElement`. Starting a different reference
  fades the current audio for 100ms, and Space toggles a focused player. Clicking a key moment both
  reveals its exact transcript and starts that cited slice; keyboard focus reveals without autoplay.
- Approved-visa decoration remains visible in normal document flow at mobile, tablet, and desktop
  widths, so the required approved artifact motif never disappears or overlaps the score dial.
  Score and verdict typography follow the prescribed 40/44 desktop scale.
- M3 drill actions are ordinary report-local links labelled `Drill this`. They preserve the chosen
  category in the URL and explain that focused drill mode is not available yet; they do not create
  a drill run or route into M4 behavior.

## Consequences

- Processing copy remains truthful during retries and failures instead of implying work completed.
- Audio, focus, keyboard, reduced-motion, and modifier-click behavior stay compatible with normal
  web interactions.
- The results page exposes a stable M4 entry seam without implementing drill runtime, dashboard,
  progress, history, or quotas early.
