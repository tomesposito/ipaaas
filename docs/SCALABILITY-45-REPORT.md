# Issue #45 · Cost of connector reconciliation

December 30, 2026 · Synthetic loopback fixtures only · Live behavior untested

A single traversal usually takes **linear requests**. At two rows per page, 2,048 rows mean 1,024 requests per pass. Quadratic work appears when each page processes the whole collection, or when each of many input rows triggers another destination scan. HubSpot search also returns quadratic **bytes** in this model.

## Reproduce

From the repository root on Linux, run `python3 tenant/scalability_benchmark.py > /tmp/scalability.json`. The human table goes to stderr. The JSON includes request counts, response body bytes, elapsed seconds, peak KiB and selected history counts. This is an on-demand benchmark outside the default regression path.

Each case starts a fresh process, temporary SQLite fixtures and the broker's HTTP server on 127.0.0.1. The harness enrolls synthetic credentials and calls the real adapter functions with a counting transport pinned to that server. It times the complete adapter call with `perf_counter`, including validation, HTTP, JSON and double-side SQLite recording. Setup and post-run ledger checks are outside the timer. Bytes exclude request bodies and HTTP headers. Peak memory is Linux `resource.getrusage(RUSAGE_SELF).ru_maxrss` for the whole process, including startup, setup, adapter and server threads. It includes the Python interpreter and is reported without subtracting an idle baseline.

The transport bypasses job scheduling and the broker's 60-second execution identity. No throttles or retries were armed. Each worker has a 180-second timeout, reported explicitly in both outputs. Timings are single samples on a shared machine and can vary with load. Request and byte counts are the stronger comparisons.

## Reads

The “before” columns use the original double with the #45 harness. The baseline reads ran against the original implementations, and the three baseline writes were measured separately against a saved copy of `50d74af`. The “after” columns use clean clone `f485aed`. All 27 cases completed without a timeout. The two runs agreed on requests, body bytes and history counts in every case. Parts of both runs overlapped other local checks. The elapsed differences include scheduling noise, visible even for Slack and Sheets where the scan code did not change.

| Case | Rows | Requests | Body bytes | Before s | After s | Before KiB | After KiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| github-issues | 100 | 50 | 13,919 | 0.1176 | 0.0956 | 23,896 | 23,980 |
| slack-directory | 100 | 50 | 14,465 | 0.1075 | 0.1813 | 23,972 | 24,588 |
| slack-history | 100 | 50 | 23,439 | 0.1057 | 0.1298 | 23,884 | 24,532 |
| sheets-values | 100 | 51 | 10,493 | 0.1002 | 0.0987 | 24,056 | 23,872 |
| stripe-charges | 100 | 50 | 22,785 | 0.1526 | 0.0969 | 24,252 | 24,072 |
| hubspot-search | 100 | 50 | 647,135 | 0.3512 | 0.1344 | 24,128 | 24,184 |
| airtable-records | 100 | 100 | 34,208 | 0.4020 | 0.2694 | 24,184 | 24,420 |
| rest-contacts | 100 | 1 | 10,501 | 0.0038 | 0.0036 | 23,988 | 23,832 |
| github-issues | 1,000 | 500 | 142,172 | 3.0605 | 1.4297 | 25,908 | 26,580 |
| slack-directory | 1,000 | 500 | 148,118 | 0.9485 | 1.0215 | 25,540 | 25,388 |
| slack-history | 1,000 | 500 | 234,939 | 1.4141 | 1.6037 | 24,756 | 24,900 |
| sheets-values | 1,000 | 501 | 105,448 | 0.9330 | 1.0590 | 24,332 | 24,472 |
| stripe-charges | 1,000 | 500 | 229,787 | 4.4326 | 1.5183 | 26,236 | 27,104 |
| hubspot-search | 1,000 | 500 | 62,276,588 | 12.1761 | 7.6409 | 28,540 | 29,824 |
| airtable-records | 1,000 | 1,000 | 349,214 | 23.7402 | 14.7085 | 27,844 | 28,428 |
| rest-contacts | 1,000 | 1 | 107,705 | 0.0092 | 0.0098 | 25,088 | 25,124 |
| github-issues | 2,048 | 1,024 | 293,633 | 10.3727 | 4.0080 | 27,400 | 28,844 |
| slack-directory | 2,048 | 1,024 | 307,414 | 1.9856 | 2.5576 | 26,488 | 26,204 |
| slack-history | 2,048 | 1,024 | 481,743 | 4.0382 | 4.0503 | 25,024 | 25,196 |
| sheets-values | 2,048 | 1,025 | 220,204 | 1.9007 | 2.0776 | 25,528 | 25,476 |
| stripe-charges | 2,048 | 1,024 | 472,923 | 15.9936 | 3.9556 | 28,644 | 29,324 |
| hubspot-search | 2,048 | 1,024 | 262,763,704 | 50.2149 | 14.3707 | 33,512 | 35,804 |
| airtable-records | 2,048 | 2,048 | 723,350 | 132.9094 | 31.5894 | 31,048 | 32,532 |
| rest-contacts | 2,048 | 1 | 224,033 | 0.0165 | 0.0152 | 29,436 | 26,280 |

## One new, verified write

| Case | Rows | Requests | Body bytes | Before s | After s | Before KiB | After KiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| github-comment | 1,000 | 3,001 | 656,402 | 30.6694 | 8.8789 | 26,116 | 28,308 |
| slack-post | 1,000 | 1,008 | 470,691 | 5.9269 | 3.1203 | 25,140 | 24,912 |
| sheets-append | 1,000 | 1,008 | 374,493 | 4.9521 | 1.9949 | 25,124 | 25,160 |

