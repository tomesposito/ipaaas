# B-15 — Brand compliance audit report

Dec 12, 2026. Audit of every branded surface against the release
checklist in `docs/brand/brand-guide.md` (brand standards v1.0), as
expanded by BUILD-QUEUE B-15. GitHub issue #8. Method: contrast ratios
computed from the CSS actually shipped (WCAG relative luminance, AA =
4.5:1 body text, 3:1 large text and UI), rendered screenshots from the
real apps on synthetic data (headless Chromium, light + dark, desktop +
390px), DOM focus-order inspection, and a line-by-line claims read of
the site and README against the shipped evidence reports.

Screenshots: `docs/brand-b15-screenshots/` — tenant Claim / Sign in /
Chat / Jobs / Keys, fleet list + new tenant, and the site, each in
light and dark at desktop and 390px (30 files), plus
`before-fix/` shots of the one in-place fix.

## Fixed in place (single-value fix, per the audit rules)

- **Tenant app, dark mode, primary button label — was FAIL, now PASS.**
  `button{color:var(--errand-white)}` in `tenant/app.py`: in dark mode
  `--errand-white` flips to the card color #222E48, so every primary
  button label rendered #222E48 on cobalt #344BD4 = **2.00:1** (guide:
  "Keep cobalt buttons with white labels"). Fixed to the literal
  #FFFFFF the fleet console already used: **6.77:1**. One value, one
  line (commit 75623e0). Verified in the browser after the fix:
  computed `rgb(255, 255, 255)` on `rgb(52, 75, 212)`. Before/after
  shots in `docs/brand-b15-screenshots/before-fix/` and the reshot
  `tenant-dark-*-signin/chat.png`.

## Contrast — PASS on every text pair actually rendered

Light (tenant app, fleet console, site share these tokens):

| Pair | Ratio | Verdict |
| --- | --- | --- |
| White on cobalt #344BD4 (buttons, primary CTA) | 6.77 | PASS AA |
| Midnight on canvas (body) | 13.84 | PASS AA |
| Midnight on white (cards) | 15.78 | PASS AA |
| Muted #526078 on white / on canvas | 6.36 / 5.58 | PASS AA |
| Cobalt links on white / on canvas | 6.77 / 5.94 | PASS AA |
| Cobalt active nav on the 14% cobalt tint | 5.51 | PASS AA |
| Success #087A55 on white | 5.35 | PASS AA |
| Warning #925500 on white / on canvas | 5.96 / 5.23 | PASS AA |
| Danger #B42336 on white / on canvas | 6.49 / 5.69 | PASS AA |

Dark:

| Pair | Ratio | Verdict |
| --- | --- | --- |
| #F4F6FC on midnight (body) / on card #222E48 | 14.60 / 12.52 | PASS AA |
| Muted #B8C3DA on midnight / on card | 8.91 / 7.64 | PASS AA |
| Pale cobalt #A9B6FF links/focus on midnight / on card | 8.13 / 6.97 | PASS AA |
| Success #4ADE80 on card / on midnight | 7.76 / 9.06 | PASS AA |
| Warning #FBBF24 on card / on midnight | 8.10 / 9.45 | PASS AA |
| Danger #F87171 on card / on midnight | 4.89 / 5.70 | PASS AA |
| White on cobalt (buttons, both modes, after fix) | 6.77 | PASS AA |

Notes: steel #A6B3D5 (2.09:1 on white) is used only as a decorative
card accent border, never as text — PASS as decorative. Border
#D5DBE8 (1.39:1) is a divider; every region it outlines is identified
by text, so no information rides on the border alone — PASS with this
note. Focus rings: cobalt on canvas 5.94:1 and pale cobalt on midnight
8.13:1, both above the 3:1 UI threshold — PASS.

Status colors are never the only signal: tenant badges pair an icon
glyph and a text label with the color (B-11), fleet badges carry the
lifecycle text itself (B-14), and the health indicator pairs its dot
with a text summary — PASS on all surfaces.

## Per-surface checklist

### 1. Tenant app, light (Claim, Sign in, Chat, Jobs, Keys)
- Contrast: PASS (table above).
- Small-size legibility: PASS — body 17px, smallest text is the mono
  class at .87rem ≈ 14.8px (guide mono is 13px), health panel .92rem.
- Keyboard focus: PASS — DOM order is the tab order on every screen
  (Claim: vm, claim, credential, Claim button, verified in the
  browser); `:focus-visible` gives a 2px ring with 2px offset.
- Reduced motion: PASS — no transition, animation, or keyframes exist
  in the stylesheet; there is no motion to reduce (stated as such).
- Logo: PASS — lockup renders 203px wide (44px tall × 406/88), above
  the 120px minimum; clear space around it exceeds one scaled chevron
  stroke (body margin 3rem top, 1.5rem sides vs ≈10px stroke);
  favicon is the simplified app tile as a data URI.
