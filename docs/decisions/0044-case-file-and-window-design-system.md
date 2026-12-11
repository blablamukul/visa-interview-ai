# 0044 - Case File & Window design system

Date: 2026-07-22
Status: accepted
Milestone: M3.5 - Face design revamp

## Context

The earlier Consular Modernism direction relied on generic cards, soft pills, Inter, broad radii,
and artifact-specific result choreography. Phase B added truthful provenance and a stronger intake
information architecture, but the visual system did not express the preparation-to-interview shift
or make the case file itself feel like the product's organizing object.

The redesign must remain one accessible Next.js application, preserve every existing functional
contract, and avoid new runtime dependencies.

## Decision

- The product has two moods on one exact token system:
  - **Case File:** warm paper, editorial hierarchy, ruled lists, file tabs, provenance, and stamps.
  - **Window:** near-black, warm-white text, one glass-like officer presence, amber luminance, and
    no decorative chrome or shadows.
- Fraunces, General Sans, and JetBrains Mono are self-hosted with their licenses. Display, UI, and
  data roles are fixed; Inter and CDN font loading are removed.
- The §8.2 palette, 4 px grid, 1120/640 px width limits, 6/10 px radii, one paper shadow, and
  150/250 ms motion timings are code-authoritative CSS tokens. No component invents another hue,
  radius, shadow, or easing.
- FileTabs, Stamp, ProvenanceChip, RuledList, and WindowPreview are the shared identity components.
  Consumers import them directly so bundle boundaries stay explicit.
- Paper depth comes from hairlines and layering. Window depth comes from luminance and a radial
  vignette; there are no drop shadows or backdrop-blur surfaces.
- The pre-interview dark preview expands into the live Window. Processing retains the Window while
  real transcription, assessment, and report stages advance. Results open in the Window, land the
  semantic verdict stamp, count the score, and only reveal the paper dossier after the user chooses
  "View your file."
- All choreography has a `prefers-reduced-motion` path that renders the final state immediately.
  Keyboard focus, 44 px touch targets, tab semantics, 375 px layouts, and WCAG AA contrast remain
  release gates.

## Consequences

- Existing feature-specific card, pill, blur, score-dial, and centered-layout styles are retired as
  screens migrate; the underlying data, replay, and report contracts remain intact.
- Pending amber is used as stamp border/state, while small text stays primary ink because amber on
  paper is below normal-text AA contrast.
- Screen reviews can use a deterministic hard-ban checklist and paired 1280/375 screenshots instead
  of subjective "looks polished" judgments.
- Owner gallery and feel review remain asynchronous evidence items and never block implementation
  or deployment.
