# B-03 pre-live credential drills

2026-12-04T10:23:09.850702+00:00

Reproduce with `python3 tenant/drills.py --report /tmp/B-03.md`. Each probe uses fresh local directories and synthetic loopback fixtures. Exit 1 means at least one gate is open.

## 1. Handover — BLOCKED

Fresh loopback client opened Keys (HTTP 200) without presenting an identity.
No owner claim or separate operator account exists in this deployment.

| Control | Provisioning | Steady state | Recovery | Who can change it here |
|---|---|---|---|---|
| Cloud account, console, guest agent | Absent | Absent | Absent | No cloud control plane exercised |
| Disk attachment | Local directory | Process UID can read | Snapshot holder can read | Filesystem administrator |
| Login and identity reset | No account store | Loopback client can open owner UI | Same UI | No delegated identity administrator |
| DNS | localhost fixture | Loopback pin | Copied pin | Host administrator |
| Certificate issuance | No TLS | No TLS | No TLS | No issuer configured |
| Update signing keys | No enrolled signer | Local runtime hashes | Same local verifier | Host filesystem administrator |

Operator login/reset denial and software provenance at secret release cannot be certified.

## 2. Denied operation — BLOCKED

Build and dispatch broker lanes each denied payment, delete and send probes. Durable lead counts after permitted upsert: [0, 1]. Manual/webhook POST returned [400, 400]. Preview and patch share the build lane. B-02 has no manual/webhook dispatch or displayed, effect-bound once grant.

## 3. Lost acknowledgement — BLOCKED

The destination committed 2 rows before acknowledgement loss. The restarted engine preserved the pause. After activation of the older snapshot, run statuses were [('complete',)], job incidents [(None,)]. The destination journal recorded committed writes per email: [('a@example.test', 2), ('b@example.test', 2)].

## 4. Reboot — BLOCKED

Recovered authoring plan resumed its stored approval and advanced to first use. Standby was ineligible, activation under the original lock was rejected, and transfer invalidated the original. Runtime dispatch has no awaiting-approval run state or point-of-effect checkpoint to resume.

## 5. Restore — BLOCKED

Fresh directory copy, activation and registry read took 0.0065 s. Maximum observed loss in this single trial: 1 committed job over 0.502 s from snapshot completion to simulated loss. Controller copy exposed 1 synthetic vault token without a tenant key. With the original directory unavailable, a clean tenant issued a replacement synthetic CRM key. At a separate recording provider the old credential returned HTTP 200 before revocation and 403 afterward; after rotation only the new credential returned 200. Revocation used the fixture administrator database. Owner-verified unlock, tenant encryption-key rotation and lost-key irrecoverability remain blocked. These are local copy measurements only; D-08 remains open.

## 6. Model-off — BLOCKED

Two scheduled jobs completed without an external model service. Schema drift created one persisted patch card. During 100 identical WASM schema failures, each followed by an author poll, the wake count stayed fixed and job 2 completed. Paused jobs cannot ingest 100 identical failure events; there is no investigation budget or model-call meter. Host-level fault injections do not establish dispatch-level failure admission or a spending bound.

## 7. Workload envelope — BLOCKED

Empty-cache compile 17.893 s, subsequent patch compile 0.640 s, retained file growth 29,516,025 bytes, Jobs GET 292.2 ms during compile. Two concurrent dispatch calls completed. Webhook burst returned HTTP [400] for 20 requests. Sampled peak process-tree RSS 432.4 MiB (40 ms sampling, shared pages counted per process); oldest schedule at claim 1.022 s. Against a nominal 2 GB, gross memory margin was 1475.0 MiB before OS and control-service reserves. Rejected webhook traffic cannot establish queue age or headroom for admitted work. D-06 remains provisional.

0/7 gates passed. Live credentials remain gated.
