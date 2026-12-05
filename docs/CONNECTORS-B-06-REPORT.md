# Errand B-06 connector conformance

All three B-06 connectors passed conformance in a clean checkout on December 5, 2026. Tenant acceptance, all eight reference-workload cases and all seven B-03 gates passed in the same checkout. The harness exercised the generic REST/webhook, Slack-style directory and Stripe test-mode invoice-item adapters through the tenant broker using the B-04 Go/WASM workloads, pin promotion and owner cards. The repository's `docs/CONNECTOR-CONTRACT.md` names the fixture maintainers and defines the operations, credentials, receipts and failure handling.

## Observed connector behavior

| Case | Wire and tenant evidence |
| --- | --- |
| REST scheduled sync | Four source contacts yielded two webhook events. The workload rejected one blank email and removed one duplicate. A subsequent response declared five records and delivered four. The job paused at its previous watermark, `2026-01-03`, with two ledger entries. |
| REST polling and restart | The harness killed the worker after its first durable checkpoint. The replacement read after cursor 2. The four saved cursors were 2, 4, 5 and 5. The destination held exactly three contact updates, with receipt IDs matching the registry. |
| REST uncertain acknowledgement | The double committed the first event, then returned a mismatched receipt. Dispatch paused with an empty receipt table and no watermark. An identical replay returned the existing receipt. Reusing its key with a changed name returned a conflict and preserved the original payload. |
| Slack directory | A signed webhook triggered one pinned sync. The first `users.list` request returned two members and a cursor. The second completed the four-member traversal. The double refused a missing scope, expiry and superseded bearers. Explicit rotation and re-enrollment restored access. A repeated cursor paused a later traversal before it could send another contact event. |
| Stripe invoice item | Rejection produced zero dispatch requests. The authenticated owner saw the exact invoice, payee, currency and amount. Standing authority, pending or expired approval, another job or pin, altered parameters and a consumed card all failed at the broker. Two separate approvals of the identical USD 27.50 draft produced two acknowledged requests, one business receipt ID and one durable invoice item. A third approval with a changed amount reached the double, conflicted and left the original item intact. |

The suite inspects recorded methods, paths, bodies, content types, idempotency keys and durable effects separately from tenant results. Build previews produced zero durable effects. All five cases checked the run pin, artifact and zero cost, model calls and author wakes.

## Verification

From the repository root, run the commands below with the Linux, Go/WASM and guest-storage prerequisites in `README.md`.

```sh
python3 tenant/connector_conformance.py
python3 tenant/acceptance.py
python3 tenant/reference_suite.py
python3 tenant/drills.py
```

| Command | Exit | Result |
| --- | ---: | --- |
| `tenant/connector_conformance.py` | 0 | Five cases passed across three connectors. |
| `tenant/acceptance.py` | 0 | HTTP authoring, offline dispatch, drift, completeness hold, fencing and watchdog recovery passed. |
| `tenant/reference_suite.py` | 0 | All four workloads passed on both reference pairs, eight cases total. |
| `tenant/drills.py` | 0 | 7/7 passed, including two networkless guest boots for handover and encrypted restore. |

The clean local verification checkout was implementation commit `dbf8e40` on x86-64 Linux, with Python 3.12.3, Go 1.23.4 and Node 24.22.1. The test processes started with only PATH, locale, a temporary directory and the drill kernel path in their environment.

On this host, the storage drill uses QEMU 8.2.2 with Ubuntu's 6.8.0-31-generic kernel and networking disabled. An initial drill run reported 5/7 while the emulator lacked its TCG module. The module and firmware were supplied from temporary Ubuntu package extracts. To reuse those files during this boot, set the following before running the commands above.

```sh
export PATH="/tmp/b06-deps/bin:$HOME/workspace/tools/go1.23.4/bin:$PATH"
export IPAAS_DRILL_KERNEL=/tmp/b06-deps/kernel/boot/vmlinuz-6.8.0-31-generic
export TMPDIR=/var/tmp
```

A separate conformance run under `strace -f -e trace=connect` also passed. Across the harness and its children, all 88 IPv4 connection attempts targeted `127.0.0.1`. The remaining 22 attempts used local Unix sockets. A scan of added implementation and documentation lines found no external HTTP URL, vendor hostname, vendor-token literal or private-key marker.

## Scope

The broker generated every connector credential in a disposable tenant and routed requests to a numeric loopback pin. The Slack fixture models bearer scope, expiry, rotation and revocation. The Stripe fixture models a pending test invoice item. Vendor interoperability, hosted OAuth and actual payment processing were outside this run. There were no vendor account registrations, live credentials, vendor network calls or spend. New bindings are exercised through pinned test manifests. The tenant UI and authoring grammar retain their existing scope.
