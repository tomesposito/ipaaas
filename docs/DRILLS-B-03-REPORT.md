# B-03 pre-live credential drills

2026-12-04T15:16:06.226050+00:00

Reproduce with `python3 tenant/drills.py --report /tmp/B-03.md`. Each probe uses fresh local directories and synthetic loopback fixtures. Exit 1 means at least one gate is open.

## 1. Handover — PASS

Owner claim accepted once. Wrong owner credential and claim replay returned 403. Anonymous and operator Keys requests and operator reset returned 403. Owner Keys returned 200.

| Control | Provisioning | Steady state | Recovery | Authority and probe |
|---|---|---|---|---|
| Guest console and management | Trusted guest installer | No delegated guest agent | Separate guest administrator | No cloud IAM exercised in the synthetic deployment |
| Disk attachment | Operator receives ciphertext | Operator UID denied vault and tenant key | Wrong key refused, owner key unlocks | Guest owner holds external wrapping key |
| Owner login/reset | VM-bound claim plus owner credential | Owner 200, operator 403 | Claimed owner record on encrypted disk | No operator reset route |
| DNS and certificates | Private loopback fixture | Numeric pin | Same pin | No public DNS or issuer in fixture |
| Secret receiver and updates | Owner enrolls receiver measurement | Operator UID cannot modify installed receiver | Substituted receiver refused release | Trusted guest installer and owner control installation and release |

## 2. Denied operation — PASS

Actual schedule, manual, webhook, preview and patch calls each denied payment, delete, send and unclassified fields. A changed recipient was refused at once-grant consumption. Permitted row counts were 0 (preview) and 1 (dispatch). Manual and signed webhook rejected all six extra-operation requests. Signed trigger accepted once. Manual approval displayed two exact rows, completed once, and rejected reuse (409). The recording destination counted exactly seven permitted writes. A once-only pin held both schedule and webhook before any write.

## 3. Lost acknowledgement — PASS

The destination committed 2 rows before acknowledgement loss. The restarted engine preserved the pause. After activation of the older snapshot, run statuses were [], job incidents [('effect unknown',)]. The destination journal recorded committed writes per email: [('a@example.test', 1), ('b@example.test', 1)].

## 4. Reboot — PASS

Standby activation failed under the original fence. Handover invalidated the original. The persisted manual run survived worker process loss and a fenced snapshot transfer awaiting approval with zero writes. Approval survived a second restart, and two dispatch attempts completed the original run with two displayed rows.

## 5. Restore — PASS

Guest-encrypted gocryptfs volume with an externally held tenant key. Controller copy contained no plaintext canaries. A wrong key failed to unlock. Owner unlock, fencing and checked registry/vault/source recovery took 14.710 s. Maximum observed loss was 1 committed job over 6.890 s since snapshot completion (one trial). Re-encryption under a new key preserved content and the old key failed. With the original unavailable the fixture provider revoked the old CRM credential (200 then 403) and accepted its clean replacement (200).

## 6. Model-off — PASS

Both scheduled jobs completed. The paused job admitted 100 further matching failure events (101 total), consumed one investigation, and produced one waiting patch. The offline model-call count was zero. A separate metering control denied a call at zero budget and charged one synthetic call after replenishment despite a lost acknowledgement.

## 7. Workload envelope — PASS

Two-CPU affinity. Empty-cache compile 17.861 s, subsequent patch compile 0.549 s, retained file growth 29,524,217 bytes, Jobs GET 248.6 ms during compile. Two concurrent dispatch calls completed. Webhook burst returned HTTP [202] for 20 requests. Sampled peak process-tree RSS 510.8 MiB (40 ms sampling, shared pages counted per process); oldest schedule at claim 1.026 s. Against a nominal 2 GB, gross memory margin was 1396.6 MiB before OS and control-service reserves. All 20 accepted events drained; maximum webhook queue age 4.877 s. Measured resident control processes after drain: 315.0 MiB; gross margin exceeded one additional such footprint.

7/7 gates passed. Exit 0. All credentials and destinations were synthetic.

Independent verification on December 4, 2026 ran `python3 tenant/drills.py` and `python3 tenant/acceptance.py`. Both exited 0. The storage test used two networkless QEMU TCG boots with separate controller-copy and owner-custody inputs. Its restore timer began after the fresh guest booted, before copying the ciphertext and attempting either unlock. The dispatch and envelope probes used Linux processes and synthetic loopback destinations on the host. The envelope used two-CPU affinity and compared the measured footprint with the nominal 2 GB size.
