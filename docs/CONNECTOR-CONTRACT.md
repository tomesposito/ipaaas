# Errand connector contract · B-06

A connector translates a pinned job operation into a bounded request. The job supplies a broker-issued reference, a logical origin, an operation and classified data. The broker owns the credential, network destination and preview flag. B-06 uses disposable tenants and HTTP recording doubles on `127.0.0.1`. All host names below are fixture `Host` headers. Enrollment accepts a catalog entry and generates synthetic credentials locally.

## Supported operations and maintenance

| Connector and logical origin | Job operation | Double's wire contract (B-06 revision 1) | Effect class | Fixture maintainer |
| --- | --- | --- | --- | --- |
| Generic REST / webhook, `rest.test` | `read` contacts, changes or invoices | `GET /contacts`, `GET /changes?after=N`, `GET /invoices` | Read | Codex |
| Generic REST / webhook, `rest.test` | `upsert` contacts | `POST /hooks/contacts` with a contact update event and an idempotency key | Write | Codex |
| Slack-style directory, `slack.test` | `read` contacts | `GET /api/users.list`, using the returned page cursor until the terminal page | Read | Codex |
| Slack (library C-02), `slack.test` | `read` contacts | `GET /api/users.list`, cursor pagination as above (the B-06 directory read, now under the named connector) | Read | Errand sweep (Muse) |
| Slack (library C-02), `slack.test` | `post` messages | `POST /api/chat.postMessage` with the business marker in the message text; the adapter searches `GET /api/conversations.history` (cursor pagination) for the marker before posting | Write (standing grant, not money-adjacent) | Errand sweep (Muse) |
| Stripe test-mode pattern, `stripe.test` | `stage` invoice-drafts | `POST /v1/invoiceitems`, a form-encoded pending invoice item for a synthetic customer | Money-adjacent | Codex |
| GitHub (library C-01), `github.test` | `read` issues | `GET /repos/errand-fixture/demo/issues?per_page=2&page=N`, Link pagination modeled as a `link_next` field (the broker reply envelope is a JSON object), declared `total_count` reconciled before commit | Read | Errand sweep (Muse) |
| GitHub (library C-01), `github.test` | `create` issues / `comment` comments | `POST /repos/errand-fixture/demo/issues`, `POST /repos/errand-fixture/demo/issues/{number}/comments` | Write | Errand sweep (Muse) |

Slack carries the library label: *verified against a local double built from the vendor's published API — live interoperability untested.* Its auth is a scoped, expiring OAuth bearer held in the vault (scopes `users:read`, `users:read.email`, `chat:write`, `channels:history`; rotation replaces the bearer and invalidates the old value, revocation prevents subsequent use). `chat.postMessage` accepts no idempotency key, so the adapter deduplicates on the business receipt per this contract: the receipt's SHA-256 travels as an `errand-effect` marker at the end of the message text, and the adapter searches every known channel's history for that marker before posting — the business key is global, not per-channel. An identical replay returns the existing receipt and leaves one durable effect; a changed payload under the same business key, or the key found in another channel, is a conflict and is refused, and a batch carrying one key with two payloads is refused whole before any row commits. Slack's tiered rate limits arrive as HTTP 429 with a `Retry-After` header and are classified as throttling: the adapter retries a bounded number of times (3 attempts, honoring Retry-After), then stops and surfaces the throttling error. `channel_not_found` and `not_in_channel` replies are classified under those names, never as generic failures.

GitHub carries the library label: *verified against a local double built from the vendor's published API — live interoperability untested.* Its auth is a personal access token held in the vault (Bearer fixture token locally; rotation replaces it and invalidates the old value, revocation prevents subsequent use). GitHub writes accept no idempotency key, so the adapter deduplicates on the business receipt per this contract: the receipt's SHA-256 travels as an `errand-effect` HTML-comment marker at the end of the issue or comment body, and the adapter searches the visible issues or comments for that marker before creating. An identical replay returns the existing receipt and leaves one durable effect; a changed payload under the same business key is a conflict and is refused.

Codex owns adapter drift, double fidelity and synthetic reproduction for these three local fixtures. Tom Esposito is the fallback contact for ownership or scope decisions. Each conformance run provisions its own test identity. The sweep owns independent verification and publication. These assignments cover the local build. A vendor account, live scope or production maintenance commitment requires Tom's ruling.

