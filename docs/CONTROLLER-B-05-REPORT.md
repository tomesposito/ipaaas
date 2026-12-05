# B-05 controller acceptance

On Dec 5, 2026 UTC, the drill provisioned two local tenant instances from the B-05 image. Each owner claimed their instance through a private synthetic mailbox and signed in to its tenant UI. The operator used a third credential. All four entry points ran from a clean Git archive of implementation tree `fa3b29855f26dcb0b5dfec41ea6e659726b88a5c`, based on `main` at `7df4772`. The read-only preflight matched that base tree to remote main at `34a934c9` (tree `83253193ebe7649bc7dca5ebaf4a2f31678283e7`).

## Flow and failure checks

| Check | Observed result |
| --- | --- |
| C1 fleet | The operator authenticated to the loopback console and opened New tenant. The fleet listed lifecycle details. The fleet and progress responses contained neither the guest URL nor the invitation token. |
| C2 create and replay | Standard size was 2 vCPU / 2 GB / 40 GB. Reposting each form with its original run UUID left one machine directory, one initial mailbox delivery and one fleet record per UUID. Each successful checklist step appeared once in the stored history. |
| C3 progress and retry | The response streamed VM creation before the remaining checklist. The second run failed at the loopback scan when the fixture supplied an invalid probe address. C3 displayed the step and `ValueError`. No invitation had been issued. Retry kept the same UUID and guest PID, passed the probe and issued the first invitation. |
| Listener proof | A real connection to the guest service succeeded on 127.0.0.1. A connection to the same port at the assigned test address 192.0.2.1 returned `ECONNREFUSED`. The emulated Linux host had no external network device. |
| C4 invitation | The operator saw the intended recipient, the 48-hour lifetime and claim status. A privileged drill observer expired the guest's invitation row. The owner received HTTP 403 and C4 showed expiry. Resend delivered a fresh link. Revoke invalidated that link, and a further resend authorized the intended owner. The operator UID could not open the owner's mailbox. |
| Unclaimed tenant | The encrypted registry showed zero runs and zero author wakes. No dispatcher heartbeat file existed before claim. Only the bootstrap and claim service was active. |
| C5 fingerprint and credentials | Each owner matched the fingerprint in their mailbox to the first guest screen, set a separate credential and saw the same fingerprint at tenant login. A session established by the tenant login form reached Chat. A token from the other tenant failed on the unclaimed guest. |
| D-08 recovery step | The owner saw recovery material once before pressing Claim. Repeating that step returned HTTP 409. Both the claim screen and the authenticated Keys page stated that losing the recovery key makes backups unrecoverable. The copy-mount control below verified the displayed key. |
| Handover and replay | Claim consumed the invitation and rewrapped the existing gocryptfs data key under the new tenant key. The bootstrap key file was gone. A second claim returned HTTP 409 and wrote a refusal inside the encrypted guest registry. The console recorded one Claimed lifecycle event through its periodic status check, without operator input. |
| Stop, start and destroy | Stop exited the guest and removed the plaintext mount. Start verified the image, remounted the tenant volume, and restored authenticated Keys access with the original owner credential. Destroy removed the machine directory and recorded the lifecycle tombstone. |

## F01 effective permissions

The console ran as Unix UID 65534 with a private lifecycle connection to the trusted local launcher. The fixture observer had host privileges to expire the invitation, count independent objects and inspect the encrypted volume after owner unlock. The operator received only the console credential.

