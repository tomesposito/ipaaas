# B-13 — Dark mode for the tenant app

Phase 3 brand compliance (BUILD-QUEUE.md B-13, GitHub issue #6). The tenant
app now follows the system preference: under
`@media (prefers-color-scheme: dark)` the B-09 CSS custom-property tokens
are re-mapped to the brand guide's dark scheme. No in-app toggle (per the
queue, v1). Light mode is byte-for-byte the same stylesheet as before —
the dark block sits at the end of `STYLE` in `tenant/app.py` and only
applies inside the media query. That placement matters: an earlier draft
put the block at the top and the base link rules later in the sheet won
the cascade, leaving links cobalt-on-dark; the screenshots caught it and
the block moved.

## Token mapping (dark)

From `docs/brand/tokens/brand.css` (`[data-theme="dark"]`) and the guide's
Dark mode section:

| Token | Light | Dark |
| --- | --- | --- |
| canvas (page base) | #EEF0F5 | #18223B |
| white (cards/surface) | #FFFFFF | #222E48 |
| midnight (text) | #18223B | #F4F6FC |
| muted | #526078 | #B8C3DA |
| border | #D5DBE8 | #43516E |
| focus | #344BD4 | #A9B6FF |

Links and the active sidebar destination use pale cobalt #A9B6FF in dark
mode (guide: "use pale cobalt for links"). Primary buttons keep cobalt
#344BD4 with white labels (white on cobalt = 6.77:1). The logo lockup's
midnight wordmark paths are re-filled with the text token in dark mode so
the lockup stays legible on the midnight base; the cobalt chevrons are
unchanged.

## Status colors in dark mode

The light status colors fail AA on the dark card surface #222E48
(success #087A55 = 2.53:1, warning #925500 = 2.27:1, danger #B42336 =
2.08:1), so the dark block re-maps only those three tokens to brighter
values in the same hues. Status colors remain paired with text labels
and icons everywhere (S-03), as before.

| Token | Dark value | Contrast on #222E48 |
| --- | --- | --- |
| success | #4ADE80 | 7.76:1 |
| warning | #FBBF24 | 8.10:1 |
| danger | #F87171 | 4.89:1 |

## Measured contrast (dark)

Computed from the token values (WCAG relative luminance):

| Pair | Ratio |
| --- | --- |
| Body text #F4F6FC on canvas #18223B | 14.60:1 |
| Body text #F4F6FC on card #222E48 | 12.52:1 |
| Muted #B8C3DA on card #222E48 | 7.64:1 |
| Muted #B8C3DA on canvas #18223B | 8.91:1 |
| Link/focus #A9B6FF on card #222E48 | 6.97:1 |
| White label on cobalt button #344BD4 | 6.77:1 |

All body-text pairs pass WCAG AA (≥ 4.5:1). Served-page check (headless
Chromium, `colorScheme: dark`): body background rgb(24, 34, 59) =
#18223B and body text rgb(244, 246, 252) = #F4F6FC on Chat, Jobs, and
Keys; with `colorScheme: light` the same pages render #EEF0F5 /
#18223B, unchanged from B-12.

## Screenshots

Captured from the real app (synthetic tenant seeded through the real
engine flow, same seed as B-11/B-12) in `docs/brand-b13-screenshots/`:

- `before/` — the pre-B-13 code under a dark system preference: every
  screen (Sign in, Claim, Chat, Jobs, Keys) still renders the light
  canvas (measured body background #EEF0F5).
- `after-dark/` — the same five screens under a dark preference on the
  new code.
- `after-light/` — the same five screens under a light preference,
  showing no light-mode regression.

All five dark screens were visually checked: logo lockup legible,
sidebar with pale-cobalt active destination, health indicator, cards,
tables, and labeled status badges all render on the dark tokens.

## Acceptance evidence

Recorded in the sweep state (`sweep-state.json`, B-13) after an
independent clean-clone run of the full regression set:
`tenant/acceptance.py`, `tenant/reference_suite.py` (4/4 workloads × 2
vendor pairs), `tenant/connector_conformance.py`,
`tenant/controller_acceptance.py`, `tenant/drills.py` (7/7 gates).
