# Errand connector library — catalog

Pre-built connectors a tenant's agent can take off the shelf: an adapter, a
manifest template, a recording double built from the vendor's published API,
and conformance cases in `tenant/connector_conformance.py`. Each entry below
states its operations, effect classes, auth shape, and the vendor quirks the
connector absorbs, under the rules of the
[connector contract](CONNECTOR-CONTRACT.md).

Every library connector carries the same verification label, stated once here
and true of each entry: *verified against a local double built from the
vendor's published API — live interoperability untested.* No vendor account
was created and no live credential was used for any of them (Phase 4, D-10:
doubles-first). Live sandbox verification is a separate later phase on its
own ruling.

A plain API that is not in this library is covered by the generic
REST/webhook connector from B-06 (see the connector contract); the library
exists to absorb each named vendor's quirks once, with proof.

## Rate limits for C-01 through C-05

GitHub, Slack, Google Sheets, Stripe reads and HubSpot retry a rate-limited
request at most twice, keeping its cursor and waiting the full `Retry-After`
each time. If the wait would reach the current session or worker deadline,
Errand stops and reports throttling with the full delay. Stripe invoice-item
staging stays outside these retries. See the [rate-limit tests](RATE-LIMITS-44-REPORT.md).

## Retry limits for C-01 through C-03

GitHub issue creation and comments, Slack messages and Google Sheets appends use the business receipt to deduplicate sequential retries. When exactly one matching marker and payload are visible, the retry returns the receipt without another POST. Two concurrent writers can both see an absent key and both write. Edits, retention, deletion or delayed visibility can hide a marker and allow a repeat. A duplicate found after a write or on a later retry is a conflict requiring reconciliation. See the [local test results](CONNECTORS-39-REPORT.md).

## C-01 — GitHub (`github.test`)

- **Operations:** read issues; create an issue; comment on an issue.
- **Effect classes:** read; write (standing grant, not money-adjacent).
- **Auth:** personal access token held in the vault, sent as a Bearer token;
  rotation replaces the token and invalidates the old one, revocation cuts
  access.
- **Pagination and retries** · The connector requests open and closed issues
  with `state=all`. It follows the modeled `link_next` and reconciles the
  double's pinned `total_count` before excluding pull requests. It checks
  issue bodies and comments for saved markers so closing an issue preserves
  retry protection while a single matching marker remains visible.
- **Throttling** · HTTP 429 and a 403 with a numeric `Retry-After` or a
  recognized rate-limit message count as throttling. Other 403 responses
  fail immediately. Without a numeric delay, a throttle calls for a
  one-minute wait that exceeds the time left in the session.
- **Manifest template:** `tenant/workloads/github-issues-manifest.json`
- **Report:** `docs/CONNECTORS-C-01-REPORT.md` and [closed issue retries](GITHUB-38-REPORT.md)

## C-02 — Slack (`slack.test`)

- **Operations:** read the user directory; post a message.
- **Effect classes:** read; write (standing grant, not money-adjacent).
  A read grant cannot post and a post grant cannot read.
- **Auth:** scoped, expiring OAuth bearer token in the vault (scopes
  `users:read`, `users:read.email`, `chat:write`, `channels:history`);
  the adapter never sees the token.
- **Directory** · The adapter follows `users.list` cursors, collapses identical
  member IDs and rejects conflicting copies. It skips members without email.
- **Posting** · The business key spans channels. Before and after posting, the
  adapter searches accessible history for its marker across cursor pages.
  It skips `channel_not_found` and `not_in_channel` during history searches
  and reports either error on a refused post. HTTP 429 triggers bounded
  retries using `Retry-After`. Previews save no messages and consume no rate tier.
- **Manifest template:** `tenant/workloads/slack-messages-manifest.json`
- **Reports** · [Original connector](CONNECTORS-C-02-REPORT.md) and [history and directory checks](SLACK-42-REPORT.md)

## C-03 — Google Sheets (`sheets.test`)

- **Operations:** read a sheet range; append rows.
- **Effect classes:** read; write (standing grant, not money-adjacent).
- **Auth:** OAuth with refresh — the broker holds the refresh token (the
  double stores only its hash); the adapter sees only the short-lived
  access token (scopes `spreadsheets.readonly`, `spreadsheets`).
- **Range reads and retries** · The connector reads full-width ranges
  using grid dimensions. Appends have no idempotency key. The connector
  checks the marker cell across all target sheets before and after appending.
  Quota errors (429) count as throttling. A read-only token cannot append and an expired
  access token is refused until the refresh exchange.
- **Manifest template:** `tenant/workloads/sheets-append-manifest.json`
- **Report:** `docs/CONNECTORS-C-03-REPORT.md`

