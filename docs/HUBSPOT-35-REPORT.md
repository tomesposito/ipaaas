# Issue 35 · Protecting newer HubSpot contacts during sync

Errand now checks the contact already in HubSpot even on its first sync. Previously, a missing `errand_effect` property let an older update overwrite a newer contact. The new test for a stale update reproduced the overwrite against the writer and double from `5ed3be0`.

**Verification scope** — Synthetic data and local recording doubles only. No vendor accounts, live credentials, vendor network calls or spend. Live interoperability remains untested.

## Write planning

For each email, `write_hubspot` selects the latest `hs_lastmodifieddate`, breaking ties by the larger numeric contact ID, just as `read_hubspot` does. That contact supplies the comparison data, the binding history and the expected ID in the upsert reply.

For a new key, the writer compares properties excluding `errand_effect`. If they differ, `updated_at` must be strictly later according to `hubspot_stamp_key`. An older or equal instant raises `ValueError("Conflicting sandbox effect")` during planning. Search requests still run, but the whole batch stops before any upsert POST. Identical data still needs one upsert to bind a new key. An exact replay recovers its receipt from search.

Search already requires a canonical `updatedAt` equal to `hs_lastmodifieddate`. We kept its `ValueError("Invalid HubSpot object")` for malformed timestamps. The selection helper also raises a conflict if parsing returns `None`. Neither path treats an unknown time as older. No broker change was needed.

## What the double did

The double traverses contacts in numeric ID order. Its old batch upsert used `setdefault` and assigned the first matching ID. After a write, the double shows one saved contact in place of all seeded contacts with that email.

In a local comparison, IDs 998 and 1001 had June 1 timestamps. IDs 999 and 1000 had June 3 timestamps. The old double assigned 998 to a June 4 update. The fixed writer rejected that reply with `Unverified HubSpot upsert`. The updated double selected 1000, matching the read. The prior-ID check remains intact.

Ranking every contact initially caused an unrelated malformed timestamp to block a valid write after a filtered search. The double now ranks only contacts with an email in the batch and still allocates new IDs against the full collection. The new fallback case reproduced the failure before this change and passed afterward.

## HubSpot conformance

The case seeds contacts directly in the double's `source_rows` without markers or history.

| Scenario | Observed result |
| --- | --- |
| June 2 change to a June 3 contact, then a different name at midnight UTC on June 3 | Each batch began with a valid row. Both raised the expected conflict, sent zero upsert POSTs and left the full collection unchanged. |
| June 2 change to the duplicate email | Refused against June 3 despite the first duplicate being older. Zero upsert POSTs and no contact changes. |
| June 4 update to the single contact | One POST saved the new name, timestamp and binding on ID 980. Replay returned the same receipt without another POST. |
| Identical data under a new key for the duplicate email | One POST bound the key to ID 1000. Replay returned the same receipt without another POST. |
| Matching modification fields with a time missing the UTC suffix | Search rejected the contact before upsert. With the search ceiling lowered, a filtered write for a different email still succeeded. |

Separate local probes checked historical acknowledgement on the selected duplicate, rejection of a changed historical payload and ordering of fractional timestamps beyond microsecond precision.

## Full regression

The run started on December 27, 2026 (Central time) at `95c046d` on local `main`. The suites ran one at a time from the repository root with `~/workspace/tools/go1.23.4/bin` first on `PATH` and `IPAAS_DRILL_KERNEL` set to `~/workspace/tools/drill-kernel/vmlinuz` (Linux 6.8.0-151-generic).

| Command | Exit | Evidence |
| --- | ---: | --- |
| `python3 tenant/acceptance.py` | 0 | The owner flow, drift handling, watchdog restart and recovery checks passed. |
| `python3 tenant/reference_suite.py` | 0 | All four workloads passed on each of two fixture pairs. |
| `python3 tenant/connector_conformance.py` | 0 | All three local contracts and six library connectors passed, including the HubSpot cases above. |
| `python3 tenant/controller_acceptance.py` | 0 | Both synthetic tenants completed provisioning and claim in a networkless QEMU guest. |
| `python3 tenant/drills.py` | 0 | All seven gates passed, including handover and restore across two networkless QEMU boots. |

Acceptance required local loopback sockets. An earlier drill attempt lacked a guest tool. After the reboot, handover and restore stopped because the guest copy of `broker.py` inherited the workspace's group (65534), giving the simulated operator write access. The full drill rerun used a private `TMPDIR` under `/tmp` (mode `0700`, owned by `root:root`). The guest file retained mode `0660` with group 0, and the original operator write-denial check passed.

## Documentation

The [contract](CONNECTOR-CONTRACT.md) and [connector guide](CONNECTORS.md) clarify first-sync protection and how duplicate contacts are selected. The original C-05 report is unchanged. The [December 27, 2026 release notes](help/release-notes.html) include a Fixed entry. A check of the help center found no article describing this behavior, so no article needed an edit.
