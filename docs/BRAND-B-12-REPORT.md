# B-12 — Jobs and Keys as tables

Phase 3, GitHub issue #5. Design of record: `docs/brand/brand-guide.md`
(Product design / Jobs & Keys) and `docs/brand/tokens/brand.css`.

## What changed

One file, `tenant/app.py` — presentation only. No registry schema, job/run
data, key storage, rotation/revocation semantics, or auth/data path changed.

- **Jobs** is now a dense table, one row per pinned job: job (id + manifest
  name), status (state as text, with the incident named when one is set —
  never color alone), version/digest (the pin's first 12 characters in IBM
  Plex Mono, the B-09 named stack), schedule, last run (time + status), and
  receipts (the count recorded in `run_receipts` for the job; the seeded
  screenshot tenant's sync workload records none, so its row honestly reads
  "0 recorded"). Runs stay inside the job (S-02): each job keeps its details
  disclosure with the schedule/next-run line, the Run job form, the exact
  manifest, and its runs as a table — occurrence, status, reconciled counts,
  duration, cost, and the run's receipts in mono ("—" when none recorded).
- **Keys** is now a table: connection, destination (host, mono), scope,
  status, and controls. Scope is the broker's own operation string for the
  connection (`read crm.test/leads`, `upsert warehouse.test/leads` — the
  operations map in `broker.request`), so the column cannot drift from what
  the key can actually do. Status is a labeled badge (✓ Connected /
  ◷ Not connected). The controls column carries the existing connect form
  (host confirmation + "Create synthetic test key") for unconnected rows.
  Secrets are never rendered, as today: the vault is not read for display —
  status comes from `broker.connected()` (names only) — and the verification
  drill asserted no vault token appears in the Jobs or Keys HTML.
- Table styling uses only the B-09 brand tokens (no new hex values in the
  diff), display font for headers, brand border between rows, and a
  horizontal-scroll wrapper so the tables stay usable at mobile widths.
  Buttons keep the 40px minimum and the 2px focus ring with 2px offset;
  the B-10 sidebar/health panel is unchanged. A successful connect now
  redirects back to /keys instead of Chat.

## One queue line not met here — filed as a follow-up, not faked

The guide and queue ask Keys to show "rotation/revocation controls per
connection." No such controls exist in the tenant UI today, and this slice
does not add them, for a concrete reason found during the build: the only
rotation/revocation operations in the codebase are the broker's Slack
sandbox pair (`rotate_slack` / `revoke_slack`, exercised end to end in
connector conformance). Exposing rotate/revoke for the fixture connections
requires new broker methods — and `broker.py` is one of the files hashed
into the pinned execution closure (`runtime.environment()`), so any change
to it invalidates every existing tenant pin on in-place upgrade (verified
during this build: a tenant pinned before the change fails
`engine.validate()` with "Execution closure changed"). That is a data-path
change with an upgrade story (the B-07 signed channel and its retained
roots), not a presentation change, so per the sweep's discipline it is
filed as its own follow-up item for Tom instead of being decided inside
B-12. The connected rows' controls cell shows "—" until that item lands.
Rotation and revocation as they exist today (the Slack sandbox pair) still
work end to end — connector conformance covers them and stays green.

## Screenshots

Captured from the real app (synthetic tenant seeded through the real
engine flow — ask, plan approval, key connection, first-use approval,
test + pin approval, then a watchdog-dispatched scheduled run) in
`docs/brand-b12-screenshots/`: `before/` and `after/` each hold `jobs.png`,
`keys.png`, `jobs-mobile.png`, and `keys-mobile.png` (390px).

One fix came out of verification: runs are inserted as `claimed` with NULL
counts/duration and filled in on completion, and the first runs-table
rendering threw on those rows — which the drills' workload-envelope gate
catches because it serves /jobs during concurrent dispatch. In-flight runs
now render with "—" placeholders for counts and duration; the dedicated
drill below covers the case explicitly.

## Acceptance evidence

Recorded in the sweep state (`sweep-state.json`, B-12) after an
independent clean-clone run of the full regression set:
`tenant/acceptance.py`, `tenant/reference_suite.py`,
`tenant/connector_conformance.py`, `tenant/controller_acceptance.py`,
`tenant/drills.py`. In addition, a dedicated drill
(`b12_keys_drill.py`, sweep hidden files) served the seeded tenant and
asserted the Jobs table against the registry row by row (state, pin,
schedule, last run, counts) and the Keys table against the vault's
connection names, with no secret value present in either page.
