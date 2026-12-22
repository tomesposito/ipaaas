# Help center backfill — "Approve a run" article report

December 21, 2026. Fourth of five core-journey articles in the help center backfill.

## What shipped

- `docs/help/approve-a-run.html` — the "Approve a run" guide, in the help center shell the first help slice built. The help index already linked this title with the line "Review what a job is about to do before you let it continue"; the link now lands on a real page, and the index wording is unchanged.
- Steps follow the approval cards as they actually work: find the card that says Awaiting approval in Chat; read the summary (what the job does, when it runs, what it may read and write, the estimated cost, the checks it runs before anything is saved, and what the test did); check the code number on the card against the full version under Details; then Approve & pin (some cards say Approve), Reject, or Change plan with a typed revision. The guide also covers what a Denied card and an Effect unknown card mean and what to do next.
- Screenshots in `docs/help-28-screenshots/`, captured from the real tenant app running on synthetic data:
  - `approve-waiting.png` — the Chat screen with a test card waiting for approval, clean original.
  - `approve-annotated.png` — a copy with numbered marks for the test counts, the Approve & pin button, and the Reject button; the article's steps use the same numbers.
  - `approve-details.png` — the same card with Details open, showing the full version under the same code number as the summary.
  - `approve-pin.png` — the final card after the test card is approved, carrying the same code number.
  - `approve-done.png` — the Chat screen after the final card is approved.
  - `approve-rejected.png` — the test card on a second seeded tenant after Reject, showing the Rejected label and no further action buttons.
  - `approve-a-run-{1280,390}-{light,dark}.png` — the article itself at desktop and phone widths in both color schemes, checked visually.
- `docs/help/release-notes.html` — a New entry for December 21, 2026, in plain language, linking the guide.

## Verification

- Every step was walked against served synthetic tenants: the waiting test card showed the reconciled counts (fetched 4, accepted 2, rejected 1, duplicates 1, committed 2) and the manifest digest 0ece4ebf29f7; Details showed the exact manifest under the same digest; approving the test card produced the pin card with the same digest; approving that pinned the version. On a second tenant, Reject marked the card Rejected and removed its action buttons.
- No tenant app code, broker, or any auth, schema, or data path changed — documents and screenshots only.
- Full regression from a clean clone is recorded in the sweep state for this run.
