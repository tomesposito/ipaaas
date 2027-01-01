# Issue #55 · Shared worker decisions

January 1, 2027 · Local checkpoints `0a1183a` and `8f7c75f` on `main`

## Runnable work

[`Engine.runnable_work(db)`](../tenant/engine.py) selects one item without claiming it.
[`serverless/backend.py`](../serverless/backend.py) uses this selection in
`runnable()` before and during the dispatch loop. The order is unchanged.

1. A pending effect can resume when its card exists and its job is live on the same pin. `resume_effect()` and the readiness check share `_pending_effect()`. An approved poll can block a new poll while its own write is ready to resume. The previous serverless check required the job to be eligible for a new run even in this case.
2. The earliest due job in `dispatchable_jobs` runs next.
3. Otherwise, the oldest unclaimed inbox event for a dispatchable job on its current pin runs next.

`dispatch()` still tries `resume_effect()` in its own transaction first. If that finds nothing, `runnable_work(db, pending_checked=True)` selects the due job or event inside the transaction that claims it. The serverless worker still caps each invocation at ten dispatches and preserves a newly recorded pause when an exception propagates.

## Author eligibility

[`Engine.author_candidate(db)`](../tenant/engine.py) returns the first eligible job by ID. A queued build qualifies immediately. Schema drift qualifies only when the job has no patch card for its current pin, the incident matches the job, pin and reason with zero investigations, and the model budget is positive.

The previous serverless query missed the patch-card check and could match an incident with a different reason. `advance()` now checks the same candidates as `wake()`. Under the existing author lock, `wake()` selects again and atomically claims an investigation with the original guarded update. It still checks that the investigation is unused and budget remains. Filtering before selection also lets a later queued build proceed when an earlier drift case is ineligible. No additional VM policy change was needed.

## Policies left in place

- **Expiry was already shared** through `Engine.expire()` in #53. VM dispatch checks even when idle. Serverless `advance()` checks once before testing for work and passes `expiry_checked=True` to dispatch. The worker saves the snapshot even when expiry is the only change. Both paths are unchanged.
- **Rescheduling was intentionally left separate.** The VM uses `Engine.reschedule()` from the current time. [`PersonalEngine.reschedule()`](../serverless/state.py) advances interval schedules from the previous due time and coalesces missed intervals. Both use the daily scheduling rule for daily jobs. This preserves the [documented deployment policy](../serverless/README.md#deployment-evidence-december-15-2026).

## Evidence

The four new [backend tests](../serverless/test_backend.py) run in normal unittest discovery. This suite can exercise the shared engine directly and through the browser worker against the same SQLite state, using the existing local store and job bundles.

- The selector, `runnable()` and `advance()` agree on idle, due, manual inbox and approved work. A separate polling fixture checks that blocking a new poll still permits resumption, while a paused job cannot resume.
- Tests isolate a current patch card with budget and an unused investigation, a spent investigation, zero budget, and mismatched incident pins and reasons. A patch for a previous pin leaves the current incident eligible for one investigation. A queued build proceeds even when an earlier job has no investigation budget.
- A temporary comparison on the same synthetic workspace showed that the `c501285` backend called `wake()` and requested a save for a current patch card. The new worker did neither. A second probe offered eleven items together. The first invocation resumed the approved write, ran the due job, then processed eight inbox events. The next invocation took the remaining event and the third was idle. Both probes ran together and exited 0.

## Working-tree regression

Python 3.12.3, Go 1.23.4 from `$HOME/workspace/tools/go1.23.4/bin` on `PATH`, Node 24.22.1 and
`IPAAS_DRILL_KERNEL=$HOME/workspace/tools/drill-kernel/vmlinuz` (6.8.0-151-generic).
The suites used `TMPDIR=/dev/shm`, loopback fixtures, mock AWS services and networkless QEMU guests. The serverless tests used a temporary virtual environment with the existing requirements installed from cached wheels. All data was synthetic.

| Command | Exit | Result |
| --- | ---: | --- |
| `python3 tenant/acceptance.py` | 0 | Tenant flow, drift, discrepancy and recovery passed |
| `python3 tenant/reference_suite.py` | 0 | 4/4 workloads on each of two fixture pairs |
| `python3 tenant/connector_conformance.py` | 0 | 3/3 contracts, 6/6 pinned recoveries, read-only Stripe pin and six library broker probes passed |
| `tenant/library_conformance.py` via `pinned_library(cache, artifacts)` | 0 (parent) | No standalone entry point. Connector conformance ran the library cases. |
| `python3 tenant/controller_acceptance.py` | 0 | B05_RESULT for both synthetic tenants |
| `python3 tenant/drills.py` | 0 | 7/7 gates passed. One investigation for 101 matching events. Both concurrent dispatches completed and all 20 webhook events drained. |
| `python3 build.py --jobs-only` in `serverless/` | 0 | Original and patch jobs built locally |
| `python3 -m unittest -v` in `serverless/` | 0 | 22/22 tests passed, 18 backend and 4 browser (157.898 s) |

## Help center and handoff

The January 1 [Improved entry](help/release-notes.html) explains the shared rules in plain language. [Use Errand in your browser](help/use-errand-in-your-browser.html) says jobs run on schedule, Jobs shows the next run, and signing out leaves scheduled jobs running. Those statements still apply. The guide does not describe automatic investigations and needed no edit.

All checkpoints remain local for the sweep's clean-clone verification and review. No push, publication or deployment.
