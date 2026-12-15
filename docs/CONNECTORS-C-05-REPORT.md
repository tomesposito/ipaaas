# C-05 — HubSpot connector · report

Phase 4 connector library, D-10 A (doubles-first). GitHub issue #20.

**Verification label: verified against a local double built from the vendor's published API — live interoperability untested.** No vendor account was created, no live credential used, no vendor network call made, no spend. Synthetic data only.

## What shipped

The HubSpot connector in the library pattern of C-01 to C-04, at `hubspot.test`:

- **Reads**: `read hubspot.test/contacts` and `read hubspot.test/companies` — CRM v3 list traversals with `after`-cursor pagination, every object validated as an exact shape before anything commits. Contacts are deduped by email on read (the latest `hs_lastmodifieddate` wins, ties go to the larger id); a contact with no email has no dedupe key and is kept as served, for the job layer to reject, exactly as the B-04 workload rejects it.
- **Sync (upsert)**: `upsert hubspot.test/contacts` — one batch upsert call for the whole batch, keyed on email (`idProperty: "email"`), gated on a reconciled search traversal (below). A standing-grant write, not money-adjacent.
- **Auth**: OAuth with refresh, modeled as in C-03 — the broker holds the refresh token in its vault (the double stores only its hash) and the adapter sees only the short-lived access token, carrying scopes `crm.objects.contacts.read`, `crm.objects.contacts.write`, and `crm.objects.companies.read`. `rotate_hubspot` performs the refresh exchange and invalidates the old access token at the double; `revoke_hubspot` deletes the key, the verifier, the modeled scope grant, and the retained refresh token.
- **Manifest template**: `tenant/workloads/hubspot-sync-manifest.json`, same shape as the C-01 to C-04 templates. Its grants are the two reads plus the upsert.
- **Contract**: `docs/CONNECTOR-CONTRACT.md` gains the named HubSpot rows and the OAuth / completeness / search-gate / throttling rules below.

## Vendor quirks absorbed

Built from HubSpot's published API documentation:

- **Cursor pagination, no declared total**: the CRM v3 list endpoints paginate with `limit` + `after` and `paging.next.after`, and carry no total count, so completeness is proven by the traversal itself. A non-final page must be exactly full, no continuation page may be empty, and no object id may repeat — a repeat with different fields is mid-traversal drift, an identical repeat means the cursor looped. The double models `paging.next.after` as the id of the last object served (HubSpot treats the cursor as opaque; the report does not claim the real cursor is an id), and the adapter requires the cursor to name that object, so a cursor that skips an object refuses.
- **Exact object validation**: every object must be exactly `{id, properties, createdAt, updatedAt, archived}` with the resource's published property set (`email`, `firstname`, `lastname`, `hs_lastmodifieddate` for contacts; `name`, `domain`, `hs_lastmodifieddate` for companies), `archived` false, and the `hs_lastmodifieddate` property in agreement with the object's `updatedAt`. The one addition is the connector's own `errand_effect` custom property on contacts it upserted (HubSpot supports custom properties); any other extra or missing field is drift.
- **The search API's completeness limits, reconciled before any write**: search (`POST /crm/v3/objects/contacts/search`) declares a `total` on every page. The sync traverses search first, pins the total on the first page (a restated total is drift), and requires the accumulated objects to reconcile with it exactly before the batch upsert is attempted. HubSpot's published ceiling — a search query can page through at most 10,000 results, however large the declared total — means an over-ceiling total can never reconcile: the double models the ceiling as a configurable limit (defaulting to the published 10,000; a conformance case lowers it to exercise the refusal without seeding ten thousand contacts) past which paging simply stops, and the sync refuses rather than writing against an unproven source.
- **Batch upsert keyed on email, no idempotency key**: `POST /crm/v3/objects/contacts/batch/upsert` upserts by `idProperty: "email"` and accepts no idempotency key, so the adapter owns the business-receipt guarantee per the contract: the receipt's SHA-256 travels as the `errand_effect` custom property, a replay finds its own marker in the reconciled search results and never re-upserts (one wire upsert POST across the original write and its replay), the same key under a changed payload or another email is a conflict, and a batch carrying one key with two payloads is refused whole before any wire call. The reply is verified exactly (`status: "COMPLETE"`, one result per input, properties echoed, and a result for an email the search already knew must carry that contact's existing id).
- **Rate limits classified as throttling**: HubSpot answers rate limiting as HTTP 429 with a `Retry-After` header, classified as **throttling** per the contract's error taxonomy. The adapter retries a bounded number of times (3 attempts, honoring Retry-After, capped at 2s against the local double), then stops and surfaces the throttling error. The double models rate limiting only when a test arms it: two armed refusals on the contacts list are retried and the read completes; an unbounded arm on search surfaces throttling with the write never attempted.