## C-04 — Stripe, full read (`stripe.test`)

- **Operations:** read charges, subscriptions, and invoices. Every subscription
  page requests `status=all` so the full read includes canceled subscriptions.
  Writes stay exactly as B-06 left them: the approval-gated invoice-item staging
  pattern (`stage` invoice-drafts, money-adjacent, point-of-effect
  approval) — no new write surface.
- **Effect classes:** read; money-adjacent write (staging only, unchanged
  from B-06).
- **Auth:** test-mode restricted key in the vault with per-resource read
  scopes (`charges:read`, `subscriptions:read`, `invoices:read`) plus the
  staging scope; rotation invalidates the old key, revocation deletes it.
- **Quirks absorbed:** `starting_after` cursor pagination over list objects
  with no declared total — completeness is proven by the traversal plus a
  modeled `collection_version` fingerprint pinned on the first page and
  reconciled at the end (Stripe's real list responses carry no such field);
  short, empty, or repeating pages refuse; restricted-key scope refusals
  surface as authorization failures, never as data; a read grant fails
  closed for writes at the broker; 429 rate limits classified as
  throttling with bounded retries.
- **Manifest template:** `tenant/workloads/stripe-read-manifest.json`
- **Report:** `docs/CONNECTORS-C-04-REPORT.md`

## C-05 — HubSpot (`hubspot.test`)

- **Operations:** read contacts and companies; sync (upsert) contacts.
- **Effect classes:** read; write (standing grant, not money-adjacent).
- **Auth:** OAuth with refresh, as in C-03 — the broker holds the refresh
  token, the adapter sees only the short-lived access token (scopes
  `crm.objects.contacts.read`, `crm.objects.contacts.write`,
  `crm.objects.companies.read`).
- **Quirks absorbed:** `after`-cursor pagination with no declared total,
  proven by traversal plus a modeled `collection_version` reconciliation;
  contacts deduped by email (latest `hs_lastmodifieddate` wins); the search
  API's completeness limits — declared totals reconciled before any write,
  and the published 10,000-result search ceiling handled by a per-email
  filtered-search fallback that still reconciles before writing; batch
  upsert keyed on email (`idProperty: "email"`) with no vendor idempotency
  key — the business receipt travels as the `errand_effect` custom
  property; 429 rate limits classified as throttling.
- **Contact updates** target the same contact as reads. Both break ties
  by choosing the larger numeric ID. Contact lists and searches request
  `errand_effect`. HubSpot sets the modification time. Even on the first
  sync, changing contact data requires a source `updated_at` strictly
  later than the contact's `hs_lastmodifieddate`.
- **Receipt verification** covers the local double's modeled surface.
  Its snapshot fields (`collection_version`, `collection_members` and
  `result_version`), `search_capped` indicator, `errand_collection_version`
  precondition, `errand_effect_history` and `errand_require_existing`
  ride-along flag are modeling aids that HubSpot does not provide.
  Live use would keep binding history in connector-owned state.
- **Manifest template:** `tenant/workloads/hubspot-sync-manifest.json`
- **Report:** `docs/CONNECTORS-C-05-REPORT.md`

## C-06 — Airtable (`airtable.test`)

- **Operations:** list records; upsert records in a base.
- **Effect classes:** read; write (standing grant, not money-adjacent).
- **Auth:** personal access token scoped per base, held in the vault
  (modeled scopes `data.records:read`, `data.records:write`); rotation
  invalidates the old token, revocation deletes it.
- **Verification** · *verified against a local double — live untested.*
- **Reads** follow opaque offsets and restart from the beginning on
  `LIST_RECORDS_ITERATOR_NOT_AVAILABLE`. Two traversals must agree.
  The latest Updated value wins for each Email on read.
- **Writes** accept up to ten distinct rows. Errand checks the table again
  before each PATCH, including after a rate limit. Errand stops the batch
  if the results change or several records match a target Email. Check the changes
  in Airtable and resolve duplicate emails before retrying.
- **Retries** use tenant receipt history and the table's `ErrandEffect`
  field. An earlier receipt requires the same record and data. Only fresh
  rows go into the Email upsert. HTTP 429 triggers a bounded retry after
  the requested delay.
- **Limits** apply even when both reads agree. There is no snapshot or
  conditional upsert. Two reads can miss the same row, and a change after
  the final check can race the write. If the result is uncertain, check
  the destination before resuming.
- The manifest is `tenant/workloads/airtable-records-manifest.json`.
- See the [original C-06 report](CONNECTORS-C-06-REPORT.md) and
  [issue #37 verification](AIRTABLE-37-REPORT.md).
