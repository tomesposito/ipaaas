# C-06 — Airtable connector · report

Phase 4 connector library, D-10 A (doubles-first). GitHub issue #21.

**Verification label: verified against a local double built from the vendor's published API — live interoperability untested.** No vendor account was created, no live credential used, no vendor network call made, no spend. Synthetic data only.

## What shipped

The Airtable connector in the library pattern of C-01 to C-05, at `airtable.test`, for one base (`appErrandFixture`) and one table (`Contacts`):

- **Read**: `read airtable.test/records` — a list traversal with offset pagination, every record validated as an exact shape before anything commits. Records are deduped by the declared key field (Email) on read, the latest `Updated` winning; a record with no email has no dedupe key and is kept as served, for the job layer to reject.
- **Upsert**: `upsert airtable.test/records` — PATCH with `performUpsert: {fieldsToMergeOn: ["Email"]}`, at most 10 records per request, gated on a reconciled list traversal before any write. A standing-grant write, not money-adjacent.
- **Auth**: a personal access token scoped per base, held in the vault by the broker (modeled scopes `data.records:read`, `data.records:write`). `rotate_airtable` replaces the token and invalidates the old value at the double; `revoke_airtable` deletes the key, the verifier, and the modeled scope grant.
- **Manifest template**: `tenant/workloads/airtable-records-manifest.json`, same shape as the C-01 to C-05 templates. Its grants are the read plus the upsert.
- **Contract**: `docs/CONNECTOR-CONTRACT.md` gains the named Airtable rows and the PAT / completeness / offset-expiry / throttling rules below.

## Vendor quirks absorbed

Built from Airtable's published API documentation:

