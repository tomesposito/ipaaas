# ipaaas — Flow Walkthrough v1

Dec 3, 2026. Screen-by-screen walk of the two flows in Solution Design v2, under the ruled decisions (D-01..D-09, S-01..S-03). Each screen names: who sees it, what is on it, what happens behind it, and what is deliberately not shown.

---

## Flow 1 — Tenant create (controller → handover → first login)

The principle the whole flow serves: the operator provisions a machine and then loses access to it, in that order, verifiably.

### C1 · Controller — Tenant Fleet
- **Who:** platform operator.
- **On it:** tenant list (name, status, version, heartbeat, resources), "New tenant" button.
- **Behind it:** nothing tenant-specific exists yet.
- **Not shown:** any tenant content — there is no "open tenant" action anywhere in this flow.

### C2 · Controller — Create Tenant form (S-01: thin)
- **Who:** operator.
- **On it:** tenant name, owner email, VM size (Standard 2 vCPU / 2 GB / 40 GB, D-06), agent image version. Create / Cancel.
- **Behind it:** submitting generates a provisioning run ID. The form is idempotent — a retry with the same run ID returns the same provisioning run, never a second VM (review F20/S-01 evidence: exactly one VM, one invitation, one record).
- **Not shown:** no keys, no jobs, no business information about the tenant. The operator never collects any.

### C3 · Controller — Provisioning progress
- **Who:** operator.
- **On it:** a checklist of lifecycle steps with states — VM created → image applied → encrypted volume initialized (D-08) → agent bootstrapped → external port scan passed (hardening: loopback-only proven) → invitation issued. Ends in one of: Ready for claim, or Failed at step X with a retry that resumes the same run.
- **Behind it:** bootstrap credentials exist only inside this run and are destroyed/rotated at handover (F01). The port scan result is lifecycle metadata, in bounds under D-04.
- **Not shown:** no console into the VM, no log stream from inside it. If a step fails, the operator sees the step and a failure class, not guest logs.

### C4 · Controller — Invitation issued
- **Who:** operator.
- **On it:** "Invitation sent to owner@… · expires in 48h · not yet claimed", with Resend and Revoke. The claim link itself is never displayed — it went to the owner's email and exists nowhere in the controller UI.
- **Behind it:** the claim token is short-lived and single-use, bound to the tenant identity the controller created.
- **Not shown:** the token, and any way for the operator to claim the VM themselves.

### C5 · Tenant VM — Owner claim (first screen the owner ever sees, served from the VM)
- **Who:** tenant owner, arriving from the email link.
- **On it, in order:** (1) the VM's identity fingerprint, with a plain-language line telling the owner this identifies *their* machine and to expect the same fingerprint at every login; (2) set owner credentials (their own login for this VM, unrelated to the controller); (3) backup key step (D-08): the VM generates its data key, wrapped under a tenant key created here — the owner is shown the key/recovery material once, told to store it outside this machine, and told plainly that losing it makes backups unrecoverable; (4) Claim button.
- **Behind it:** claiming consumes the token, binds the VM to the owner identity set here, destroys the bootstrap credentials, and notifies the controller of exactly one fact: "claimed" (a lifecycle state change, D-04).
- **Not shown:** anything about the operator or the controller beyond the fingerprint line. After this screen, the controller's role in this tenant's life is start/stop/destroy and version notices.

### C6 · Tenant VM — First login (lands on Agent chat, S-03)
- **Who:** tenant owner.
- **On it:** the agent chat landing with the status strip (S-03 condition) reading "No jobs yet · No keys connected", and the agent's first message: what it can do, and that the first step is either connecting a key or describing a job — it will ask for the key when a job needs one.
- **Behind it:** the tenant is live. Everything from here happens inside the VM.

**Failure cases named for this flow:** invitation expires unclaimed (operator can resend; the VM sits unclaimed and runs nothing), claim attempted twice (second attempt is refused and logged on the VM), provisioning fails mid-run (C3 retry resumes the same run), owner loses their backup key later (D-08: backups are unrecoverable — the Keys/settings surface says so before it happens, not after).

---

## Flow 2 — Job create (inside one tenant VM)

The principle: chat builds, the registry remembers, and nothing goes live that has not produced visible sample output and an approved manifest.

