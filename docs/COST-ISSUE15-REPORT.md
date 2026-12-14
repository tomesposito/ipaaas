# Issue #15 — Approve & pin card summary states the estimated cost

Dec 14, 2026. Filed by the weekly persona & journey walk (tenant owner,
J-FirstJob step 5): on the test / pin / patch cards the estimated cost
appeared only inside the Details disclosure, so at the exact step where
approval binds the manifest digest the owner could not see the cost in
the summary view. The plan card showed the cost in its main view; the
approval cards did not.

## Change (tenant/app.py only)

- `manifest_summary()` now renders `Estimated cost $<value>` from the
  manifest's own `estimated_cost` field, between the permissions sentence
  and the completeness sentence. The test / pin / patch card summaries
  show it next to the manifest digest; the Jobs detail view, which shares
  the helper, shows it too (consistent with B-16's scope).
- The Details cost line now reads the same manifest field instead of a
  hard-coded `$0`. One source of truth; for the fixture value
  `estimated_cost=0` the rendered Details bytes are unchanged, verified
  by the drills below (byte-identical manifest and checkpoint JSON).
- No auth, schema, or data paths touched; the approval mechanism is
  unchanged and still binds exactly the displayed digest.

## Evidence

- Dedicated drill `issue15_cost_drill.py` (sweep hidden files): PASS —
  the test-card summary contains `<p>Estimated cost $0</p>`, equal to the
  manifest's `estimated_cost` in the underlying JSON; the same line is in
  Details and on the Jobs page; Details and Review code JSON are
  byte-identical to the pre-#15 cards.
- B-16 summary drill: PASS — summaries still match the fixture JSON,
  Details byte-identical, denied vs effect-unknown still distinct.
- Full regression set from a clean clone (acceptance, reference suite
  4/4 x 2 vendor pairs, connector conformance 3/3, controller
  acceptance, drills 7/7): recorded in the sweep state for this issue.
- Screenshots in `docs/issue15-screenshots/`: `before-chat.png` (summary
  has no cost line) and `after-chat.png` (summary shows "Estimated cost
  $0" above the manifest digest, Details still closed), plus Jobs views.
  Synthetic tenant only; no live credentials, no spend.
