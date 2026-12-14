# Agentic iPaaS — Ruling Sheet v1

Dec 2, 2026. For Tom to rule in one numbered shot, the way he rules IDD sheets.
Source: Solution Design v2 (`AGENTIC-IPAAS-SOLUTION-DESIGN-v1.md`, titled v2 inside).
Nothing here is ruled until Tom says so. A pick against the recommendation is still the ruling — record the pick, not the recommendation.

## How to answer

Reply with the decision numbers and your pick, e.g. `D-01: A, D-02: B, ...` — or "as recommended" for the lot, with any exceptions listed.

---

## D-01 First deployment — REFRAMED Dec 3, 2026 — RULED: A (Dec 3, 2026)

Tom's direction: the goal is a platform that is open source for others to leverage — not a specific integration product. D-01 and D-02 are reframed accordingly; the original "first customer / wedge job" framing is retired.

**Question:** Who runs the first reference deployment, and in what roles?

- **A (recommended) — Tom's own VM as the reference deployment.** Operator and owner roles exercised separately in the gates drills (second identity/person plays operator), so role separation is demonstrated, not assumed. The deployment must be installable by someone who is not us — external self-hosters are the audience from the start.
- **B — An external self-hoster first.** Proves installability immediately, at the cost of debugging our own platform through someone else's hands.
- **C — Both.** Reference deployment plus one external self-hoster in parallel.

**Unblocks:** what "done" means for the first deployment, and the install path the platform must ship with.

## D-02 Reference workload suite — REFRAMED Dec 3, 2026 — RULED: A (Dec 3, 2026)

**Question:** Which canonical jobs prove the platform's generality? (Replaces "wedge job.")

The suite is a conformance test for the platform, not a product offering. Synthetic data, test destinations, vendor names as interchangeable fixtures.

- **A (recommended) — Four workloads.** (1) Scheduled two-system sync with dedupe and completeness checks. (2) Webhook-triggered job. (3) Polling job with checkpoints. (4) Money-adjacent job against a test destination, exercising point-of-effect approval and the denied-operation drill.
- **B — Two workloads.** The scheduled sync and the webhook job only; polling and money-adjacent follow once the core is proven.
- **C — A different suite.** Name the general cases you want proven first.

**Unblocks:** the spike workload for D-03, the gates drills' test material, and the connector contract's first exercise.

## D-03 Compiled default — RULED: A (Dec 3, 2026)

**Question:** Go as the default compiled target, with WASM as the intended runtime form?

- **A (recommended) — Yes.** Agent picks language per job; Go is the default when a job is compiled. Rust only when a job is truly CPU-bound. TypeScript/Python only for low-frequency glue. C and Perl stay out.
- **B — Go default, no WASM direction yet.** Same default, but do not design toward WASM until a real job needs its capability model.
- **C — A different default.** Name it.

**Unblocks:** the agent skill that tells it how to choose, and what the runtime worker has to support.

## D-04 Controller metadata line — RULED: A (Dec 3, 2026)

**Question:** Is lifecycle metadata in bounds for the controller — running/stopped, version, heartbeat, CPU/memory/disk — with no view into jobs, data, keys, or logs?

- **A (recommended) — Yes, that line.** The controller needs to know a VM is alive, what version it runs, and what it costs to size and bill it. Nothing else crosses.
- **B — Even less.** The controller provisions and then goes blind, even to heartbeat — the tenant VM reports health only to its owner.
- **C — More is fine.** Name what the controller may also see, and why.

**Unblocks:** what the controller UI is allowed to store, and the trust sentence in any pitch.

## D-05 Upgrade mechanism — RULED: A as reframed (Dec 3, 2026) — pull, with a signed security channel; nobody pushes code into a sovereign VM. The options below are the pre-reframe text, kept for the record.

**Question:** Who moves a tenant VM to a new agent/image version?

- **A (recommended) — Tenant VM pulls.** The controller publishes a new version; the tenant VM pulls and applies it on its own schedule (or its agent applies it after the owner approves in chat). The controller can flag that an update is available — it cannot force it in.
- **B — Controller pushes.** Faster rollout, weaker trust story: the party that cannot see in can still change what runs inside.
- **C — Push for security fixes only, pull for the rest.** A split, with the split written down in advance so it is not decided per incident.

**Unblocks:** the rollout path and the security-patch promise.

## D-06 VM sizing and idle cost — REFRAMED Dec 3, 2026 — RULED: A (Dec 3, 2026)

**Question:** One VM size for v1, or sizes by tenant?

