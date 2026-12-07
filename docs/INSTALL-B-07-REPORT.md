# B-07 install acceptance

The Stage 3 harness installed the full platform from the operator guide,
ran all eight reference cases, applied a signed update with an invoice
awaiting approval, and restored an encrypted backup on December 6, 2026.
It builds on the committed Stage 1 installer (`packaging/install.py`) and
Stage 2 verifier (`packaging/release.py` and `tenant/upgrade_channel.py`).

## What the sweep can reproduce

From a clean local checkout, with the prerequisites in `docs/OPERATOR-GUIDE.md`
on PATH and `IPAAS_DRILL_KERNEL` pointing to the guest kernel, run the harness.

```sh
python3 tenant/install_acceptance.py
```

The checkout acts as a test release custodian. It builds the initial ZIP
twice from the committed tree in independent checkouts, verifies equal
SHA-256 digests, and prepares a second full release. A comment in the
second WASM host changes its measured runtime digest without changing
invoice semantics. The custodian generates a throwaway Ed25519 seed in
memory and hands over public verification material, signed documents,
the ZIPs, the standalone installer and the guide.

The operator shell starts in that delivery directory with an empty home
and a restricted environment. It runs the eight shell blocks printed in
the guide in order. The installer and operator commands need no package
registry or source checkout. Missing evidence or a nonzero command
status fails the harness. The fleet drill provisions and claims two guests.
The reference workloads use disposable tenants. The update rehearsal keeps
its own claimed tenant, registry, authority, approval and destination across
the update. The encrypted restore uses the B-03 guest fixture and external
owner custody. To perform a manual handoff, the guide's `prepare-kit`
command leaves the same delivery inputs in a new directory and prints the
version and digest for the custodian to supply separately. I also followed
the install block in a standalone kit and compared the delivered and
installed guides byte for byte.

## Recorded harness output

A fresh clone of `3b768ee` supplied the inputs. The complete guide run
exited 0. The later `311ddc6` handoff change preserved all eight operator
shell blocks byte for byte. The selected output includes both release
digests and the job pin on each side of the switch.

```text
REPRODUCIBLE initial bundle 5689f160ffdf0f65def98f4fdf57d9f03ed512e741139bc5cccd049db5366a6a
4/4 workloads passed on 2 pairs each
Signed security release 2
REFUSED signature does not verify
REFUSED signer key revoked
REFUSED digest mismatch: expected 6bb9192695791971fc8ed31354a6834df29eed7125600a78cf64fd2e80d3a188, got 5689f160ffdf0f65def98f4fdf57d9f03ed512e741139bc5cccd049db5366a6a
SUSPENDED invoice on pin 615845989738494a2f255a58a4fb870f5013ba3af0b28cb18ed705b75967588b
upgraded
REFUSED release is not newer than installed version (stale)
RESUMED same tenant and occurrence on pin 615845989738494a2f255a58a4fb870f5013ba3af0b28cb18ed705b75967588b; one USD 27.50 draft
RESTORE_RESULT {"loss": 1, "window": 4.363679300000001, "restore": 7.3604386}
INSTALL_ACCEPTANCE_RESULT all guide steps passed (541.6 s)
```

| Guide step | Elapsed |
| --- | ---: |
| Install and repeat install | 1 s |
| Provision, claim and read lifecycle state | 335 s |
| Eight reference cases | 34 s |
| Verify the signed advisory | 2 s |
| Check candidate refusals and suspend the invoice | 23 s |
| Apply signed release 2 | 3 s |
| Restart, approve and verify the receipt | 6 s |
| Encrypted backup and restore, including guest boots | 138 s |

The two fleet tenants reached Running. Provision and claim took
35.017 s and 16.819 s for the first tenant, and 51.286 s and 26.705 s
for the second with its deliberate failed scan and retry. In the storage
drill, 7.360 s elapsed from starting the copy on the recovery guest through
owner unlock, verification and fencing. The one lost job was the
deliberate post-snapshot commit. These are single-run timings on a shared host.

## Upgrade trust trace

| Role or decision | Observed boundary |
| --- | --- |
| Publisher and signer | The local test custodian signs the version, bundle SHA-256, security-fix flag, issue time, minimum version and key ID. A separately signed advisory identifies the security release. The signing seed stays in publisher memory. Trust comes from the supplied public key, independent of the example verification key shipped in the ZIP. |
| Reviewer and consent | The owner supplies trusted public keys and revocations, reads the verified advisory, then invokes the tenant-side upgrade. The test kit stands in for those local inputs. Independent release review and publication belong to the sweep. |
| Verifier and installer | The installed tenant checks document kind, signature, signer, floor and version. The installer authenticates the ZIP against the signed digest. A fresh installation must pass its smoke check before the release state switches. |
| Refusals | Flipping the signed security-fix flag, revoking the signer and swapping the signed ZIP each produced exit 1. After upgrading, the authentic initial release failed the strictly-older check. The rehearsal checked the on-disk state and release directory after each refusal. |
| Suspended run | The current UI and watchdog select the retained engine whose closure validates the tenant's pins. The loopback owner approved the original effect card. The original tenant, occurrence, pin and artifact completed with one matching receipt and one USD 27.50 invoice draft. A second approval returned HTTP 409. |
| Report recipient | The guest reports results to the local operator running the synthetic checks. The fleet store exposes lifecycle events and resource measurements. Tenant credentials, approval contents and vault data stay on the tenant side. |

