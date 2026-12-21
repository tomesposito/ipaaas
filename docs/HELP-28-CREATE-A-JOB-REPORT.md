# Help center backfill — "Create a job" article report

December 21, 2026. Third of five core-journey articles in the help center backfill.

## What shipped

- `docs/help/create-a-job.html` — the "Create a job" guide, in the help center shell the first help slice built. The help index already linked this title; the link now lands on a real page.
- Steps follow the Chat flow as it actually works: describe the task in the box at the top and select Plan job; read the plan card (what it reads and writes, how it combines records, when it runs, its permissions, and the estimated cost) and Approve, with Change plan and Reject always available; confirm the connections the first time a job uses them; check the test card's counts under "What the test did"; select Approve & pin on the test card and again on the final card, which shows the exact version being pinned; then find the job listed as live in Jobs. The approval detail that belongs to the "Approve a run" guide stays short here — this guide ends with a created, pinned job.
- Screenshots in `docs/help-28-screenshots/`, captured from the real tenant app running on synthetic data:
  - `chat-test.png` — the Chat screen with the test card waiting for approval, clean original.
  - `chat-annotated.png` — a copy with numbered marks for the task box, the test counts, and the Approve & pin button; the article's steps use the same numbers.
  - `chat-pin.png` and `chat-pinned.png` — the final card after the test is approved, and the Chat screen after pinning.
  - `jobs-after-create.png` — the Jobs screen with the new job listed as live.
  - `create-a-job-{1280,390}-{light,dark}.png` — the article itself at desktop and phone widths in both color schemes, checked visually.
- `docs/help/release-notes.html` — a New entry for December 21, 2026, in plain language, linking the guide.

## Verification

- Every step was walked against a served synthetic tenant: the seeded plan and first-use cards were already approved, the test card showed the reconciled counts (fetched 4, accepted 2, rejected 1, duplicates 1, committed 2) and the manifest digest; approving the test card produced the final pin card; approving that made the job live, and Jobs listed it with the same digest, its schedule, and no runs yet.
- No tenant app code, broker, or any auth, schema, or data path changed — documents and screenshots only.
- Full regression from a clean clone is recorded in the sweep state for this run.