- **A (recommended) — One standard size for v1.** 2 vCPU / 2 GB / 40 GB, as prototyped — but not final until the workload-envelope measurement in the gates exists (review F17: a compile plus two overlapping syncs plus a webhook burst has to fit with room left for vault, scheduler, and UI). A tenant may also suspend when idle, with the stated cost that a suspended VM cannot receive a webhook or run a schedule until it wakes.
- **B — Small / standard / large from day one.** More choice, more provisioning surface before anyone runs it.
- **C — Size per deployment, measured from the reference deployment.** Ship one size, but treat the reference deployment's measurements as the spec for a second size before any external self-hoster needs one.

**Unblocks:** the Create Tenant form.

## D-07 Paid layer — REFRAMED Dec 3, 2026 — RULED: A (Dec 3, 2026) — no paid layer for v1

**Question:** Is there a paid layer, and what is it?

- **A (recommended) — None for v1.** The platform is free and Apache-2.0. No hosted controller, no meter, no billing in the controller. If a hosted layer ever makes sense, it is a separate future decision — and D-05's push option and D-04's billing fields only exist in that world.
- **B — Hosted controller as the paid layer, later.** We run the provisioning plane for people who don't want to; tenant VMs stay sovereign either way. Park the design, build nothing now.
- **C — Paid support / connector maintenance.** The platform stays free; what anyone pays for is maintained connectors and support.

**Unblocks:** whether the controller implements any billing at all.

## D-08 Backups — SHARPENED Dec 3, 2026 — RULED: A as sharpened (Dec 3, 2026) — guest-encrypted volume, tenant key outside the snapshotted disk, tenant export; lost key = unrecoverable, stated plainly

**Question:** Who holds the backup key, and what form do backups take?