- Responsive: PASS — sidebar collapses to a row at ≤640px; all three
  destinations reachable at 390px (screenshots).
- Claims: n/a (no marketing claims in the app UI).

### 2. Tenant app, dark
- Contrast: PASS after the in-place button fix above; all other pairs
  in the dark table.
- Legibility, focus, logo, responsive: PASS — same layout as light;
  the wordmark's midnight fills are remapped to the dark text color by
  the dark block, so the lockup stays legible on midnight (screenshots).
- Reduced motion: PASS (no motion exists).

### 3. Fleet console, light + dark
- Contrast: PASS — same token pairs as the tenant app; its button
  label was already literal #FFFFFF (6.77:1 in both modes).
- Small-size legibility: PASS — body 17px, mono .87rem.
- Keyboard focus: PASS — 2px ring + 2px offset, DOM tab order.
- Reduced motion: PASS (no motion exists).
- Logo: PASS — same 203px lockup treatment as the tenant app.
- Responsive: PASS with note — there is no ≤640px media block; the
  fleet table sits in a horizontal-scroll wrapper and the layout holds
  at 390px (screenshots). No destination or control is lost.
- D-04 boundary: untouched by the audit; the console still shows
  lifecycle metadata only.

### 4. Site (docs/index.html)
- Contrast: PASS — body/link/footer pairs in the tables above
  (footer #F4F6FC on midnight 14.60, footer links #A9B6FF 8.13,
  muted step text on cards 6.36).
- Small-size legibility: PASS at desktop and 390px (h1 steps down to
  2rem); smallest running text .9rem ≈ 14.4px.
- Keyboard focus: PASS — anchors carry `:focus-visible` 2px + 2px
  offset in both modes (dark redefines the ring color to #A9B6FF).
- Reduced motion: PASS (no motion exists).
- Logo: **FAIL — footer lockup.** Header lockup renders 138.4px wide
  (PASS), but the footer lockup is set at height:26px and renders
  **119.95px** wide, just under the guide's 120px minimum. Filed as
  issue #11. Clear space PASS (header padding 14px/24px, footer
  28px, both above the scaled stroke width ≈7px at these sizes).
  Favicon is the brand package's favicon.ico — PASS.
- Claims: PASS — the page states the evidence accurately: four
  workloads × two fixture pairs, five connector cases on local
  doubles, "Vendor interoperability is still unverified," "no hosted
  version or paid layer in v1," and the install rehearsal story
  matches docs/INSTALL-B-07-REPORT.md.

### 5. README
- Logo: PASS — primary lockup at width 260px, above the minimum.
- Claims: **FAIL — two lines.**
  1. "Keys to connect, rotate, and revoke credentials" — rotation and
     revocation controls do not exist yet; they are the open build in
     issue #10 (broker is in the pinned execution closure, found in
     B-12). Filed as issue #12.
  2. Status line: "the build queue is complete" — Phases 1–2 and
     Gate 1 are complete, but Phase 3 items B-15/B-16 (issues #8/#9)
     were still open at audit date. Filed as issue #13.
  Everything else checks against the evidence tables in the README
  itself (7/7 drills, 4/4 workloads ×2 pairs, 5 connector cases,
  clean install) and the claims discipline (Apache-2.0, no hosted or
  paid layer, vendor interoperability untested) — PASS.

## Cross-surface items

- Logo masters unchanged: PASS — the app and console embed the
  primary lockup verbatim from `docs/brand/logos/errand-primary.svg`
  (checked in B-09/B-14 and re-verified here by the identical rendered
  geometry); no stretch, rotation, gradient, or shadow anywhere.
- Tokens versioned with the application: **FAIL** — the shipped dark
  status palette (#4ADE80 / #FBBF24 / #F87171) exists only inline in
  the two apps; `docs/brand/tokens/brand.css` carries no dark status
  colors, and keys dark mode off `[data-theme="dark"]` while both
  apps use `prefers-color-scheme`. The dark variants are load-bearing
  (the light status colors score 2.08–2.53:1 on the dark card).
  Filed as issue #14.
- Trademark clearance: the guide itself records it has not been
  performed — that is Tom's call, not an audit miss, and it is not
  filed.

## Issues filed by this audit

- #11 — site footer logo below the 120px minimum (119.95px measured).
- #12 — README claims Keys rotate/revoke controls that do not exist.
- #13 — README status line says the build queue is complete while
  Phase 3 items are open.
- #14 — versioned token file does not carry the shipped dark status
  palette.

No known AA failure remains unfiled: the one AA failure found in a
rendered surface (dark button labels, 2.00:1) was a single-value fix
and is fixed in this slice with before/after evidence above.

## Regression evidence

Full Phase 3 regression set re-run by the sweep from a clean clone of
the published tree (acceptance, reference suite, connector
conformance, controller acceptance, drills) — results recorded in the
issue #8 closing comment and the sweep state.
