# Issue #64 — Help center gaps and inaccuracies

The help center missed two controls that exist, described one kind of
approval card as if it were the other, misstated what waits while a card
waits, placed two failure labels in only one of the two places they
appear, and had nothing at all on updating or restoring. All five are
fixed in the articles; no product code changed.

## Facts checked against the code before writing

- Manual run: the Jobs detail carries a "Run job" form in both modes.
  A manual run is enqueued as its own occurrence, and the engine treats
  a manual-lane run as needing approval, so a card waits in Chat
  (`tenant/app.py`, `tenant/engine.py`; `serverless/README.md` says the
  same). The schedule is unchanged.
- Delete: the delete form renders only in the browser workspace
  (when the UI is served with a scheduler state), and the own-machine
  version refuses the delete request — the tenant acceptance harness
  asserts HTTP 400 for it. Deleting removes the job row and its cards,
  inbox, runs, receipts, effect heads, hooks, pending items and
  incidents (`serverless/state.py`); connections and keys stay.
- Effect cards vs version cards: pin/test/patch cards carry a manifest
  and digest with an "Approve & pin" button. Effect cards carry no
  digest; their summary names the operation and, per row, what the
  write will do, and their button says "Approve" (`tenant/app.py`
  effect rendering and `effect_summary`).
- Waiting: the dispatchable-jobs view holds a job's later runs only
  when a run awaiting approval belongs to a pin whose manifest reads a
  changing feed (`input = 'changes'`). An ordinary job's later
  scheduled runs can still happen while an effect card waits. The
  waiting run itself never writes before approval and expires after
  one hour.
- Failure locations: Denied and Effect unknown appear on the Chat card
  and in Jobs — the banner, the job's status line, and the run's
  status in the Runs table (`tenant/app.py` Jobs rendering).
- Update and restore: the exact steps live in the operator guide
  (signed release checks, retained older roots, encrypted-volume
  backup with the key held separately). The new help article explains
  what these do in plain words and links the guide for the steps, so
  the commands live in exactly one place.

## Changes

- New article `docs/help/run-or-delete-a-job.html`: run a job by hand
  (Jobs → open the job → Run job → approve the one run in Chat; the
  schedule does not change) and delete a job (browser workspace only;
  permanent; schedule, waiting cards, runs and history go; connections
  stay). Screenshot `docs/help-64-screenshots/run-or-delete-jobs.png`,
  captured from the real browser-workspace app on synthetic data with
  a pinned job: the opened job shows the Run job button and the delete
  control with its confirmation box.
- `docs/help/use-errand-in-your-browser.html`: a short "Run a job now,
  or delete it" section linking the new article; date bumped.
- `docs/help/approve-a-run.html`: a new section, "Approving one write
  is different", describing effect cards (no version code, the summary
  states the write, Details shows the full rows, Approve lets that one
  write happen and pins nothing); and a corrected paragraph on what
  waits while a card waits (change-feed jobs hold later runs, ordinary
  jobs may not). Date bumped.
- `docs/help/read-a-failure.html`: Denied and Effect unknown now said
  to appear in Jobs (banner, job status, run status) as well as on the
  Chat card. Date bumped.
- New article `docs/help/update-and-restore.html`: what updating,
  going back to the kept older version, and backing up/restoring do,
  in plain words, with the operator guide linked for the exact steps.
- `docs/help/index.html`: both new articles listed (Everyday tasks and
  Reference); latest-update date bumped.
- `docs/help/release-notes.html`: January 1, 2027 entry gains the new
  coverage under Improved and the two accuracy corrections under
  Fixed, in plain language.

## Verification

Sweep verification from a clean clone of the fixed tree (Go 1.23.4 on
PATH, persisted drill kernel, serverless venv from
requirements-dev.txt): acceptance, reference suite, connector
conformance, controller acceptance and drills all exit 0, and the
serverless unit tests pass. Results are recorded in the sweep state
and the closing comment on issue #64.