- **A (recommended) — Guest-encrypted volume + tenant-held external key + tenant export.** All protected content sits on a volume encrypted inside the guest, its data key wrapped under a tenant key that lives *outside* the snapshotted disk. Controller snapshots (for a self-hoster, their own infrastructure's snapshots) hold ciphertext only. Restoring ciphertext and authorizing the restored guest to unlock are separate operations. Tenant can also export workspace + vault on demand. Lost key = unrecoverable, stated plainly.
- **B — Controller/infrastructure holds the key.** Restores get easy; "cannot see in" gets an asterisk the size of the whole promise.
- **C — Tenant export only, no snapshots.** Cleanest trust, and a dead disk is a dead deployment unless they exported recently. Maximum data loss = time since last export.

**Unblocks:** the delete/destroy flow and the restore promise.

## D-09 License — ADDED Dec 3, 2026 — RULED: A, Apache-2.0 (Dec 3, 2026)

**Question:** Which license for the open source platform?

- **A (recommended) — Apache-2.0.** Permissive, patent grant included. Maximum leverage by others, including commercial use — matches the stated goal. Amuse is Apache-2.0; OpenClaw is MIT.
- **B — MIT.** Same spirit, shorter, no explicit patent grant.
- **C — Copyleft / fair-code.** AGPL, or a sustainable-use style license (Windmill CE terms, n8n). Restricts a hosted competitor; the fair-code variants are not OSI open source, and copyleft deters some adopters.

**Unblocks:** the repo, and what anyone building on the platform is allowed to do with it.

## D-10 Connector library — RULED: A (Dec 14, 2026)

**Question:** Build a library of pre-built connectors for popular systems, shipped in the repo as pinned, conformance-tested packages (adapter, manifest template, recording double, conformance cases) that a tenant's agent can take off the shelf instead of building per ask?

- **A (recommended) — Yes, doubles-first.** Each connector is built to the vendor's published API and verified against a local recording double, per the B-06 pattern, and carries the honest label in the catalog: verified against a double built from the published API, live interoperability untested. First tranche of six, chosen to cover the common jobs and every auth and pagination shape: GitHub, Slack (full), Google Sheets, Stripe (full read), HubSpot, Airtable. One `sweep` issue per connector (Phase 4, C-01 to C-07); live sandbox verification is a separate later phase on its own ruling.
- **B — Library, but live-verified as built.** Couples the library to the sandbox-account decision and slows every connector to account-setup speed.
- **C — No library.** The agent builds per ask, as originally pitched; common systems get rebuilt per tenant, unproven each time.

**Ruled A as recommended, Dec 14, 2026.** No vendor accounts are created under this ruling: account creation and any live credential remain Tom's separate go-ahead, unchanged. Draft kill criterion 4 (connector drift cost) watches the library's maintenance burden.

**Unblocks:** Phase 4 of the build queue.

---

## Prototype screen questions

From the prototype screens drawn Dec 2. These are smaller than the D-decisions, but they change the UI build.

## S-01 Create Tenant — keep it thin? — RULED: A (Dec 3, 2026)

**Question:** Is the Create Tenant form really just name, owner email, VM size, and agent image, with keys added later inside the tenant VM?

- **A (recommended) — Yes, keep it thin.** The operator never touches a tenant's keys.
- **B — No, add more here.** Say what, and who it is for.

## S-02 Runs screen — separate, or inside Jobs? — RULED: A (Dec 3, 2026), with the review's condition: Jobs carries a cross-job alert banner (e.g. two jobs blocked by the same connection), and "effect unknown" is visually distinct from "failed safely"

**Question:** Does the tenant need a separate Runs screen, or is Runs-inside-Jobs enough?

- **A (recommended) — Inside Jobs.** Each job's detail shows its runs and logs. One less top-level screen, and runs only make sense in the context of their job.
- **B — Separate Runs screen.** A single timeline of everything that ran, filterable by job — better when a tenant is debugging across jobs.

## S-03 Default landing screen — Jobs, or Agent chat? — RULED: A (Dec 3, 2026), with the review's condition: a status strip (stale data, paused incident, expiring approval) exists on both Chat and Jobs, visible even when the agent is offline or out of budget

**Question:** When a tenant owner opens their VM, what do they see first?

- **A (recommended) — Agent chat.** Building and fixing are the primary work; Jobs is one click away. This matches "chat is how a job gets created."
- **B — Jobs.** Monitoring-first: the owner checks what ran before they ask for anything new.

---

---

## Codex review evidence — added Dec 3, 2026

From `CODEX-REVIEW-v1.md` §4 (21 findings: 3 critical, 13 high, 4 medium, 1 low). The review ruled nothing. These are the questions and evidence to weigh alongside each pick above; the full findings are folded into Solution Design v2 as requirements and pre-live-credentials gates.

| Decision | Evidence / question the review adds |
|---|---|
| **D-01** | Who can play the independent owner and operator in handover, lockout, and restore drills? For solo dogfooding, how is role separation demonstrated? For an external/parallel pilot, who fields an incident without guest access? |
| **D-02** | What real accounts, scopes, stable business IDs, vendor replay guarantees, and completeness checks does the candidate job require? Is alert delivery a third connector? What observed loss, duplicate, or delay would make the owner abandon it? |
| **D-03** | On the same fixtures and connector contract, which candidates pass denial, timeout, crash, checkpoint/resume, and dependency-lock tests? Cold build time, peak memory, patch effort, runtime cost under contention? Which interpreter/host-function version must each pin retain? |
| **D-04** | Which actors does "cannot see in" cover? For every field and infrastructure log: who produces it, receives it, retains it, and can join it with another source? Under each boundary, who detects a dead guest, establishes patch status, and reconciles a bill? |
| **D-05** | Who can label/sign a security release, change trusted keys, authorize installation, and verify rollback? Maximum patch delay, owner choice, and new plaintext-access capability per option? How does a suspended run survive the update? |
| **D-06** | What does the measured build-plus-sync peak leave for vault, scheduler, and UI? Per size/uptime policy: what still incurs charges when stopped, what can wake the VM, what happens to an incoming event or missed deadline? Note: sizing and suspension are separate choices — option C above groups them, and both can apply. |
| **D-07** | Idle, typical, and correlated-outage margins including blind support? Who pays when the product's connector breaks? Which meters reconcile independently within the D-04 line, and what does the owner see on a disputed invoice? |
| **D-08** | Who can decrypt each data class, authorize release after reboot, rotate or lose the key? Maximum data loss and restore time per option? Can a clean VM recover, the old VM be fenced, stale grants be invalidated, and deletion of provider copies be evidenced? Sharpened by F03: removing the key from a snapshot does not make it opaque — all protected content needs the encryption boundary. |
| **S-01** | With each form, how does the intended owner claim the correct VM, recover identity, and verify the in-guest Keys page? If provisioning is retried after address assignment, can the operator establish exactly one VM, one invitation, and one bill? |
| **S-02** | Can the owner find the cause of two jobs blocked by the same connection, distinguish "effect unknown" from "failed safely," and identify the exact approved version and next action? Time this task under each navigation option. |
| **S-03** | On first visit, after an ordinary morning run, and after an overnight approval expiry — how many steps to the owner's actual task? From either landing, can they see stale data, a paused incident, or an expiring decision while the agent is offline or out of budget? |

## After ruling

1. Record the picks in Solution Design v2 (D-01 to D-08, S-01 to S-03) and in `~/MEMORY.md`.
2. Walk the tenant-create flow (controller) and the job-create flow (tenant VM) screen by screen, with the ruled defaults.
3. Run the reference workload suite on the first reference deployment, synthetic first and then live per the gates, before any second deployment exists.
