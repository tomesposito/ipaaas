# Issue #57 · Shared Go workload

January 1, 2027 · Local `main` · Base `103b182` · Move `e539b8a` · B-01 note `b53039f`

The maintained [`workload/`](../workload/) directory sits alongside both editions because both build from the same Go module. Only `main.go` and `go.mod` moved. Both editions built the original and patched contacts jobs from an archive containing just `tenant/`, `serverless/` and `workload/` (exit 0).

## Consumers and packaging

- [Tenant runtime](../tenant/runtime.py) resolves `WORKLOAD` as `HERE.parent / "workload"`. `contact_source()` still edits literal strings in `main.go`. `build()` reads the same `go.mod` for contacts and invoices. The invoice source stays in `tenant/workloads/`.
- [Controller](../tenant/controller.py) copies the tenant image to `vm/image/` and the module to `vm/workload/`. The worker starts in the copied image, so the parent of the directory containing `runtime.py` is the VM root.
- [Serverless](../serverless/build.py) already uses `runtime.WORKLOAD` and `runtime.contact_source()` in `compile_jobs()`. The deployment ZIP takes the job index and its referenced objects. No separate source path needed editing.
- [Installer](../packaging/install.py) assembles a ZIP from `git archive --format=tar HEAD`. No path list needed updating. The ZIP contained exactly the two expected files under `workload/`, with matching bytes and no entries under `spike/workload/`. Assembly, SHA-256 verification, install, repeat install and `python3 packaging/install.py selftest` all exited 0.

The QEMU controller fixture packages selected tenant modules and omits the Go source. A separate local check exercised the copy from the installed ZIP. It ran `Machines.step()` for VM creation and image application, compared both copied files byte for byte, and imported `runtime` from `vm/image/` in a fresh process. The copied runtime resolved `vm/workload/` and reproduced both generated source hashes and the module hash without a `vm/spike/` directory (exit 0).

## Repository search and file identity

Both searches printed nothing and exited 1 (no matches). The scope includes the controller, tests and installation scripts.

```sh
git grep -n -F 'spike/workload' HEAD -- tenant/ serverless/ packaging/
git grep -ni 'spike' HEAD -- tenant/ serverless/ packaging/
```

Outside those directories, `git grep -il spike HEAD` finds the experiment record, its binary ignore rules, historical design and queue documents, this report, and the two preserved Go files. The Go module identifier `ipaaas/spike/workload` and the B-01 comments in `main.go` refer to the original experiment. Neither directs a filesystem lookup. [The B-01 report](../spike/SPIKE-B-01-REPORT.md) now links to the maintained source. The harness runs the local binaries directly. The harness, host, results and both ignored binaries stayed in place.

`git diff --name-status -M100% 103b182 HEAD -- spike/workload/ workload/` reports `R100` for each file. For each name, `git show "103b182:spike/workload/$name" | cmp - "workload/$name"` exited 0. SHA-256 matched on both sides.

| File | SHA-256 before and after |
| --- | --- |
| `main.go` | `d5b9276b20dda6a4403b7a8ae9dab7fdc14e45d516e87391f8f820dc775ff9bd` |
| `go.mod` | `421480359b6c4a74bd0350787f472376cba6c9d6dbdf56d9ce57f4e836ca58ed` |

## Digests and existing pins

**Workload content is unchanged.** `runtime.save()` hashes bytes. Both builders stage the files as `main.go` and `go.mod` in a temporary directory and use `-trimpath -buildvcs=false`. A local comparison against a clean `103b182` checkout found identical tenant build records for original contacts, patched contacts and invoices. Serverless `jobs.json` and all five referenced objects matched byte for byte. Both editions produced these generated source hashes.

| Contacts | SHA-256 before and after |
| --- | --- |
| Original | `d4ac1fd5559fc9deb339db432ecd7a7a36ee45450988d5ac0fcd593990e5dd3f` |
| Patch | `1b4ce4d97f857183655861cd81a4bce9f1f302a5a999136c03a204b5a36377e5` |

**Existing pins bind to the runtime.** [Engine.preview()](../tenant/engine.py) hashes the full manifest. Both `runtime.environment()` and [`runner.environment()`](../serverless/runner.py) include the contents of `runtime.py`. Its path literal changed, so its hash changed from `faca23a2ca0d` to `77487f75542f` (prefixes). This was the only difference in either environment map. With otherwise identical job data, both verifiers accepted the current environment and rejected the base environment. A pre-move pin therefore fails the existing execution check under the new runtime. No verification or migration policy changed.

**Release digests include paths.** [`tree_digest()`](../tenant/upgrade_channel.py) hashes relative paths and contents. Moving only the two files in a scratch tree changed that digest. The ZIP checksum also covers member names. The controller image measurement and [volume software digest](../tenant/volume.py) changed with the Python files they measure. Neither reads the Go path. These checks remain intact.

## Regression results

The checks ran in clean local clones on Linux with Python 3.12.3, Node 24.22.1, Go 1.23.4 and the persisted kernel file (6.8.0-151-generic). All data was synthetic. The tests used loopback doubles, mocked AWS services and networkless QEMU guests. No vendor accounts, live credentials, external calls or spend.

```sh
export PATH="$HOME/workspace/tools/go1.23.4/bin:$PATH"
export IPAAS_DRILL_KERNEL="$HOME/workspace/tools/drill-kernel/vmlinuz"
```

| Command | Exit | Result |
| --- | ---: | --- |
| `python3 tenant/acceptance.py` | 0 | Owner flow, drift, discrepancy, watchdog and recovery passed |
| `python3 tenant/reference_suite.py` | 0 | 4/4 workloads each on Cedar / Quartz and Birch / Slate |
| `python3 tenant/connector_conformance.py` | 0 | 3/3 contracts, 6/6 pinned recoveries, read-only Stripe pin and all six library broker probes passed |
| `python3 tenant/controller_acceptance.py` | 0 | `B05_RESULT` for both synthetic tenants, including claim and restart |
| `python3 tenant/drills.py` | 0 | 7/7 gates passed, including one investigation for 101 matching events and all 20 webhook events drained |
| `python3 serverless/build.py --jobs-only` | 0 | Original and patch built offline |
| `python3 -m unittest -v` in `serverless/` | 0 | 22/22 passed, 18 backend and 4 browser |

The serverless suite used a temporary virtual environment with `requirements-dev.txt` installed from cached wheels only. I interrupted a slow disk-backed unit run during the 2,500-job SQLite fixture (exit 130, no failed assertion) and restarted the entire suite with `TMPDIR=/dev/shm`. No regression failed.

## Help center and handoff

This internal source move changes no user workflow. The Help Center Standard excludes changes without a user-visible effect from release notes. No knowledge base article or release-note entry was needed. The work remains local for review. Nothing was published or deployed.
