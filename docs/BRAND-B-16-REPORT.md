# B-16 — Plain-language cards; JSON becomes the detail view

Phase 3 brand compliance, queue item B-16, GitHub issue #9. Directed by
Tom, Dec 11, 2026, on the B-11 screenshots: the approval cards showed raw
JSON (sample input/output, the full manifest, test evidence), which is
more technical than a less technical owner can read. Presentation-only
change in `tenant/app.py`; the approval mechanism, the manifest, and every
stored field are unchanged.

## What changed

- Every Chat card now leads with a plain-language summary rendered by
  template from the card's own structured fields — no model-written prose
  at render time, no new stored fields, so a summary cannot drift from the
  artifact it describes:
  - test / patch / pin cards: "This job is CRM leads sync. It runs every
    1s." + the grants verbatim ("It may use these permissions: read
    crm.test/leads; upsert warehouse.test/leads.") + the completeness
    check in words + "What the test did" with the reconciled counts per
    evidence batch. The manifest digest stays visible in the summary
    view; approving still binds exactly that digest.
  - plan card: a summary sentence (reads, writes, transform, trigger)
    above the existing plain Plan/Grants lists.
  - first use card: a sentence naming the test connections to confirm.
  - effect card: a sentence naming the operation and how many rows it
    will send, plus counts so far.
- All raw JSON moved behind a "Details" disclosure (the Review code
  pattern): sample input/output, reconciled counts, the exact manifest,
  manifest changes (patch delta), the effect rows, the unclassified list,
  and the Jobs job-detail manifest. Nothing was removed; the JSON is
  byte-identical to the pre-B-16 cards (same `pre()` rendering).
- Denied and effect-unknown states still render distinctly in summary
  form: the labeled badges (B-11) stay outside the disclosure.
- Jobs job detail gained the same manifest summary above its Details
  disclosure; the runs table is unchanged.

## Evidence

- Dedicated drill (`b16_summary_drill.py`, sweep hidden files): seeds a
  synthetic tenant through the real engine flow and asserts, through the
  HTTP UI, that every grant, the schedule, the digest, and every
  reconciled count in the test-card summary equals the checkpoint JSON;
  that the Details and Review code blocks are byte-identical to the
  pre-B-16 rendering; that the effect card's first `<pre>` still parses
  to the effect rows (the reference-suite / conformance read); that a
  rejected effect card shows the denied badge and an "effect unknown"
  incident shows the distinct dashed unknown badge; and that the Jobs
  detail carries the summary plus the byte-identical manifest. PASS.
- Full regression from a clean clone of the published tree (acceptance,
  reference suite 4/4 x 2 vendor pairs, connector conformance,
  controller acceptance, drills 7/7): all exit 0. Logs in the sweep's
  hidden files (`b16-verify-*.log`). First controller/drills attempts
  failed on /tmp disk exhaustion (512 MB tmpfs at 90%, initramfs staging
  copies) — an environment fault, not a code failure; after cleaning
  temp clones both passed on re-run (`b16-verify2-*.log`, drills 7/7).
- Screenshots in `docs/brand-b16-screenshots/` (before/ from the B-15
  tree, after/ from this tree, same seeded flow): `before-chat.png` (the
  wall of JSON Tom flagged), `after-chat.png` (summary view),
  `after-chat-details-open.png` (Details expanded — the same JSON, one
  tap away), `before-jobs.png` / `after-jobs.png`. The manifest digest
  is identical in the before and after chat shots (7e9f0e…), because the
  artifact did not change — only its presentation.

## Found and fixed during the build

The first drill run degraded every page to 503: the Jobs branch's local
variable `details` shadowed the new `details()` helper inside `do_GET`.
Renamed to `details_block`; the base tree was verified rendering 200
before the fix, and the drill passes after it.
