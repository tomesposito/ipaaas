# Help center backfill — "Read a failure" article report

December 21, 2026. Fifth of five core-journey articles in the help center backfill; this slice completes the set.

## What shipped

- `docs/help/read-a-failure.html` — the "Read a failure" guide, in the help center shell the first help slice built. The help index already linked this title with the line "Find a failed run in Jobs and see what went wrong"; the link now lands on a real page, and the index wording is unchanged.
- Steps follow the Jobs screen as it actually works: the red Failed banner at the top of every screen names the job and the problem; the sidebar health note counts paused problems; the jobs table shows the job paused with the problem named in its status and in the Last run column, next to the version code that was running; opening the job shows the Runs table (when, status, counts, duration, cost, receipts) so a failed run can be compared with the last complete run. The guide then explains the common problems in plain language: schema drift (the source changed the shape of its records; the job pauses and a fix card waits in Chat — deciding on it links to Approve a run), a completeness discrepancy (counts did not add up; the job pauses and holds its place), and Denied / Effect unknown, which live on Chat cards and are covered by Approve a run.
- Screenshots in `docs/help-28-screenshots/`, captured from the real tenant app running on synthetic data. The failure was seeded for real: a pinned job ran once to completion, then the fixture source renamed its email field and the next scheduled run paused the job with a schema drift problem:
  - `failure-jobs.png` — the Jobs screen after the failed run: Failed banner, the job paused with the problem named, clean original.
  - `failure-annotated.png` — a copy with numbered marks for the banner, the table status, and the job detail line; the article's steps use the same numbers.
  - `failure-detail.png` — the job opened, with the Runs table showing the schema drift run above the earlier complete run (fetched 4, accepted 2, rejected 1, duplicates 1, committed 2).
  - `read-a-failure-{1280,390}-{light,dark}.png` — the article itself at desktop and phone widths in both color schemes, checked visually.
- `docs/help/release-notes.html` — a New entry for December 21, 2026, in plain language, linking the guide.

## Verification

- Every step was walked against a served synthetic tenant with the real failure seeded: the registry showed the job paused with the schema drift problem; the runs were one complete and one schema drift; the Jobs page banner, table status, Last run column, and Runs table all matched the article's wording, and the version code in the table (0ece4ebf29f7) is the pinned version the runs used.
- No tenant app code, broker, or any auth, schema, or data path changed — documents and screenshots only.
- Full regression from a clean clone is recorded in the sweep state for this run.
