# ipaaas — Solution Design v2

**Name:** the project is **ipaaas** (Tom, Dec 3, 2026) — *integration platform as an agentic service*: iPaaS with the extra "a" for agentic. A clever brand name comes later, as the project gets further along; ipaaas is the working name until then. (Filed as AGENTIC-IPAAS-SOLUTION-DESIGN-v1.md; earlier drafts say "Agentic iPaaS," the same project.)

Updated Dec 2, 2026, to match the architecture Tom confirmed in the diagrams the same day. Codex review findings (F01–F21, `CODEX-REVIEW-v1.md`, Dec 3, 2026) folded in Dec 3, 2026 — see "Pre-live-credentials gates" and the amended sections; finding numbers are cited inline where a requirement comes from the review.
Supersedes Solution Design v1 and the multi-tenanted design in the sections of the original concept draft. The concept draft is background only: where its central-scheduler / shared-control-plane guarantees conflict with this document, the guarantee is either re-owned locally here or explicitly lost — it is not silently inherited (F20). Builds on `AGENTIC-IPAAS-DRAFT-v1.md` for the original claim and economics, except where this document overrides it.

Not a product commitment. Decisions in the Open Decisions section are unruled unless marked otherwise.

## The product in one line

An **open source platform** (Tom's direction, Dec 3, 2026) that other people can take and run themselves: a controller that provisions a sovereign VM per tenant, and on that VM a thinned personal agent, focused only on integrations, that builds jobs as real code and lets boring code run them — Workato / Zapier / Boomi's job, done the way Muse operates.

That goal changes the framing of the early decisions. This is a platform, not a specific integration product: nothing in the core may be built for one tenant, one vendor pair, or one job. Specific integrations live in connectors and reference workloads, which exist to prove the platform's generality — they are examples and conformance tests, not the product. (License and any hosted/paid layer are separate decisions, not yet ruled.)

## Principles

1. **The controller is multi-tenant. Tenants are not.** The controller exists to set tenants up. It is not a shared runtime and it has no view into a tenant after provisioning.
2. **Each tenant is its own VM.** Isolation is a machine boundary, not a database rule, a schema, or a namespace.
3. **The agent builds, boring code runs.** A recurring job runs as a pinned artifact with no model in the loop. The model wakes only to set a job up, or to fix one that broke in a new way.
4. **The agent configures its own machine through APIs, never by hand-editing the platform.** Jobs are registered through the VM's local scheduler API. The agent never edits a crontab directly.
5. **Everything a tenant does stays on the tenant's VM** — jobs, data, keys, logs, memory — unless the tenant exports it, sends it out through one of their own integrations, or it goes to the model/memory services named in the data-flow section below (F04). That exception is disclosed, consented to, and minimized — never silent. Principle 5 is a claim about routine operator access; confidentiality against a malicious infrastructure administrator is a stronger claim and requires an independent root of trust (tenant-controlled infrastructure, or measured execution with tenant-controlled key release) — we do not make that stronger claim by default (F01).

## Architecture overview

```
                        ┌─────────────────────────────────┐
                        │  CONTROLLER (provisioning only) │
                        │  Operator UI · VM lifecycle     │
                        │  Create / start / stop / destroy│
                        │  Version rollout · Billing      │
                        └───────┬─────────────────▲───────┘
              create VM,      │                   │  heartbeat, version,
              bootstrap agent │                   │  CPU/memory only
                              ▼                   │
        ┌──────────────┐  ┌──────────────┐  ┌──────────────┐
        │ Tenant VM A  │  │ Tenant VM B  │  │ Tenant VM N  │
        │ own agent    │  │ own agent    │  │ own agent    │
        │ own UI/vault │  │ own UI/vault │  │ own UI/vault │
        │ own scheduler│  │ own scheduler│  │ own scheduler│
        └──────┬───────┘  └──────────────┘  └──────────────┘
               │ egress allowlisted per job
               ▼
        External APIs (HubSpot, Snowflake, Slack, ...)

        Package registry: connectors / skills / agent versions.
        Tenant VMs pull from it. It never calls into a tenant.
```

There is no shared execution plane, no shared database, and no central scheduler.

## The controller

The controller is a fleet manager, and nothing more. It can:

- Create a tenant VM from the tenant image and bootstrap its agent
- Assign the VM its address / domain so the tenant owner can reach its UI
- Start, stop, and suspend a VM (suspend stops the machine; the disk, and everything on it, stays)
- Destroy a VM on delete — deletion is the one place where "gone" has to mean gone, disk included
- Roll out new agent / image versions (mechanism open, see D-05)
- See lifecycle metadata only: running or stopped, agent/image version, a heartbeat, and resource usage (CPU / memory / disk) for sizing and billing

It cannot:

- See a tenant's jobs, scripts, runs, or logs
- See a tenant's data, in transit or at rest
- See or use a tenant's credentials
- Run, schedule, or inspect an integration

If the controller makes disk backups or snapshots, they are opaque blocks — it can restore a tenant's disk, it cannot read it. "Opaque" is a property to be *demonstrated*, not asserted: the protected content on the disk (job source, chat, fixtures, logs, checkpoints, state, vault ciphertext) sits on a guest-encrypted data volume whose data key is wrapped under an external tenant key, and authorizing a restored guest to run is a separate operation from restoring its ciphertext (F03; the exact construction is D-08's to settle).

**Effective permissions, specified (F01).** A lifecycle UI with no content fields does not by itself establish who can reach plaintext. Before any live tenant, we produce an effective-permissions matrix naming the trusted parties and who can do what at provisioning, in steady state, and in recovery — including: who owns the cloud account and console, who holds disk-attachment rights, whether any guest management agent exists and its disposition after handover, who can reset the owner's identity, who controls DNS and certificate issuance for the tenant's address, and who holds update signing keys — plus who can change any of those permissions. Handover binds a short-lived, single-use owner claim to a tenant-controlled identity and a verifiable VM identity; bootstrap credentials are destroyed or rotated at handover, and no controller-issued reusable login survives it. The acceptance test is exercised, not reviewed on paper: with separate operator and owner accounts, a tested operator role must fail to log in, reset the owner, mount readable storage, or substitute the software that receives a test secret.

The operator UI is therefore a lifecycle screen: tenant list with status, version, health, and resource use; create, suspend, and delete. There is no tenant-content screen at this level because there is nothing the operator is allowed to see.

## Inside one tenant VM

Everything below lives on that one machine, on its persistent disk, and is recovered after a reboot the way Muse's setup is: an on-boot check finds what was running, what was interrupted, and what needs resuming or reporting.

### Tenant web UI — three things only

Served from the tenant VM itself, not from a central app. The tenant owner connects only to their own machine.

- **Keys.** Connect, rotate, and revoke API keys and OAuth connections. The raw secret lives in this VM's vault and nowhere else.
- **Jobs.** The existing jobs: list, pause / resume, delete, and for each job its runs, logs, schedule or trigger, and current pinned version.
- **Agent chat.** A persistent chat window with the tenant's agent. Asks, plans, sample outputs, approvals, and patch diffs all happen here.

