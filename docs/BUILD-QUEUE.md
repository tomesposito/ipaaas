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

## Phase 3 — Full-product brand compliance (directed by Tom, Dec 11, 2026)

The brand package Tom merged in PR #1 (`docs/brand/`, guide v1.0) is the design of record for this phase: its Product design section prescribes the app surfaces, and Tom directed Dec 11, 2026 that the full product follow the branding — the site and README were rebranded Dec 11, the app was not. Each item carries a matching GitHub issue labeled `sweep`. Acceptance for every item includes the full regression set green (acceptance, reference suite, connector conformance, controller acceptance, drills 7/7) and fresh screenshots of every changed screen, before and after.

### B-09 — Brand foundation in the tenant app
Bring the tenant UI onto the brand tokens: CSS variables from `docs/brand/tokens/brand.css` (cobalt #344BD4, midnight, canvas, steel, muted, border, success/warning/danger), the guide's type stacks (Manrope display, Inter body, IBM Plex Mono for hashes, counts, and code — named stacks with system fallbacks; the app must render correctly offline with no webfont fetch), the primary logo lockup and favicon/app tile on every screen including Claim and Sign in, 40px minimum buttons, and the 2px focus ring with 2px offset.
*Acceptance:* every tenant screen (Claim, Sign in, Chat, Jobs, Keys) renders on the tokens with no leftover pre-brand palette; status colors always paired with a text label; screenshots filed.

### B-10 — Navigation: quiet sidebar + health indicator
Replace the top link row with the guide's navigation: a quiet sidebar holding Chat, Jobs, and Keys with an active cobalt tint, plus an instance health indicator fed by the existing status-strip data (agent state, paused incidents, expiring approvals, dispatcher state). The status strip's information survives — it moves, it is not dropped (S-03). Sidebar collapses on narrow screens without losing any destination.
*Acceptance:* all three destinations reachable in one click at desktop and mobile widths; health indicator reflects a forced dispatcher-offline state in a drill run; screenshots filed.

### B-11 — Chat and approvals to brand spec
Rebuild the card presentation per the guide: plan, grants, sample input/output, reconciled counts, and the exact manifest shown before pinning, with manifest and hashes in Plex Mono; primary action labeled "Approve & pin," secondary "Review code," reject and change-plan always accessible. Approval, failure, and effect-unknown states use the guide's status colors with labels and icons, never color alone.
*Acceptance:* the full J1–J6 flow runs end to end on the new cards in the acceptance harness; a denied operation and an effect-unknown state render distinctly; screenshots filed.

### B-12 — Jobs and Keys as tables
Jobs becomes a dense, readable table: status, version/digest, schedule, last run, and receipts per job, with runs inside the job as today (S-02). Keys shows destination, scope, and rotation/revocation controls per connection; secrets are never rendered, as today.
*Acceptance:* both screens render the same underlying data as the current lists (verified against the registry in a drill run); rotation and revocation still work end to end; screenshots filed.

### B-13 — Dark mode for the tenant app
Apply the guide's dark scheme: midnight base #18223B, cards #222E48, borders #43516E, text #F4F6FC, pale cobalt #A9B6FF for links and focus, cobalt buttons with white labels. Follow the system preference; no in-app toggle required for v1.
*Acceptance:* every tenant screen legible in dark mode with AA contrast on body text; screenshots in both modes filed.

### B-14 — Fleet console branding
Bring the controller's fleet console (`tenant/fleet_ui.py`) onto the same system: logo lockup, tokens, table presentation for the fleet list, and lifecycle states labeled with the status colors. The D-04 boundary is untouched — the console still shows lifecycle metadata only.
*Acceptance:* console renders on brand with the same lifecycle data as today, verified in the controller acceptance run; screenshots filed.

### B-15 — Brand compliance audit
Walk every branded surface (tenant app light + dark, fleet console, site, README) against the guide's release checklist: contrast, small-size legibility, keyboard focus order, reduced motion, logo clear space and minimum sizes, and every marketing claim against current evidence. File each miss as its own issue labeled `sweep` (or fix in place when the fix is a token value).
*Acceptance:* a written audit report in `docs/` with a pass/fail line per checklist item per surface; no surface ships a known AA failure unfiled.

### B-16 — Plain-language cards; JSON becomes the detail view
Directed by Tom, Dec 11, 2026, on the B-11 screenshots: the cards show raw JSON (sample input/output, the full manifest, test evidence), which is more technical than a less technical owner can read. Layer the presentation: the default card view is a plain-language summary — what the job does, what it may read and write, when it runs, and what the test actually did, in sentences. The JSON moves behind a "Details" disclosure, the same pattern as "Review code" today; nothing is removed, and the full manifest stays one tap away. The manifest digest stays visible in the summary view, and approving still binds exactly that digest — the approval mechanism does not change. Summaries are rendered from the manifest's existing structured fields (source, destination, grants, schedule, dedupe key, reconciled counts) by template — no model-written prose at render time and no new stored fields, so a summary cannot drift from the artifact it describes. Scope: the Chat cards (plan, first use, test, pin) and any Jobs run detail that renders raw JSON.
*Acceptance:* the J1–J6 flow runs end to end with summaries as the default view; every number and permission named in a summary matches the underlying JSON, checked in the harness against the fixture data; the detail view shows byte-identical JSON to today's cards; a denied operation and an effect-unknown state still render distinctly in summary form; screenshots filed (summary and detail views).

**Phase 3 complete and published, Dec 12, 2026** (B-15 audit follow-ups #10–#14 and persona-loop follow-up #15 closed by Dec 14, 2026).

## Phase 4 — Connector library (ruled by Tom, Dec 14, 2026 — D-10: A, doubles-first)

Pre-built connectors for popular systems, shipped in the repo as pinned, conformance-tested packages a tenant's agent can take off the shelf: adapter, manifest template, recording double built from the vendor's published API, and conformance cases in `tenant/connector_conformance.py`. The generic REST/webhook connector already covers any plain API; the library exists to absorb each named vendor's quirks once, with proof — pagination shape, auth and refresh behavior, rate limits, and whether the vendor honors idempotency keys or the connector must rely on business receipts per the contract. Every entry carries the honest label in the catalog: *verified against a local double built from the vendor's published API — live interoperability untested.* No vendor accounts, no live credentials, no vendor network calls in this phase (D-10); live sandbox verification is a separate later phase on its own ruling. Each item carries a matching GitHub issue labeled `sweep`. Acceptance for every connector item includes the full regression set green from a clean clone (acceptance, reference suite, connector conformance, controller acceptance, drills 7/7), conformance cases covering read completeness across the vendor's pagination, write idempotency (or its documented absence, handled per the contract), auth failure and rotation behavior, and drift rejection — plus a written report in `docs/` naming the published API documents the double was built from.

### C-01 — GitHub connector
Issues and comments for a repository: read issues (paginated, completeness-checked) and write an issue or comment. Auth: personal access token held in the vault. Vendor quirks in scope: Link-header pagination, secondary rate limits, no idempotency keys on writes — the connector deduplicates on the business receipt per the contract.
*Acceptance:* per the phase acceptance above; a sequential retry with one visible matching marker sends no new POST at the double.

### C-02 — Slack connector (full)
Extends the B-06 Slack-style fixture to the named system: post a message (write) alongside the directory read. Auth: scoped, expiring OAuth bearer, modeled as in B-06. Vendor quirks in scope: cursor pagination, tiered rate limits with retry-after, channel-not-found and not-in-channel failures classified per the contract's error taxonomy.
*Acceptance:* per the phase acceptance above; posting is a standing-grant write (not money-adjacent), and a preview produces zero durable effects at the double.

### C-03 — Google Sheets connector
Read a sheet range and append rows. Auth: OAuth with refresh — the broker holds the refresh token, the adapter sees only the short-lived access token. Vendor quirks in scope: range reads with declared-total reconciliation, append semantics (no idempotency — appends dedupe on the business receipt), quota errors classified as throttling.
*Acceptance:* per the phase acceptance above; a sequential retry with one visible matching marker skips the append at the double.

### C-04 — Stripe connector (full read)
Extends the B-06 test-mode pattern to the full read surface: charges, subscriptions, and invoices, paginated and completeness-checked. Auth: test-mode restricted key. Writes stay exactly as B-06 left them — the approval-gated invoice-item staging pattern; no new write surface in this item.
*Acceptance:* per the phase acceptance above; the read operations run under a read grant only, and a write attempt under that grant fails closed at the broker.

### C-05 — HubSpot connector
Contacts and companies: read with dedupe and sync (upsert) contacts. Auth: OAuth with refresh. Vendor quirks in scope: cursor pagination, the search API's completeness limits (declared totals reconciled before any write, per the contract), batch upsert keyed on email.
*Acceptance:* per the phase acceptance above; the reference sync workload runs against this connector's double unchanged in shape from the B-04 suite.

### C-06 — Airtable connector
List records and upsert records in a base. Auth: personal access token scoped per base. Vendor quirks in scope: offset pagination (offsets are opaque and expire — a stale offset restarts the traversal, never resumes mid-way), the 5-requests-per-second base limit, upsert by a declared key field.
*Acceptance:* per the phase acceptance above; an expired offset mid-traversal restarts cleanly and the destination still ends with each record once.

### C-07 — Library catalog + persona journey
A catalog page in the repo (`docs/CONNECTORS.md`, linked from the README) listing every library connector: operations, effect classes, auth shape, the quirks it absorbs, and its verification label. The weekly persona & journey loop gains J-Library: the tenant owner asks for a job on a library connector and it runs off the shelf, end to end.
*Acceptance:* the catalog lists C-01 to C-06 with no claim beyond their labels; J-Library is added to the persona journey set and the weekly loop's journey list; README links the catalog.

**Phase 4 complete and published, Dec 15, 2026** (C-01..C-07, issues #16–#22, all closed).

## Parked / out of queue

- Hosted controller, any paid layer — ruled out for v1 (D-07). Not a build item.
- Marketing surface — parked until there was something an outside installer could run; that condition was met Dec 7, 2026. Site design + exact copy v2 approved by Tom Dec 9, 2026; the single static page is built at `docs/index.html` and published. Serving it on GitHub Pages (main, /docs) is a repo-Settings step for Tom — the repo token cannot enable Pages.
