# C-03 — Google Sheets connector · report

Phase 4 connector library, D-10 A (doubles-first). GitHub issue #18.

**Verification label: verified against a local double built from the vendor's published API — live interoperability untested.** No vendor account was created, no live credential used, no vendor network call made, no spend.

## What shipped

A named Google Sheets connector (`sheets.test`) in the library pattern of C-01/C-02:

- **Read**: `values.get` range reads of the Contacts sheet, in row chunks of the suite page size. Each chunk carries the declared total (see below); the adapter pins the first chunk's total, refuses a restated total as drift, and reconciles the accumulated rows with the total exactly before anything commits.
- **Write**: `values.append` row appends (`append sheets.test/values`), a standing-grant write, not money-adjacent. A read grant cannot append and an append grant cannot read; the broker enforces the exact grant, role, origin, and resource before any wire call, and validates the append fields (`key`, `sheet`, `id`, `email`, `name`, `updated_at`) as classified data.
- **Auth**: OAuth with refresh. The broker holds the refresh token — the double stores only its hash — and the adapter sees only the short-lived access token in the vault (scopes `spreadsheets.readonly` and `spreadsheets`). `rotate_sheets` models the refresh exchange: a new access token is issued and the old one is invalid at the double; an expired access token is refused until that exchange. `revoke_sheets` deletes the access token, the verifier, and the modeled grant.
- **Manifest template**: `tenant/workloads/sheets-append-manifest.json`, same shape as the C-01/C-02 templates.
- **Contract**: `docs/CONNECTOR-CONTRACT.md` gains the named Sheets rows and the reconciliation / dedupe / quota rules below.

## Vendor quirks absorbed

Built from Google's published Sheets API documentation:

- **Declared-total reconciliation**: `values.get` returns only the rows in the requested range, so completeness needs a declared total. The double models the spreadsheet metadata's grid row count as `total_rows` on every chunk response; the adapter reads in chunks, pins the first total, and refuses a traversal whose rows do not reconcile with it exactly, a chunk that restates it, or a short/empty chunk before the total is reached. A row that is not four string cells (id, email, name, updated_at), or a duplicate id, is rejected as drift. (An empty cell is data, not drift — the fixture's fourth contact carries an empty email, which the job layer rejects, not the connector.)
- **Append semantics, no idempotency**: `values.append` accepts no idempotency key, so appends dedupe on the business receipt per the contract. The receipt's SHA-256 travels as an `errand-effect` marker in the appended row's last cell; before appending, the adapter searches every target sheet's values for that marker — the business key is global, not per-sheet. An identical replay returns the existing receipt without a second append POST (proven on the wire in conformance), so a retried append lands each row once; a changed payload under the same key, or the key found in another sheet, is refused as a conflict. A batch carrying one key with two payloads is refused whole before any row commits, in preview and dispatch alike; identical duplicate rows collapse to one append. The double's marker ledger is the backstop. At the traversal cap a new write fails closed.
- **Quota errors classified as throttling**: Sheets quotas answer HTTP 429 with a `Retry-After` header, classified as **throttling** per the contract's error taxonomy — distinct from a generic refusal. The adapter retries a bounded number of times (3 attempts, honoring Retry-After, capped at 2s against the local double) and then surfaces the throttling error. The double throttles one target sheet for its first two non-preview attempts (the append succeeds on the third) and another on every attempt (the adapter stops and surfaces throttling; no durable effect). Previews neither land effects nor consume the modeled quota.
- **OAuth scope and expiry behavior**: a read-only access token (`spreadsheets.readonly` only) reads but cannot append (the double answers PERMISSION_DENIED, refused as an authorization failure); an expired access token is refused (UNAUTHENTICATED) until the broker's refresh exchange issues a new one.

## Published API documents the double was built from

- Google Sheets API v4 — `spreadsheets.values.get` method reference (range reads, `values` / `majorDimension` response shape).
- Google Sheets API v4 — `spreadsheets.values.append` method reference (`valueInputOption`, the `updates` response with updated range/rows/columns/cells).
- Google Sheets API v4 — spreadsheet resource reference (grid properties / declared row counts used to model the declared total).
- Google Sheets API — quotas and rate limits documentation (per-minute quotas, HTTP 429 / RESOURCE_EXHAUSTED with retry guidance).
- Google Identity — OAuth 2.0 for Sheets (access/refresh token model, `spreadsheets.readonly` and `spreadsheets` scopes).

## Conformance evidence

`tenant/connector_conformance.py`, dedicated Sheets case:

- 5 rows over 3 chunks reconciled against the declared total; wire paths verified.
- Preview (build lane) append produced zero durable effects at the double.
- Repeated dispatch append: one durable effect, exactly one append POST on the wire; changed payload under the same key refused as a conflict; the key reused in another sheet refused by the adapter before any POST; a conflicting batch refused whole in preview and dispatch; identical duplicate batch rows collapse to one append.
- Quota sheet throttled twice then succeeded (3 wire POSTs, one durable effect); the always-throttled sheet surfaced `Throttled` after 3 attempts with no durable effect; a preview consumed no quota.
- Read-only scope could not append; an expired access token could not read until refresh rotation; rotation invalidated the old token at the double; revocation refused reads and appends and a later rotation; re-enrollment restored reads with the old tokens still invalid.
- Drifted row shape and a restated declared total were both rejected.
- No access token appears in the double's recorded data.

Full regression (acceptance, reference suite, connector conformance, controller acceptance, drills 7/7) is re-run from a clean clone by the sweep before publication; the results are recorded in the sweep state and the issue #18 closing comment.