There is no visual integration builder. Building happens in chat. Managing happens in the two lists.

### The thinned agent

One agent per VM: a model, a tool loop, job memory, and skills, where a skill is a playbook for one integration or one class of task.

Stripped of the personal-assistant surface: no persona, no chat channels, no life context. Its whole job is integrations — building them, watching them, and fixing them.

It wakes for three things only: a new ask, an exception its jobs cannot handle, and a drift signal (see Failure handling — drift is observed by deterministic checks, not by the model watching). Any model-backed background work — health checks, memory distillation — is also a wake, is named as such, and is charged to the same budget (F14). The rest of the time it is idle and costs nothing in tokens.

### Data flow — model and memory services (F04)

The architecture diagram must show every recipient of tenant content, not just connectors: the inference endpoint, any embeddings service used by memory search, the alert channel, and the optional generalized-learning export. For each supported deployment we specify: who the recipient is, who pays, owner consent, data minimization (what is stripped before a prompt, response, or embedding leaves the VM), retention at the recipient, and credential custody. A controller-operated model proxy is a content recipient and is disclosed as one. Generalized learnings are an export like any other: their wording can identify a tenant, so a learning leaves only through the owner's approved export path. An ordinary scheduled run must work with model access unavailable and make zero model calls — that is a release test, not an assumption.

### Workspace

The VM's persistent filesystem holds script source, compiled artifacts, skills, agent memory, and a local state store (key-value plus tables) for the watermarks, dedupe keys, and cursors jobs need between runs. State never leaves the VM except through a job's own destination.

### Secure vault

This VM's vault only. Scripts and the agent reference a connection by name; the vault resolves the reference and injects the credential just in time for a run, scoped to that run. A secret never appears in a script, a log, or the agent's memory.

**The broker is the credential holder (F05).** Resolution happens at the connector-call boundary inside a broker service, not by handing the secret to job code. Each run carries a short-lived authenticated run identity; the broker grants it a particular connection, origin (including port), operation, and resource — never "any credential belonging to this tenant." Two jobs using the same vendor with different accounts must be unable to exercise each other's credentials, including via a copied surrogate or a caller-supplied job ID. Builds and previews run under their own identities against test connections. Where a connector protocol cannot work through the broker, that exception is named explicitly for that connector, not assumed away.

### Local scheduler and run registry

Scheduling is local to the VM, like Muse's crons. The agent registers jobs through the local scheduler API; it never edits a crontab.

The local scheduler owns, for this tenant only:

- What fires when — schedules and the other trigger primitives below
- A per-connector rate budget shared across this tenant's jobs, so two jobs cannot jointly blow one connected account's limit
- Concurrency locks per resource, so two jobs cannot overwrite the same table or file at once
- The run registry: every run, its pinned version, its status, and what it did

Because scheduling is local, a tenant's jobs can only collide with each other, and the agent that built them can see and fix the collision.

### Watchdog and on-boot recovery

A supervisor **outside** the scheduler checks the scheduler and the registry (F10 — the watchdog cannot be a job the scheduler itself must fire). It notices runs that died quietly, and restarts or reports them. After a reboot, the on-boot pass resumes interrupted work where it is safe to, and reports the rest to the tenant owner. Agent work dies quietly by default; this is the part that notices.

Recovery rules: durable claims and fencing so a stale worker cannot act after its lease is reassigned; at most one active dispatcher per tenant — a recovered copy starts with dispatch inhibited until it is validated and the original is fenced; integrity checks on the registry and artifacts, with a visible degraded state rather than an invented empty "healthy" registry; and who detects loss of the whole machine is answered under the D-04 boundary, not assumed. Full disk, missing artifact, damaged registry, and overlapping workers are tested cases, not surprises.

### Deterministic workers

When the scheduler fires, a worker runs the job's pinned artifact, with credentials injected just in time and network egress allowlisted to only the APIs that job uses. Then the worker dies. No model is in the loop.

Worker boundaries are enforced independently of the job's language (F05): filesystem, network (including DNS, redirects, IP families, local sockets, and cloud metadata endpoints), CPU, memory, process, and payload limits are the runtime's, not the script's promise. Diagnostics are field-minimized before logging, and stored logs/traces are checked against planted secrets in tests — redacting known encodings is a layer, not a guarantee.

## Job lifecycle

Example ask, in chat: "Every morning sync new HubSpot leads to Snowflake, dedupe on email, ping #sales in Slack if more than 50."

1. **Ask and plan.** The agent drafts a plan in plain language: what it will read, what it will write, what it will transform, what could go wrong. It lists the keys it needs; the tenant owner adds any missing ones on the Keys page.
2. **Build and test.** The agent chooses a trigger and a language for this job (below), writes the script, and tests it in its authoring sandbox against sample or recorded payloads. It shows sample output in chat. A job that has never produced a visible sample output does not go live.
3. **Approve and pin.** The tenant owner approves in chat. That artifact version is pinned and registered with the local scheduler.
4. **Run deterministically.** The scheduler fires; a worker runs the pinned artifact. Each destination operation carries a stable business-effect ID across retries and restores; intent is journaled before dispatch and the vendor receipt is recorded before the cursor advances (F07). Where the vendor genuinely supports idempotency, that gives one verified effect. Where it does not, an unknown outcome is a visible state with automatic replay stopped — we never claim an idempotency key guarantees "never double-writes" against a destination that ignores, scopes, or expires it. The run is written to the local run registry and the Jobs page, including an explicit "effect unknown" state distinct from "failed safely" (see S-02).
5. **Exception wakes the agent.** A new error or API drift wakes the agent in this VM. It reads the failing payload and logs, writes a patch, tests the patch against the failed payload, and shows a diff in chat.
6. **Fix compiles back.** An approved patch becomes the new pinned version. The old version stays available to roll back to.

Editing a live job is the same loop: new version, tested, approved, pinned.

## Authoring vs. runtime — language is per job

Authoring and runtime are different environments, on purpose.

- **Authoring sandbox** (only while the agent is awake): a full toolchain — Go, Rust, TypeScript, Python, bash, package managers, and a test harness. The agent picks the language per job, the way Muse picks per task, and states why.
- **Runtime** (every run, no model): only the artifact the agent produced. No toolchain, no agent, no chat history.

Language guidance, encoded as an agent skill:

- Low-frequency glue sync: TypeScript or Python is fine — faster to author and to patch, and the run cost barely matters.
- High-frequency, large-payload, or latency-sensitive: compile it. **Go is the proposed default compiled target** — a static binary, roughly 10–20 MB of memory, fast start, compile in seconds, and the agent writes it almost as easily as Python. Rust when a job is truly CPU-bound and worth the slower compile and patch loop.
- C is out: agent-written C on a machine holding credentials is a safety problem, and sandboxing it hard enough erases its speed advantage. Perl is out: the modern API and OAuth client ecosystem is too thin.
- Intended runtime form, longer term: WASM modules run with capabilities only — a host function for allowlisted HTTP with vault-injected credentials, a host function for the local state store, and logging. No syscalls, no raw filesystem. This is a direction, not a v1 commitment.

