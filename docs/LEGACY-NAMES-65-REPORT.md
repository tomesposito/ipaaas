# Errand #65 — Operator settings and labels

January 2, 2027 · Local `main` · Starting revision `7a9f005`

## Compatibility

| Setting | Primary name | Also accepted |
| --- | --- | --- |
| Kernel image for the QEMU exercises | `ERRAND_DRILL_KERNEL` | `IPAAS_DRILL_KERNEL` |
| Assigned IPv4 address for the native controller probe | `ERRAND_SCAN_ADDRESS` | `IPAAS_SCAN_ADDRESS` |

Existing runbooks can keep using either legacy name. When both names
are set, the Errand name wins. Install acceptance passes the selected
settings to its isolated shell under their Errand names and resolves
relative kernel paths before changing directories. The native scan default remains
`192.0.2.1`. The networkless guest still supplies its own test address.

Controller acceptance and the storage probe both call
`drill_kernel()` in `tenant/storage_guest.py`. If no explicit kernel
path is set, both use the first available match in this order.

1. `/usr/local/share/errand/drill-vmlinuz`
2. `/usr/local/share/ipaaas/drill-vmlinuz`
3. The lexicographically last regular file matching `/boot/vmlinuz*`

This preserves the storage probe's preference for a dedicated drill
image and removes the controller's conflicting first-match rule. The
persisted kernel and its symlink were left in place.

## Visible changes and limits

- The README, operator guide and existing install help article put the new
  settings first and mark each alias as also accepted. The January 2
  **Improved** release note covers the visible changes. Repository and
  Pages links and historical filenames stayed in place. No new article
  was needed.
- Only the description changed in `tenant/watchdog.service`. The service
  account `ipaaas`, working directory `/opt/ipaaas`, tenant directory
  `/var/lib/ipaaas/tenant` and fence `/var/lib/ipaaas-fence` are part of
  the installed layout. Renaming them would require a migration.
- The fleet list and create form say **Build label**. The identifier
  `B-05` comes from the build queue. `tenant/controller.py:19,177–184`
  uses `VERSION` as both a default and an equality check on creation.
  Its value, the submitted `version` field, stored records and the check
  are unchanged. Controller acceptance still requires a substituted
  value to be refused.
- Chat headings now read **Job plan**, **Test connections**, **Test
  results**, **Job version**, **Proposed fix** and **One write**.
  The original step identifiers remain in storage and `data-step`.
  I compared Chat, Jobs and Keys against `7a9f005` with synthetic cards.
  Only the six headings differed. Forms and disclosures were byte-identical.
- After #58 the install harness expected an obsolete heading and
  picked up two manual templates with placeholders as rehearsal commands.
  The harness now expects the current title. The guide marks those two
  templates as text. All ten command bodies stayed identical and the
  harness still requires all eight executable phases in order.

## Builder verification

I ran the commands in order from a clean local clone at `09058f2` with
Python 3.12.3, Go 1.23.4, Node 24.22.1 and the existing Linux
6.8.0-151-generic image at `$HOME/workspace/tools/drill-kernel/vmlinuz`.
The tests used synthetic data, local doubles, loopback sockets and
networkless QEMU guests. The serverless commands used a temporary
virtual environment installed offline from cached wheels for
`serverless/requirements-dev.txt`. Times below are elapsed whole seconds.

| Command | Exit | Seconds | Result |
| --- | ---: | ---: | --- |
| `python3 -B tenant/test_drill_settings.py -v` | 0 | 1 | 2/2 passed, including precedence and file discovery |
| `python3 -B tenant/acceptance.py` | 0 | 30 | Owner flow, scheduling, drift, discrepancy, watchdog and recovery passed |
| `python3 -B tenant/reference_suite.py` | 0 | 34 | 4/4 workloads on each of two pairs |
| `python3 -B tenant/connector_conformance.py` | 0 | 67 | 3/3 contracts, 6/6 pinned recoveries, read-only Stripe pin and all six library broker probes passed |
| `python3 -B tenant/controller_acceptance.py` | 0 | 204 | Legacy kernel name alone. Both tenants provisioned and claimed |
| `python3 -B tenant/drills.py` | 0 | 255 | Errand kernel name alone. 7/7 gates passed, including simulated reboot |
| `python3 -B tenant/install_acceptance.py` | 0 | 426 | 8/8 phases and crash recovery passed. Harness time after kit preparation was 412.2 s |
| `python -B serverless/build.py --jobs-only` | 0 | 13 | Both workload variants built |
| `python -B -m unittest discover -s serverless -v` | 0 | 110 | 22/22 passed in 109.136 s |

The install run supplied a relative `ERRAND_DRILL_KERNEL` and a
missing file for `IPAAS_DRILL_KERNEL`. The installed controller and storage
probe both booted. The harness reproduced the bundle across checkouts,
resumed the suspended invoice on its original pin with one USD 27.50
draft and restored the encrypted backup. The separate crash rehearsal
found one verified effect, a paused job, no receipt and no replay.

This host has no native FUSE device. I used test doubles to check the
arguments to the native controller and the install shell environment.
The default, each name alone and both names together passed for both
settings. The guest runs used real QEMU. The clone remained clean.

## Follow-ups for the sweep

No issues were filed or closed. Check for existing issues before filing
each item separately.

1. **Explain exact permissions and operations in plain language.**
   In `tenant/app.py`, `grants_sentence` and `manifest_summary` show
   grants such as `read crm.test/leads` and
   `once upsert warehouse.test/leads` in Chat summaries and expanded
   Jobs. Keys shows the exact scope. `effect_summary` shows operations
   such as `stage stripe.test/invoice-drafts` above Details alongside the
   description of the write. These strings encode the action, target
   and sometimes a one-use restriction. A translation must preserve
   those distinctions, the exact approval data and the row descriptions
   from #52. The summaries currently show the exact grants by design
   (see `docs/BRAND-B-16-REPORT.md`). A static label would lose detail.
2. **Reconcile the design document with the decisions already made.**
   `docs/AGENTIC-IPAAS-SOLUTION-DESIGN-v1.md:381,394–401` records the
   completed spike and rulings through D-09, then asks readers to rule
   again and run the spike. See `spike/SPIKE-B-01-REPORT.md` and the D-10
   connector library ruling in `docs/AGENTIC-IPAAS-RULING-SHEET-v1.md:107–117`.
3. **Decide whether to retain the historical public test key.**
   `packaging/test-signing-key.pub.json` already says TEST ONLY.
   `docs/UPGRADE-B-07-STAGE2-REPORT.md` mentions it. No code references
   its filename, key ID or public value. `tenant/install_acceptance.py`
   generates a fresh test signer and trust file in `publisher`.
4. **Define the VM distribution contents with Tom before filtering.**
   `packaging/install.py:22–34` packages the files from `git archive HEAD`.
   An assembled ZIP at `09058f2` contained all 330 tracked files, including
   160 screenshot PNGs, `docs/COHESION-64-REPORT.md` and
   `serverless/backend.py`. The intended contents may need Tom's ruling.
   Packaging, the public key and both design documents are unchanged.

The sweep owns independent clean-clone verification and publication.
No push, deployment or live service access occurred.
