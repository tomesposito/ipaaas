# ipaaas Phase 2 queue — DRAFT for Tom's ruling (Dec 4, 2026)

Phase 1 (B-00→B-05) is complete and published. These are the three parked
directions from BUILD-QUEUE.md, scoped. Nothing here is queued until Tom
rules; on his ruling the approved items move into BUILD-QUEUE.md as
B-06+ and the sweep works them in order.

## B-06 — Connector contract + first real connectors (connector breadth)

Why: the reference suite proves the platform against interchangeable
fixtures. Real connectors are where the platform meets the world — and
where the maintenance cost lives (Codex finding F19: connector drift is
the long-tail cost; premise 5's weakest point).

Scope:
- A written connector contract: operations, effect classes (read /
  write / money-adjacent), idempotency and effect-ID rules, error
  taxonomy, credential needs. The broker's per-connector operation
  contracts from B-02/B-03 become the spec.
- First connectors built against vendor sandbox/test endpoints only —
  no live credentials (that stays a separate Tom go-ahead even though
  the B-03 gate has passed).
- Each connector ships with a conformance run: the reference-suite
  checks pointed at the sandbox.

Open decision for Tom: WHICH connectors first. Recommendation: three,
chosen to cover the three effect shapes, not three logos —
  1. a generic REST/webhook connector (covers most long-tail APIs),
  2. one real SaaS with a sandbox (covers OAuth-style key handling),
  3. one money-adjacent sandbox (covers point-of-effect approval
     against a real vendor's test mode).
Named products can be picked at build-brief time; the shapes are what
the platform has to prove.

Kill-criteria link: draft criterion 4 — if drift fixes on these
connectors exceed the time they save two months running, breadth parks.

## B-07 — Installable by someone who is not us (Gate 1)

Why: D-01 as reframed — the reference deployment only counts if an
outsider can install it. Draft kill criterion 1: no second operator
within 90 days of the reference deployment running the suite → the
platform premise fails its first test and ipaaas parks as a personal
tool. The 90-day clock starts when the install path is declared ready.

Scope:
- One documented install path: image + install script + a short
  operator guide (provision a tenant, hand over the claim link, read
  lifecycle state, upgrade via the signed channel, back up / restore).
- Verified the B-03/B-04 way: a clean-environment install run by the
  sweep from the guide alone, no builder knowledge — the guide is the
  product being tested.
- Then Tom recruits the outside installer (his network, his call).
  Their run of the reference suite on their own install is Gate 1.

Open decision for Tom: none for the packaging build. The installer
recruit is his, when the package is ready.

## B-08 — Brand name

Why: parked since Dec 3 ("a clever brand name later"). Needed before
Gate 1 outreach — an outside installer installs something with a name.

Scope: a naming pass on the Lexicon/Placek lines Tom likes — a short
candidate list with the reasoning per name, checked for the obvious
collisions (GitHub org/repo, domain, trademark quick scan). Tom picks;
nothing is renamed until he does. The repo rename and doc sweep are a
small mechanical build once picked.

Open decision for Tom: the pick itself, from the candidate list.

## Recommended order

B-06 (contract first, it disciplines the connectors) → B-07 (Gate 1
packaging; the 90-day clock is the project's sharpest test) → B-08
(name) prepared in parallel and ruled before B-07 outreach.