Whatever the agent chooses, the estimated run cost is shown before approval, so the choice is visible to the tenant owner.

## Triggers — primitives, agent-decided

The platform does not fix a trigger set per version. The VM provides primitives, and the agent picks and composes them per ask:

- **Schedule** — a cron-style schedule registered through the scheduler API
- **Webhook** — the VM provisions a unique endpoint for the job and routes calls to it
- **Polling** — a scheduled job plus a checkpoint in the local state store
- **Event / queue subscription** — where a connected system supports one
- **Manual** — run on demand from the Jobs page or in chat

**Entry rules differ by surface (F11).** Owner UI, webhooks, OAuth callbacks, and local-only services are separate routes with separate principals — a webhook sender and an OAuth browser cannot authenticate as the owner. We draw, per surface: routes, TLS termination point, and what the access log records. Owner sessions bind to the tenant's correct origin, with origin checks on browser/WebSocket traffic and renewed owner authentication for sensitive changes. Webhook deliveries are authenticated against the vendor's scheme, checked for freshness and duplicate event IDs, bounded in size/rate/queue, and acknowledged only after durable acceptance. TLS or request bodies are never terminated or queued at the controller — that would give it content visibility. Allowed public routes are re-verified after every upgrade, not just at provisioning.

## How a job breaks, and who fixes it

| Failure | Who handles it |
|---|---|
| Transient API error, rate limit, timeout | Deterministic retry with backoff. No agent, no human. |
| Known error shape, known fix | Deterministic handler in the script, or a compiled rule. |
| New error, API drift, data that looks wrong in a way no rule anticipated | The tenant's agent wakes, diagnoses from the failing payload and logs, patches, tests, and shows a diff in chat. |
| Money-moving, destructive, or irreversible action | Human approval, always — enforced at the point of effect (below), not just at pin time. The agent proposes; it never executes. |
| Agent cannot diagnose, or its patch fails its own test | Escalates to the tenant owner with the failing payload, the logs, and what it tried. |
| Silent drift — run "succeeds" but the data is wrong (renamed optional field returning nulls, a skipped page, a watermark that advanced past lost records) | Deterministic completeness checks wake the agent (below). A successful HTTP response is not evidence the data is right. |

**Approval binds the operation, not the job (F02).** "Human approval, always" is enforced where the request leaves the VM, by the connector broker, against an independently reviewed operation contract for each connector: account, resource, permitted fields, and effect class. A standing write grant allows the agreed writes and nothing beyond them — zero payments, deletes, or sends outside its scope, even to an allowed host. A once grant authorizes exactly the displayed effect, with its material parameters shown to the owner. Unclassifiable generic-HTTP or batch operations get a safe disposition (ask, or refuse), never a free pass from a method-to-class mapping. This is tested on every path — schedule, manual, webhook, preview, and patch — against a recording destination.

**Drift needs a measured signal (F15).** At authoring time the owner (with the agent) specifies per job: source identity, completeness and freshness bounds, permitted nulls, and update/deletion semantics. Every batch records fetched, accepted, rejected, and committed counts. A discrepancy, or unknown completeness, stops watermark advancement and alerts within a bound the owner set. Repairs are approved against an independent regression fixture, not only the failing payload — a patch that makes the sample pass while dropping valid records from later pages must fail its test.

Alerts go from the tenant VM straight to the tenant owner. The platform operator is not in this loop and cannot see it.

## Isolation, concretely

Isolation is the VM boundary. There is no per-tenant partitioning inside a shared system to get wrong, because there is no shared system at runtime:

| Layer | How it is isolated |
|---|---|
| Compute | One VM per tenant |
| Data and state | That VM's own disk and local stores |
| Agent memory and skills | Local to that VM's agent |
| Credentials | That VM's own vault; just-in-time, per-run injection |
| Network | Egress allowlisted per job, from that job's connections only |
| Logs | Local to the VM; scrubbed of secrets before they are written |
| Controller access | Lifecycle metadata only; no content access (see The controller) |
| Learning across tenants | Generalized learnings may cross only if a tenant's agent submits one out, in generalized form — for example "this vendor renames fields often, watch for it." Raw data, schemas, and job specifics never cross. There is no shared pipeline that could leak them by accident. |

## Connector and skill distribution

Connectors and skills ship as versioned packages in a registry that tenant VMs pull from. Someone owns each governed connector over time, because vendors break things weekly — that maintenance is the moat Zapier and Workato already have.

**Ownership is named, per connector (F19).** For each connector in the first job: a named maintainer and fallback, a test account, supported operations and API versions, release and revocation authority, and who owns failures at the connector/job boundary. A tenant-local patch can make one job green while the governed connector stays broken for everyone else — so a tenant can submit a synthetic reproducer through an owner-previewed export, the maintainer can test and publish a signed compatible fix, and other tenants evaluate it without their existing pins moving. That exercise is timed and its cost feeds the economics (F18).

**OAuth is a transaction, owned (F12).** Per vendor we establish before building on it: registration model, callback limits, scopes, PKCE and state binding, client-secret custody, rotation/reuse behavior, and app/account-level quotas. Refresh is serialized per connection, token writes are versioned, refreshes are staggered with bounded retries. A provider issuing a replacement token just before the VM dies, concurrent refresh by two jobs, provider revocation, and restoring an old backup over a current grant are tested cases. A lost grant becomes an actionable reconnect on the Keys page — never a token in a callback log, and never an agent wake per failing job. Note the cross-tenant consequence: shared vendor apps and accounts can hit quotas across VMs, so "jobs only collide within a tenant" is true of our scheduler, not of every vendor limit. One confidential client secret shipped to every VM is forbidden — loss of one tenant must not become an app-wide incident.

Execution always happens locally on the tenant VM. A tenant may also use a generic HTTP connection with an explicit allowlist, but a governed connector is the supported path — subject to the unclassifiable-operation disposition in Failure handling (F02).

## Fleet operations

- **Provisioning.** Create VM from image, bootstrap agent, assign address, hand the tenant owner their UI login. The tenant adds their own keys after handover; the controller never touches them.
- **Upgrades.** New agent and connector versions are distributed through the registry / image channel. Whether the controller pushes them or the tenant VM pulls and applies them is open (D-05). Transport alone does not establish trust (F09): for whichever mechanism is ruled, we trace publisher, reviewer, signer, installer, tenant consent or enforcement authority, and report recipient; demonstrate provenance verification, signer revocation, resistance to stale releases, staged rollout, and recovery from a migration interrupted with a run suspended — with the old pin's compatibility and tenant identity preserved. Advisory counts alone do not choose the transport; the comparison is maximum exposure window vs. new operator authority, per option.
- **Support and compromise recovery (F13).** There is no operator back door into a tenant VM. Help requires the tenant to export logs or grant temporary access, on their terms — and temporary access is named, tenant-approved, expiring, and locally auditable, with its access boundary disclosed. Recovery from a *compromised* VM cannot depend on evidence inside that VM (a compromised guest can falsify its own health and logs): the owner has a recovery path independent of guest chat covering external isolation, provider-side credential revocation, verified clean rebuild, selective state recovery, key rotation, and explicit reactivation. Support works from an owner-previewed, minimized export with a named recipient, retention, and deletion — and we measure what remains unknowable after local audit tampering, rather than pretending otherwise.
- **Delete.** Stop the VM, destroy the VM and its disk on a stated schedule, and confirm destruction to the operator. Nothing of the tenant's survives in a shared store, because there is no shared store.

