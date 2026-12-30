# Issue #44 · Rate limits and retry deadlines

December 30, 2026 · Verified against a local double built from the vendor's published API — live interoperability untested.

## Failure and fix

Slack, Google Sheets, Stripe reads and HubSpot capped waits at two seconds. The one-second fixtures hid the defect. GitHub rate limits took the generic refusal or credential path. Counting refusals alone could let an early retry succeed even while a rate window was still full.

The [broker](../tenant/broker.py) now supplies the original 60-second identity expiry and, when supervised, uses the earlier of that expiry and the [worker's 30-second heartbeat deadline](../tenant/watchdog.py). Both limits are unchanged. Time already spent on other requests, pages and waits counts against the remaining time.

The [adapters](../tenant/sandbox_connectors.py) allow three attempts per request. The shared `Throttled.wait()` method checks the remaining time, sleeps for the full delay if it fits and checks the deadline again on waking. A delay that would reach or exceed the deadline stops the request immediately. The third refusal also stops it without another sleep. Both paths preserve the full `retry_after` on `Throttled`.

For GitHub, the broker checks HTTP 403 and 429 before its general credential check. `github_retry_after` recognizes 429, a 403 with integer `Retry-After`, or a 403 whose JSON `message` starts with a recognized primary or secondary rate-limit message. Other 403s raise `PermissionError`. The [double](../tenant/recording_doubles.py) sends status, an optional HTTP header and a JSON message. The adapter never reads the fixture's counters. `github_send` retries the refused page or POST, including calls made during marker checks.

## Evidence

The [conformance cases](../tenant/connector_conformance.py) run through broker sessions and loopback HTTP. They record requested sleeps and advance simulated clocks for the deadline and window cases.

| Case | Observed result |
| --- | --- |
| Before the fixes | Against the new doubles, each of the four old adapters recorded `[2, 2]` for two seven-second waits and failed its new assertion. The old GitHub path raised `PermissionError` on the first rate-limited 403. |
| Slack post and Sheets append | Each recorded `[7, 7]` and wrote once on attempt three. Previews consumed no quota. Sustained refusals recorded `[1, 1]` and raised `Throttled(1)`. |
| Stripe charges and HubSpot contacts | Each recorded `[7, 7]` and completed the read. Persistent limits on Stripe invoices and HubSpot search stopped after three attempts. No extra HubSpot upsert occurred. |
| GitHub reads | A 403 with a five-second delay retried successfully. Three 403s with a header and three 429s each repeated the same first page, waited `[6, 6]` and surfaced `Throttled(6)`. |
| GitHub writes | A 429 on issue creation and a 403 on a comment each led to one four-second wait, an identical POST and exactly one new effect. |
| GitHub without a delay | A rate-limit 403 identified by either message shape and a 429 surfaced `Throttled(60)` without sleeping. A permission 403 and a rejected credential each failed immediately. |
| Stripe rolling window | Two admissions per ten seconds. Hits at 97 and 100 expired separately at 107 and 110. The recorded waits were `[7, 3]`. The five request cursors were initial, `ch_2`, `ch_2`, `ch_4`, `ch_4`. All five charges returned once in order. |
| Oversized wait on a continuation | A 75-second window stopped the Stripe read at `ch_2` with `Throttled(75)`. No sleep, next page or partial result followed. |
| Slack write deadlines | A 75-second wait recorded `[]`. Two 30-second delays recorded only `[30]`. A seven-second delay with five seconds left on the heartbeat recorded `[]`. Each surfaced its full delay and the stored message count stayed at three. |

Separate local probes checked the worker's deadline handoff, a second request 58 seconds into an identity and a late wake after expiry. None sent a retry. Reopening a pre-change fixture created the new tables, retained an armed failure and allowed GitHub and Stripe reads without re-enrollment.

## Clean-clone regression

The local clone at `5e627f3` contains all code and conformance changes. The run used Python 3.12.3, Go 1.23.4, Node 24.22.1, the supplied drill kernel and a private temporary directory on the workspace volume.

| Command from the clone root | Exit | Result |
| --- | ---: | --- |
| `python3 tenant/acceptance.py` | 0 | Tenant acceptance and watchdog recovery passed |
| `python3 tenant/reference_suite.py` | 0 | 4/4 workloads passed on each of two fixture pairs |
| `python3 tenant/connector_conformance.py` | 0 | 3/3 local contracts and all six library connectors passed |
| `python3 tenant/controller_acceptance.py` | 0 | Both synthetic tenants passed, including recovery after a failed loopback check |
| `python3 tenant/drills.py` | 0 | 7/7 gates passed, including reboot, restore and workload capacity |

The clone remained clean after all five commands. Its `tenant` tree matches the final local implementation. Only documentation and help changed after `5e627f3`.

## Limits and handoff

- The GitHub model covers integer delay seconds and selected English error messages. With no usable delay it uses a conservative one-minute fallback that cannot fit the current session. Header-only reset calculations, other message variants, live quotas and vendor-specific concurrency rules remain untested. The Stripe window is a configurable local model.
- A request rejected for rate limiting has no destination effect. Earlier successful writes are independent, and a failure during verification can still leave an uncertain write. The dispatcher's existing reconciliation behavior and Stripe invoice-item staging are unchanged.
- **#61** remains open for Airtable's 30-second cooldown and execution limits. The Airtable retry path is unchanged. **#45** still covers traversal cost with `PAGE_SIZE=2`. **#60** still covers the separate retry loops. Only the wait and deadline check are shared across the five adapters in this fix.

The [contract](CONNECTOR-CONTRACT.md), [catalog](CONNECTORS.md) and [December 30 Fixed entry](help/release-notes.html) describe the change. All data and credentials were synthetic. No vendor calls, deployment or spend occurred. Muse's cold review, independent clean-clone verification, publication, remote tree comparison, issue closure and sweep-state update remain with the sweep.
