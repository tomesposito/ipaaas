# Issue #11 — Site footer logo below the 120px minimum width

Dec 13, 2026. Follow-up filed by the B-15 brand compliance audit
(issue #8). Checklist item: logo minimum sizes — the brand guide sets
a minimum horizontal logo width of 120 CSS px.

## The miss

`docs/index.html` set the footer lockup (`brand/logos/errand-reverse.svg`,
viewBox 406x88) to `height:26px`, which rendered 119.95 CSS px wide in
headless Chromium — just under the 120px minimum. The header lockup
(height:30px, 138.4px) and the tenant app and fleet console lockups
(203px) already passed.

## The fix

One CSS value: footer logo height 26px → 27px in `docs/index.html`.
No other value, rule, or surface was touched.

## Evidence

Measured in headless Chromium against the real `docs/index.html`
(1280px viewport), before and after:

| Lockup | Before | After | Verdict |
| --- | --- | --- | --- |
| Footer (errand-reverse.svg) | 119.95px wide × 26px | 124.56px wide × 27px | PASS (≥120px) |
| Header (unchanged) | 138.41px wide | 138.41px wide | PASS |

Screenshots: `docs/brand-issue11-screenshots/` — `before/site-footer.png`
and `after/site-footer.png`, visually checked (lockup renders on the
midnight footer with clear space intact).

Full regression set re-run from a clean clone of the fixed tree:
acceptance, reference suite (4/4 workloads × 2 vendor pairs), connector
conformance (3/3), controller acceptance, and the gates drills (7/7) —
all exit 0. Synthetic data only; no live credentials, no spend.
