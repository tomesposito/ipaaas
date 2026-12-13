# Issue #14 — Dark-mode status palette versioned in the token files

Filed by the B-15 brand compliance audit: `docs/brand/tokens/brand.css`
(and `brand.json`) did not carry the dark-mode status palette the apps
actually ship, and the token file keys dark mode off `[data-theme=dark]`
while both apps key off `prefers-color-scheme`. Checklist item: design
tokens versioned with the application.

## Change

Token files only. No app behavior, value, or mechanism changed.

- `docs/brand/tokens/brand.css`: the `[data-theme="dark"]` block now
  carries `--errand-success: #4ADE80`, `--errand-warning: #FBBF24`, and
  `--errand-danger: #F87171` — exactly the values shipped inline in
  `tenant/app.py` and `tenant/fleet_ui.py`. A comment above the block
  records the mechanism note: the apps apply dark mode via
  `prefers-color-scheme`; this block is the versioned record of the
  same palette.
- `docs/brand/tokens/brand.json`: matching `dark-success`,
  `dark-warning`, and `dark-danger` keys in the existing flat
  `dark-*` structure, plus a `notes.dark-mode` entry carrying the
  same mechanism note.

## Verification

- Grep: all three values present in both token files and unchanged in
  both apps (`tenant/app.py`, `tenant/fleet_ui.py`); `brand.json`
  parses as valid JSON.
- Computed WCAG contrast of each dark status color on the dark card
  color `#222E48`: success 7.76:1, warning 8.10:1, danger 4.89:1 —
  all pass AA for body text. The danger figure matches the B-15
  audit's measured lowest remaining text pair (4.89:1), confirming
  the versioned values are the ones the audit measured in the
  rendered apps. The light status tokens fail AA on the dark card
  color, so these dark variants are load-bearing, not decorative
  (B-15).
- Full regression set from a clean clone of the final HEAD: tenant
  acceptance, reference suite (4/4 workloads x 2 vendor pairs),
  connector conformance (3/3), controller acceptance, and the gates
  drills (7/7) — all exit 0. Logs in the sweep's hidden_files
  (issue14-verify-*.log).
