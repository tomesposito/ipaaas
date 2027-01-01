# B-01 — Go vs. WASM spike: evidence report

Dec 3, 2026. Build queue item B-01. Settles the open half of D-03 (runtime form) with evidence, per the queue's acceptance.

> The shared Go source and module moved to [`workload/`](../workload/) at the repository root. This directory now holds only the B-01 experiment record, including the harness, host, local binaries, results and report. The paths below describe the original run.

## What was built

Reference workload #1 (scheduled two-system sync) as ONE shared Go source (stdlib only), compiled two ways:

- **Native:** `go build` → linux/amd64 binary (2,919,595 bytes)
- **WASM:** `GOOS=wasip1 GOARCH=wasm go build` → WASM module (3,324,140 bytes), run under a capability host sketch: Node's built-in WASI, which hands the module only a preopen of its work directory (`/work`) and an allowlist of three env vars. Nothing else.

The workload: read a 120-row CRM fixture, dedupe on email (latest `updated_at` wins), reject rows with no email, reconcile a completeness check (fetched = kept + duplicates + rejected, else the run fails), write the warehouse destination, checkpoint after every commit. Synthetic data and test destinations only. Toolchain: Go 1.23.4, installed under `~/workspace/tools/`. Code and raw results: `~/workspace/projects/ipaaas/spike/` (`workload/main.go`, `host.mjs`, `harness.py`, `results.json`). The harness ran every measurement; the numbers below are its output, run twice with consistent results (report uses the final run).

## Results

| Test | Native Go | WASM under WASI host |
|---|---|---|
| Correctness (same fixture) | 120 fetched, 95 kept, 20 dup dropped, 5 rejected, completeness reconciled, watermark 2026-12-02T09:00:00Z | Identical in every field |
| Cold start, full sync, median of 20 | **11.84 ms** | 285.78 ms |
| Peak RSS, full sync | **11,284 KB (~11 MB)** | 99,020 KB (~97 MB, includes the Node host process) |
| Denial: program tries to read `/etc/passwd` (ungranted effect) | **SUCCEEDED** — read 1,191 bytes, exit 10. Nothing stopped it: a native binary holds the VM user's ambient authority. | **BLOCKED** — `open /etc/passwd: Invalid argument`, exit 11. The host never granted a capability covering `/`, so the path cannot even resolve. |
| Timeout (5 s sleep, 500 ms harness limit) | Killed by supervisor at 502 ms | Killed by supervisor at 508 ms |
| Crash + checkpoint/resume | Crash after 2 commits (exit 3, destination at 2); resume commits 93, skips 2, ends at 95 unique emails, no duplicates | Identical |
| Dependency lock | Zero external dependencies: no `go.sum` exists; both targets build offline with `GOPROXY=off`. Pin = Go version + source. | Same source, same result |
| Cold build time (first build) | 12.9 s | 10.4 s |
| Agent patch loop | One-token change (dedupe keeps "first" instead of "latest"), warm rebuild 1.72 s, behavior change verified (watermark fell to 2026-12-01T08:59:00Z, first record kept) | Same one token — it is the same source file — warm rebuild 0.56 s, identical behavior change verified |

## Reading the numbers honestly

- The WASM cold-start and RSS figures are dominated by the host sketch (a fresh Node process per run: Node startup + module compile). A long-lived host that instantiates modules per run would cut both sharply. What the spike actually proves about the WASM form is the denial result and identical semantics — not that WASM is 24x slower in principle.
- The native figures are the floor any host must beat or justify: ~12 ms and ~11 MB for the whole job.
- Timeout is a supervisor property, not a runtime-form property: the harness killed both at ~500 ms. Neither form enforces its own timeout; the platform's runner must, for both.
- Crash/resume behaved identically because checkpointing lives in the workload (checkpoint after every commit), not in the runtime. That is a design rule the spike confirms: resume semantics belong to the job contract, not the form.

## Settlement of D-03's runtime form

The evidence supports the ruled direction (D-03 option A) with one sharpening:

- **Go stays the default compiled target and the authoring language.** One source, both forms, identical outputs; the agent patch loop is a one-token change either way because there is only one source to patch.
- **WASM is confirmed as the intended runtime form for pinned jobs, on the denial evidence** — the one test where the forms differ in kind, not degree. A native binary that goes wrong (or is patched badly) can read anything the VM user can read; the same source as a WASM module under a capability host cannot resolve a path it was not granted. For a platform whose trust claim is that pinned jobs hold only their granted effects, that difference is the claim.
- **Sharpening for B-02:** the runner must supervise both forms (timeout, kill) and the checkpoint contract stays in the job, per the two neutral results above. And B-02's runtime work should use a long-lived WASM host, not a process-per-run host, so the cold-start/RSS cost measured here does not become the platform's steady state.

This settlement is recorded in the SDD under D-03. No new decision was needed: the evidence confirmed the ruled option instead of contradicting it.
