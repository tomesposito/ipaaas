# Issue #61 · Airtable waits under supervision

January 1, 2027 · Local checkpoints on `main` from `0b435f1`

## Design and outcomes

I chose design 1, progress during the wait (`d95954d`). Airtable's usual
30-second delay is as long as the entire heartbeat timeout. Even a fresh
heartbeat would leave no time for the retry if the worker slept once.

The [worker](../tenant/watchdog.py) gives the [broker](../tenant/broker.py)
a callback that touches `worker-alive`, updates the worker deadline and
returns a safe sleep interval of one third of `HEARTBEAT_TIMEOUT`. The
broker attaches it only to Airtable throttles. The execution identity still
expires 60 seconds after session creation. The broker continues checking
the original expiry on every wire attempt.

- **One 30-second delay.** If the full delay leaves time in the session,
  the worker reports progress immediately, sleeps three times for ten
  seconds each and reports progress after each sleep. It rereads the
  records before retrying the PATCH. A changed table still stops the write.
- **Two 30-second delays.** The first wait consumes at least half the
  session. A second full delay would reach or pass expiry, so the second
  429 surfaces as `Throttled` immediately. There is no second wait, third
  PATCH or session renewal. The engine records `failed safely` and pauses
  the job with its checkpoint intact.
- **Stalled worker.** No thread publishes progress in the background.
  Outside the bounded wait, the worker touches the file only after
  dispatch returns. The supervisor still terminates a worker on the first
  poll more than 30 seconds after its last heartbeat or startup, whichever
  is later.

All six adapters now call [`Throttled.wait()`](../tenant/sandbox_connectors.py).
The remaining delay must fit strictly inside the deadline before sleeping.
A late wake that uses up the budget raises the original throttle before
further progress or another attempt. The other five connectors keep their
single sleep and the earlier of the worker and session deadlines. Only
`Throttled` from the wire call enters the retry loop. Airtable keeps its
three-attempt limit and its `before_attempt` revalidation outside the catch.

## Evidence

The [#60 read case](../tenant/connector_conformance.py) still starts with
five seconds left on the worker deadline and completes after the full
30 seconds. It now supplies a progress callback and requires sleeps of
10, 10 and 10 seconds with reports at 0, 10, 20 and 30. The previous
assertion required one uninterrupted sleep. With a finite deadline and
no callback the same request now surfaces `Throttled` without sleeping.
An ordinary unsupervised broker has no worker deadline and still enforces
the session limit.

The broker probes also cover two consecutive 30-second PATCH refusals,
a wake at expiry, three short-delay refusals, a conflicting edit during
the wait and a Slack throttle with the callback installed. In a separate
local run with simulated time, I completed a pinned Airtable job, added
a second record and armed two 429s. The next dispatch made exactly two
PATCH attempts and slept for 30 seconds total. It paused as `failed safely`.
The prior receipts, watermark and destination effects were unchanged.

[`supervised_airtable`](../tenant/library_conformance.py) (`1e3b777`) runs a
pinned job in a child process against the recording double. The worker
clock, sleeps and supervisor timing run at 10× speed. The HTTP header
remains `Retry-After: 30`. The test observes multiple new `worker-alive`
timestamps between PATCHes, two intervening GETs, at least 30 seconds of
scaled run time, one new effect and a completed checkpoint. The same
worker then blocks in its next dispatch. The test requires a stale
heartbeat and termination by the supervisor with `SIGTERM`. The extracted
monitor loop and cleanup match the syntax tree at `0b435f1`. The existing
acceptance test separately verifies replacement after an external kill.

Two additional local checks used simulated time. Across 3,675 combinations
of connector, deadline, delay, late wake and wire outcomes, GitHub, Slack,
Sheets, Stripe reads and HubSpot produced the same attempts, sleeps and
results as `0b435f1`. All 4,636 combinations of 0–60 whole seconds left
and 0–75 seconds requested either slept the full delay or refused it up
front when it would leave no time for a retry.

## Working-tree regression

The runs used Python 3.12.3, Go 1.23.4 and Node 24.22.1 with synthetic data,
loopback recording doubles and networkless guests. After the reboot I
restored QEMU and the guest tools from the VM's local package cache.
For controller acceptance and drills I set `IPAAS_DRILL_KERNEL` to the
supplied `vmlinuz-6.8.0-151-generic`.

| Command | Exit | Result |
| --- | --- | --- |
| `python3 tenant/acceptance.py` | 0 | Scheduled run, drift, discrepancy, fencing, worker replacement and recovery passed |
| `python3 tenant/reference_suite.py` | 0 | 4/4 on Cedar / Quartz and 4/4 on Birch / Slate |
| `python3 tenant/connector_conformance.py` | 0 | 3/3 local contracts, 6/6 pinned recoveries, the read-only Stripe pin, all six library broker probes and the supervised Airtable case passed |
| `python3 tenant/controller_acceptance.py` | 0 | Both synthetic tenants passed, including recovery from the deliberately failed loopback check on the second tenant |
| `python3 tenant/drills.py` | 0 | 7/7 gates passed on the first run, including handover, reboot, restore, model-off and workload envelope |

The guest-copy permission problem did not recur. No `TMPDIR` override
was needed. The [January 1 release notes](help/release-notes.html) include
a Fixed entry. No knowledge base article changed. The checkpoints remain
local for independent review and clean-clone verification by the sweep.