## Economics, restated for this shape

A VM per tenant has a real base cost that a packed multi-tenant system does not. Pricing therefore needs a per-tenant base that covers the machine, before any usage.

In exchange: deterministic runs cost near compute only, and tokens are spent only on setup, exceptions, and drift — a small minority of runs. That is still the undercut against per-task iPaaS pricing, and the reliability win against a raw agent doing every run by reasoning.

**Cost it before claiming it (F18).** The undercut claim is unproven until three cases are costed with real numbers: an idle tenant for a month, a normal daily sync, and one vendor outage affecting ten tenants at once — using the actual host's running/stopped/destroyed tariffs, storage retention, measured model and build usage, a timed blind-support drill (F13), and allocated connector maintenance (F19). Report contribution per tenant (base + usage revenue minus those costs) for each pricing shape in D-07, including who pays when the product's own connector breaks. The review's illustrative math is a warning about shape, not a price: at one listed $12/month VM bundle, a single 15-minute support incident at an illustrative $60/hour loaded rate already exceeds the month's machine cost.

**Billing must reconcile within the D-04 line (F16).** Lifecycle telemetry alone cannot substantiate invoices for tokens, exceptions, or jobs — none of those are lifecycle fields. For each pricing option we identify payer, source of truth, units, allowed fields, cadence, retention, and dispute evidence, and reconcile an invoice without job IDs, prompts, or logs unless D-04 is explicitly changed. If guest-reported aggregates are used, the receiver validates a fixed schema, bounds metadata precision and frequency, and rejects free-text labels — and metadata from image pulls, DNS, monitoring, and support channels is counted as a disclosure surface too, not just the reporting endpoint.

The trust story is one sentence: your integrations run on your machine; we provision it, and then we cannot see in — with the F01 caveat recorded in Principle 5 about which adversary that sentence covers.

## What this is not

- Not a multi-tenanted SaaS runtime. No shared scheduler, database, or execution plane.
- Not a general personal agent. The tenant agent is thinned to integrations only.
- Not a visual integration builder. Chat builds; the UI manages keys and jobs.
- Not a replacement for human approval on money-moving or destructive actions.

## Appendix — Borrowed patterns (pattern extraction, Dec 2, 2026)

Ideas only, in our own words — no code copied, no project embedded as a dependency. Full notes with repo citations live in `patterns/AMUSE-PATTERNS.md`, `patterns/WINDMILL-PATTERNS.md`, and `patterns/OPENCLAW-PATTERNS.md`; the wider research dossier is the "Agentic iPaaS — Open Source Patterns" page.

### One approval system, from three sources

- **Amuse — one sentinel, scoped grants.** Every tool action proposes a typed action (class, target, purpose) to a single gate. Grant scopes are per class: read/write/send get once/task/always, web/submit get once/task/site, purchase gets once/deny only and can never be pre-granted; `forceAsk` reduces any action to once/deny. Unanswered cards expire (6h in Amuse) to deny.
- **Windmill — suspend and release.** An approval suspends the run, saves a checkpoint of completed step results, and releases the worker entirely — the wait costs one database row. Resume is by signed link, cancel event, or a timeout that can branch instead of fail.
- **OpenClaw — layered tool policy.** Access, tool policy, exec approvals, sandbox — each layer only narrows. Deny always wins, and a policy-removed tool is invisible to the model, not just blocked.

