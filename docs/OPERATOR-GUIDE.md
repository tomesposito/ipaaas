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
upgrades into a fresh root (the signed upgrade channel is covered in
the upgrade section, added with the release-channel work).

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
