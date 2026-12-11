# B-11 — Chat and approvals to brand spec

Phase 3, GitHub issue #4. Design of record: `docs/brand/brand-guide.md`
(Product design / Chat & approvals + Interaction) and
`docs/brand/tokens/brand.css`.

## What changed

One file, `tenant/app.py` — presentation only. No card state machine,
approval semantics, replay protection, manifest contents, or card data
changed.

- Approval cards (test / patch / pin) now render in the guide's order:
  **Plan** (name, schedule, language, short artifact hash, completeness
  rule), **Grants** (one per line), **Sample input/output** (per test
  batch: label, input, output), **Reconciled counts** (per batch:
  fetched / accepted / rejected / duplicates / committed), then the
  **Exact manifest** — the full manifest in IBM Plex Mono (the B-09 named
  stack, system fallbacks, no webfont fetch), headed by its digest in
  mono. Patch cards keep their Manifest changes section before the exact
  manifest. Plan cards render the same structure for what they carry:
  Plan fields, Grants (the requested effects), and estimated cost.
  Effect (point-of-effect) cards render operation, sample rows, and
  counts in the same order. The sample/counts rendering accepts both
  recorded test-evidence shapes — the author's per-batch map and the
  reference suite's single batch — which the first clean-clone
  verification caught (the suite's shape had degraded the page to a
  503); fixed and re-verified before publish.
- Actions: the primary button on test / patch / pin cards is labeled
  exactly **Approve & pin**; the full card data (approved closure and
  version history) sits behind a **Review code** disclosure; **Reject**
  (danger-outline) and **Change plan** (secondary outline, on the steps
  that support revision) are always visible directly on the card, never
  hidden behind the disclosure.
- Status is never color alone. Every card carries a labeled badge with
  an icon glyph: ◷ Awaiting approval (warning), ✓ Approved (success),
  ✕ Rejected, ⊘ Denied — operation denied (danger, for a refused effect
  card). Job incidents render the same way in the alert banner, and
  **effect unknown** is a distinct rendering — a dashed warning badge
  labeled "? Effect unknown — outcome not confirmed" — visibly different
  from both the denied badge and the ordinary ✕ Failed badge used for
  other incidents.
- Card geometry per the guide: 12px card radius, 20px card padding
  (inside the 16–24px range), buttons keep the B-09 40px minimum and
  the 2px focus ring with 2px offset. All colors come from the B-09
  brand tokens — no new hex values.

Out of scope and untouched, per the queue: Jobs/Keys tables (B-12),
dark mode (B-13), fleet console (B-14). No auth, schema, or data path
changed, so no cold Codex review was required by the brief.

## Screenshots

Captured from the real app (synthetic tenant seeded through the real
engine flow — ask, plan approval, key connection, first-use approval,
author-built test card — served offline) in
`docs/brand-b11-screenshots/`:

- `before/` and `after/`: `chat-pending.png` (Chat with a waiting test
  card) and `chat-pinned.png` (the same flow approved through the pin
  card).
- `after/` also holds `chat-denied-effect-unknown.png`: a refused effect
  card (⊘ Denied) under a paused job whose incident is effect unknown
  (? badge in the alert banner) — the two states side by side, rendered
  distinctly.

## Acceptance evidence

Recorded in the sweep state (`sweep-state.json`, B-11) after an
independent clean-clone run of the full regression set:
`tenant/acceptance.py` (the full J1–J6 flow through the new cards,
including first-use replay refusal), `tenant/reference_suite.py`,
`tenant/connector_conformance.py`, `tenant/controller_acceptance.py`,
`tenant/drills.py`. The denied / effect-unknown distinction was
additionally verified in the served HTML: the page carries both
`status-denied` ("Denied — operation denied") and `status-unknown`
("Effect unknown — outcome not confirmed") renderings at once.