**Our version:** Amuse's sentinel, with Windmill's durable suspended-awaiting-approval state in the on-disk run registry (Amuse's wait is an in-memory promise — a restart kills it), resumed from the owner's authenticated chat session rather than a bearer URL, and OpenClaw's invisible-when-removed rule underneath. Job-centric classes (pin-job, patch-job, money-move) instead of Amuse's generic ones. This fills a gap in the design as written: we had pin-time approvals but no suspended state for long runs.

**Continuation is specified, not implied (F06).** A persisted card does not by itself define how a native program resumes. Every supported wait is an explicit step boundary with a versioned continuation: the registry persists the request digest, effect ID, parent pin, principal, account, policy revision, expiry, and checkpoint. Cards are rendered from that trusted record — agent prose, vendor strings, and sample output are inert text on the card, never instructions or parameters. Resolution is transactional (a grant is consumed exactly once), worker capacity and locks are released while waiting, and authority and state are revalidated before dispatch. Double-click vs. timeout, pause/delete, revocation, and re-pin across a reboot are tested cases; denial or expiry takes a safe branch only. Note the honest accounting from the review (F21): Windmill's zero worker occupancy during a wait is supported, but "the wait costs one database row" was our unsupported estimate — suspended runs retain inputs, step results, and execution history, and that storage counts in disk sizing (D-06) and privacy accounting.

### One per-VM egress service

Amuse's vault and its egress proxy merge into one service on the tenant VM:

- **Vault with stand-in tokens (Amuse).** The model only ever sees a random surrogate. The real secret (AES-256-GCM at rest) is swapped in only at egress, only inside an allowlisted auth header, only when the destination host exactly matches the credential's bound hosts. Surrogates in URLs or bodies are rejected; first use of any credential always asks; responses are scrubbed of the secret in plain, URL-encoded, form-encoded, base64, and base64url forms. Gap to close: Amuse has no OAuth/refresh, and its single key-file + weak key derivation is not copyable.
- **Egress control (Amuse).** Public-only, DNS-pinned (resolve all addresses, refuse if any is blocked, pin the connection to the checked address — anti-rebinding), redirects re-checked per hop, and the browser forced through a local forward proxy so the policy binds at the transport.

**Our version:** allowlist-first from the job's declared connector hosts, with Amuse's blocklist and DNS-pinning underneath, enforced structurally in the worker runtime. A job never holds a raw secret and never connects anywhere unchecked.

### Version pinning

- **Windmill — immutable versions identified by hash.** Every deployment is an immutable, full-content version identified by a content hash, in a linear parent chain; the path is only a pointer to the latest hash. Correction from the Codex review (F08/F20): Windmill's ordinary schedules follow redeployment — **hash-pinned schedules are our addition, not Windmill behavior**, and the appendix previously attributed them to Windmill in error.
- **Our version:** the schedule/trigger record stores the artifact hash, so an agent patch can be deployed and tested while the live job stays on the old hash until the owner approves re-pinning. Rollback is re-pinning the parent hash — for code; rollback does not undo external writes, and state-schema compatibility with the older version is part of the rollback test (F07). We add what Windmill does not: test evidence recorded on the version, because our approver is trusting an agent's work. Pin both source hash and built-binary hash, and freeze dependency resolution into the version at authoring time, never at run time.
- **The pin covers the executable closure (F08).** Source + binary + dependencies are not the whole of what determines behavior: connector packages, generated adapters, interpreter/runtime and host-function versions, effective skills, schedule arguments, and connection bindings all count. The approved manifest covers that closure, its capabilities, the connection identity, the trigger, and independent test evidence. The author (agent) writes drafts only; a separate service verifies the immutable bytes and conditionally promotes against the expected previous pin. Builds happen isolated from production accounts, from locked and verified inputs; install-time downloads and archive paths outside the install root are rejected. Taint and provenance survive fixtures, memory distillation, and later sessions. Deploying version B while version A is scheduled and suspended must still resolve A at execution.

### Scheduler and run registry

- **OpenClaw — scheduler inside the daemon.** Stored jobs, five schedule kinds (`at`/`every`/`cron` + `on-exit`/`stream`), four payload kinds, top-of-hour stagger, per-provider rate-limit backoff, missed-slot coalescing, and restart reconciliation that never auto-replays command/script payloads. Key inversion: upstream's default payload is an agent turn; ours is the pinned deterministic artifact.
- **Windmill — one store is queue, registry, and state.** One store holding the queue, completed jobs, and state makes a run's identity continuous and makes watchdog/on-boot recovery trivial: anything still marked `running` after a reboot is interrupted work. Test runs are first-class jobs, which makes our "no visible sample output, no go-live" rule auditable.
- **Windmill — triggers are attachments, not job types.** Every runnable gets every trigger; and **two-phase retries**: all constant attempts before the exponential phase, per step, with "continue on error with the error as the return value" so a job can decide instead of only dying. Ship as two agent-chosen presets.

### Failure handling

- **Windmill — layered error handlers, top layer is a runnable.** Five layers (in-script → flow handler with a `recover: true` verdict → schedule failure/recovery handlers → workspace handler → instance handler), all consuming one structured error shape. Collapses to three layers for us, where the top layer — "on unhandled failure, invoke this other thing with a fixed argument shape" — is the tenant agent waking. Keep the `recover: true` distinction (failed vs. failed-but-handled) and the recovery handler (fires when a broken schedule succeeds again).
- **Amuse — restart recovery retries only if the run provably didn't act.** Worth taking as the rule for our watchdog: never re-run a run whose side effects are unknown.

### Agent memory, skills, and taint

- **OpenClaw — two-layer Markdown memory.** Curated `MEMORY.md` injected at bootstrap (per-file budgets) + daily notes retrieved on demand via hybrid vector + BM25 search, with a background "dreaming" sweep distilling daily notes into long-term memory. Ours: distillation becomes a visible scheduled job; SOUL.md/IDENTITY.md are dropped entirely (persona = prompt-injection surface).
- **OpenClaw — SKILL.md system.** Instruction folders with YAML frontmatter, 7-tier loading precedence (workspace wins), load-time gating on declared requirements, per-agent allowlists separate from precedence, and a compact index with full text loaded lazily. Ours: cut to 3 tiers (bundled-signed / governed registry / tenant-workspace) and add "required vault connection" as a gate.
- **Amuse — memory sentinel (untrusted-read taint).** Tools that ingest outside content mark the run tainted; a tainted run's writes to memory files become force-ask with once/deny only, while facts told directly by the user save silently. Ours: widen the protected set to skills, connector configs, and pinned job artifacts; persist taint on the run-registry record (Amuse's is in-memory); set taint automatically from the result envelope rather than by a manual per-tool call Amuse already forgets in one place.
- **Amuse — scheduler guardrails.** The agent may not programme itself unchecked — its scheduler rules (a job may not schedule a job that schedules jobs, and related guards) map onto our local scheduler.

### Usage budget — agent wakes only

- **Amuse — weighted cost units, hard stop, graceful background pause.** Weighted units (input ÷1000, output ×4, images ×40, audio ÷10), an atomic per-day ledger in the tenant's timezone with a DST-correct midnight reset, a hard cap checked *before* each model call, and on cap-hit a transactional postponement of background jobs plus one deduplicated chat notice; per-tool step caps sit alongside.
- **Key inversion for us:** Amuse's scheduled jobs *are* agent runs, so the cap pauses the work. Our deterministic jobs use no model and must never pause; the cap gates only agent wakes (fixes/builds). Amuse's per-run token fields on its `runs` table are the shape to copy for D-07 cost attribution.
- **A pre-call check is not a hard bound (F14).** Checking the recorded balance before a call does not bound outstanding spend — one large completion, or concurrent wakes, can overshoot. Our version reserves a bounded cost atomically before dispatch and settles actual usage after, including failures with uncertain charges. Per-wake step, time, and output limits; concurrent-wake limits; incident fingerprinting so 100 identical failures during a pending patch produce one bounded investigation and one durable owner notice (not 100 paid investigations); retry ceilings; and reset-time jitter so capped tenants do not stampede at midnight. These rules apply to model-backed background work too.

### Hardening — defaults to invert

From OpenClaw's defaults and security history. The counts here come through secondary reporting and are hedged accordingly (F21): ~722 advisories by Nov 2026 including a maintainer-documented 9.9-rated advisory, large numbers of instances reported internet-exposed (the reviewed material does not establish how many allowed unauthenticated control or ran an affected version), and the ClawHavoc campaign of hundreds of malicious registry skills. The requirements below stand on their engineering merits and are verified against our own image, independent of those counts. Each borrowed security-sensitive claim in this appendix should carry its upstream release/revision, section, scope, and date — and distinguish upstream behavior, our estimates, and our product rules. Two corrections from the review are already folded in: Amuse's first-use/header-only checks are visible in its generic HTTP path, not universal across its connectors, and its key-derivation concern is key custody and absent rotation, not the hashing of high-entropy material; and OpenClaw documents an elevated host-execution mode, so "each layer only narrows" overstates the upstream guarantee — it is our rule, not theirs.

1. Sandbox ON for everything, with no off switch in the image.
2. Exec approvals on, allowlist-only; `ask: always` for money/delete/credential classes; delete any unsandboxed escape hatch entirely.
3. Loopback-only, proven at provisioning — externally port-scan each new tenant VM before handover.
4. Patch currency as a fleet feature — this makes D-05 security-critical (see below).
5. No public-registry installs, ever. Borrow only the mechanics (install CLI, origin/lock-file provenance) and invert the policy to a private, signed, digest-pinned registry the agent cannot install from.

### What this extraction changed in the decisions

