# B-14 — Fleet console branding — report

Built by Muse direct (medium UI slice, `tenant/fleet_ui.py` only — no auth,
schema, or data paths; no cold Codex review required per routing), registered
`ipaaas-B-14`, fresh boot window. Commits 3e06a97 + bfd2641 on top of the
B-13 tip 2935bea.

## What changed

- Every console page (fleet list, new tenant, progress/detail, and the
  streaming progress write) now renders in a branded shell: the primary logo
  lockup (verbatim from `docs/brand/logos/errand-primary.svg`, same constant
  as the tenant app) and the app-tile favicon as a data URI. No webfont fetch;
  the named type stacks (Manrope display, Inter body, IBM Plex Mono) fall back
  to system fonts offline.
- CSS custom-property tokens from `docs/brand/tokens/brand.css`: cobalt
  #344BD4, midnight #18223B, canvas #EEF0F5, steel, muted #526078, border
  #D5DBE8, success #087A55 / warning #925500 / danger #B42336. Buttons and
  inputs are 40px minimum with 8px radius; focus is a 2px ring with 2px
  offset.
- The fleet list is now a table — Tenant (link to progress), Status,
  Version, Heartbeat, Resources — the same lifecycle fields the old list
  stringified inline. No new data is read or shown; the D-04 boundary is
  untouched (lifecycle metadata only, no credentials, no tenant data).
- Lifecycle status mapping (color always paired with the status text itself
  as the label, never color alone): Running → success; Ready for claim →
  warning; Failed → danger; Stopped, Destroyed, and any other state →
  neutral (muted/border).
- Dark mode follows the system preference with the guide's dark scheme
  (midnight base #18223B, cards #222E48, borders #43516E, text #F4F6FC, pale
  cobalt #A9B6FF for links and focus; status colors brighten to the same
  dark variants the tenant app uses). Button labels stay white on cobalt in
  both modes, per the guide.
- All routes, form fields, actions, auth, and host/origin checks are
  unchanged.

## Fix found by verification

The first clean-clone controller-acceptance run failed at the streamed
create: the harness reads the progress stream line by line and expects
`<ol>` in the first line. The branded shell's multi-line `<style>` block put
`<ol>` on a later line. The console now emits its STYLE with newlines
collapsed to spaces in the page head, so the streamed first line carries the
shell, the tenant `<h1>`, and `<ol>` exactly as the stream protocol expects
(bfd2641). Rendering is unchanged (CSS whitespace-insensitive).

A second controller-acceptance run then failed once in the `finally:`
cleanup — `host.stop(run)` raised "Guest shutdown failed" (the QEMU guest
exited non-zero on shutdown) after the full exercise body had passed. The
identical run on the pre-B-14 base tree passed, and a re-run of the B-14
tree passed; the failure is recorded here as an environmental guest-shutdown
flake, not a console regression.

## Verification (sweep, clean clones, Go 1.23.4 on PATH, persisted drill kernel)

- `python3 tenant/acceptance.py` — exit 0
- `python3 tenant/reference_suite.py` — exit 0 (4/4 workloads × 2 vendor pairs)
- `python3 tenant/connector_conformance.py` — exit 0 (3/3)
- `python3 tenant/controller_acceptance.py` — exit 0 on the fixed tree
  (exercises the branded console end to end: two tenants provisioned and
  claimed under separate owners, "New tenant" present on the list page,
  streamed create/failure/retry, lifecycle store carries metadata only)
- `python3 tenant/drills.py` — exit 0 (7/7 gates)

## Screenshots

`docs/brand-b14-screenshots/` — before/ (bare unstyled HTML), after-light/,
after-dark/: fleet list, new-tenant form, and a tenant progress page in each
set, captured from the real console handler against a synthetic stub fleet
and visually checked. The after-dark progress shot shows the labeled warning
badge and white-on-cobalt action buttons; the light fleet shot shows all
four status mappings.