The launcher validates all registered job pins against one retained runtime
before starting a service. If no single runtime satisfies that tenant, the
launcher stops. This run covers one suspended pin across a changed WASM
host and the same Node version.

## Regression results

All five commands exited 0 from a clean clone of `311ddc6`.

| Command | Exit | Elapsed | Result |
| --- | ---: | ---: | --- |
| `python3 tenant/acceptance.py` | 0 | 40.7 s | Tenant authoring, dispatch, fencing and watchdog recovery. |
| `python3 tenant/reference_suite.py` | 0 | 44.2 s | 4/4 workloads on each of two vendor pairs. |
| `python3 tenant/connector_conformance.py` | 0 | 24.4 s | 3/3 connector contracts across five cases. |
| `python3 tenant/controller_acceptance.py` | 0 | 103.1 s | Two claimed guests, lifecycle and encrypted-volume checks. |
| `python3 tenant/drills.py` | 0 | 146.2 s | 7/7 gates, including handover, reboot and restore. |

An earlier standalone controller run on checkpoint `6240de9` returned
HTTP 503 while stopping a guest. Other QEMU tests were running at the
time. The installed controller exercise passed, and the standalone
controller rerun with QEMU to itself passed, including stop and restart.
The cause of the earlier 503 was not established. The Stage 2 upgrade
harness also exited 0, including interrupted apply, rollback, minimum
floor and revocation through a key alias.

## Verification host and observations

The host used x86-64 Linux, Python 3.12.3, Go 1.23.4, Node 24.22.1 and
QEMU 8.2.2 with TCG. The reboot had cleared the previous drill kernel.
Before testing, I extracted Ubuntu's 6.8.0-31.31 amd64 kernel package
after matching its SHA-256 to the host's package index
(`fd2ed023c84163e62c73d3b7b613a9b004bd31e335641c23d42bd249e489fbe6`).
The guest boots used `-nic none`. All connector traffic used local doubles.
The temporary images and Go builds used `/var/tmp`.

The full release exposed two gaps in the miniature Stage 2 demonstration.
The platform needed a shipped smoke check, and the changed host digest
required a retained runtime for the suspended job. Direct installer checks
also confirmed that an incorrect initial digest failed before the target
was created and that repeating a valid install returned the same root.

The launch brief recorded remote main at `04176ca0`. This checkout has
no configured Git remote. An anonymous read of the specified GitHub main
tip returned HTTP 403, so its current revision is unverified. The sweep's
independent clean install is the decision point for the 90-day clock.

## Postscript — cold-review fixes and the sweep's independent pass (Dec 7, 2026)

A cold Codex review of the stage-3 diff (critical 0, high 4, medium 5,
low 1) was fixed pre-publish: byte-wise revocation comparison,
verified-copy install with installed-tree re-verification, explicit
trust documents, and authenticated retained roots in `launch()` (a
per-root tree digest recorded in the operator-owned state). The first
sweep re-run of this harness on the post-fix tree then failed at
"Verify the resumed run": `launch()` reported that no retained platform
verified the registered pins. Reproduction showed the digest-skip
branch, not a probe failure — an internal platform subprocess launched
without `-B` (for example the app server started by the acceptance
harness) wrote `tenant/__pycache__/*.pyc` into the installed root, the
recorded digest no longer matched, and the root was silently skipped.

The fix excludes derived `__pycache__` bytecode from both tree checks
(`upgrade_channel.tree_digest` and `install._tree_matches` — the `.py`
sources it derives from are still digested, and a tampered source still
fails), adds `-B` at the six internal subprocess launch points, and adds
`launch()` regression coverage to the upgrade harness: fallback to a
retained root that verifies the pins, tolerance of derived bytecode in
that root, and refusal of a genuinely tampered retained root. The
upgrade harness passes 21/21 checks.

The sweep then re-ran the full verification independently from a clean
clone of the fixed tree (Go 1.23.4 on PATH, persisted drill kernel):
`tenant/install_acceptance.py` exited 0 with
`INSTALL_ACCEPTANCE_RESULT all guide steps passed (394.2 s)` — the
resumed run started from the current root with the verified retained
runtime and completed the suspended invoice on its original pin — and
`acceptance.py`, `reference_suite.py`, `connector_conformance.py`,
`controller_acceptance.py` and `drills.py` (7/7) all exited 0 from the
same clone. On this pass the install path is declared ready and the
90-day second-operator clock starts on the publish date; recruiting the
outside installer is the operator's step. Remaining review mediums
(pin-aware restore activation, the storage fixture's key channel, two
harness coverage gaps) are recorded in the sweep state as follow-ups,
not blockers for the synthetic-data Gate 1 package.