- **D-05 (upgrades):** extraction recommends option C — push/auto-apply for security fixes only (after a grace period), pull for everything else. Still unruled; the evidence is now behind C.
- **D-08 (backups):** extraction surfaced a collision — Amuse backs up its key file together with its database, so an "opaque" controller snapshot of a VM disk would contain both ciphertext *and* key. "Tenant holds the key" needs a sharper option: the key must live outside the snapshotted disk (or the snapshot must exclude it), or option A does not mean what it says.

## Appendix — Codex review v1: required mechanisms and pre-live gates (Dec 3, 2026)

Independent review: `CODEX-REVIEW-v1.md` (21 findings: 3 critical, 13 high, 4 medium, 1 low). Verdict: ready for a first slice with synthetic data and a test destination only. No live tenant credentials until the gates below are demonstrated, not just designed. No decision in the Open decisions section is ruled by this review.

### Pre-live gates (all must be demonstrated)

- Owner handover with separate operator and owner accounts, a short-lived single-use owner claim, and a verifiable VM identity — with bootstrap credentials disposed of and guest-agent privileges named (F01)
- A denied operation: a standing write grant allows the agreed write and produces zero payments, deletes, or sends beyond its scope; a once grant authorizes exactly the displayed effect (F02)
- A lost vendor acknowledgement: drop the ack after the destination commits, then reboot/restore — the outcome must be one verified effect or a visible unresolved outcome with automatic replay stopped (F07)
- A reboot and an owner-verified restore: controller-only restore yields no readable canaries; an authorized fresh-machine restore works; the lost-key outcome is shown (F03)

### Required mechanisms, by finding

- **F01 Controller privileges (critical).** Produce an effective-permissions matrix for provisioning, steady state, and recovery — cloud account, console, disk attachment, guest management agent, identity reset, DNS, certificate issuance, update signing keys — including who can change those permissions. "No content fields in the controller UI" is not a privilege claim. To claim protection from a malicious infrastructure admin, name an independent root of trust (tenant-controlled infrastructure, or measured execution with tenant-controlled key release) and test whether that root can be altered.
- **F02 Approval must bind the operation (critical).** A connector broker needs an independently reviewed operation contract binding account, resource, permitted fields, and effect class. The owner sees the material parameters of any one-time effect, enforced where the request leaves the VM. Unclassifiable HTTP or batch operations get a safe disposition (deny or a narrower approval), not a generic write grant. Note the pattern-source correction: Amuse's generic tool maps GET to read and other methods to write, but does not identify purchases — its purchase class being non-grantable does not cover that path.
- **F03 Snapshot opacity (critical).** Excluding the vault key does not make a snapshot opaque. Trace every plaintext surface through capture, copy, boot, unlock, rotation, and deletion: job source, chat, fixtures, logs, checkpoints, state, journals, temp files, swap, and any memory-bearing suspend image. One testable construction is a guest-encrypted data volume covering all protected content, with its data key wrapped under an external tenant key — and release must be authorized to the original or a replacement guest separately from restoring ciphertext. Give all retained copies an expiry, and distinguish deleting the live disk from expiring backups and tenant-held exports. This sharpens D-08 further than the pattern extraction did: even with the key outside the disk, fixtures/logs/chat can disclose tenant data.
- **F04 Model and memory services missing from the diagram.** Draw the recipients of prompts, responses, embeddings, alerts, and optional shared learnings for each supported deployment, with owner consent, data minimization, retention, credential custody, and what happens when the model is unavailable. Test with a marked synthetic record across chat, diagnostics, and indexing, and check observed network traffic against the disclosed recipients. An ordinary scheduled run must complete with model access unavailable and zero model calls.
- **F05 Job isolation on one VM.** The broker is the credential holder, with a short-lived authenticated run identity and grants for a particular connection, origin including port, operation, and resource. Builds and previews get their own identities with test connections. Network and filesystem boundaries are enforced independently of the language (DNS, redirects, IP families, local sockets, cloud metadata). Two-job test: job A cannot use job B's handle at the same vendor or contact an undeclared service. Amuse's vault is a single-owner design; it does not supply this.
- **F06 Suspended approval resumption.** Specify a versioned continuation or explicit step boundary for every supported wait. Persist request digest, effect ID, parent pin, principal, account, policy revision, expiry, and checkpoint; render cards from that trusted record, treat agent prose and vendor strings as inert text, consume the grant once transactionally, release worker capacity, and revalidate authority and state before dispatch. Test double-click vs. timeout, pause/delete, revocation, and repin across reboot. Denial or expiry takes a safe branch only.
- **F07 Idempotency.** Assign a stable business-effect ID per destination operation across retries and restore, journal intent before dispatch, and record the vendor receipt before advancing the cursor. Document each destination's dedupe scope, validity window, reconciliation query, and the owner's action for unknown outcomes. Include state-schema compatibility in rollback tests.
- **F08 Approved manifest must cover the executable closure.** The manifest covers source, binary, dependencies, connector packages, generated adapters, interpreter, runtime host functions, effective skills, schedule arguments, and connection bindings. The author writes drafts only; a separate service verifies immutable bytes and promotes against the expected previous pin. Preserve provenance across fixtures, memory distillation, and later sessions. Note the attribution correction from the review: hash-pinned schedules are this design's addition — Windmill's ordinary schedules follow redeployment; do not attribute them to Windmill.
- **F09 Update trust.** For each rollout option, trace publisher, reviewer, signer, installer, tenant consent or enforcement authority, and report recipient. Demonstrate provenance verification, signer revocation, resistance to stale releases, staged rollout, and recovery from a migration interrupted with one run suspended. Note: the ruling sheet and this appendix previously stated different D-05 preferences; the review requires the IDD to settle publisher/signer/authority per option, not just push vs. pull.
- **F10 Scheduler watchdog.** Use a supervisor outside the scheduler for process health. Specify who detects loss of the whole machine under each D-04 boundary. Define durable claims, fencing, unique occurrences, atomic pin publication, consistent backups, and integrity checks. Start a recovered copy with dispatch inhibited pending validation and fencing of the original. A healthy tenant and a dead one must not both look silent.
- **F11 Entry rules per surface.** Draw routes, principals, TLS termination, and access-log fields for owner UI, webhooks, OAuth callback, and local-only services separately. Owner sessions bind to the correct tenant origin; webhooks authenticate deliveries, check freshness and duplicate event IDs, and impose size/rate/queue bounds, acknowledging only after durable acceptance. Test late duplicates, saturation, endpoint rotation, suspension, and resubscription.
- **F12 OAuth refresh.** Name, per vendor: registration model, callback limit, scopes, PKCE and state binding, client custody, rotation/reuse behavior, and app/account quotas. Serialize refresh per connection, version token writes, stagger refreshes, and bound retries. Test concurrent expiry, crash after remote rotation, provider revocation, and old backup. A lost grant becomes an actionable reconnect on Keys, without exposing a token in a callback log and without starting an agent per failing job.
- **F13 Compromised-VM recovery.** Give the owner a recovery path independent of guest chat. Drill external isolation, provider-side revocation, verified clean rebuild, selective state recovery, key rotation, and explicit reactivation. Temporary access is named, tenant-approved, expiring, and locally auditable, with its access boundary disclosed. Note the tension the review flags: the OpenClaw hardening checklist disallows a support login while this design permits temporary access — the IDD must settle it.
- **F14 Spend bound.** Atomically reserve a bounded call cost before dispatch and settle actual usage, including failures with uncertain charges. Specify per-wake step, time, and output limits, concurrent-wake limits, incident fingerprinting, retry ceilings, and reset jitter. Trigger 100 identical failures with one call's budget remaining and expect one bounded investigation, one durable owner notice, and continuing service for unrelated deterministic jobs.
- **F15 Silent data drift.** The owner specifies source identity, completeness/freshness bounds, permitted nulls, and update/deletion semantics. Record fetched, accepted, rejected, and committed counts per batch. Present discrepancies and stop watermark advancement when completeness is unknown. Test empty-but-valid days, a missing field with HTTP success, reordered pages, late updates, and two IDs sharing an email. Require an independent regression fixture before approving a repair.
- **F16 Billing evidence.** For each pricing option, identify payer, source of truth, units, allowed fields, cadence, retention, and dispute evidence. Reconcile the invoice without job IDs, prompts, or logs unless the human explicitly changes D-04. Validate any guest-reported aggregates at the receiver with a fixed schema, bound metadata precision and frequency, and no free-text labels.
- **F17 VM size envelope.** Measure cold build and patch latency, peak memory, disk growth, queue age, and UI response with two overlapping syncs and a burst of arrivals. Reserve capacity for control services and journal writes. Bound job CPU, memory, processes, payload size, and retention. Key locks and quotas on actual external account/resource identity where possible.
- **F18 Price must include the expensive minutes.** Cost an idle tenant, a normal daily sync, and one vendor outage affecting ten tenants, using the actual host's running/stopped/destroyed tariffs, storage retention, measured model/build usage, and a timed support drill (F13). Report contribution per tenant as base plus usage revenue minus those costs and allocated connector maintenance.
- **F19 Connector ownership.** For each connector in the first job, name a maintainer and fallback, test account, supported operations/API versions, release and revocation authority, and owner of failures at the connector/job boundary. A tenant-local patch must not leave the governed connector broken for everyone else; a maintainer must be able to test a synthetic reproducer from a previewed export and publish a signed compatible fix without moving other tenants' pins.
- **F20 Inherited guarantees.** In the IDDs, map every superseded component to its new owner or an explicitly lost guarantee, and record acceptance criteria separately from upstream behavior and unruled examples. Walk an unapproved draft through every trigger and confirm it stays inert.
- **F21 Source-claim corrections.** Attach a release or revision, upstream section, scope, and date to each security-sensitive borrowed claim. Corrections recorded by the review: Amuse's first-use prompting and header-only substitution are visible in the generic HTTP path, not all credentials (its IMAP client retrieves a password directly, calendar reads retrieve a secret feed URL); Amuse's key material is 32 random bytes, so its key derivation is not a password-guessing risk — the copyable key alongside the data and the absence of a rotation protocol are the demonstrated problems; Windmill's approval wait does not cost "one row" — it retains inputs and execution history; and the OpenClaw exposure counts (~722 advisories, 135k instances) come from a chain of secondary reports and do not establish how many instances allowed unauthenticated control. The hardening requirements stand on engineering merits.

