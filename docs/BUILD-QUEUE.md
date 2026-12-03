# ipaaas — Build Queue (ITD)

Dec 3, 2026. The project's plan, worked with the AIPM process: the SDD is the design of record (`AGENTIC-IPAAS-SOLUTION-DESIGN-v1.md`), the IDD queue is ruled (D-01..D-09, S-01..S-03 in `AGENTIC-IPAAS-RULING-SHEET-v1.md`), and this file is the ITD queue the build loop works from. Per Tom, Dec 3, 2026: keep this plan; use the AIPM loops and process — not a case. (AIPM learning G14, filed in the AIPM process learnings the same day.)

## Loop discipline (inherited from the AIPM process and Tom's other build loops)

- One item per run, in number order. A brief is saved before every build; the brief is the resume path if a run is interrupted.
- Verify before declaring done: the item's own acceptance checks, run and recorded — not the builder's say-so.
- Synthetic data and test destinations only, until the gates drills (B-03) pass. No live tenant credentials before that, per the SDD's pre-live-credentials gates.
- New decisions that surface during a build become IDDs in the ruling sheet and go to Tom — they are not decided inside a build.
- Design-first gate: anything that changes the product surface goes back through the SDD and Tom's approval before it is built.

## Queue

### B-00 — Repo and license (first, small)
Create the public repo for the platform under Apache-2.0 (D-09): license file, README stating what the platform is and is not (per the SDD product line), the SDD / ruling sheet / flows / this queue as the founding docs. No code yet.
*Acceptance:* repo exists, license present, docs published, README claims nothing the SDD does not support.

### B-01 — Go vs. WASM spike (settles D-03's open half)
Build reference workload #1 (scheduled two-system sync) twice: as a native Go binary and as a WASM module under a capability host sketch. Same inputs, same fixtures. Compare: cold start, memory, denial behavior (a module/binary attempting an ungranted effect), timeout, crash, checkpoint/resume, dependency-lock behavior, and how hard the agent patch loop is against each form.
*Acceptance:* a short evidence report in this workspace; D-03's runtime form recorded as settled in the SDD, with the numbers.

### B-02 — Tenant VM skeleton
The thinned integration agent on one VM: local scheduler + run registry (one store), vault with stand-in-token substitution, egress service (allowlist-first, DNS-pinned), watchdog/on-boot recovery, the three tenant screens (Chat landing with status strip, Jobs with runs inside and the cross-job alert banner, Keys) at functional quality. Runs reference workload #1 end to end on synthetic data.
*Acceptance:* a job created in chat (flow J1–J6 in `FLOWS-v1.md`) runs on schedule with no model in the loop; a forced API-drift break wakes the agent, produces a patch card, and re-pins on approval.

### B-03 — Gates drills harness
The seven pre-live-credentials drills from the SDD as repeatable, recorded exercises: handover, denied operation, lost acknowledgement, reboot, restore, model-off, workload envelope. Includes the D-06 envelope measurement (compile + two overlapping syncs + a webhook burst, with headroom) and the F01 effective-permissions matrix, demonstrated not asserted.
*Acceptance:* all seven drills pass on the reference deployment, with evidence filed per drill; D-06 size confirmed or revised from the envelope numbers; maximum data loss and restore time for D-08 measured and recorded in the SDD.

### B-04 — Reference workload suite, completed
Workloads #2–#4 from D-02: webhook-triggered job, polling job with checkpoints, money-adjacent job against a test destination exercising point-of-effect approval and the denied-operation drill. Vendor names are fixtures; a workload that only passes for one vendor pair is a platform bug, not a workload pass.
*Acceptance:* all four workloads run green on the reference deployment, synthetic data, with the suite runnable by someone who is not us (the install test in kill-criterion terms: the platform's first outside installer is the real Gate 1 — tracked in the SDD, not as an AIPM case).

### B-05 — Controller skeleton (last, deliberately)
Provision / start / stop / destroy a tenant VM from an image; lifecycle metadata only, per D-04; the C1–C5 flow from `FLOWS-v1.md`, including idempotent provisioning and the claim handover that destroys bootstrap credentials.
*Acceptance:* a second tenant VM created through the controller and claimed under a separate owner identity, with the operator demonstrably unable to see into it (the F01 matrix, exercised end to end).

## Parked / out of queue

- Brand name — the working name is **ipaaas** (Tom, Dec 3, 2026); a clever brand name is a later exercise, as the project gets further along. Not a build item, and nothing waits on it.
- Hosted controller, any paid layer — ruled out for v1 (D-07). Not a build item.
- Connector breadth beyond the reference suite — after B-04, and only with named maintainers per connector (F19).
- Marketing surface — none until there is something an outside installer can run.
