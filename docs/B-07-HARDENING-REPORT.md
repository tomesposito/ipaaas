# B-07 hardening — issue #26 evidence report

Cold-review follow-ups to the B-07 Gate 1 package, ruled into the
build queue by Tom on Dec 26, 2026 (harden before recruiting the
outside installer, #25). Five items, each with a test or harness
case that fails on the previous implementation and passes on this
one (item 2: fixture inspection plus drill evidence, per the brief).

Build history: the queued Codex run was cut off by a provider
content flag after drafting item 1's harness cases; the Muse
fallback then failed on a provider transport error. The build was
completed by Muse directly, with an independent cold review of
the full diff before publish (no blockers; one assertion-strength
nit found and fixed).

## Item 1 — Pin-aware restore activation (medium)

`tenant/upgrade_channel.py`: the launcher now accepts the
`activate` service. Restore activation authenticates the current
platform against its recorded tree digest before resuming work,
and selects the retained runtime that verifies the tenant's pins.
This matters because the launcher executes the *current* root's
service entry even when a retained runtime is selected, so that
entry is now digest-covered.

Evidence (upgrade_channel harness, all checks passed):
- "activation selects the retained runtime"
- "activation refuses a changed current service even with a valid fallback"
- "activation refuses a changed retained runtime"

## Item 2 — Storage-fixture key channel (medium)

`tenant/storage_drill.py`, `tenant/storage_guest.py`: the fixture
handoff no longer bundles the owner custody directory with the
ciphertext. The controller channel (guest console) carries only
`controller-copy` + `state.json`; the drill asserts no `owner`
member is present and the key bytes appear in no decompressed
member. Owner custody travels on a physically separate channel —
the guest's second serial port, wired to its own host file — and
reaches the recovery guest as its own input archive. Provision
refuses to run without the owner channel; recovery refuses to
proceed without the owner material.

Evidence: `storage_guest.py` end-to-end guest run after the change:
`RESTORE_RESULT {"loss": 1, "window": 3.23, "restore": 9.37}` —
wrong-key rejection, owner unlock, recovered registry, vault and
source, and fence activation all still verified.

## Item 3 — Install-acceptance: crash between effect and receipt (medium)

`tenant/install_acceptance.py`: new `crash-effect` phase, executed
by `run_guide` on every install-acceptance run. It builds a second
suspended invoice, approves it, and runs the effect in a child
process that hard-exits inside the receipt-recording step, after
the destination commits. The watchdog is then restarted through
the launcher.

Evidence (asserted in the phase): exactly one destination effect,
the run left `claimed` by the crash and surfaced as
`effect unknown` after restart, the job paused with that incident,
no recorded receipt, and no replayed effect.
`CRASH_EFFECT_RESULT` is printed on success and required by
`run_guide`.

## Item 4 — Install-acceptance: restore guide commands verbatim (medium)

`tenant/storage_drill.py`: recovery no longer paraphrases the
operator guide's restore procedure through library calls. It
extracts the four restore commands verbatim from
`docs/OPERATOR-GUIDE.md` ("Back up and restore") — the two
`cp -a` copies, `volume.py unlock`, and `app.py activate`, with the
guide's own variable names — and executes them in order in a
shell, with the fence-eligibility assertions between unlock and
activate. The guide file ships inside the drill guest so the
extraction is from the documented text itself; a count/prefix
assertion fails the drill if the guide's commands change shape.
No guide command changed, so no help article or release note was
required for this item.

Evidence: the same `storage_guest.py` guest run as item 2 — the
restore it reports was performed by the guide's commands.

## Item 5 — Atomic install entry publishing (low)

`packaging/install.py`: `install()` extracts and marks the
complete tree in a sibling staging directory and renames it into
place in one operation, instead of renaming entries one by one.
A crash before the rename leaves nothing at the install root and
a retry completes; a crash after it leaves a complete,
marker-bearing tree the retry verifies.

Evidence: new `install.py selftest` harness — crashed publish
refused, no partial tree after the crash, retry publishes the
complete tree, reinstall verifies and returns the same root,
digest mismatch refused. The crash case was also run against the
previous implementation: it left a partial tree
(`docs/`, `docs/g.md` visible, no marker) and every retry refused
with "install root must be empty".

## Regression

Full set, run on the final tree (synthetic data and destinations
only):

- tenant acceptance — passed
- reference suite — 4/4 workloads passed on 2 pairs each
- connector conformance — 3/3 local connector contracts passed;
  GitHub, Slack, Sheets, Stripe, HubSpot and Airtable library
  connectors passed
- drills — 7/7 gates passed
- upgrade channel harness — all checks passed
- install selftest — all checks passed
- controller acceptance — passed (B05_RESULT, two tenants claimed
  and running)
- storage guest — passed on the final tree
  (`RESTORE_RESULT {"loss": 1, "window": 3.28, "restore": 9.92}`)
- install acceptance — all guide steps passed (245.6 s), including
  `CRASH_EFFECT_RESULT one verified effect, run 'effect unknown',
  job paused, no receipt and no replay after a crash between
  effect and receipt`