## Authority and credentials

* Follow the `operation(role, method, resource)` pattern in `tenant/reference_connectors.py`. Match the entire role, origin, verb and logical resource before looking up a key. A read reference cannot write. `tenant/broker.py` requires a live build or dispatch session and the exact manifest grant, e.g. `upsert rest.test/contacts`. Unknown methods, fields and routes fail closed. A caller cannot supply a URL, authorization header or idempotency key.
* The broker connects to the enrolled numeric loopback address and its own fixture port. A fixture checks the presented credential against a verifier before serving the exact wire route. Credentials stay in the tenant vault. Requests recorded for evidence contain paths, synthetic payloads, replay keys and preview state. They omit authorization headers. Job inputs, results and receipts contain no credentials.
* REST uses a generated fixture credential. Slack models a scoped, expiring OAuth bearer for `users:read`, `users:read.email`, `chat:write` and `channels:history`. Local rotation replaces the bearer and invalidates the old value. Revocation prevents subsequent use. Stripe uses a generated test-only credential. None of the three needs a vendor login, OAuth redirect, external token exchange, payment instrument or network registration.
* A build preview validates the same request and receipt shape as dispatch. The double records it as a preview and leaves its effect ledger untouched. A standing write grant can authorize the generic webhook. A dispatch to Stripe always requires `once stage stripe.test/invoice-drafts` and an owner-approved effect card for the live job and pin. The broker checks expiry, operation and exact rows and consumes the approval in a transaction before egress. Decline, expiry, changed amount or payee, and reuse cannot produce a second write. Only pending invoice items are in scope.

## Business identity and acknowledgement

`reference_connectors.receipt_id` defines a compact JSON array `[host,resource,key]`. For contact updates the key is `[email,updated_at]`. For a staged invoice it is the invoice ID. The same business occurrence retains its ID across previews, attempts and worker restarts. A card's unique `effect_id` identifies one approval request. A run occurrence identifies one scheduled or delivered run. Neither replaces the business key on a retry.

Both write adapters send `Idempotency-Key` set to the lowercase hexadecimal SHA-256 of the UTF-8 business receipt. The webhook double echoes the receipt. The Stripe double returns an invoice item with `livemode=false`, the customer, currency, amount and matching invoice and effect metadata. The adapter checks the reply before acknowledging each row. The double durably binds the key to the exact payload before replying. Repeating identical input returns the same receipt and leaves one ledger entry. Reusing the key with different parameters is a conflict. The host requires the expected number and order of receipts before committing a cursor or watermark. A request count may exceed the number of durable business effects.

A contact webhook carries one event per row. Staging maps the invoice, payee, USD currency and positive integer minor units into the test item. The approval covers the exact ordered rows. A lost reply or failure partway through a batch can leave effects at the destination. Dispatch holds the run for reconciliation with its receipts and leaves the previous checkpoint in place. A spent money approval never authorizes a retry.

## Failure handling

| Condition | Connector and host behavior |
| --- | --- |
| Unclassified operation or payload, missing grant, expired session or invalid approval | Broker denies before sending the effect. |
| Missing, revoked, expired or insufficiently scoped credential | Enrollment or identity needs attention. Refuse the operation and suppress the credential in diagnostics. |
| Schema or protocol drift | Reject an unexpected envelope, invalid page cursor or unverifiable success. The contact workload also detects missing required fields. |
| Incomplete source | Reconcile the declared REST total or contiguous changes page before writing. Slack supplies a continuation cursor. Its terminal page establishes traversal completion, without an independent directory total. |
| Duplicate or conflict | Identical replay is acknowledged by its existing key. A changed payload for that key is refused. |
| Transport error, non-success response, throttling or missing/mismatched receipt | Stop. Dispatch treats an uncertain write as `effect unknown`, pauses the job and retains the checkpoint. Reconcile the destination before resuming. |

The [B-04 reference suite](../tenant/reference_suite.py) defines the behavior exercised at the job boundary. Its value checks, signed webhook delivery, page checkpoints, worker replacement and owner decisions are the baseline for the local doubles.
