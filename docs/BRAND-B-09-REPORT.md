# B-09 — Brand foundation in the tenant app

Phase 3, GitHub issue #2. Design of record: `docs/brand/brand-guide.md`
(Product design) and `docs/brand/tokens/brand.css`.

## What changed

One file, `tenant/app.py` (the tenant UI is a single inline stylesheet):

- The pre-brand palette (cream `#f6f6f1`, greens `#182d26` / `#295649` /
  `#12614a` / `#205744` / `#cbd6cd`, alert cream `#fff1c3`) is gone. Every
  hex value left in the tenant UI is a brand token: cobalt `#344BD4`,
  midnight `#18223B`, canvas `#EEF0F5`, steel `#A6B3D5`, white `#FFFFFF`,
  muted `#526078`, border `#D5DBE8`, success `#087A55`, warning `#925500`,
  danger `#B42336` — declared as the same CSS variables as
  `docs/brand/tokens/brand.css` and used throughout.
- Type stacks from the tokens, with system fallbacks and no webfont fetch
  (the app renders correctly offline): Manrope display for headings,
  Inter body, IBM Plex Mono for hashes, counts, and code (`pre`).
- The primary logo lockup (`docs/brand/logos/errand-primary.svg`, embedded
  verbatim) heads every screen, including Claim and Sign in. The app tile
  (`docs/brand/icons/app-cobalt.svg`) is the favicon on every screen, via a
  data URI so it also works from the installed bundle; the CSP gained only
  `img-src data:` for it.
- Buttons are 40px minimum height in cobalt with white labels; inputs are
  40px minimum. Focus is a 2px ring in the focus token with a 2px offset
  (`:focus-visible`) on links, buttons, inputs, and summaries.
- Status is never color alone: the status strip, incident banner, job and
  card states all keep their text labels, as before.

Out of scope and untouched, per the queue: sidebar/health indicator
(B-10), card rebuild (B-11), Jobs/Keys tables (B-12), dark mode (B-13),
fleet console (B-14). No auth, schema, or data path changed.

## Screenshots

Before and after for every tenant screen, captured from the real app
(synthetic tenant, headless Chromium) in `docs/brand-b09-screenshots/`:
`before/` and `after/` each hold `signin.png`, `claim.png`, `chat.png`,
`jobs.png`, `keys.png`.

## Acceptance evidence

Recorded in the sweep state (`sweep-state.json`, B-09) after an
independent clean-clone run of the full regression set:
`tenant/acceptance.py`, `tenant/reference_suite.py`,
`tenant/connector_conformance.py`, `tenant/controller_acceptance.py`,
`tenant/drills.py`.
