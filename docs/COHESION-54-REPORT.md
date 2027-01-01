# Issue #54 · Distinguishing a stopped write from a lost reply

January 1, 2027 · Local checkpoints on main

## What a failed run means

[Failure in broker.py](../tenant/broker.py) holds the three labels and tracks evidence for one logical request across rows and retries.

| Run status and job incident | Evidence | Jobs banner |
| --- | --- | --- |
| `not attempted` | Preparation stopped before the write, or local validation, credentials, grants or approval prevented the request. | Failed |
| `failed safely` | A read failed on the wire, a connection failed before send, or the destination explicitly rejected the write without committing it. | Failed |
| `effect unknown` | A write may have reached the destination and the outcome cannot be verified. | Effect unknown — outcome not confirmed |

`Broker.request()` attaches `failure_status` to the original exception. This preserves existing callers’ handling of permission, validation, transport and throttling errors without matching message text. The broker connects before sending, distinguishes read-only requests (including HubSpot’s POST search) from writes, and treats a first explicit HTTP 4xx rejection as safe except for a timeout (408). A later rejection cannot clear uncertainty about an earlier write in the same batch.

[Engine.dispatch() and resume_effect()](../tenant/engine.py) start with no attempted write. At the write call they conservatively allow for lost replies, using the broker’s evidence on exceptions. Both persist one status for the run and the paused job. Resumption still propagates the exception after recording the failure. The separate schema drift and completeness paths are unchanged. [Watchdog recovery](../tenant/watchdog.py) retains the conservative treatment of interrupted claims and mismatched journals. There is no new durable phase marker for process death.

[The Jobs banner](../tenant/app.py) uses the shared unknown label through the watchdog. A compatibility fallback preserves that label for retained brokers predating #54. Loading the current service with `pinned_service.py` and the runtime from `c8c0ac3` passed (`app.py --help`, exit 0). Older pinned engines keep their original behavior.

## Pause and recovery

The [solution design](AGENTIC-IPAAS-SOLUTION-DESIGN-v1.md) distinguishes failed safely from effect unknown in F07 and S-02, stops automatic replay for uncertain writes, and allows deterministic backoff for transient errors. F02 requires refusal or approval for unclassified operations. Neither the design nor the [connector contract](CONNECTOR-CONTRACT.md#failure-handling) directs automatic resumption after a terminal refusal. Existing pauses, bounded retries and checkpoint retention remain in place. No worker policy or approval changes were made.

[Read a failure](help/read-a-failure.html) now explains each label and corrects the claim that Effect unknown appears only in Chat. The [Fixed entry](help/release-notes.html) describes a job stopping before sending anything.

## Evidence

- [Serverless backend tests](../serverless/test_backend.py) exercise the shared engine through the saved workspace. After scheduled revocation only the source GET reached the wire. Revoking after approval left one run not attempted and its sibling awaiting approval. A read exception stopped before writing. A refused connection on resumption failed safely. Dropping the reply after two committed rows produced effect unknown. The tests check the run, paused incident, watermark, destination count and rendered Jobs banner.
- [The lost acknowledgement drill](../tenant/drills.py) now checks both run and job. The damaged receipt and pinned recovery probes still require uncertainty, including Stripe’s lost reply on resumption. The installation crash-effect assertion was left unchanged.
- One [Stripe approval assertion](../tenant/connector_conformance.py) encoded the bug. The only write of that occurrence received an explicit 409 conflict. The earlier item remained intact. The test now requires failed safely for both run and job, and still checks that the spent approval cannot be reused.

## Working-tree regression

Python 3.12.3, Go 1.23.4 first on PATH, Node 24.22.1 and `IPAAS_DRILL_KERNEL=$HOME/workspace/tools/drill-kernel/vmlinuz`. Serverless used the repository’s existing requirements installed from cached wheels in a temporary virtual environment. All test data was synthetic, with loopback fixtures, mock AWS services and networkless guests.

| Command | Exit | Result |
| --- | ---: | --- |
| `python3 tenant/acceptance.py` | 0 | Tenant acceptance, drift, discrepancy and recovery passed |
| `python3 tenant/reference_suite.py` | 0 | 4/4 workloads on 2 pairs each |
| `python3 tenant/connector_conformance.py` | 0 | 3/3 local connector contracts, 6/6 pinned recoveries, read-only Stripe pin and all six library broker probes passed |
| `tenant/library_conformance.py` via `pinned_library(cache, artifacts)` | 0 (parent process) | GitHub, Slack, Sheets, Stripe, HubSpot and Airtable recovery passed. No standalone entry point. |
| `python3 tenant/drills.py` | 0 | 7/7 gates passed |
| `<venv>/bin/python serverless/build.py --jobs-only` | 0 | Both bundled jobs built |
| `python3 tenant/controller_acceptance.py` | 0 | B05_RESULT for both synthetic tenants |
| `<venv>/bin/python3 -m unittest discover -s serverless -v` | 0 | 18/18 tests passed, 14 backend and 4 browser. Initial run 133.091 s, final rerun 93.686 s. |

Earlier environment failures all exited 1. The first controller attempt exhausted temporary space and the first drills attempt lacked loopback socket permission (0/7). The second controller attempt could not load QEMU’s TCG module. The second drills attempt (5/7) encountered that module error and a guest shell permission error. A third controller attempt hit the same shell permission problem. The passing runs used system guest tools and QEMU, local socket permission and `TMPDIR=/dev/shm`. No regression gate or timeout was relaxed.

## Local scope

The run was registered as `ipaaas-issue54` (codex, main) at startup. The clean base `c8c0ac3` had tree `b481309cb7b3a0045f64520d993bdf0fbf13ed13`, matching the brief’s recorded remote tree. No Git remote was configured and no live credentials were used, so the remote tip was not independently reverified. No push, publication or deployment.
