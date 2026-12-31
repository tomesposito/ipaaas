# Issue #52 — approval cards state the material effect

December 30, 2026. Cohesion review finding F05 (2026-12-26): the
point-of-effect approval card showed only the internal operation id,
the row count, and counts in its summary; the actual payload — for the
money-adjacent fixture, the exact invoice, payee, and USD 27.50 — sat
behind the Details disclosure. The SDD requires the owner to see the
material parameters before approving. Enforcement was already strong
(the broker checks the exact rows, operation, expiry, and pin); only
the presentation was missing.

## Change

`tenant/app.py` only. `effect_summary()` now renders one plain-language
sentence per row, built by template from the row's own structured
fields — the B-16 rule: no model-written prose and no new stored
fields, so the summary cannot drift from the artifact it describes.

- An invoice-shaped row (invoice, payee, currency, amount in minor
  units) renders as: "Create a draft invoice item for $27.50 for
  Supplier-9 against invoice INV-7." Non-USD amounts render as
  "EUR 27.50" style, from the row's own currency field.
- A contact row renders as: "Save the contact for <email>."
- Rows with neither shape keep the existing count sentence; nothing is
  invented for them.

The Details disclosure and Review code are unchanged and byte-identical,
the manifest digest stays visible, and approval still binds exactly the
approved rows — the approval mechanism does not change.

Other card types checked: plan, first use, test, patch, and pin cards
carry no per-row material payload of this kind — their summaries already
state the job, its permissions, its schedule, and its estimated cost
(B-16, issue #15). The effect card was the only one hiding a material
payload behind Details.

## Evidence

- Dedicated drill (`issue52_effect_drill.py`, sweep hidden files) PASS
  from a clean clone: the summary states $27.50 / Supplier-9 / INV-7 and
  those values equal the underlying JSON; the contact row is named by
  email; the Details `<pre>` is byte-identical to the effect data; a
  denied effect and an effect-unknown incident still render distinctly
  in summary form.
- Screenshots in `docs/issue52-screenshots/`: `before-effect-card.png`
  (operation id and counts only) and `after-effect-card.png` (the same
  card with the plain-language sentence added), captured from the real
  app on a synthetic tenant and visually checked.
- Full regression from a clean clone, all exit 0: acceptance,
  reference suite (4/4 workloads x 2 vendor pairs), connector
  conformance, controller acceptance, drills 7/7.

## Help center

- Release notes, December 30, 2026: an "Improved" entry in plain
  language.
- The "Approve a run" guide now says that a card approving one write
  states what that write will do (amount, who it is for, the invoice)
  in its summary; its date is updated. Its screenshots teach the
  test/pin cards, which did not change, so they were not retaken.

Synthetic data and local doubles only. No live credentials, no spend.
