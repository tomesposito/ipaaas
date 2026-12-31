# Issue #53 · Approval expiry on both editions

December 31, 2026 · Local code and test checkpoint `9ae1878`

## Shared transition

[`Engine.expire(now=None)`](../tenant/engine.py) uses one cutoff and one
`BEGIN IMMEDIATE` transaction. It first marks a run `expired` only if its
status is `awaiting approval` and a waiting effect card for the same job and
checkpoint occurrence has reached its deadline (`expiry <= now`). It then
expires all waiting effect cards at or past that cutoff. The return value
counts runs. Other card types and run statuses keep their existing behavior.

- On the VM, [`watchdog.worker()`](../tenant/watchdog.py) calls
  `Engine.dispatch()` every cycle. Dispatch checks expiry before resuming
  approved work or looking for a due job. An idle cycle can therefore
  release a polling job that its own waiting run kept out of `dispatchable_jobs`.
- [`serverless/backend.py`](../serverless/backend.py) calls
  `workspace.expire()` at the start of `advance()`. The run count still
  triggers a snapshot save when expiry is the only work. The batch calls
  `dispatch(expiry_checked=True)` to keep one expiry check per invocation.

The VM watchdog can load a retained engine for existing pins. Keeping the
call inside dispatch preserves that interface. A retained pre-fix engine
continues to run its original code. This change does not migrate pins.

## Pending work and checkpoints

While a decision is outstanding, the rows and cursor live in the card's
checkpoint. Only `resolve(..., "approve")` inserts a `pending` row, in the
same transaction that marks the run `approved`. `resume_effect()` takes its
work from `pending` and deletes the row when claiming the run. An unanswered
approval has no row to resume or remove. Expiry leaves the watermark and
receipts alone. The next poll reads from the same cursor.

## Evidence

- Before the fix, the new [polling probe](../tenant/reference_suite.py)
  timed out waiting for the VM worker to expire the run (exit 1). On both
  fixture pairs, an idle cycle now preserves a fresh approval, then closes
  the overdue card and run without a decision. A late approval is refused.
  There are no pending rows, receipts or writes before the next poll, which
  reads from cursor zero again. The invoice probe checks that approval
  queues the right card, resumption consumes it and exactly one draft lands.
- [The serverless tick test](../serverless/test_backend.py) reloads the saved
  snapshot at the one-hour boundary. Only the older of two occurrences of
  the same job expires. An overdue plan card stays waiting. The newer
  occurrence completes after approval.
- A separate temporary SQLite probe forced the card update to abort and
  verified that the run update rolled back. With the fault removed, the
  same cutoff expired two matching runs and zero on retry. It left a run
  with the same occurrence on another job alone, along with a later
  occurrence, approved and completed runs, and non-effect cards (exit 0).

## Working-tree regression

Python 3.12.3, Go 1.23.4 first on `PATH`, Node 24.22.1 and
`IPAAS_DRILL_KERNEL=$HOME/workspace/tools/drill-kernel/vmlinuz`
(6.8.0-151-generic). The serverless suite used a temporary virtual
environment with the repository's existing requirements from the local
package cache. All data was synthetic. Tests used loopback fixtures,
mock AWS services and networkless guests.

| Command | Exit | Result |
| --- | ---: | --- |
| `python3 tenant/acceptance.py` | 0 | Tenant acceptance and recovery |
| `python3 tenant/reference_suite.py` | 0 | 4/4 workloads on each of two pairs |
| `python3 tenant/connector_conformance.py` | 0 | 3/3 contracts, 6/6 pinned recoveries, read-only Stripe pin and six broker probes |
| `python3 tenant/controller_acceptance.py` | 0 | Both synthetic tenants |
| `python3 tenant/drills.py` | 0 | 7/7 gates |
| `<venv>/bin/python serverless/build.py --jobs-only` | 0 | Both local job variants built |
| `python3 -m unittest discover -s serverless -v` | 0 | 14/14 tests, including 10 backend and 4 browser tests |

An earlier serverless run exited 1 because I edited the runtime files
between the two pins in the stale-deletion test. Recomputing the fixture
pins with each version reproduced both values. The complete rerun above
used unchanged runtime files.

## Help center

The December 31 [Fixed entry](help/release-notes.html) describes the
timeout on every edition. [Approve a run](help/approve-a-run.html) previously
said the job stayed paused until the owner decided. It now explains the
one-hour limit for a single write and that an unanswered request makes
no write. I also checked [Create a job](help/create-a-job.html),
[Read a failure](help/read-a-failure.html) and
[Use Errand in your browser](help/use-errand-in-your-browser.html).
No other approval timeout wording needed correction.
