# Errand operator guide

For the operator of an Errand controller: the person who installs the
platform, provisions tenant VMs, hands over claim links, and reads
lifecycle state. The operator never sees a tenant's jobs, data, keys,
or logs — the controller holds lifecycle metadata only (D-04).

Every step below is a command or a checkable observation. If a step
cannot be followed literally, the guide is wrong, not the reader.

## Prerequisites

- A Linux machine with Python 3, Go 1.23, Node 24, and OpenSSL.
- The install bundle from the release custodian: `platform.zip`,
  `install.py`, and the bundle's SHA-256 digest, supplied through a
  channel separate from the bundle itself.
- For the provisioning exercise: QEMU (`qemu-system-x86_64`) and a
  drill kernel. Extract one from your distribution's kernel package
  (for example `linux-image-*-generic`) and point the exercise at it:

  ```sh
  export IPAAS_DRILL_KERNEL=/path/to/vmlinuz
  ```

  Without it the controller exercise stops with
  "Set IPAAS_DRILL_KERNEL to the B-03 drill kernel".

## Install

Start in the directory containing `platform.zip` and `install.py`.
Set `DIGEST` to the independently supplied digest.

```sh
export DIGEST="<digest from the custodian>"
export ROOT="$PWD/installed"
export PLATFORM="$(python3 -B install.py platform.zip "$DIGEST" "$ROOT")"
test -f "$PLATFORM/tenant/controller.py"
```

The installer verifies the digest before extracting anything and
fails closed on a mismatch. It refuses paths that would escape the
install root, and re-running it against the same digest is a no-op.
A different digest in an existing install root is refused — install
upgrades into a fresh root (see "Upgrade through the signed channel"
below).

## Provision a tenant and hand over the claim

Provisioning runs through the authenticated fleet console. The
console exercise below provisions a tenant end to end on synthetic
data: it creates the tenant VM from the platform image, delivers a
claim link to the owner's mailbox, and the owner claims the tenant
through the tenant's own endpoint. The operator sees the provisioning
steps and lifecycle state — never the claim link itself, which goes
to the owner's mailbox only.

```sh
python3 -B "$PLATFORM/tenant/controller_acceptance.py"
```

Exit code zero means: the tenant was provisioned, the claim link was
delivered to the recipient mailbox (not displayed to the operator),
the owner claimed the tenant, and a second claim attempt was refused.

Claiming destroys the bootstrap credentials. After a successful
claim, the controller's record for the tenant shows only that it is
claimed — the operator cannot log in as the owner, reset the owner's
credentials, or open the tenant's volume.

## Read lifecycle state

Lifecycle state — running or stopped, platform version, heartbeat,
CPU, memory, disk — is read through the fleet console, the same
surface used to provision. Anything beyond lifecycle metadata (job
names, schedules, keys, run contents) is not present in the
controller's store at all; there is nothing to grant or withhold.

The reference suite runs against a provisioned platform as the
standing health check:

```sh
python3 -B "$PLATFORM/tenant/reference_suite.py"
```

Exit code zero means all four reference workloads pass on this
install: the scheduled sync, the webhook job, the polling job with
checkpoints, and the money-adjacent job with point-of-effect
approval.

## Upgrade through the signed channel

Upgrades are pulled, never pushed (D-05). A release is a bundle plus
a signed manifest (version, bundle digest, issued-at, minimum-version
floor, signer key id), signed with Ed25519. The tenant side verifies
before anything is installed:

- the signer key is trusted and not revoked;
- the signature verifies over the manifest;
- the release is newer than the installed version (stale releases
  are refused);
- the installed version meets the manifest's signed minimum floor.

The upgrade installs into a fresh root beside the current one, runs
a smoke check, and only then switches the current pointer. The old
root stays intact and can be switched back. If an upgrade is
interrupted mid-apply, the tenant registry (including suspended
runs), the old pin, and the tenant identity are preserved, and the
upgrade can be completed or abandoned from that state.

A signed advisory channel flags security releases. Checking an
advisory never applies anything — pulling and consenting to an
upgrade stay with the owner.

The demonstrations are automated:

```sh
python3 -B "$PLATFORM/tenant/upgrade_channel.py"
```

To apply one pulled release to an installed tenant, the operator
runs the same code against the tenant's persisted state, the
release manifest, the bundle, and the trust store (trusted key ids
and revocations). It verifies and applies, or refuses and changes
nothing; the owner pulls and consents — nothing here runs itself:

```sh
python3 -B "$PLATFORM/tenant/upgrade_channel.py" upgrade \
  state.json manifest.json platform.zip trust.json
```

Exit code zero means provenance, revocation, stale/floor refusal,
staged rollout, interrupted-migration recovery, and the advisory
check all pass. Signing keys in this repo are TEST ONLY fixtures;
the private key is never committed.

## Back up and restore

Tenant data lives on a guest-encrypted volume (gocryptfs, per
B-03/D-08). To back up: copy the encrypted volume directory while
the tenant is stopped. The tenant key does NOT live on the volume
or in the controller — it stays with the tenant owner, outside any
snapshot the operator takes. An operator-side copy of the volume
exposes no plaintext.

To restore: provision or stop a tenant, place the encrypted volume
copy back, and let the owner supply the tenant key at start. Unlock
also reads the external owner-approved `.image` measurement — a
volume restored without its matching measurement will not unlock.
A wrong key is rejected and nothing mounts. After the volume opens,
the recovered registry is activated against the existing fence
authority before it is eligible to dispatch work (the B-03 restore
drill performs both steps). Measured on the reference
deployment (B-03 drills): restore completed 14.7 s after guest
boot; maximum observed data loss was one committed job over the
6.9 s since the snapshot (one trial) — see
`docs/DRILLS-B-03-REPORT.md`.
