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

**Phase 1 (B-00→B-05) complete and published, Dec 4, 2026.**

## Phase 2 (approved by Tom, Dec 4, 2026 — scoped in `PHASE-2-QUEUE-DRAFT.md`)

### B-06 — Connector contract + first real connectors
A written connector contract (operations, effect classes — read / write / money-adjacent, idempotency and effect-ID rules, error taxonomy, credential needs; the broker's per-connector operation contracts from B-02/B-03 become the spec), then the first real connectors against vendor sandbox/test endpoints only — no live credentials (a separate Tom go-ahead, even though the B-03 gate has passed). First three chosen by effect shape, per Tom's approval of the draft: (1) a generic REST/webhook connector, (2) one real SaaS with a sandbox (OAuth-style key handling), (3) one money-adjacent sandbox (point-of-effect approval against a real vendor's test mode). Named products are picked at build-brief time. Named maintainer per connector (F19); draft kill criterion 4 watches drift cost.
*Acceptance:* the contract is written and in the repo; each connector passes a conformance run (the reference-suite checks pointed at its sandbox); no live credential used anywhere.

### B-07 — Installable by someone who is not us (Gate 1 packaging)
One documented install path: image + install script + a short operator guide (provision a tenant, hand over the claim link, read lifecycle state, upgrade via the signed channel, back up / restore). The guide is the product being tested.
*Acceptance:* a clean-environment install run by the sweep from the guide alone, no builder knowledge, ending with the reference suite green on the fresh install. On that pass the install path is declared ready and the 90-day second-operator clock (draft kill criterion 1) starts; recruiting the outside installer is Tom's.

### B-08 — Brand name
A naming pass on the Lexicon/Placek lines: a short candidate list with reasoning per name, checked for the obvious collisions (GitHub, domain, trademark quick scan). Tom picks; the repo rename and doc sweep are a small mechanical build once picked. Prepared in parallel with B-06/B-07; must be ruled before B-07 outreach.
*Acceptance:* candidate list presented to Tom with collision checks; on his pick, rename executed and published.
*RULED Dec 5, 2026:* Tom picked **Errand**. Path there, for the record: the first-pass recommendation was Orrery; Tom picked it, a deeper screen found it crowded by live AI products (an AI-model platform, SuperNova Leap's "Orrery Platform," 2389 Research's Orrery), and Tom switched to Errand with the known collision in front of him — Runta's Errand (runta-dev/errand, "persistent AI teammates with their own cloud computers," a live open-source product) is a premise neighbor; Tom confirmed "rename anyway" on Dec 5. Brand adopted in the README and docs Dec 5, 2026. The GitHub repo rename itself needs Tom's web-UI step (the fine-grained PAT has no Administration permission — API rename returns 403): repo Settings → rename tomesposito/ipaaas → tomesposito/errand. Local directory names (~/workspace/ipaaas/, ~/workspace/projects/ipaaas/) stay as-is; they are internal.

## Parked / out of queue

- Hosted controller, any paid layer — ruled out for v1 (D-07). Not a build item.
- Marketing surface — parked until there was something an outside installer could run; that condition was met Dec 7, 2026. Site design + exact copy v2 approved by Tom Dec 9, 2026; the single static page is built at `docs/index.html` and published. Serving it on GitHub Pages (main, /docs) is a repo-Settings step for Tom — the repo token cannot enable Pages.
