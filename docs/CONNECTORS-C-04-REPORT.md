# C-04 — Stripe connector (full read) · report

Phase 4 connector library, D-10 A (doubles-first). GitHub issue #19.

**Verification label: verified against a local double built from the vendor's published API — live interoperability untested.** No vendor account was created, no live credential used, no vendor network call made, no spend. Test-mode pattern only; no live-mode key shape anywhere.

## What shipped

The B-06 Stripe test-mode pattern (`stripe.test`) extended to the full read surface, in the library pattern of C-01 to C-03:

- **Reads (the whole new surface)**: `read stripe.test/charges`, `read stripe.test/subscriptions`, `read stripe.test/invoices` — list traversals with `starting_after` cursor pagination over Stripe list objects, each object validated as an exact test-mode shape before anything commits.
- **Writes unchanged**: the approval-gated invoice-item staging pattern from B-06 (`POST /v1/invoiceitems`, `once stage stripe.test/invoice-drafts` + owner-approved effect card, consumed in a transaction before egress) is untouched — not widened, renamed, or re-shaped. The B-06 conformance case passes unchanged against the extended connector.
- **Auth**: a test-mode restricted key held in the vault, carrying per-resource read scopes (`charges:read`, `subscriptions:read`, `invoices:read`) plus the `invoice_items:write` scope the staging pattern uses. `rotate_stripe` replaces the key and invalidates the old value at the double; `revoke_stripe` deletes the key, the verifier, and the modeled scope grant.
- **Manifest template**: `tenant/workloads/stripe-read-manifest.json`, same shape as the C-01 to C-03 templates. Its grants are the three reads only.
- **Contract**: `docs/CONNECTOR-CONTRACT.md` gains the named Stripe read row and the restricted-key / completeness / throttling rules below.

## Vendor quirks absorbed

Built from Stripe's published API documentation:

- **Cursor pagination, no declared total**: Stripe lists paginate with `starting_after` + `has_more` and carry no total count, so completeness is proven by the traversal itself. Every page must be a well-formed list object for the requested resource (`object: "list"`, matching `url`); a non-final page must be exactly full and no page may exceed the requested limit (a short or empty continuation means objects were skipped or the collection moved — an empty page after a page that promised more is silent truncation and refuses); the cursor must advance to the last object's id; and no object id may repeat — a repeat with different fields is mid-traversal drift, an identical repeat means the cursor looped. Either refuses the read before any row commits. Each object is validated exactly (id prefix `ch_` / `sub_` / `in_` with a non-empty suffix, `livemode=false`, integer minor-unit amounts — booleans are not integers — lowercase three-letter currencies, known subscription/invoice status vocabularies); any extra or missing field is drift.
- **Collection version (modeled)**: cursor pagination alone cannot see an object that moves ahead of the cursor between pages — it simply never appears. The double therefore models a `collection_version` on every list page, a snapshot fingerprint of the full ordered collection, in the same modeling pattern as GitHub's `link_next` field in C-01 (Stripe's real list responses carry no such field, and the report does not claim they do). The adapter pins the first page's version, refuses a traversal whose version restates, and — before returning — recomputes the fingerprint over the accumulated ordered rows and requires an exact match: a page that ends the traversal early (premature `has_more=false`) or omits an object while restating the correct version is caught at that terminal reconciliation, not silently committed. Conformance deletes an object between pages, ends a traversal early, and omits an object under an unchanged fingerprint; all three reads refuse.
- **Restricted-key scope enforcement**: a restricted key carries per-resource permissions. The double refuses a list whose resource read scope the key lacks (HTTP 403, `invalid_request_error`), while other resources still read — the adapter surfaces that as an authorization refusal, never as data.
- **Read grant fails closed for writes**: the read operations run under a read grant only. A write attempt carrying only that grant — a POST to a read resource, or the invoice-drafts staging without its `once` grant and owner-approved card — is refused at the broker before egress; conformance proves zero wire POSTs for both attempts.
- **Rate limits classified as throttling**: Stripe answers rate limiting as HTTP 429 (`rate_limit_error`) with a `Retry-After` header, classified as **throttling** per the contract's error taxonomy. The adapter retries a bounded number of times (3 attempts, honoring Retry-After, capped at 2s against the local double), then stops and surfaces the throttling error. The double models rate limiting only when a test arms it: two armed refusals on charges are retried and the read completes; an unbounded arm on invoices surfaces throttling with no partial commit.

## Published API documents the double was built from

- Stripe API reference — List charges (`GET /v1/charges`), List subscriptions (`GET /v1/subscriptions`), List invoices (`GET /v1/invoices`): list-object shape (`object`, `data`, `has_more`, `url`) and per-resource object fields.
- Stripe API — Pagination documentation (`starting_after` / `ending_before` cursors, `limit`, `has_more` semantics).
- Stripe — Restricted keys documentation (per-resource read/write permissions, scope refusal behavior).
- Stripe API — Errors and rate limits documentation (`rate_limit_error`, HTTP 429 with retry guidance; test-mode `livemode=false` object marking).
- Stripe API reference — Create invoice item (`POST /v1/invoiceitems`), unchanged from B-06.

## Conformance evidence

`tenant/connector_conformance.py`, dedicated Stripe full-read case:

- 5 charges, 5 subscriptions, and 5 invoices, each reconciled over 3 `starting_after` pages; wire paths verified per resource.
- A build-lane (preview) read validated the same shape and landed zero durable effects.
- Role/grant separation: the write role cannot read, a partial grant set cannot read the remaining resources.
- Write attempts under the read grant refused at the broker with zero wire POSTs — both a POST to a read resource and the invoice-drafts staging without its once grant.
- Restricted-key scope refusal per resource (charges refused without `charges:read`, subscriptions still readable); rotation restored full scopes.
- Rate limiting: two armed 429s on charges retried to completion (wire counts verified); an unbounded arm on invoices surfaced `Throttled` after the bounded attempts; an arm triggered mid-traversal (after the first page) retried the same continuation cursor, then surfaced `Throttled` with the accumulated rows discarded — no partial commit. A 429 on the money-adjacent write path keeps its B-06 refusal shape (a plain refusal, not the read path's throttling classification).
- Rotation/revocation of the test-mode key verified, including stale-bearer refusal at the double, refusal to rotate after revocation, and revocation from an inconsistent state (vault key already gone) still removing the verifier and scope grant.
- Drift rejection: an object with an unexpected field, an object changed mid-traversal, an object deleted between pages (collection version restated), a looping cursor page, an empty continuation page, an oversized page, a same-page duplicate, a live-mode object, a boolean amount, and a list object naming the wrong resource all refused.
- The B-06 Stripe approval case in the same run passes unchanged (rejection wrote zero, two exact approvals produced one USD 27.50 item, changed replay held).

Full regression from a clean clone (acceptance, reference suite, connector conformance, controller acceptance, drills 7/7) is recorded in the sweep state for this item.
