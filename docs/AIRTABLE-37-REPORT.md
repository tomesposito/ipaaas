# Airtable replay protection (C-06, issue #37)

## Findings before changes

At `1cd7d38`, `tenant/sandbox_connectors.py` required a synthetic list version and marker history. Its PATCH included a collection version, expected ID and creation time, and an existing-binding flag for replays. `tenant/recording_doubles.py` reconstructed records from effects, replacement expectations and invalidated overlay chains. It kept historical bindings, checked the snapshot inside the transaction and derived new creation times from the supplied Updated field.

One correction to the issue is that the adapter already checked duplicate matches, current markers, payloads, supersession and reply identities. The missing independent protections were historical evidence and revalidation after traversal. A reply check alone comes too late to prevent a write.

**Verification** · verified against a local double — live untested. All data was synthetic. No vendor accounts, live credentials, Airtable network calls or spend. The live check remains gated under #24.

## What changed

The broker serializes Airtable writes in a tenant vault transaction. It exposes only lookup and insert operations to the adapter. The receipt table is keyed by base/table path and receipt hash. It stores the destination ID, creation time and a digest of Email, Name and Updated. Token rotation leaves these bindings intact. Preview rolls back the transaction.

The adapter checks visible markers and that local history. A replay needs the original data on the same marked record. A changed payload under a new key must have a strictly newer Updated value. The adapter repeats the entire list traversal immediately before acknowledging replays or attempting PATCH, including after a 429 wait. Any observed difference, even to another row or the order of rows, raises the contract conflict `ValueError("Conflicting sandbox effect")`. Ordinary reads also compare two traversals. This costs an extra set of list calls.

Only fresh rows go into one PATCH. It carries `performUpsert` keyed on Email and records containing just `fields`. The four fields are Name, Email, Updated and the configured ErrandEffect text field. The adapter verifies reply fields, identities and the created and updated ID sets. It sends no idempotency header or synthetic preconditions.

The double now serves mutable records directly. It logs each write independently, assigns UTC creation times and preserves them on updates. The list returns records and an optional offset. It supplies no history or collection fingerprint. The original [C-06 report](CONNECTORS-C-06-REPORT.md) describes the earlier fixture. See the updated [contract](CONNECTOR-CONTRACT.md), [catalog](CONNECTORS.md), [manifest](../tenant/workloads/airtable-records-manifest.json) and [Fixed entry](help/release-notes.html).

## Local evidence

The Airtable case in `tenant/connector_conformance.py` changes the stored destination after the first traversal returns. It checks both the recorded HTTP requests and the destination contents.

| Scenario | Result |
| --- | --- |
| Edit | Changing Name alone stopped a newer update and a mixed retry before PATCH. The external edit remained intact. |
| Delete | Removing the matched record stopped both batches. Replaying after another traversal left it absent. |
| Replace | Changing either ID or creation time with the marker and payload intact stopped both batches. |
| Duplicate matches | Two records for one Email blocked the batch, including its unrelated fresh row. |
| Historical replay | An older key for identical data recovered its receipt without writing. Superseded data, changed data under the old key and reuse under another email all conflicted. |
| Mixed batch | A valid retry sent only the fresh row and preserved the current marker. Repeating it sent no PATCH. An edit during Retry-After stopped a second attempt. |

A separate local probe damaged a successful create reply by dropping its created ID. The adapter reported an unverified write. After a broker restart the visible marker recovered the receipt. A second key bound identical data. After clearing the double's effect log and restarting again, the historical receipt still replayed. The destination held one record after two PATCH requests in total. The unfrozen creation clock was independent of the supplied year 2000 business date.

## Limits and IDD candidate

Airtable supplies no atomic condition tying the list to the PATCH. Both passes can omit the same row. A writer can change a row after its last observation, including while later pages are being read. An update can overwrite such a change, a deletion can turn an update into a creation, or a replay can become stale while fresh rows land. Reply verification can detect some mismatches after the effect, but cannot undo them. There is no live exactly-once guarantee.

The local receipt commit and remote effect are separate. An uncertain write needs reconciliation before resuming. A surviving marker can recover a matching receipt. If the marker and local evidence are both lost, the adapter cannot reconstruct that history. Old synthetic overlay fixtures are superseded by fresh fixtures. No historical vendor bindings were imported.

**IDD candidate** · Before live enablement, decide whether the residual concurrent-writer window is acceptable for shared tables. No live-use policy was changed here.

## Full regression

I ran the following commands sequentially from a clean local clone of `98c6d37`, with `~/workspace/tools/go1.23.4/bin` first on PATH (Go 1.23.4), `IPAAS_DRILL_KERNEL=~/workspace/tools/drill-kernel/vmlinuz` and a private temporary directory. The initial sandbox attempt could not bind the loopback server. The complete run used local sockets and networkless QEMU guests. Only documentation and descriptive manifest text changed after the tested commit.

| Command | Exit | Evidence |
| --- | ---: | --- |
| `python3 tenant/acceptance.py` | 0 | Owner flow, discrepancy handling, watchdog and recovery passed. |
| `python3 tenant/reference_suite.py` | 0 | 4/4 workloads passed on each of two fixture pairs. |
| `python3 tenant/connector_conformance.py` | 0 | 3/3 local contracts and all six library connectors passed, including the Airtable cases above. |
| `python3 tenant/controller_acceptance.py` | 0 | Both synthetic tenants completed provisioning and claim. |
| `python3 tenant/drills.py` | 0 | 7/7 gates passed, including handover and restore across two guest boots. |

All changes stayed local on main. Cold Muse review and independent verification remain with the sweep before publication.
