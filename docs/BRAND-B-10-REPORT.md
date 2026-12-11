# B-10 — Navigation: quiet sidebar + health indicator

Phase 3, GitHub issue #3. Design of record: `docs/brand/brand-guide.md`
(Product design / Navigation) and `docs/brand/tokens/brand.css`.

## What changed

One file, `tenant/app.py`:

- The top link row is gone. Owner screens (Chat, Jobs, Keys) now render in
  a two-column layout: a quiet sidebar (white card, brand border, 12px
  radius, sticky on desktop) holding the three destinations as vertical
  links, and the screen content beside it. The active destination carries
  a cobalt tint (`color-mix` from the cobalt token — no new hex values)
  with semibold cobalt text and `aria-current="page"`.
- The instance health indicator sits in the sidebar under the navigation,
  fed by the same data the status strip used: agent state, paused-incident
  count, approvals expiring within an hour, and dispatcher state. The
  strip's full line survives verbatim in the health panel (S-03 — the
  information moves, it is not dropped), headed by a summary that pairs a
  colored dot with a text label, never color alone: "Health: Healthy",
  "Health: Attention needed" (incidents or expiring approvals),
  "Health: Dispatcher offline" (dispatch inhibited or stale), or
  "Health: Agent offline" (offline mode).
- On narrow screens (max-width 640px) the sidebar collapses to a full-width
  card above the content with the three destinations in a horizontal row —
  every destination stays reachable in one click at mobile widths.
- Claim and Sign in keep the B-09 brand header alone; the destinations are
  owner-only and no sidebar is shown before sign-in.

Out of scope and untouched, per the queue: card rebuild (B-11), Jobs/Keys
tables (B-12), dark mode (B-13), fleet console (B-14). No auth, schema, or
data path changed.

## Screenshots

Before and after for every tenant screen, captured from the real app
(synthetic tenant, headless Chromium) in `docs/brand-b10-screenshots/`:
`before/` and `after/` each hold `signin.png`, `claim.png`, `chat.png`,
`jobs.png`, `keys.png`, plus mobile-width (390px) `chat-mobile.png`,
`jobs-mobile.png`, `keys-mobile.png`. `after/` also holds
`chat-dispatcher-offline.png`: the app served with `--offline`, showing
"Health: Agent offline" with the dispatch line reading "dispatch
inhibited or stale". (The regular desktop shots also show an honest
"Dispatcher offline": the screenshot tenant runs no watchdog, so its
heartbeat is stale.)

## Acceptance evidence

Recorded in the sweep state (`sweep-state.json`, B-10) after an
independent clean-clone run of the full regression set:
`tenant/acceptance.py` (which itself serves the app `--offline` and
asserts "Agent offline" appears — now rendered by the health indicator),
`tenant/reference_suite.py`, `tenant/connector_conformance.py`,
`tenant/controller_acceptance.py`, `tenant/drills.py`. The offline HTML
check additionally verified the sidebar markup: the active Chat link
carries `class="active" aria-current="page"` and the health panel reads
"Health: Agent offline".