### What the review says is genuinely strong (do not redesign)

- The agent builds and repairs, and routine work has no model dependency — an unrelated approved sync can still finish when model access or spend runs out. Preserve that as a release test.
- One tenant owns one execution history, scheduler, workspace, and credential namespace, with no shared job console.
- Approval promotes a tested version while the live job continues on its old version; pin identity at enqueue and keep it with the run through completion.
- Secrets captured directly in a tenant-controlled UI and resolved at the connector boundary.
- Keys, Jobs, and Agent chat describe the owner's actual tasks, whichever navigation and landing choices the IDDs settle.

### How this appendix changes the decisions

- **D-04:** the review asks which actors "cannot see in" covers and, for every metadata field and infrastructure log, who produces, receives, retains, and can join it. The ruling needs that actor list, not just the field list.
- **D-05:** per-option publisher, signer, enforcement authority, maximum patch delay, and suspended-run survival must be stated; the sheet and appendix previously differed on the preference.
- **D-07:** a meter must be independently reconcilable within the D-04 line, and the ruling must say who pays when the product's connector breaks.
- **D-08:** the key-exclusion fix is insufficient on its own; the ruling must cover all plaintext surfaces on the disk, release authorization, and backup expiry.

## Pre-live-credentials gates (from Codex review, Dec 3, 2026)

The review's verdict, adopted as a rule: **the first slice is built and demonstrated with synthetic data and a test destination. No tenant gets live credentials until these gates pass as exercised tests, not design reviews.**

1. **Handover drill (F01).** Effective-permissions matrix produced; owner claim exercised with separate operator/owner accounts; operator role demonstrably cannot log in, reset the owner, mount readable storage, or substitute software receiving a test secret.
2. **Denied-operation drill (F02).** Against a recording destination, on schedule/manual/webhook/preview/patch paths: a standing write grant produces the agreed writes and zero payments, deletes, or sends beyond scope; a once grant authorizes exactly the displayed effect.
3. **Lost-acknowledgement drill (F07).** A mock destination commits, its acknowledgement is dropped, the VM reboots and an older backup is restored: one verified effect where the vendor supports it, or a visible "effect unknown" with replay stopped.
4. **Reboot drill (F06, F10).** A run suspended awaiting approval survives a reboot and resumes at its original step (or reports precisely why it cannot); a recovered copy starts dispatch-inhibited and fences the original.
5. **Restore drill (F03, F13).** Owner-verified restore on a fresh machine works; a controller-only restore yields no readable canaries; the lost-key outcome is what the D-08 ruling says it is. Compromise recovery (clean rebuild, provider-side revocation, key rotation) is drilled with guest access unavailable.
6. **Model-off drill (F04, F14).** Ordinary scheduled runs complete with model access unavailable and zero model calls; 100 identical failures during a pending patch produce one bounded investigation within budget.
7. **Workload envelope (F17).** Before D-06 is ruled: measured cold build and patch latency, peak memory, disk growth, queue age, and UI response under two overlapping syncs plus a webhook burst, with capacity reserved for control services — the 2 vCPU / 2 GB figure is a prototype guess until this exists. Locks and quotas key on actual external account/resource identity where possible, not on connection aliases.

## Open decisions

