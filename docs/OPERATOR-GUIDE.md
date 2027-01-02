# Errand operator guide

## Prerequisites

Use x86-64 Linux with Python 3.12, Go 1.23 on PATH, Node 24, OpenSSL,
libseccomp and Landlock ABI 3. The synthetic tenant exercises use loopback
sockets. For the encrypted guest exercises, provide QEMU with TCG and its
firmware, busybox-static, cpio, gocryptfs, fusermount3 and a distribution
kernel with built-in FUSE and devtmpfs. Use a temporary filesystem with at least
1 GiB free for the guest images and Go builds (`TMPDIR` selects it).

For QEMU, set `ERRAND_DRILL_KERNEL` to the absolute path of the kernel
image. `IPAAS_DRILL_KERNEL` is also accepted. Without an explicit path,
the provisioning and storage exercises look for
`/usr/local/share/errand/drill-vmlinuz`, then
`/usr/local/share/ipaaas/drill-vmlinuz`, then the last file in
alphabetical order matching `/boot/vmlinuz*`.

When running the provisioning exercise as root with native FUSE, set
`ERRAND_SCAN_ADDRESS` to a non-loopback IPv4 address assigned to the
host. `IPAAS_SCAN_ADDRESS` is also accepted. QEMU supplies its own test
address. For both settings, the `ERRAND_` name takes precedence if you
set both names.

Start a shell in a fresh directory containing the custodian's `platform.zip`
and standalone `install.py`. Obtain the installer, initial release number
(`VERSION`) and SHA-256 (`DIGEST`) through a trusted channel independent
of the ZIP. Export both values. Keep this shell open through the upgrade.

For an independent synthetic rehearsal, a custodian with Git and a clean
checkout can prepare the entire delivery directory, including the two full
releases and refusal fixtures. From the checkout, give it a new directory:

    python3 -B tenant/install_acceptance.py prepare-kit /tmp/errand-delivery

It prints the `export VERSION=… DIGEST=…` assignment. Give that assignment
and the trusted installer and trust file to the operator independently of
the candidate release. In the operator shell, enter the delivery directory,
run the supplied assignment, then follow the remaining steps.

## Install

```sh
: "${VERSION:?set the initial release number}" "${DIGEST:?set the supplied SHA-256}"
ROOT="$PWD/installed"
PLATFORM=$(python3 -B install.py platform.zip "$DIGEST" "$ROOT")
export ROOT PLATFORM
test -f "$PLATFORM/tenant/controller.py"
test "$(python3 -B install.py platform.zip "$DIGEST" "$ROOT")" = "$PLATFORM"
python3 -B "$PLATFORM/tenant/upgrade_channel.py" init state.json "$PLATFORM" "$VERSION"
```

The installer prints the extracted directory after digest verification.
A second install of the same ZIP and digest returns the same directory.
The owner keeps `state.json`, its sibling `releases/` directory and the
initial installation together, outside tenant data.

## Rehearse provisioning and claim (synthetic exercise — destroys its test tenants)

Run the fleet console exercise on the installed software. This is a
rehearsal only: it provisions two synthetic tenants, exercises the claim
hand-over end to end, and then destroys its test instance before it
returns. Nothing it creates is a tenant you keep — to provision a tenant
that stays, use the fleet console section below instead.

```sh
python3 -B "$PLATFORM/tenant/controller_acceptance.py"
```

Look for `B05_RESULT`. The console provisions two synthetic tenants.
Each invitation goes to the recipient mailbox. The recipient confirms the
VM fingerprint, sets an owner credential, saves the recovery key and redeems
the invitation. The console shows “Claimed” and then “Running”. Repeat claim
is refused. The result includes lifecycle events, the fleet build label,
heartbeat and resource use. Owner credentials, vault contents and the
claim link stay outside the fleet store.

## Provision a tenant that stays (fleet console)

Start the fleet console against a state directory you keep. Tenants
provisioned from the console stay provisioned — running, stopped or
awaiting claim — until you destroy them from the console.

```text
python3 -B "$PLATFORM/tenant/fleet_ui.py" "$PWD/fleet-state" \
  --mailboxes "$PWD/mailboxes" --operator-key "$PWD/operator.key" \
  --scan-address <the address the console scans for guests>
```

It prints the console's loopback address. Provision the tenant from the
console; the invitation goes to the recipient's mailbox and works for
48 hours. The recipient opens the link, confirms the VM fingerprint,
sets an owner credential, saves the recovery key the claim shows, and
redeems the invitation. The console then shows the tenant as running.
This invitation flow is the fleet claim described in the install help
article; it is not the standalone enrollment below.

## Enroll a standalone tenant (no fleet)

A tenant installed on its own, outside the fleet, is claimed by
enrollment, not by invitation. The owner credential is chosen before
enrollment: enrollment records only a fingerprint of it, and the claim
screen asks for that same credential — it does not let the owner pick a
new one, and it issues no recovery key. Enrollment prints a one-time
claim value that expires five minutes later, so enroll only when the
owner is ready to claim right away.