### J1 · Tenant VM — Agent chat (landing, S-03)
- **Who:** tenant owner.
- **On it:** chat window, the status strip (agent state, paused incidents, expiring approvals — visible even if the agent is offline or out of budget), Jobs and Keys one click away.
- **Behind it:** the agent is idle until a message arrives (a wake, charged to the usage budget).

### J2 · Tenant VM — The ask → plan card
- **Who:** owner types the ask in plain language ("Every morning sync new leads from the CRM to the warehouse, dedupe on email, ping #sales in chat if more than 50").
- **On it:** the agent's plan card, inline in chat: what it will read, what it will write, the transform, the trigger it chose and why (schedule 07:00), the language it chose and why (Go — daily, growing volume), the connections it needs with their status, the effect classes involved (read + write; no money, no delete), and an estimated run cost.
- **Behind it:** the plan is a draft. Nothing is built, scheduled, or connected yet. Unclassifiable effects in the plan are flagged on the card, not buried (F02).
- **Owner actions:** Approve plan / Change plan (reply in chat) / Abandon.

### J3 · Tenant VM — Missing key detour (Keys, only if needed)
- **Who:** owner, only when the plan needs a connection that is not connected.
- **On it:** the chat card says which connection is missing and links to Keys; the Keys connect screen is the vendor's OAuth flow (or key entry), with the destination host shown and confirmed by the owner at save time (the Amuse pattern: a well-known service's credential cannot be bound to the wrong host). On completion the owner returns to the same chat, where the plan card now shows the connection as connected.
- **Behind it:** the secret lands in this VM's vault only. The agent receives a connection reference, never the value (F05). First use of any credential asks (approval sentinel).
- **Not shown:** the secret, anywhere, to anyone, including in the chat transcript.

### J4 · Tenant VM — Build & test (progress in chat)
- **Who:** owner watches, does nothing.
- **On it:** build progress as chat updates (writing → compiling → test run), then the test result card: sample input, sample output, counts (fetched / accepted / rejected / committed), and any warnings. A job that has not produced a visible sample output cannot advance (design rule).
- **Behind it:** the build runs in the authoring sandbox under a build identity against test connections — never production credentials (F05/F08). Dependencies are locked and frozen into the version here, not at run time.
- **Owner actions:** Proceed to approval / Ask for changes (back to build) / Abandon.

### J5 · Tenant VM — Approve & pin card
- **Who:** owner.
- **On it:** the manifest being approved, in plain terms: job name, trigger, artifact hash (short form), language/runtime, connections by name, effect classes and their grants (e.g. "write to warehouse.leads — standing grant; no payment, delete, or send effects"), completeness checks in force (counts must reconcile; watermark does not advance on unknown completeness, F15), estimated cost, and the version it replaces (none, for a new job).
- **Behind it:** approval is recorded against this manifest digest — approving is approving *this* closure (code, dependencies, connector versions, skills, schedule arguments, connection bindings), not a description of it (F08). A separate promotion step verifies the immutable bytes against the digest before the pin moves.
- **Owner actions:** Pin v1 & schedule / Reject.
- **Not shown:** no "approve and also grant future changes" option. A patch is a new manifest and a new card.

### J6 · Tenant VM — Job live (Jobs)
- **Who:** owner, from the Jobs screen (or the chat confirmation card linking there).
- **On it:** the job in the list with its pinned version (v1 · hash), trigger, next run; its detail shows the manifest summary, the schedule, and an empty runs list that fills at first fire. The chat card confirms: "Live. First run tomorrow 07:00. I'll wake only if something breaks in a new way."
- **Behind it:** the local scheduler holds the registration against the artifact hash (our addition on Windmill's model); the deterministic lane owns it from here. The agent is idle again.
- **First run, when it fires:** the run appears in the job's runs with status, counts, duration, and cost; a discrepancy against the completeness checks stops the watermark and alerts here and in chat — it does not silently pass (F15).

**Where the exception path joins:** a later failure in a new way wakes the agent, which returns to this same chat with a patch diff card shaped like J5 (manifest delta, test evidence against the failed payload plus the regression fixture). Approval re-pins; rejection leaves the live job on its current hash, paused or running per the failure class. The create flow and the fix flow are the same cards, on purpose.