- **D-01 First deployment — RULED Dec 3, 2026: option A as reframed.** Tom's own VM as the reference deployment, with operator and owner roles exercised separately in the gates drills (a second person or a second identity plays operator) so role separation is demonstrated, not assumed. External self-hosters are the audience from the start — the deployment must be installable by someone who is not us.
- **D-02 Reference workload suite — RULED Dec 3, 2026: option A as reframed.** The four-workload suite: (1) a scheduled two-system sync with dedupe and completeness checks, (2) a webhook-triggered job, (3) a polling job with checkpoints, (4) a money-adjacent job against a test destination that exercises point-of-effect approval and the denied-operation drill. Vendor names in these jobs are interchangeable fixtures — if a workload only passes for one vendor pair, the platform, not the workload, is wrong.
- **D-03 Compiled default — RULED Dec 3, 2026: option A.** Go as the default compiled target, with WASM as the intended runtime form. The Go-vs-WASM spike on a reference workload settles the runtime form with evidence, including the review's denial/timeout/crash/checkpoint-resume/dependency-lock tests, not speed alone.
  - **Runtime form SETTLED by the B-01 spike, Dec 3, 2026** (evidence: `SPIKE-B-01-REPORT.md` in this workspace; code and raw results in the repo's `spike/`). One shared Go source for reference workload #1 compiled both ways produced identical outputs (120 fetched, 95 kept, 20 duplicates dropped, 5 rejected, completeness reconciled). The decisive test was denial: attempting an ungranted effect (reading `/etc/passwd`), the native binary SUCCEEDED (ambient authority, 1,191 bytes read) while the same source as a WASM module under a capability host (Node WASI, workdir preopen only) was BLOCKED at path resolution. Timeout (both killed by the supervisor at ~500 ms) and crash/checkpoint-resume (crash after 2 commits, resume to 95 unique, no duplicates) behaved identically in both forms — so timeout enforcement belongs to the runner and checkpointing to the job contract, for both forms. Dependency lock: zero external dependencies, offline `GOPROXY=off` builds for both targets. Native cold start 11.84 ms median / ~11 MB RSS vs. WASM 285.78 ms / ~97 MB under a process-per-run Node host — host overhead, not a module property; B-02 therefore uses a long-lived WASM host. Settlement: Go is the default compiled target and authoring language; WASM under a capability host is the runtime form for pinned jobs.
- **D-04 Controller metadata line — RULED Dec 3, 2026: option A.** Lifecycle metadata (running/stopped, version, heartbeat, CPU/memory/disk) visible to the controller, as drawn. No view into jobs, data, keys, or logs. This holds unchanged for a self-hoster running their own controller: the operator role is distinct from the tenant role even when the same person or company holds both.
- **D-05 Upgrade mechanism — RULED Dec 3, 2026: option A as reframed for an open source platform.** Pull, with a signed security channel. Tenant VMs pull releases and verify provenance and signatures; security fixes are flagged in a signed advisory channel the VM checks, so an owner (or their agent) can apply fast — but nobody can push code into a sovereign VM. (The pre-reframe option C, push-for-security-where-we-operate-the-controller, applies only if a hosted layer is ever ruled into existence under D-07.) Signer revocation, resistance to stale releases, and a suspended run surviving an update are designed in per F09.
- **D-06 VM sizing and idle cost — RULED Dec 3, 2026: option A as reframed.** The B-03 synthetic reference envelope confirms the standard 2 vCPU / 2 GB / 40 GB size for this workload (F17). Sizing and suspension are separate choices that can both apply to one machine. A tenant may also suspend when idle, with the stated cost that a suspended VM cannot receive a webhook or run a schedule until it wakes.
  - B-03 measured 17.861 s for an empty-cache compile and 0.549 s for a patch. Two syncs overlapped, and all 20 signed webhook deliveries received HTTP 202 and completed. Maximum webhook queue age was 4.877 s, oldest schedule at claim was 1.026 s, and Jobs responded in 248.6 ms during compilation. Peak sampled process-tree RSS was 510.8 MiB and retained file growth was 29,524,217 bytes. Two-CPU affinity bounded the workload. Against nominal 2 GB capacity, the gross margin was 1396.6 MiB before OS reserves. The post-drain control processes occupied 315.0 MiB. [Drill evidence](DRILLS-B-03-REPORT.md)
- **D-07 Paid layer — RULED Dec 3, 2026: option A as reframed.** None for v1. The platform is open source and Apache-2.0; no hosted controller, no meter, no billing in the controller. D-05's push option and D-04's billing fields only exist in a hosted world, which would be a separate future decision. The old pricing-shape options are retired; their evidence (F16, F18 — cost the idle / normal / correlated-outage cases, reconcile any meter within the D-04 line, say who pays when the product's own connector breaks) applies to any paid layer ruled in later.
- **D-08 Backups — RULED Dec 3, 2026: option A as sharpened.** Guest-encrypted volume holding *all* protected content (source, chat, fixtures, logs, checkpoints, state), its data key wrapped under a tenant key living outside the snapshotted disk, restoring ciphertext and authorizing the restored guest to unlock as separate operations, plus tenant export on demand. Lost key = unrecoverable, stated plainly. The B-03 restore lost 1 committed job in the 6.890 s between snapshot completion and simulated loss. This was the maximum observed in one trial. Data committed since the last recoverable snapshot remains at risk. Once the fresh emulated guest booted, ciphertext copy, wrong-key rejection, owner unlock, fence activation and content verification took 14.710 s. [Drill evidence](DRILLS-B-03-REPORT.md)

- **D-09 License — RULED Dec 3, 2026: Apache-2.0.** Permissive, with a patent grant — maximum leverage by others, including commercial use, matching the platform goal.
- **S-01 Create Tenant — RULED Dec 3, 2026: A.** Keep it thin (name, owner email, VM size, agent image); keys are added inside the tenant VM. The claim/identity-recovery requirements from F01/F20 still apply to the flow behind the thin form.
- **S-02 Runs — RULED Dec 3, 2026: A, with conditions.** Runs live inside Jobs, not as a separate screen — with a cross-job alert banner on Jobs (two jobs blocked by the same connection must be findable) and "effect unknown" visually distinct from "failed safely."
- **S-03 Landing screen — RULED Dec 3, 2026: A, with conditions.** Agent chat is the tenant's default landing screen — with a status strip on both Chat and Jobs (stale data, paused incident, expiring approval), visible even when the agent is offline or out of budget.

**All decisions D-01 to D-09 and S-01 to S-03 are ruled as of Dec 3, 2026.** The ruling sheet (`AGENTIC-IPAAS-RULING-SHEET-v1.md`) is the record of the picks.

## Next steps

1. Rule on D-01 to D-08, or at least D-01, D-02, and D-04, which unblock the rest. The ruling sheet is `AGENTIC-IPAAS-RULING-SHEET-v1.md`. The Codex review's section 4 questions feed these rulings; no decision is ruled by the review.
2. Walk the tenant-create flow (controller) and the job-create flow (tenant VM) screen by screen.
3. Spike: build one reference workload as a Go binary and as WASM, same inputs, compare cold start, memory, and agent patch-loop difficulty — settles D-03 with evidence.
4. Build the first slice with synthetic data and a test destination, and run the pre-live-credentials gates above as drills. Only after they pass does the reference deployment run a reference workload with live credentials, before any second deployment exists.
