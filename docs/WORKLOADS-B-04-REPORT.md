# B-04 reference workload evidence

On December 4, 2026, all four D-02 workloads passed with both Cedar → Quartz and Birch → Slate. The suite used a fresh local clone of implementation commit `6dcbcbb`, Linux x86-64, Python 3.12.3, Node 24.22.1 and Go 1.23.4. Each case used a new disposable tenant on the reference host with generated credentials and loopback HTTP services. Every ordinary run used its approved Go/WASM pin and recorded zero model calls, author wakes and model cost.

## Results per fixture pair

Each row gives the observed counts for **one pair**. Both pairs produced these counts independently. Rejected counts refer to invalid source rows. A declined owner approval appears separately.

| Workload | Cedar → Quartz | Birch → Slate | Fetched | Accepted | Rejected | Input duplicates | Committed |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1. Scheduled contact sync, complete batch | PASS | PASS | 4 | 2 | 1 | 1 | 2 |
| 2. Webhook contact sync, one accepted notification | PASS | PASS | 4 | 2 | 1 | 1 | 2 |
| 3. Polling contact changes, four polls combined | PASS | PASS | 5 | 3 | 1 | 1 | 3 |
| 4. Stage invoice draft, owner declined | PASS | PASS | 2 | 1 | 1 | 0 | 0 |
| 4. Stage invoice draft, owner approved | PASS | PASS | 2 | 1 | 1 | 0 | 1 |

The first three workloads reuse the pinned contact transform with separate trigger and source bindings. The fourth uses a Go/WASM invoice transform. The two pairs differ at the connector boundary. Cedar returns a `rows` envelope and Quartz receives contact fields including `id` and `email`. Birch returns `items` and Slate receives `reference` and `mailbox`. Invoice fields similarly change from `invoice` and `amount_minor` to `document` and `minor_units`. Each manifest binds both logical roles to the actual pair's `.test` origins. The destination records wire requests and business effects independently of the tenant run registry. Previews left both effect ledgers empty.

## 1. Scheduled contact sync

A due schedule dispatched the tested artifact. It kept the newer of the two records for `a@example.test` (ID 2), accepted ID 3 and rejected the blank email. For the negative control the source declared five records and returned four. The job paused with a completeness discrepancy, held the watermark at `2026-01-03` and issued zero additional destination writes.

## 2. Webhook contact sync

The webhook-only pin had no next scheduled occurrence. An idle dispatch produced zero runs. A sender without owner credentials posted a signed change notification to the existing tenant webhook route. An invalid signature received HTTP 409, the valid delivery received 202 and the registry contained one unclaimed event bound to the expected pin. Replaying the event received 409. Two dispatch attempts then produced one completed run and one destination request carrying IDs 2 and 3.

## 3. Polling checkpoint and resume

The source fixture is an append-only change feed with numbered positions and two records per page. Each scheduled occurrence read after the committed cursor. The broker checked the returned receipt IDs against its submitted effects. The registry stored the receipts, occurrence result and next cursor in one transaction.

| Source request | Fetched | Accepted | Rejected | Input duplicates | Committed | Saved cursor |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `after=0` | 2 | 1 | 0 | 1 | 1 | 2 |
| `after=2` | 2 | 1 | 1 | 0 | 1 | 4 |
| `after=4` | 1 | 1 | 0 | 0 | 1 | 5 |
| `after=5` | 0 | 0 | 0 | 0 | 0 | 5 |

After the first destination write and durable checkpoint, the suite sent SIGKILL to the dispatcher. The watchdog started a worker with a different PID. Its first source request read after position 2. The complete wire log contained IDs 2, 3 and 5 exactly once each, and the three persisted receipt IDs matched the three destination effects. The final empty poll made zero writes. The interruption was at a committed page boundary. The separate B-03 lost-acknowledgement drill covers an interruption after a destination commit with an uncertain acknowledgement.

## 4. Point-of-effect approval and denied operations

The approved operation staged invoice `INV-7` for payee `Supplier-9`, USD 2,750 minor units ($27.50), in the pair's synthetic invoice-draft ledger. The zero-amount input failed validation. The suite read the material parameters from the waiting card on the authenticated owner's Chat screen.

| Attempt per pair | Observed result |
| --- | --- |
| Standing write control | One permitted contact write reached the same destination origin. The broker denied a standing draft grant, payment, delete and send. |
| Owner declined the first occurrence | The run recorded zero commits. The broker refused the rejected grant. |
| Second occurrence awaiting a decision | The broker refused the waiting grant. The destination still contained only the control write. |
| Owner approved the displayed draft | The owner endpoint returned 303. A second approval returned 409. Changing the amount to 2,751 minor units or the payee to Supplier-10 at egress failed and left the grant usable for the original draft. |
| Exact dispatch followed by grant replay | The destination recorded exactly one displayed draft. The broker refused reuse and the next dispatch produced zero further writes. |

The only non-preview writes received were the permitted contact control and the approved draft. Neither destination can move funds.

## Reproduction and scope

From the repository root, run `python3 tenant/reference_suite.py`. The README lists the system prerequisites. The suite preconfigures and previews the reference jobs, then promotes them through the tenant's existing test and pin cards. The B-02 gate separately exercises creation through Chat. The tests use disposable local tenants and do not provision cloud infrastructure.

Clean-copy verification used `git clone --no-local --branch main` from the local repository. The checkout reported no tracked or untracked changes before execution. Temporary build caches and tenant state lived outside the clone. A second suite run with Go explicitly on PATH reproduced all eight passes.

| Command from clean checkout | Exit code | Observed result |
| --- | ---: | --- |
| `python3 tenant/reference_suite.py` | 0 | 4/4 workloads on each of two pairs, eight passing cases |
| `python3 tenant/acceptance.py` | 0 | HTTP owner flow, offline schedule, drift and re-pin, completeness hold and watchdog recovery passed |
| `python3 tenant/drills.py` | 0 | 7/7 passed, including handover, denied operation, lost acknowledgement, reboot, restore, model-off and workload envelope |

The storage gates used the documented QEMU fallback with two networkless guest boots. An earlier development-tree drill invocation exited 1 (6/7) when its parent and restarted child loaded different schema revisions during editing. The clean checkout's reboot drill passed against a single revision.

No new product decisions surfaced. The vendor schemas, page size, invoice values and draft destination are synthetic test fixtures.
