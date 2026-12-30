# Issue #47 · Pinned dispatch and recovery for the six library connectors

December 30, 2026 · Local recording doubles and synthetic data only. Live interoperability remains untested.

## What the checks cover

The five baseline scenarios exercised the dispatcher. The six Phase 4 probes exercised broker operations directly. Those probes still cover grant denials, changed payloads, malformed replies and races. The [conformance suite](../tenant/connector_conformance.py) now also runs [pinned recovery cases](../tenant/library_conformance.py) for C-01 through C-06.

Each case loads its JSON template from `tenant/workloads/`, previews the job against its own double, then approves the test and pin cards through the [shared reference fixture](../tenant/reference_suite.py). The templates describe operations and row shapes. A test-only host maps the double's data to and from the compiled Go/WASI contact or invoice workload. The manifest includes the mapping source digest. The replacement worker checks that digest again when it loads the saved version.

The real dispatcher opens the dispatch sessions, verifies the manifest and artifact, and owns the run, receipt and watermark transactions. Each case checks the job and every run against the approved digest and artifact, with zero run cost, zero model calls and zero agent wakes.

## Lost acknowledgement and recovery

1. The first scheduled occurrence commits one effect and records its receipt and watermark.
2. The second occurrence reads both source events. The double closes the connection before returning the successful write response, only after a separate SQLite connection sees both durable effects. The job pauses with `effect unknown`. The first receipt and watermark survive. The second occurrence has no receipt.
3. The original engine, WASM host and HTTP double stop. A fresh Python process takes the dispatch fence and runs `watchdog.worker`. Even with the job overdue, its first dispatch leaves the pause, request count, effects and checkpoint unchanged.
4. After checking the destination markers, the fixture owner reapproves the same tested version through the test and pin cards. A new occurrence completes with both exact business receipts. The uncertain occurrence stays in the history. The two destination records remain unchanged.

| Connector | Business keys in the recovered batch | Additional writes during the approved retry |
| --- | --- | --- |
| C-01 GitHub issues | `sync-10`, `sync-20` | 0 create POSTs |
| C-02 Slack messages | `sync-1`, `sync-2` | 0 message POSTs |
| C-03 Google Sheets | `sync-1`, `sync-2` | 0 append POSTs |
| C-04 Stripe invoice items | `ch_1`, `ch_2` | 2 POSTs with the original idempotency keys, 0 new items |
| C-05 HubSpot contacts | `sync-1`, `sync-2` | 0 batch upserts. Search POSTs are reads. |
| C-06 Airtable records | `sync-rec1`, `sync-rec2` | 0 PATCHes. The worker rebuilt the missing local binding from the table. |

GitHub, Slack and Stripe write rows omit `updated_at`, so the fixture carries the source time as the batch cursor. It stays at `1767225601` across the loss and restart, then advances to `1767225602`. Sheets, HubSpot and Airtable use the dispatcher's row timestamp path. Their watermarks stay at `2026-01-01T00:00:01Z` until the retry advances them to `2026-01-01T00:00:02Z`.

**Stripe has two pins in separate fixtures.** The unmodified read-only template reads one charge. The invoice workload finds no eligible draft, with zero wire writes, empty receipts and no watermark. The loss case uses a separate version derived from that template with `invoice-drafts` output and the existing `once stage stripe.test/invoice-drafts` grant. It maps synthetic charges to drafts. Every occurrence requires a fresh approval of the exact rows. All three cards end spent.

These checks cover sequential recovery with visible markers and explicit reconciliation. They do not imply automatic resumption, protection against concurrent writes or recovery of hidden markers.

## HubSpot company pagination

The C-05 probe checks all three companies and the exact ordered GET paths for both pages. Both request `limit=2` and `properties=name%2Cdomain%2Chs_lastmodifieddate`. Only the second adds `after=102`. Two in-memory negative controls passed. Omitting the second page's property list still returned the same rows and failed the path assertion. Changing only company 103's name failed the row assertion.

## Clean-clone regression

The local clone at `f13dcdb` contained all code changes. The run used Python 3.12.3, Go 1.23.4, Node 24.22.1 and the supplied 6.8.0-151 drill kernel. The sandbox initially blocked socket creation before the focused HubSpot probe started. The probe passed with loopback enabled. The regression used loopback doubles and networkless QEMU guests.

| Command | Exit | Passed | Failed | Counting unit |
| --- | ---: | ---: | ---: | --- |
| `python3 tenant/acceptance.py` | 0 | 1 | 0 | End-to-end tenant drill |
| `python3 tenant/reference_suite.py` | 0 | 8 | 0 | Four workloads on each of two pairs |
| `python3 tenant/connector_conformance.py` | 0 | 18 | 0 | Five baseline scenarios across three contracts, six pinned recoveries, one read-only Stripe run and six broker probes |
| `python3 tenant/controller_acceptance.py` | 0 | 2 | 0 | Synthetic tenants |
| `python3 tenant/drills.py` | 0 | 7 | 0 | Pre-live gates |

All five commands exited 0 and the clone stayed clean. The focused runs also passed the HubSpot probe, all six pinned recoveries and the separate read-only Stripe case.

## Scope

Only the test harness and this report changed. No production engine or dispatcher change, IDD or cold engine review was needed. User-visible behavior is unchanged, so no help article or release-note entry applies. Testing used no vendor accounts, live credentials, vendor calls or spend. Independent verification, publication and issue closure remain with the sweep.