## CPU cross-check

A separate 1,000-row run measured `time.process_time()` around each full `measure` call, including seeding and ledger checks. This counts both client and server CPU and excludes time waiting for other processes. With identical requests and body sizes, process CPU fell 54–67% on the four optimized reads. These paired measurements support the double-side change without attributing every wall-clock difference to the cache.

| Read | Original CPU s | Cached CPU s |
| --- | ---: | ---: |
| GitHub issues | 3.166 | 1.458 |
| Stripe charges | 4.592 | 1.569 |
| HubSpot search | 11.783 | 3.887 |
| Airtable records | 23.116 | 8.770 |

## What scales, and why

1. **Page size is a fixture choice.** Two rows force continuations even in tiny conformance fixtures. Real APIs support larger pages. The page size and traversal limits stay unchanged. Sheets adds one metadata request. REST `/contacts` is unpaginated. Slack history looks for the oldest marker in one joined channel, including the capacity signal at 2,048. Airtable compares two complete traversals, so 2,048 records take 2,048 requests. At the issue's assumed five requests per second, that is about 410 seconds of request budget (205 per pass), well beyond one execution identity. This estimate assumes steady throughput without retries. Page-size redesign needs Tom's decision.

2. **Rebuilding collections on every page is a double implementation cost.** The server retains one derived snapshot per cached operation. It compares ordered SQLite inputs on every call, including effect rows and relevant filter options. This detects direct edits even if the count stays fixed. GitHub reuses decoded issues and comments, Stripe reuses its filtered list and fingerprint, and HubSpot search reuses the matched objects, membership and both digests. Airtable reuses decoded records and recovered IDs while still executing the reservation inserts and checking the high-water mark. The cache trades resident memory for less parsing, sorting and hashing. It does not remove full SQLite scans, cursor lookups, reservation work or adapter verification. Repeated full scans can still mean quadratic local work.

3. **Destination scans are structural adapter costs.** The new GitHub comment targets issue 1 among 1,000 open issues with one existing comment each. Each scan reads 500 issue pages and 1,000 comment pages, including the other issues to detect key reuse. The added comment still fits the target's first page. Two scans plus the POST make 3,001 requests. In general the comment-page count is the sum across issues, with at least one request per issue. Slack starts with 1,000 messages in C-GENERAL and probes three other channels. Sheets starts with 1,000 rows in Appends and checks metadata and the two other target grids. Each uses 503 requests before writing, one POST and 504 afterwards. Each new input row repeats this work. The preflight and verification scans preserve the #38/#39 replay and conflicting-marker guarantees. No adapter changes were made.

4. **HubSpot membership is structural in the modeled wire response.** The unfiltered search sends all member IDs, emails and hashes on every page. At 2,048 contacts it transmits 2,097,152 member entries. The body total rises from 62,276,588 bytes at 1,000 to 262,763,704 at 2,048, about 4.22× for 2.05× the contacts. C-05 uses this evidence to bind results to the snapshot and reject stale or forged objects, including filtered searches. The cache cannot remove these bytes. This modeled evidence says nothing about actual vendor payload sizes.

5. **History growth is structural and unbounded by retention.** The seeded Slack history held 100, 1,000 and 2,048 effects with 15,600, 156,000 and 319,488 payload bytes respectively. The new post took 1,000 effects to 1,001 and 156,155 bytes. The GitHub write finished with 1,001 comment effects and 138,028 payload bytes. Sheets was seeded as cells, so only the new append created a log entry (172 bytes). These are JSON payload lengths excluding SQLite overhead, indexes and keys. Airtable reserved 100, 1,000 and 2,048 distinct IDs even on reads. The broker's separate Airtable marker receipts and HubSpot's per-email binding history also lack retention limits. These runs did not create those bindings. **Tom needs to rule on retention** given replay, historical payload checks and ID reuse. No policy was introduced.

## Verification

With `PYTHONHASHSEED=45`, a separate comparison at 100 rows per scenario hashed the ordered sequence of length-prefixed HTTP response bodies. All 11 digests matched across 919 responses. The fixed seed keeps the existing set-based Sheets metadata order stable across interpreters. A separate direct-edit probe warmed the snapshots, changed stored issues, comments, charges, contacts and Airtable fields in place, and cleared the Airtable ID reservations. Subsequent reads reflected all edits and re-reserved the IDs.

The clean clone used Python 3.12.3, Node 24.22.1, Go 1.23.4 first on PATH and `IPAAS_DRILL_KERNEL` pointing to `boot/vmlinuz-6.8.0-151-generic` under the supplied drill-kernel directory.

All five programs ran unchanged in the clean local clone at `f485aed`. The clone remained clean. Subsequent commits changed only this report.

| Command | Exit | Result |
| --- | ---: | --- |
| `python3 tenant/acceptance.py` | 0 | Tenant acceptance and recovery passed |
| `python3 tenant/reference_suite.py` | 0 | 4/4 workloads on both fixture pairs |
| `python3 tenant/connector_conformance.py` | 0 | 3/3 local contracts and all six library connectors |
| `python3 tenant/controller_acceptance.py` | 0 | Both synthetic tenants passed |
| `python3 tenant/drills.py` | 0 | 7/7 gates, including reboot, restore and workload envelope |

Only the loopback doubles changed at runtime. There is no user-visible change or release-note entry. The connector catalog and contract remain accurate. No live credentials, vendor calls, deployment or publication were involved.
