# C-01 — GitHub connector · Report

Phase 4 connector library (D-10, ruled by Tom Dec 14, 2026: A, doubles-first).
GitHub issue #16.

**Verification label: verified against a local double built from the vendor's
published API — live interoperability untested.** No vendor account was
created, no live credential used, and no vendor network call made. All traffic
ran between the broker and a recording double on 127.0.0.1.

## Published API documents the double was built from

GitHub REST API documentation (docs.github.com/en/rest):

- Issues — "List issues for a repository"
  (`GET /repos/{owner}/{repo}/issues`) and "Create an issue"
  (`POST /repos/{owner}/{repo}/issues`), in *REST API endpoints for issues*.
- Issue comments — "List issue comments" and "Create an issue comment"
  (`POST /repos/{owner}/{repo}/issues/{issue_number}/comments`), in
  *REST API endpoints for issue comments*.
- "Using pagination in the REST API" — `per_page` / `page` parameters and
  traversal via the `Link` response header.
- "Rate limits for the REST API" — primary and secondary rate limits;
  throttling responses are classified as refusals per the connector contract's
  error taxonomy, never retried blindly inside a pinned run.
- "Authenticating to the REST API" — personal access token sent as a Bearer
  token in the `Authorization` header.

## What shipped

- **Adapter** (`tenant/sandbox_connectors.py`, origin `github.test`):
  `read issues`, `create issues`, `comment comments` under the broker's
  grant checks. Reads follow pagination to the terminal page and reconcile
  the declared `total_count` before returning; a looping or skipping
  continuation is rejected. Issue payloads are validated strictly — any
  unexpected field is drift and is rejected.
- **Recording double** (`tenant/recording_doubles.py`): serves the issue
  list (seeded issues plus created issues merged, sorted by number), issue
  creation (assigns the next number, replies 201 as the vendor does), and
  comments, recording every request for evidence with no credentials in the
  recording.
- **Manifest template**: `tenant/workloads/github-issues-manifest.json`.
- **Contract**: a GitHub section in `docs/CONNECTOR-CONTRACT.md` naming the
  operations, effect classes, auth shape, and maintainer (Errand sweep).
- **Broker** (`tenant/broker.py`): GitHub tokens are Bearer fixture tokens;
  `rotate_github` / `revoke_github` mirror the Slack lifecycle; GitHub write
  rows are validated by the adapter's own validator before egress; a 201
  reply is accepted for sandbox adapters (the vendor's create status).

## Vendor quirks absorbed

- **Pagination**: the vendor paginates with the `Link` header. The broker's
  reply envelope is a JSON object and cannot carry headers, so the double
  models the next-page link as a `link_next` field and the adapter follows
  it with the same discipline (strictly sequential, no repeats, declared
  total reconciled at the end). This is the one deliberate wire compromise,
  recorded here and in the contract.
- **No idempotency keys on writes**: the connector deduplicates on the
  business receipt per the contract. The receipt's SHA-256 travels as an
  `errand-effect` HTML-comment marker at the end of the issue or comment
  body; before creating, the adapter searches the visible issues or comments
  for the marker. An identical replay returns the existing receipt and
  leaves one durable effect; a changed payload under the same business key
  is refused as a conflict.
- **Auth lifecycle**: a personal access token in the vault. Rotation
  replaces the token and the old value is refused by the double (403);
  revocation prevents subsequent use; re-enrollment is explicit and does
  not resurrect a revoked token.

## Conformance evidence

`tenant/connector_conformance.py` gained a dedicated GitHub case, run
against the double through real broker sessions:

- 5 seeded issues read over 3 pages (`per_page=2`), declared total
  reconciled; the recorded wire paths are exactly pages 1–3.
- Grant separation: a read reference cannot create, a write reference
  cannot read, and a create-only grant cannot read.
- A build-lane preview of a create records the request and leaves zero
  durable effects.
- The same create twice produces one durable issue effect and one receipt;
  the created issue then appears in the read list (6 total). A changed
  body under the same business key is refused and the effect count does
  not move. The same discipline holds for comments (one durable comment).
- Rotation: the old token gets 403 at the double and the new token reads;
  revocation refuses reads and rotation; re-enrollment restores reads and
  the revoked token stays refused. No token appears in the double's
  recording.
- Drift: an issue payload carrying an unexpected field is rejected, and a
  continuation that loops back to page 2 is rejected.

Known limits, stated plainly: search-before-create is not atomic. Two
creators racing the same business key in the same instant could both pass
the search; the double's marker ledger refuses the second as a conflict,
and a live deployment would need the run reconciled the same way. Inside
Errand this does not arise — a tenant's pinned runs are dispatched serially
by its own scheduler. Traversal is capped at 2,048 records per collection;
a create that would pass the cap is refused rather than leaving the
collection unreadable.

## Cold Codex review and fixes

The diff received a cold Codex review (gpt-6.3-astra, review-only) before
publication, because the broker is the credential path: critical 0, high 2,
medium 3, low 1, verdict not-publishable. All highs and mediums and the low
were fixed before publication:

- **High — pagination totals**: each page's declared total was trusted
  independently, so a total restated mid-traversal could shrink the
  reconciled set. The first page's total is now pinned and any restatement
  is rejected; a conformance case restates the total on page 2 and asserts
  refusal.
- **High — dedupe proof**: the double's own marker ledger could mask an
  adapter that sent redundant POSTs. Conformance now counts wire POSTs —
  a replayed create and a replayed comment each produce exactly one POST.
  A re-review found the cross-issue comment guarantee still rested on the
  double: the adapter now scans every other issue's comments for the
  marker before creating, so a key replayed onto a different issue is
  refused by the adapter itself and no POST is sent (asserted on the
  wire). The concurrency limit is stated above.
- **Medium — comment validation**: comment IDs and issue numbers are now
  strictly positive integers (booleans excluded), the whole collection is
  validated before any marker is honored, and duplicate comment IDs are
  rejected.
- **Medium — 201 scope**: the broker accepts a 201 reply only for a
  GitHub POST, not for every sandbox adapter or for GitHub reads.
- **Medium — traversal capacity**: creates refuse at the traversal cap
  (see known limits).
- **Low — preview coverage**: comment creation is now also exercised in
  the build (preview) lane, with zero durable effects asserted.

Full regression from a clean clone (acceptance, reference suite, connector
conformance, controller acceptance, drills 7/7) is recorded in the sweep
state for this item, together with the publish tree verification.