## The reference sync workload

The B-04 reference sync workload's shape runs against this connector's double in the conformance case, unchanged in shape from the suite: read the source contacts, dedupe (the connector's read dedupes the duplicate `a@example.test` records to the latest), reject the empty-email record at the job layer, and upsert the remaining three contacts keyed on email — a build-lane preview of the same sync lands zero durable effects, and a dispatch replay is acknowledged from the reconciled search with no second upsert.

## Published API documents the double was built from

- HubSpot CRM API v3 — List contacts (`GET /crm/v3/objects/contacts`) and List companies (`GET /crm/v3/objects/companies`): object shape (`id`, `properties`, `createdAt`, `updatedAt`, `archived`) and `properties` selection.
- HubSpot CRM API — Pagination documentation (`limit` / `after` cursors, `paging.next.after` semantics).
- HubSpot CRM API v3 — Search contacts (`POST /crm/v3/objects/contacts/search`): `total`, `results`, `paging` response shape, `filterGroups` request shape.
- HubSpot CRM API — Search documentation: the 10,000-result ceiling on search queries.
- HubSpot CRM API v3 — Batch upsert contacts (`POST /crm/v3/objects/contacts/batch/upsert`): `inputs` with `idProperty: "email"`, `status: "COMPLETE"` results shape, HTTP 201.
- HubSpot — OAuth documentation (access/refresh token flow, scoped access tokens) and the CRM object scopes (`crm.objects.contacts.read/write`, `crm.objects.companies.read`).
- HubSpot API — Rate limits documentation (HTTP 429 with retry guidance).

## Conformance evidence

`tenant/connector_conformance.py`, dedicated HubSpot case:

- 5 seeded contacts over 3 cursor pages deduped to 4 by email (latest wins, empty email kept); 3 companies over 2 pages; wire paths verified per page.
- Grant/role separation: the read role cannot write, the write role cannot read, and partial grant sets are refused at the broker with zero wire POSTs.
- The B-04 sync shape above: preview zero effects, one batch-upsert wire POST for the 3-contact sync, replay acknowledged with no second POST; changed payload and cross-email key reuse refused as conflicts; a conflicting batch refused whole in both lanes; identical duplicates in one batch collapse to one upsert.
- Search gate: a restated search total and an over-ceiling total (modeled ceiling lowered to 3 against a total of 5) both refuse the sync with zero upsert wire calls; a malformed (string) search total refuses the same way.
- Rate limiting: two armed 429s on the contacts list retried to completion (wire counts verified, 3 pages + 2 retries); an unbounded arm on search surfaced `Throttled` with the write never attempted.
- Auth: a read-only access token could not upsert at the vendor (403 surfaced as a refusal) while reads still worked; an expired access token was refused until the refresh exchange; a tampered grant hash refused rotation and left the access token unchanged; rotation invalidated the old bearer (stale-bearer <redacted> at the double); revocation refused reads, writes, and rotation; reconnect restored reads with the revoked bearer still invalid. No token value appears in the double's recording.
- Drift rejection: a seeded object with an unexpected property, a wire page carrying an unexpected field, a cursor that does not name the last object served, and an empty continuation page all refused.

Full regression from a clean clone (acceptance, reference suite, connector conformance, controller acceptance, drills 7/7) is recorded in the sweep state for this item.
