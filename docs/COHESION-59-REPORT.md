# Issue #59 report — connector catalog, contract and manifest templates drifted from the implemented behavior

Cohesion review finding F12 (2026-12-26), verified and fixed 2027-01-01. Docs only; no code changed.

## The three filed drifts, checked against the implementation

- **Google Sheets (already fixed before this issue was worked).** The catalog
  (`docs/CONNECTORS.md`, C-03) and the manifest template
  (`tenant/workloads/sheets-append-manifest.json`) no longer promise a
  declared `total_rows` pinned on the first chunk. Both now describe what
  the implementation does (`tenant/sandbox_connectors.py`, sparse-grid read
  shipped in #41): full-width range reads bounded by the sheet's grid
  dimensions, blank rows skipped, no record total in a values response.
  The contract's Sheets section already said the same. A search of the catalog, contract
  and manifest templates for `total_rows` finds no remaining promise.
- **Airtable (already fixed before this issue was worked).** The manifest
  template (`tenant/workloads/airtable-records-manifest.json`) no longer
  describes stale offsets as `INVALID_OFFSET`. It names the error the
  double and broker actually use: HTTP 422
  `LIST_RECORDS_ITERATOR_NOT_AVAILABLE`
  (`tenant/recording_doubles.py`, `tenant/broker.py`), matching the
  contract. A search of the catalog, contract
  and manifest templates for `INVALID_OFFSET` finds nothing.
- **Contract scope (fixed here).** `docs/CONNECTOR-CONTRACT.md` presented
  itself as a B-06 document — title, introduction, the operations table's
  wire-contract column, the maintenance paragraph ("these three local
  fixtures"), and the authority section's credential list ("None of the
  three…") — while its own table and per-connector sections cover the
  full library C-01 through C-06.

## What changed

- `docs/CONNECTOR-CONTRACT.md`:
  - Title and a new scope paragraph state that the contract covers the
    three B-06 fixtures plus library connectors C-01 through C-06, and
    that a library section is the current one where both cover a system.
  - The operations table column is now "Double's wire contract", with no
    B-06 revision qualifier.
  - The maintenance paragraph assigns the B-06 fixtures to Codex and the
    library connectors to the Errand sweep, matching the table's
    maintainer column.
  - The authority section's credential paragraph now lists every
    connector's credential shape (adding the GitHub personal access
    token, Sheets and HubSpot OAuth with a broker-held refresh token,
    Stripe's test-mode restricted key, and Airtable's per-base token)
    and states that no connector, fixture or library, needs a vendor
    login or external exchange.
  - The failure-handling table's incomplete-source row now points to the
    library connectors' own completeness rules instead of describing
    only the B-06 fixtures.
- `docs/help/release-notes.html`: plain-language Fixed entry dated
  January 1, 2027.

## Verification

Full regression run from a clean clone of the fixed tree; results
recorded in the sweep state and the closing issue comment. Acceptance,
reference suite (4/4 workloads on 2 pairs), connector conformance,
controller acceptance, and drills (7/7) all exit 0. The serverless
backend tests fail in this environment (12 of 22, all at the authoring
step) — and fail identically on the pre-change base tree, verified by
re-running a failing test against the base commit in a separate clone,
so the failure is environmental and predates this docs-only change; no
code was touched here.