| Capability | Provisioning | After claim and during recovery | Exercise and authority |
| --- | --- | --- | --- |
| Infrastructure account and machine console | The local launcher creates the directory, installs the pinned image and starts the guest process. | The operator can stop, start or destroy the instance. The launcher owns machine handles. | Lifecycle actions succeeded. The operator interface has no shell, guest-console or log-stream operation. Host root controls Unix permissions and is trusted in this construction. |
| Owner login and identity reset | The guest binds its single-use invitation to its own encrypted registry and the fixed delivery route. The owner sets the credential. | The tenant authenticates the owner. The operator has no reset capability. | With the genuine login CSRF value, the operator credential, first owner's credential and retired bootstrap credential each received HTTP 403 on tenant two. Operator reset returned 403. Tenant two's owner signed in and retained access across restart. |
| Bootstrap and guest management | The run has a temporary wrapping credential. The guest handles invitation operations over a narrow management channel. | Claim deletes the bootstrap material and refuses further invitations. The guest emits a fixed claim status. Restart uses private guest custody outside the disk. | The drill observed token consumption, bootstrap deletion, and refusal on reuse. Guest application output is separate from lifecycle replies. The image maintainer and host administrator control this boundary. |
| Disk attachment and key custody | The guest-encrypted filesystem holds the tenant registry and vault. The bootstrap wrapping key stays outside the disk. | The operator can read the copied ciphertext. The guest retains its external unlock material, and the owner holds the recovery copy. | UID 65534 could read the copied volume configuration and its own fleet record. It could not read the mounted vault or external key. Read-only mounts with the operator key and the retired bootstrap key both returned gocryptfs wrong-password exit 12. The displayed recovery key mounted the same copy and recovered the original synthetic vault secret. |
| Secret receiver and release authority | Only the installed image version was accepted. The trusted launcher measured the image before starting its code. | The operator cannot write the installed receiver or supply a replacement image on restart. Release trust resides with the installer and the owner's external measurement. | An operator-supplied version was refused before allocation. The operator could neither write `broker.py` nor connect the fixture secret. The owner connected it through Keys. A privileged observer then altered the receiver in the stopped image. Launch refused the altered bytes before unlock, and accepted the restored image. The fixture uses a local pin. Production signing keys and a release channel were outside this run. |
| Address, DNS and certificates | The localhost claim address and fingerprint travel through the private mailbox. | The tenant presents the fingerprint at login. The operator cannot redirect an existing run's recipient. | The harness verified the positive and negative socket probes and fingerprint continuity. The launcher owns the numeric binding. This fixture has no public DNS or certificate issuer. |

## Timings

| Instance | Provision through initial invitation | Owner claim |
| --- | ---: | ---: |
| Reference | 44.523 s | 21.003 s |
| Second tenant | 32.482 s | 16.056 s |

Elapsed times use the monotonic clock. Provisioning includes the duplicate create check. The second measurement also includes the failed scan and retry. Claim timing starts when the owner opens the valid link and ends with the successful Claim response.

## Controller-store inspection

The observer enumerated every entry in the fleet store. It contained two UUID-named JSON records and one lock file. It checked the exact top-level and resource field sets, then searched all store bytes for the owner credential, fixture vault secret, bootstrap key, recovery key, current claim token, recipient email and VM fingerprint. None appeared. The private delivery adapter supplies the recipient for C4. The owner mailbox, guest disk, external guest custody and fence are separate from the fleet store.

The following record was read after stop and start, immediately before destroy. Heartbeat is Unix time. CPU and memory are samples of the guest service process. Disk measures allocated blocks in the encrypted directory.

```json
{
  "name": "Tenant 2",
  "status": "Running",
  "version": "B-05",
  "heartbeat": 1796429748,
  "resources": {
    "cpu_seconds": 4,
    "memory_mib": 24,
    "disk_kib": 188
  },
  "events": [
    "VM created",
    "Image applied",
    "Encrypted volume initialized",
    "Agent bootstrapped",
    "Failed at Loopback-only scan passed (ValueError)",
    "Loopback-only scan passed",
    "Invitation issued",
    "Invitation expired",
    "Invitation resent",
    "Invitation revoked",
    "Invitation resent",
    "Claimed",
    "Stopped",
    "Started"
  ]
}
```

## Clean-copy verification

| Command | Exit | Evidence |
| --- | ---: | --- |
| `python3 tenant/controller_acceptance.py` | 0 | Two separately claimed guests, C1–C5, F01 denials and owner controls, lifecycle operations and complete store inspection. |
| `python3 tenant/acceptance.py` | 0 | Existing owner HTTP flow, offline schedule, schema drift, completeness, watchdog replacement and fencing checks passed. |
| `python3 tenant/drills.py` | 0 | 7/7 gates passed, including handover, denied operation, lost acknowledgement, reboot, restore, model-off and workload envelope. |
| `python3 tenant/reference_suite.py` | 0 | 8/8 workload/vendor-pair cases passed across scheduled sync, webhook sync, checkpointed polling and invoice-draft approval. |

The verification directory was `/tmp/b05-final`. The tests used Python 3, the offline Go/WASM toolchain and the B-03 networkless QEMU/FUSE construction on a host without native FUSE. The kernel was Ubuntu 6.8.0-151-generic, supplied as `IPAAS_DRILL_KERNEL=/tmp/b05-kernel/boot/vmlinuz-6.8.0-151-generic`. Go 1.23.4 was on PATH. Temporary build and image files used `/var/tmp`. The standard VM size was the selected profile. The measurements above describe local emulation. This build required no cloud account, spend, live credential or additional product ruling.
