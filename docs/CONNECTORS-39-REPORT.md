# Concurrent retries in GitHub, Slack and Google Sheets (C-01 through C-03, issue #39)

## Findings before changes

At `01ad052` I checked four claims against the local code and documentation.

1. **Search before write confirmed.** GitHub issues and comments, Slack messages and Sheets appends all searched for the receipt marker. The broker also sent an `Idempotency-Key` header, but none of these modeled endpoints used it. No live API behavior was tested.
2. **Race and visibility limits confirmed.** Search and creation are separate calls. Both writers can see absence. An edit, retention, deletion or delayed visibility can hide a prior write. A malformed Sheets row can instead cause a refusal.
3. **Double stronger than the modeled write confirmed.** The double looked up the marker inside each SQLite write transaction and blocked a second insert. The sequential tests already counted POSTs, but never forced two successful absence checks before either commit.
4. **Wording partly confirmed.** Slack and Sheets overclaimed in the contract. GitHub already required an intact, visible marker and the [#38 report](GITHUB-38-REPORT.md) named the race. The contract lacked an explicit concurrency limit. The catalog promised one row on Sheets retry, and all three manifest templates overclaimed.

**Verification** · verified against a local double built from the vendor's published API — live interoperability untested. Only synthetic data, loopback doubles and local guests were used. The live check remains Tom-gated under #24.

## What changed

Each accepted dispatch now gets its own log entry, even with identical marker text. The four writes omit the unused idempotency header. They search before sending and repeat the search after a valid dispatch reply. Build previews still save nothing.

A second visible match, even with identical content, raises the existing conflict error. Searches continue past the first match across issue bodies, comments on other issues, known Slack channels and target sheets as applicable. Verification requires the returned issue number, comment ID, Slack timestamp or Sheets row to match the visible result. A failed check withholds the receipt so dispatch can hold the checkpoint for reconciliation.

The [contract](CONNECTOR-CONTRACT.md), [catalog](CONNECTORS.md), templates and [Fixed entry](help/release-notes.html) describe the limits. The Sheets catalog and template also reflect the grid dimensions used during these searches.

## Local evidence

In `tenant/connector_conformance.py`, two broker sessions wait at a barrier immediately before POST. A second barrier holds both replies until both POSTs have completed. Each case then retries once more and separately edits a saved marker under a fresh key.

| Write | Interleaved dispatches | Retry with both visible | Sequential retry with one visible | Retry after edit |
| --- | --- | --- | --- | --- |
| GitHub issue | 2 saved, 2 conflicts | Conflict, 0 POSTs | Original receipt, 0 POSTs | Second issue |
| GitHub comment | 2 saved, 2 conflicts | Conflict, 0 POSTs | Original receipt, 0 POSTs | Second comment |
| Slack message | 2 saved, 2 conflicts | Conflict, 0 POSTs | Original receipt, 0 POSTs | Second message |
| Sheets append | 2 saved, 2 conflicts | Conflict, 0 POSTs | Original receipt, 0 POSTs | Second row |

The edit removes the suffix from the body or text, or replaces the fifth cell with ordinary text. The first result remains in place. The new write can return the same business receipt because only its marker is visible. Additional in-memory probes supplied missing and mismatched post-write scan results for all four paths. Each refused acknowledgement.

## Limits and IDD candidate

The additional reads cost time and quota. A bounded scan cannot see a later commit or a hidden marker. One writer may finish before the other commits. If visibility lags, neither scan may see the other writer. Reconcile visible conflicts before resuming. No duplicate was automatically removed.

**IDD candidate** · If stronger protection is needed, should Errand retain its own per-destination record of business keys and unresolved writes across runs? No persistent coordination or recovery policy was added.

## Full regression

I ran the five commands from a clean local clone with Go 1.23.4 and the local drill kernel. The initial sandbox denied socket creation. The regression used loopback sockets and networkless QEMU guests. Acceptance and the reference suite started at `8ef9f7c`. The clone fast-forwarded to `3c15197` for the remaining suites, adding only conformance cases. Subsequent edits were documentation and template descriptions.

| Command | Exit | Result |
| --- | ---: | --- |
| `python3 tenant/acceptance.py` | 0 | Owner flow, discrepancy, watchdog and recovery passed. |
| `python3 tenant/reference_suite.py` | 0 | 4/4 workloads passed on each of two fixture pairs. |
| `python3 tenant/connector_conformance.py` | 0 | 3/3 contracts and all six library connectors passed, including all four race cases. |
| `python3 tenant/controller_acceptance.py` | 0 | Both synthetic tenants passed. |
| `python3 tenant/drills.py` | 0 | 7/7 gates passed. |

The clone stayed clean. All commits remain on local main. Cold Muse review, independent verification and publication remain with the sweep.