- **Offset pagination, no declared total**: list responses return `records` plus an `offset` only when more pages remain, and carry no total count, so completeness is proven by the traversal itself. A non-final page must be exactly full, no continuation page may be empty, and no record id may repeat — a repeat with different fields is mid-traversal drift, an identical repeat means the offset looped. The double additionally models a `collection_version` on every list page — a snapshot fingerprint of the full ordered collection (Airtable's real list responses carry no such field) — which the adapter pins on the first page and reconciles against the accumulated records at the end, so a traversal that ends early or omits a record refuses instead of silently committing a partial read.
- **Offsets are opaque and expire — a stale offset restarts, never resumes**: the double models expiry as an offset epoch carried in the token it issues; bumping the epoch (a test arms this to model an offset expiring mid-traversal) makes every outstanding offset answer HTTP 422 `INVALID_OFFSET`. The adapter catches that refusal and restarts the traversal from the beginning, discarding the partial accumulation, so the records a read commits always come from one complete traversal and each record appears once. Restarts are bounded (3); offsets that keep expiring refuse the read.
- **Exact record validation**: every record must be exactly `{id, createdTime, fields}` with the table's fields (`Name`, `Email`, `Updated`), a `rec…` id, and a canonical full-UTC `createdTime`. The one addition is the connector's own `ErrandEffect` field on records it upserted (Airtable tables carry user-defined fields; the connector's table declares this one); any other extra or missing field is drift. `Updated` stamps must be canonical — a plain date or a full UTC timestamp ending in `Z` — so the dedupe's latest-wins comparison and the sync's supersession check compare parsed instants, never raw strings.
- **Upsert by a declared key field, no idempotency key**: `performUpsert` with `fieldsToMergeOn: ["Email"]` merges on the Email field, and Airtable accepts no idempotency key, so the adapter owns the business-receipt guarantee per the contract: the receipt's SHA-256 travels as the `ErrandEffect` field, a replay finds its own marker in the reconciled pre-write traversal and, on its own, never re-upserts (one wire PATCH across the original write and its replay), the same key under a changed payload or another email is a conflict, and a batch carrying one key with two payloads — or two rows for one email — is refused whole before any wire call. A differing payload for an email this connector already wrote lands only when strictly newer; a stale occurrence, including a replay of a superseded key, is refused as a conflict rather than silently re-applied, and an identical payload under a new key is still upserted so its key is durably bound before its receipt is acknowledged. The double's own marker-keyed ledger is a second backstop behind the adapter's traversal, and the double revalidates supersession inside the upsert transaction, so an occurrence superseded after the caller's traversal is refused there. The upsert reply is verified exactly (one record per input, fields echoed, an existing email keeping its record id, no id assigned across emails).
- **The base rate limit classified as throttling**: Airtable limits each base to 5 requests per second and answers excess with HTTP 429. The double models the limit only when a test arms it (a per-resource refusal count): the adapter retries a bounded number of times (3 attempts, honoring Retry-After, capped at 2s against the local double), then stops and surfaces the throttling error — on the list path and on the upsert path alike, where an unbounded arm surfaces throttling with no effect landed.

## The reference sync workload

The B-04 reference sync workload's shape runs against this connector's double in the conformance case, unchanged in shape from the suite: read the source records, dedupe by Email (the duplicate `a@example.test` records dedupe to the latest), reject the empty-email record at the job layer, and upsert the remaining three records keyed on Email — a build-lane preview of the same sync lands zero durable effects, and a dispatch replay is acknowledged from the reconciled list traversal with no second PATCH.

## Published API documents the double was built from

- Airtable API — List records (`GET /v0/{baseId}/{table}`): the `records` array (`id`, `createdTime`, `fields`), `pageSize` (max 100), and the opaque `offset` returned only when more pages remain.
- Airtable API — Update records (`PATCH /v0/{baseId}/{table}`): `performUpsert: {fieldsToMergeOn}` upsert semantics keyed on a declared field, at most 10 records per request, and the returned `records` shape.
- Airtable API — Authentication: personal access tokens as Bearer tokens, scoped (`data.records:read`, `data.records:write`) and restricted per base.
- Airtable API — Rate limits: 5 requests per second per base, excess answered with HTTP 429.
- Airtable API — Errors: HTTP 422 `INVALID_OFFSET` for an offset that cannot be used.

## Conformance evidence

`tenant/connector_conformance.py`, dedicated Airtable case:

- 5 seeded records over 3 offset pages deduped to 4 by Email (latest wins, empty email kept); wire paths verified per page.
- Grant/role separation: the read role cannot write, the write role cannot read, and partial grant sets are refused at the broker with zero wire PATCHes.
- The B-04 sync shape above: preview zero effects, one PATCH for the 3-record sync, replay acknowledged with no second PATCH; changed payload and cross-email key reuse refused as conflicts; a conflicting batch refused whole in both lanes; identical duplicates in one batch collapse to one upsert; two rows for one email in a batch refused whole before any wire call.
- Supersession: a newer occurrence updated a record, its superseded key's replay was refused as a conflict with no wire PATCH, and an identical payload under a new key was upserted so its key is durably bound (and a later reuse of that key under another email refused).
- Offset expiry: with expiry armed for one offset, a read's second page answered 422 and the traversal restarted from the beginning, completing with each record once (wire GET counts verified: 2 for the failed attempt, 4 for the restarted traversal over the 7-record universe); with expiry armed unboundedly, the read refused after bounded restarts and recovered once disarmed.
- Rate limiting: two armed 429s on the list retried to completion; an unbounded arm on the upsert surfaced `Throttled` with no effect landed.
- Auth: a read-only PAT could not upsert at the vendor (403 surfaced as a refusal) while reads still worked; rotation invalidated the old bearer (stale-bearer <redacted> at the double); revocation refused reads, writes, and rotation; reconnect restored reads with the revoked bearer <redacted> invalid. No token value appears in the double's recording.
- Drift rejection: a seeded record with an unexpected field, a wire page carrying an unexpected top-level field, and a list page that ends the traversal early (dropping its `offset`, caught by the collection-version reconciliation) all refused.

Full regression from a clean clone (acceptance, reference suite, connector conformance, controller acceptance, drills 7/7) is recorded in the sweep state for this item.
