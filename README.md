# Errand

**Errand** is an open source integration platform as an agentic service: iPaaS, with an agent for the errands. (Developed under the working name *ipaaas*; renamed Errand on Dec 5, 2026.)

## What it is

An open source platform that other people can take and run themselves:

- A **controller** that provisions one sovereign VM per tenant — and then cannot see into it. The controller handles VM lifecycle only (create, start, stop, destroy, version rollout) and sees lifecycle metadata only: running or stopped, agent/image version, a heartbeat, and resource usage.
- On each tenant VM, a **thinned integration agent** whose whole job is integrations. It compiles a plain-language ask in chat into a real, pinned job — code, dependencies, connector versions, and schedule bound to an approved manifest.
- **Boring code runs the jobs.** A recurring job runs as a pinned artifact with no model in the loop. The agent wakes only for three things: a new ask, an exception its jobs cannot handle, and a drift signal.
- The tenant UI is three things, served from the tenant VM itself: **Chat** (the landing screen, with a status strip), **Jobs** (each job with its runs inside it), and **Keys** (connect, rotate, and revoke credentials, which live only in that VM's vault).

Jobs are registered through the VM's local scheduler API. Everything a tenant does — jobs, data, keys, logs, memory — stays on the tenant's VM, except for the disclosed model and memory services described in the solution design.

## What it is not

- Not a hosted product. There is no paid layer for v1: no hosted controller, no meter, no billing.
- Not a shared runtime. Tenants are not multi-tenanted together; isolation is a machine boundary, not a database rule.
- Not a visual integration builder. Building happens in chat; managing happens in the Jobs and Keys lists.
- Not built for one tenant, one vendor pair, or one job. Specific integrations live in connectors and reference workloads, which are examples and conformance tests, not the product.

## Status

B-02 implements the single-VM tenant skeleton for reference workload #1. The local author handles the synthetic CRM sync and a known schema change. The scheduler executes pinned Go/WASM artifacts independently. Design and scope are in [docs](docs/).

### Run the four reference workloads

From the repository root on x86-64 or arm64 Linux, run the following command. Use Python 3.10+, Node 22+ with WASI, Go 1.23+ on PATH, libseccomp.so.2 and a kernel that permits Landlock ABI 3+, seccomp, loopback sockets and process supervision. The run needs a writable temporary directory with space for a Go build cache. Set `TMPDIR` if your system temporary directory is small.

```sh
python3 tenant/reference_suite.py
```

The command builds the contact and invoice jobs offline with the Go standard library. It creates a disposable tenant for each workload and connector pair, previews the artifact against test connections, and pins the tested manifest. All endpoints run on loopback and the suite generates its own fixture keys. You can run it again from the same checkout.

Expect eight `PASS` lines and exit 0. Each line identifies the workload, vendor pair and record counts. An assertion or runtime failure exits nonzero. The scheduled sync checks deduplication and a short source batch. The webhook test delivers a signed notification to the tenant HTTP endpoint. The polling test kills the dispatcher after the first page and checks the replacement worker's reads, writes and receipts. The invoice test exercises owner rejection, exact approval and attempted grant reuse against a recording draft ledger. Neither the model nor a vendor account is needed.

The [B-04 evidence report](docs/WORKLOADS-B-04-REPORT.md) records the results for both pairs. The B-02 and B-03 regression commands and the extra guest-storage prerequisites for B-03 are documented below.

Run `python3 tenant/connector_conformance.py` with the same prerequisites to exercise the generic REST/webhook, Slack-style directory and Stripe test-mode invoice-item connectors. The five cases use loopback recording doubles and locally generated credentials. See the [connector contract](docs/CONNECTOR-CONTRACT.md) for the supported operations and approval rules.

### Run the tenant skeleton

Use Linux with Landlock ABI 3 or newer, libseccomp, Python 3.10+, Node 22+ and Go 1.23+ on PATH. The compiler uses an offline cache and the standard library. Run as a dedicated local account. Each initialized tenant needs its own private state directory. The fence authority must be outside the snapshot, shared by the original and any recovery candidate, with working exclusive file locks.

```sh
umask 077
# OWNER_MEDIA is the tenant's external key storage. GUEST_MOUNT receives plaintext.
openssl rand -hex 32 > "$OWNER_MEDIA/volume.key"
python3 tenant/volume.py create "$CIPHER_DISK" --key "$OWNER_MEDIA/volume.key"
python3 tenant/volume.py unlock "$CIPHER_DISK" --key "$OWNER_MEDIA/volume.key" --mount "$GUEST_MOUNT"
tenant_root="$GUEST_MOUNT/tenant"
python3 tenant/app.py init "$tenant_root" --interval 10
python3 tenant/app.py enroll "$tenant_root" --owner-fingerprint "$OWNER_FINGERPRINT"
python3 tenant/app.py activate "$tenant_root" --authority "$FENCE"
python3 tenant/app.py watchdog "$tenant_root" --authority "$FENCE"
```

Set these paths to separate guest mount, ciphertext, tenant-held key storage and fencing locations. The volume commands require gocryptfs and guest FUSE. The owner supplies the SHA-256 fingerprint of a high-entropy synthetic login credential generated on their own device (hash the credential bytes without a trailing newline). Deliver the VM identity and five-minute, single-use claim to that owner through the trusted provisioning channel. The owner claims the VM at `/claim` and signs in using their credential. The external key storage also holds the owner-approved guest software measurement. Stop services and lock the volume with `python3 tenant/volume.py lock "$GUEST_MOUNT"` before copying its ciphertext for a consistent offline snapshot.

In a second terminal run `python3 tenant/app.py serve "$tenant_root" --authority "$FENCE"` and open [the local Chat screen](http://127.0.0.1:8765). Approve the plan, confirm both fixture hosts in Keys, then return to Chat to authorize first use, review the sample and pin the job. The prefilled ask uses the configured interval. Prefix it with “Every morning” for 07:00 UTC. Keys generates fixture credentials internally. The VM accepts no user-supplied credential or connector URL.

For boot supervision, [the systemd unit](tenant/watchdog.service) gives the watchdog its own service. Set its account, checkout and persistent directories for your VM. The watchdog starts inhibited on a new kernel boot. Only the explicit activation command binds the external fence to that boot and tenant directory. On restore, start the watchdog inhibited, stop the old watchdog and its dispatcher, then activate the restored directory against the same authority. Activation verifies the registry and pinned artifacts before the dispatcher may start.

Run `python3 tenant/acceptance.py` for the HTTP create flow, offline schedule, drift approval and rejection, broker denial, completeness and recovery drills. It creates and removes private temporary tenants and loopback destinations.

Run `python3 tenant/drills.py` for the seven B-03 gates. The storage and Unix permissions probes use a disposable guest with FUSE. On a FUSE-less x86-64 host the runner uses QEMU TCG, busybox-static, cpio, gocryptfs, fusermount3 and a distro kernel with built-in FUSE and devtmpfs. Set `IPAAS_DRILL_KERNEL` to its vmlinuz path or install the test kernel at `/usr/local/share/ipaaas/drill-vmlinuz`. The two emulated boots have loopback only and receive no host filesystem mounts. The remaining drills use temporary synthetic directories and test destinations.

## Decisions of record

All v1 design decisions were ruled on Dec 3, 2026 (D-01..D-09, S-01..S-03, in `docs/AGENTIC-IPAAS-RULING-SHEET-v1.md`), including:

- Apache-2.0 license (D-09)
- Go as the default compiled target, WASM under a capability host as the runtime form settled by B-01 (D-03)
- One standard VM size for v1 — 2 vCPU / 2 GB / 40 GB — confirmed for the B-03 synthetic workload envelope (D-06)
- Tenant VMs pull updates; nobody pushes code into a sovereign VM, with a signed security channel (D-05)
- Backups are a guest-encrypted volume under a tenant-held external key; a lost key means backups are unrecoverable, stated plainly (D-08)

## License

Apache-2.0. See [LICENSE](LICENSE).

## B-05 synthetic fleet controller

Run `python3 tenant/controller_acceptance.py` from the repository root. The drill provisions two local tenant instances, submits the C1–C5 forms, claims each through its own synthetic mailbox, and checks the operator permissions against the running guests and an offline disk copy. A passing run prints `B05_RESULT` with provisioning and claim times in seconds and the inspected fleet record. The drill uses the B-03 guest prerequisites above, plus Node on the guest image builder's PATH. On a native Linux test host with root and FUSE, set `IPAAS_SCAN_ADDRESS` to an assigned non-loopback IPv4 address. The QEMU fallback provisions its own test address with networking disabled.

On a native FUSE test host as root, `python3 tenant/fleet_ui.py --help` describes the standalone loopback console. Supply a private synthetic operator bearer credential file, the host's scan address, and a private fixture mail directory containing a separate recipient directory for each synthetic owner. The trusted launcher owns these directories and runs the console under UID 65534. Only the fleet store is writable by that UID. The operator opens the printed loopback URL and signs in as `operator` with the fixture credential. Scripted clients can use the same credential in an Authorization bearer header. Each owner receives the local claim URL and expected fingerprint through their own mailbox. The launcher keeps the local guest unlock key and fence outside the snapshotted disk. For a controlled shutdown, interrupt the launcher. The disks and fleet records persist for its next start.
