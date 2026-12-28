# Issue 36 · HubSpot replay and vendor timestamps

December 28, 2026 (Central time) · Local `main` from `71d4322`

Errand now requests the property it needs to recognize a saved contact update and accepts the modification time assigned by the destination. Verification used synthetic data and local recording doubles only. No vendor accounts, live credentials, vendor network calls or spend were involved. Live HubSpot verification belongs to the issue #24 sandbox step with Tom's accounts.

## Requests, replies and bindings

- Contact lists and searches, including filtered searches, request `errand_effect`. The double rejects the old property list and a contact list request without properties. Contacts Errand hasn't written can still lack a marker. Company requests are unchanged.
- Batch upserts send only `email`, `firstname`, `lastname` and `errand_effect` as properties. The double takes one UTC clock reading per batch, with millisecond precision. Each new binding stores that time as `hs_lastmodifieddate`. The reply and subsequent lists and searches return it as both `updatedAt` and `hs_lastmodifieddate`. Revalidating an existing binding leaves the contact's time intact.
- The adapter requires `COMPLETE`, one result per input, a canonical `updatedAt` and exact agreement on all four writable properties. A returned `hs_lastmodifieddate` must agree with the reply's own time. Positive decimal ID validation and all four ownership checks remain in place, covering the selected ID, its holder, the pinned snapshot and other results in the batch.
- The adapter and double use the same projection for payload comparisons and history digests. It contains only email and the two names. Each history entry keeps its vendor time separately for ordering, with insertion order breaking ties. Snapshot fingerprints still cover whole objects, including their times.

## Supersession and the local guarantee

A different payload under a new key requires the offered source `updated_at` to be strictly later than the selected contact's current `hs_lastmodifieddate`. For a seeded contact this is the destination fixture time. After a write it is the double's vendor time. The adapter compares parsed instants and rejects an equal or older change before any upsert. A new key for identical data still needs a binding. A superseded key cannot restore an old value.

This rule needs no saved source timestamp. It can reject an update later than the previous source event if it still predates the vendor write. Ordering successive source events independently of the destination clock would require a separate decision and connector-owned source state.

The source time stays out of the upsert. To keep the check valid until commit, the double rechecks the search snapshot inside the transaction, following the local Airtable pattern. The new `errand_collection_version` precondition carries the pinned version. Any intervening collection change, even to an unrelated contact, causes a conflict before any input lands. The double also refuses a backwards vendor clock that would hide a new binding behind an earlier write.

The receipt guarantee is verified against the double's modeled surface. HubSpot does not provide the snapshot fields (`collection_version`, `collection_members`, `result_version`), `search_capped`, the upsert precondition, `errand_effect_history` or the `errand_require_existing` flag for mixed batches. Live use would keep binding history in connector-owned state. The live equivalent of the snapshot and transaction checks remains unverified.

## Local evidence

The `hubspot_connector` case in `tenant/connector_conformance.py` controls the double's clock independently of the offered rows. The fixture stores full properties and builds history from them on each read. There were no precomputed digests to migrate. The test independently hashes just the three contact fields. The injected `gate-2` binding now has a May 3 vendor stamp so that it still supersedes `gate-1`. The equal-stamp case keeps the clock fixed across both bindings.

| Check | Observed result |
| --- | --- |
| Recorded requests and replay | Three contacts took one upsert POST. Every list page and every recorded replay search requested `errand_effect`. The next read showed January 8 at 12:00:00.123 UTC, different from all three source times. Replay returned the original receipts with zero additional upserts. |
| Vendor time boundary | A January 20 source row landed at noon UTC. Changes dated 11:59:59 and 12:00:00.000 that day both failed before upsert. The January 21 change succeeded. |
| Altered replies | Changing each writable field in turn or dropping the UTC suffix from both reply timestamps produced `Unverified HubSpot upsert`. Each retry recovered the committed write without another POST. |
| History and races | A historical replay succeeded with a different source time and unchanged data. Its mixed-batch replay preserved the current vendor time. A disappearing binding, supersession during dispatch, a new contact appearing after search and a backwards clock each prevented the batch from landing. |
| Issue #35 | All cases passed. The only changed expectations were the saved times for the June 4 change on ID 980 and the June 3 first binding on ID 1000. Both now assert June 5 at noon UTC. Duplicate selection, stale and equal-time refusals, replay counts, malformed stamps and filtered fallback still passed. |

A separate local probe used the double's unfrozen UTC clock. The double rejected an input containing the system property. The adapter accepted a reply with just the writable properties alongside the ID and canonical `updatedAt`. List and search returned that same time. Replay and two stale attempts left the upsert count at one.

Twelve additional synthetic preview probes altered the status, result count, ID type or value, ID ownership, property set or vendor times. All raised `Unverified HubSpot upsert` and left zero effects.

## Full regression

The suites ran sequentially from the repository root starting at `d4b1749`, with `~/workspace/tools/go1.23.4/bin` first on `PATH` (Go 1.23.4), `IPAAS_DRILL_KERNEL` set to the file `~/workspace/tools/drill-kernel/vmlinuz` and a private `TMPDIR` under `/tmp`. Local loopback sockets were enabled for the recording doubles.

| Command | Exit | Evidence |
| --- | ---: | --- |
| `python3 tenant/acceptance.py` | 0 | Owner flow, drift handling, watchdog replacement and recovery passed. |
| `python3 tenant/reference_suite.py` | 0 | Four workloads passed on both synthetic fixture pairs. |
| `python3 tenant/connector_conformance.py` | 0 | All three local contracts and six library connectors passed, including HubSpot. |
| `python3 tenant/controller_acceptance.py` | 0 | Both synthetic tenants completed provisioning and claim in a networkless QEMU guest. |
| `python3 tenant/drills.py` | 0 | All seven gates passed, including handover and restore across two networkless QEMU boots. |

## Documentation

The [connector contract](CONNECTOR-CONTRACT.md) and [connector guide](CONNECTORS.md) describe the local verification boundary. The original C-05 report is unchanged. No help article describes this behavior. The [December 28 release notes](help/release-notes.html) include a Fixed entry for contact sync retries.
