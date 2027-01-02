<img src="docs/brand/logos/errand-primary.svg" alt="Errand" width="260">

**Intelligent setup. Predictable execution.** Your agent builds the integration. Boring code runs it.

Errand is an open source integration platform as an agentic service — iPaaS, with an agent for the errands. You describe the job you want in chat. The agent on your machine builds it, shows you the plan and a test run with real sample output, and pins the exact version you approved. From then on the job runs on schedule as compiled code, with no model in the loop. The agent wakes only for a new ask, an exception the job cannot handle, and a drift signal.

The VM edition gives each tenant its own machine. The controller that provisions it can start it, stop it, and roll out versions. Jobs, data, keys, and logs stay on the tenant's machine.

For our own AWS account, use the [personal serverless deployment](serverless/README.md). Open the workspace link in the owner invitation and sign in with Cognito and an authenticator app. Chat, Jobs, and Keys run against synthetic CRM and warehouse fixtures on Lambda. The owner trusts the AWS account with workspace state. This mode has a different isolation and recovery model from the VM edition.

Apache-2.0 · No hosted version · No paid layer in v1 · [Operator guide](docs/OPERATOR-GUIDE.md) · [Install report](https://github.com/tomesposito/ipaaas/issues/new)

> **Status, Dec 2026:** the build queue (B-00 through B-16) is complete, the B-15 brand compliance audit follow-ups are closed, and the Gate 1 install path is verified — a clean install run from the operator guide alone, ending with the reference suite green on the fresh install. Errand has one operator today, its builder. We are looking for the second: install it, run the suite, and [file an install report](https://github.com/tomesposito/ipaaas/issues/new) with what passed or where you got stuck.

![The test card in Chat: sample input and output, counts reconciled — 4 fetched, 2 accepted, 1 rejected, 1 duplicate, 2 committed — with the plan and first-use approvals below it](docs/images/chat-test.png)

*The whole flow happens in Chat. The test card shows sample input and output with reconciled counts before anything is pinned. No visible sample, no pin.*

## How an errand runs

1. **Ask in chat.** "Sync CRM leads to the warehouse, dedupe on email." Chat is the landing screen. There is no visual builder.
2. **Review the plan.** The agent writes the job and runs it against test connections first. You see the plan — reads, writes, transform, trigger, language — and the grants it asks for.
3. **Approve the pin.** You approve a manifest, not a description: code, dependencies, connector versions, schedule, and grants, bound to a digest. Money-adjacent effects ask again at the point of effect, against the exact amount and payee.
4. **It runs itself.** The pinned job runs as a Go artifact compiled to WASM under a capability host. A fix for drift or an exception is tested, approved, and pinned as a new version — never edited live.

![The plan card: reads, writes, transform, trigger, language, effects, and estimated cost, with Approve, Reject, and Change plan](docs/images/chat-plan.png)

## VM edition — one machine per tenant

![Architecture: an owner, a lifecycle-only controller, one sovereign tenant VM holding the agent, scheduler, vault, and connector broker, and the source and destination systems](docs/images/architecture.svg)

Errand is not multi-tenanted. The controller manages many machines and is blind to all of them: it sees running or stopped, the platform version, a heartbeat, and resource use. There is nothing in its store to grant or withhold — jobs, credentials, and run logs are not there.

Inside the VM, three screens are the whole tenant UI: **Chat** to build, **Jobs** to manage, **Keys** to connect, rotate, and revoke credentials. Keys live in the VM's vault and nowhere else; the agent works with stand-in references, never the secret. Backups are an encrypted volume under a key the owner holds outside the disk. Lose that key and the backup is unrecoverable — stated plainly, because it is the price of the arrangement.

Updates work the same way. The tenant pulls signed releases and verifies the signature, the signer, and the version before applying anything. A revoked signer is refused. An older release is refused. Nobody pushes code into a sovereign VM.

![Keys: each connection is confirmed by destination before a test key is created; credentials live only in the VM vault](docs/images/keys.png)

![Jobs: the pinned manifest — artifact digest, runtime hashes, grants, schedule, test evidence — and a completed run with counts and cost](docs/images/jobs.png)

## What passed

Errand's claims are the ones its harnesses have passed, on synthetic data and test destinations. The evidence reports sit in [docs](docs/) next to the code that produced them.

| Check | Result |
| --- | --- |
| Seven pre-live-credentials drills: handover, denied operation, lost acknowledgement, simulated reboot, restore, model off, workload envelope | 7 of 7 passed |
| Four reference workloads — scheduled sync, webhook, polling with checkpoints, money-adjacent approval — each on two vendor fixture pairs | 4 of 4, on both pairs |
| Connector conformance: baseline cases for generic REST/webhook, a SaaS directory, a money-adjacent test-mode connector, plus a broker probe for each library connector | 5 baseline cases passed across 3 connectors, and all 6 library connector probes passed (GitHub, Slack, Google Sheets, Stripe, HubSpot, Airtable) |
| Clean install from the operator guide alone, including a signed upgrade applied while an invoice waited for approval | Passed — the invoice resumed and completed on its original pin |

The first connectors were verified against local recording doubles and sandbox fixtures, not live vendor accounts. Vendor interoperability is still untested, and this page will say so until it isn't.

## Run it

For the personal AWS workspace, follow the [serverless guide](serverless/README.md). The commands below are for the VM edition.

From the repository root:

```sh
python3 tenant/reference_suite.py
```

Expect eight `PASS` lines and exit 0. To install the platform the way an operator would, follow the [operator guide](docs/OPERATOR-GUIDE.md) — it installs from a digest-verified bundle, provisions and hands over a tenant, applies a signed upgrade, and restores an encrypted backup. The detailed runbooks are below.

## What it is not

- Not a hosted product. There is no paid layer for v1: no hosted controller, no meter, no billing.
- Not a shared runtime. Tenants are not multi-tenanted together; isolation is a machine boundary, not a database rule.
- Not a visual integration builder. Building happens in chat; managing happens in the Jobs and Keys lists.
- Not built for one tenant, one vendor pair, or one job. Specific integrations live in connectors and reference workloads, which are examples and conformance tests, not the product.

## Runbooks

### Run the four reference workloads

From the repository root on x86-64 or arm64 Linux, run the following command. Use Python 3.10+, Node 22+ with WASI, Go 1.23+ on PATH, libseccomp.so.2 and a kernel that permits Landlock ABI 3+, seccomp, loopback sockets and process supervision. The run needs a writable temporary directory with space for a Go build cache. Set `TMPDIR` if your system temporary directory is small.

```sh
python3 tenant/reference_suite.py
```

The command builds the contact and invoice jobs offline with the Go standard library. It creates a disposable tenant for each workload and connector pair, previews the artifact against test connections, and pins the tested manifest. All endpoints run on loopback and the suite generates its own fixture keys. You can run it again from the same checkout.

Expect eight `PASS` lines and exit 0. Each line identifies the workload, vendor pair and record counts. An assertion or runtime failure exits nonzero. The scheduled sync checks deduplication and a short source batch. The webhook test delivers a signed notification to the tenant HTTP endpoint. The polling test kills the dispatcher after the first page and checks the replacement worker's reads, writes and receipts. The invoice test exercises owner rejection, exact approval and attempted grant reuse against a recording draft ledger. Neither the model nor a vendor account is needed.

The [B-04 evidence report](docs/WORKLOADS-B-04-REPORT.md) records the results for both pairs. The B-02 and B-03 regression commands and the extra guest-storage prerequisites for B-03 are documented below.

Run `python3 tenant/connector_conformance.py` with the same prerequisites to exercise the generic REST/webhook, Slack-style directory and Stripe test-mode invoice-item connectors. Those five baseline cases use loopback recording doubles and locally generated credentials. The same run also checks pinned recovery for each library connector and runs a broker probe for each one (GitHub, Slack, Google Sheets, Stripe, HubSpot, Airtable); its final summary line reports the baseline cases, the pinned recoveries and the library probes separately. See the [connector contract](docs/CONNECTOR-CONTRACT.md) for the supported operations and approval rules.

The pre-built connector library — GitHub, Slack, Google Sheets, Stripe, HubSpot, and Airtable, each verified against a local double built from the vendor's published API, with live interoperability untested — is catalogued in [docs/CONNECTORS.md](docs/CONNECTORS.md), with operations, effect classes, auth shape, and the quirks each connector absorbs.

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

Run `python3 tenant/drills.py` for the seven B-03 gates. The gate named reboot is simulated: it ends processes, transfers a snapshot to a fenced standby and resumes from disk — no VM or kernel is rebooted. On a host without FUSE, the storage and Unix permissions probes boot a disposable guest with FUSE. The two emulated boots have loopback only and receive no host filesystem mounts. The remaining drills use temporary synthetic directories and test destinations.

For emulation on x86-64, provide QEMU TCG, busybox-static, cpio, gocryptfs, fusermount3 and a distribution kernel with built-in FUSE and devtmpfs. Set `ERRAND_DRILL_KERNEL` to the full path of its vmlinuz. `IPAAS_DRILL_KERNEL` is also accepted. Without an explicit path, the storage and controller drills look for `/usr/local/share/errand/drill-vmlinuz`, then `/usr/local/share/ipaaas/drill-vmlinuz`, then the last file in alphabetical order matching `/boot/vmlinuz*`.

### Run the synthetic fleet controller (B-05)

Run `python3 tenant/controller_acceptance.py` from the repository root. The drill provisions two local tenant instances, submits the C1–C5 forms, claims each through its own synthetic mailbox, and checks the operator permissions against the running guests and an offline disk copy. A passing run prints `B05_RESULT` with provisioning and claim times in seconds and the inspected fleet record. The drill uses the guest prerequisites above, plus Node on the guest image builder's PATH. On a native Linux test host with root and FUSE, set `ERRAND_SCAN_ADDRESS` to an assigned non-loopback IPv4 address. `IPAAS_SCAN_ADDRESS` is also accepted. For either setting, the `ERRAND_` name takes precedence when both names are set. The QEMU fallback provisions its own test address with networking disabled.

On a native FUSE test host as root, `python3 tenant/fleet_ui.py --help` describes the standalone loopback console. Supply a private synthetic operator bearer credential file, the host's scan address, and a private fixture mail directory containing a separate recipient directory for each synthetic owner. The trusted launcher owns these directories and runs the console under UID 65534. Only the fleet store is writable by that UID. The operator opens the printed loopback URL and signs in as `operator` with the fixture credential. Scripted clients can use the same credential in an Authorization bearer header. Each owner receives the local claim URL and expected fingerprint through their own mailbox. The launcher keeps the local guest unlock key and fence outside the snapshotted disk. For a controlled shutdown, interrupt the launcher. The disks and fleet records persist for its next start.

## Decisions of record

All v1 design decisions were ruled on Dec 3, 2026 (D-01..D-09, S-01..S-03, in `docs/AGENTIC-IPAAS-RULING-SHEET-v1.md`), including:

- Apache-2.0 license (D-09)
- Go as the default compiled target, WASM under a capability host as the runtime form settled by B-01 (D-03)
- One standard VM size for v1 — 2 vCPU / 2 GB / 40 GB — confirmed for the B-03 synthetic workload envelope (D-06)
- Tenant VMs pull updates; nobody pushes code into a sovereign VM, with a signed security channel (D-05)
- Backups are a guest-encrypted volume under a tenant-held external key; a lost key means backups are unrecoverable, stated plainly (D-08)

Developed under the working name *ipaaas*; renamed Errand on Dec 5, 2026.

## Brand assets

The [brand package](docs/brand/README.md) contains the brand guides, logos, app icons, social images, design tokens, and original concept reference.

## License

Apache-2.0. See [LICENSE](LICENSE).