```text
python3 -B "$PLATFORM/tenant/app.py" enroll <tenant-root> --owner-fingerprint <SHA-256 hex of the owner credential>
```

The owner then opens the tenant, selects “Claim this tenant”, and enters
the provisioned VM identity, the one-time claim value and the enrolled
owner credential. See the install help article for the owner-facing
steps and the claim screen.

## Run the reference workloads

```sh
python3 -B "$PLATFORM/tenant/reference_suite.py"
```

Expect `4/4 workloads passed on 2 pairs each`. The checks exercise scheduled
sync, webhook delivery, polling checkpoints and approval of an invoice draft.

## Check the signed advisory

On the tenant side, place the pulled candidate bundle, manifest and advisory
in `update/platform.zip`, `update/manifest.json` and `update/advisory.json`.
Supply the owner's trusted signer mapping and current revocations separately
in `trust.json` using the form `{"trusted":{"key-id":"public-key-hex"},"revoked":[]}`.
The local rehearsal supplies all four files. Verify the advisory.

```sh
python3 -B "$PLATFORM/tenant/upgrade_channel.py" advisory update/advisory.json trust.json
```

A verified security advisory prints its release number. The owner decides
whether to pull and apply the release. Checking the advisory leaves the
installed version in place.

## Rehearse a suspended run (synthetic kit only)

For install acceptance, the local test custodian also supplies invalid
candidate and revoked-trust fixtures. Create a claimed synthetic tenant,
suspend an invoice at owner approval and exercise signature, revocation
and bundle-digest refusals.

```sh
python3 -B "$PLATFORM/tenant/install_acceptance.py" suspend
```

## Apply the signed release

With the tenant services stopped, apply the owner's chosen release.

```sh
python3 -B "$PLATFORM/tenant/upgrade_channel.py" upgrade state.json update/manifest.json update/platform.zip trust.json
PLATFORM=$(python3 -c 'import json; print(json.load(open("state.json"))["current_root"])')
test -f "$PLATFORM/tenant/controller.py"
```

The tenant checks the Ed25519 signature, trusted key and revocations, signed
minimum version and version progression. The installer checks the signed
bundle digest, stages a fresh root and smoke-tests it before switching
`current_root`. Keep the retained roots. To restart the owner's UI and
dispatcher, run the following in separate shells from the directory
containing `state.json`, with `PLATFORM` set to the current root and
`TENANT` and `FENCE` set to the unlocked tenant directory and its existing
fencing authority. The upgraded UI and watchdog load the execution engine from a retained
installation that verifies the tenant's registered job pins. A missing compatible runtime inhibits launch.

    python3 -B "$PLATFORM/tenant/upgrade_channel.py" launch state.json serve "$TENANT" --authority "$FENCE"
    python3 -B "$PLATFORM/tenant/upgrade_channel.py" launch state.json watchdog "$TENANT" --authority "$FENCE"

## Verify the resumed run (synthetic kit only)

```sh
python3 -B "$PLATFORM/tenant/install_acceptance.py" resume
```

The rehearsal restarts both services through the upgraded launcher, submits
the owner's pending decision and checks the original occurrence, pin,
artifact, tenant identity and destination receipt. It also submits the
authentic older release to the upgraded verifier and checks its refusal.

## Back up and restore

Stop the tenant and copy its entire encrypted volume directory. The owner
retains the external wrapping key, matching `.image` measurement and
existing fencing authority separately. Losing the key makes the backup
unrecoverable. Restore the copy to a fresh volume, have the owner unlock
it with the approved guest image, then activate the recovered registry
against its fence before enabling dispatch.

For a stopped volume at `VOLUME`, set `BACKUP` and `RESTORED` to new
directory names. The snapshot holder copies ciphertext:

    cp -a -- "$VOLUME" "$BACKUP"
    cp -a -- "$BACKUP" "$RESTORED"

In the guest, the owner sets `MEASURED_PLATFORM` to the installation
matching the key's external measurement, `KEY` to the private key file,
`MOUNT` to a fresh mount point and `FENCE` to the existing authority.
Unlock and activate before starting the services:

    python3 -B "$MEASURED_PLATFORM/tenant/volume.py" unlock "$RESTORED" --key "$KEY" --mount "$MOUNT"
    python3 -B "$MEASURED_PLATFORM/tenant/app.py" activate "$MOUNT/tenant" --authority "$FENCE"

Exercise the complete procedure on disposable data with the installed guest.

```sh
python3 -B "$PLATFORM/tenant/storage_guest.py"
```

`RESTORE_RESULT` reports seconds to recover and the measured loss window.
The drill checks wrong-key rejection, owner unlock, recovered registry,
vault and source, and fence activation before dispatch.
