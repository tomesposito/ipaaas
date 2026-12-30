# Issue #46 · Rejected drafts in serverless workspaces

December 30, 2026 · Local synthetic data and in-memory storage only

## Snapshot measurements

I used a disposable `Store` with the in-memory table from `serverless/test_backend.py`, a 300-second interval and the local fixture broker. Each iteration called `workspace.resolve(workspace.ask(ASK), "reject")`. I saved every 100 rejections, then after each rejection once within 22,000 bytes of the cap. Sizes below are compressed database bytes plus the 12-byte nonce and 16-byte authentication tag. Random identifiers and timestamps vary between runs.

| Rejected plans | Before (bytes) | After (bytes) |
| ---: | ---: | ---: |
| 0 | 2,182 | 2,182 |
| 100 | 20,097 | 2,410 |
| 1,000 | 174,031 | 2,412 |
| 2,000 | 347,760 | 2,429 |
| 2,100 | 364,847 | 2,417 |
| 2,500 | Blocked | 2,435 |

Before the fix at `accdd55`, the last successful save held 2,123 unpinned drafts at 368,540 bytes, **172.6 bytes per draft** above baseline on average. Rejection 2,124 reached 368,664 bytes and failed the 368,640-byte limit. After reloading, changing an unrelated tenant field and calling the old `trim_history` still left 369,190 bytes. The save failed again. A refused write never replaces the last committed snapshot.

After the fix, all 25 batch saves measured **2,402–2,443 bytes**. The net increase from the empty workspace averaged **0.10 bytes per draft**, with only 25 bytes of growth between 100 and 2,500 rejections. The unrelated change saved at 3,228 bytes.

## Recovery and scope

In a separate run the old store saved 2,117 rejected drafts, no pins, at 368,598 bytes. Connecting the synthetic CRM reached 368,751 bytes and failed. Retrying from that same stored revision with the fixed code saved at 5,013 bytes. Reloading confirmed the connection and zero jobs and cards.

The worker skips idle workspaces. Compaction therefore runs in `Store.save` before packing on both web and worker writes. It drops only abandoned, unpinned jobs with no waiting or effect cards, clears the deleted SQLite content so free pages compress, and reuses the existing version cleanup. A waiting card protects the entire draft, even if the job is marked abandoned. Pinned jobs and the conditional write guard are unchanged.

The next ordinary write recovers space occupied by rejected drafts. No recovery UI or IDD is needed for this case. Workspaces whose retained data alone exceeds the limit can still fail a save. The deletion screen is unchanged. Chat previously displayed rejected cards, so the Create a job and Approve a run guides and the December 30 Fixed entry describe their removal.

Deployment remains separate. The serverless execution digest includes `state.py`. The existing deployment check can refuse incompatible pins or pending version approvals. No deployment or publication was attempted.

## Working-tree checks

The new bounded-size and recovery tests failed before the fix. The recovery test seeds an oversized legacy snapshot under a temporary limit, then restores the production limit before connecting the fixture. The separate recovery probe above used the production limit throughout.

| Command | Exit | Result |
| --- | ---: | --- |
| `python3 serverless/test_backend.py -v` | 0 | 9/9, including 2,500 rejections, recovery and waiting approvals |
| `python3 serverless/test_browser.py` | 0 | 4/4 |
| `python3 tenant/acceptance.py` | 0 | Tenant acceptance and recovery |
| `python3 tenant/reference_suite.py` | 0 | 4/4 workloads on both fixture pairs |
| `python3 tenant/connector_conformance.py` | 0 | 3/3 contracts and six library connectors |
| `python3 tenant/controller_acceptance.py` | 0 | Both synthetic tenants |
| `python3 tenant/drills.py` | 0 | 7/7 gates |

These checks used Python 3.12.3, Go 1.23.4, cached Python packages and the supplied 6.8.0-151 drill kernel. Clean-clone verification remains with the sweep.
