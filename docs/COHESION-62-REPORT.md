# Issue #62 — Approval card isolation

The three harnesses now use `card_section` in `tenant/acceptance.py`.
It splits raw HTML at each `<section`, keeps card sections up to their
closing tag, and requires exactly one section with the requested hidden
ID in a `/resolve` form. The test card has two resolve forms, so the
selector counts sections once even when both forms match.

- The reference invoice and Stripe conformance checks decode the first
  `<pre>` inside the selected card, compare its rows to `[INVOICE]`, and
  require the operation string in that same card.
- Owner acceptance checks the waiting test card for job 1 and approves
  that same ID. It requires “test connection” in the visible Summary
  before the first disclosure. The fixture address `a@example.test` appears
  only in disclosed data. The check requires it in the test connection
  input JSON under Details, so a copy in Review code cannot satisfy it.
- The negative control requires the first-use card marker on the page and
  excludes it from the selected test card. Returning the whole page fails.

## Verification (builder sandbox, January 1, 2027)

All five commands ran from the repository root with synthetic data,
Go 1.23.4 first on PATH and `IPAAS_DRILL_KERNEL` set to
`$HOME/workspace/tools/drill-kernel/vmlinuz`.

| Command | Exit | Result |
| --- | --- | --- |
| `python3 -B tenant/reference_suite.py` | 1 | Sandbox denied the fixture server socket before invoice checks |
| `python3 -B tenant/connector_conformance.py` | 1 | Sandbox denied the fixture server socket before Stripe checks |
| `python3 -B tenant/acceptance.py` | 1 | Sandbox denied the initial loopback socket |
| `python3 -B tenant/controller_acceptance.py` | 0 | Both synthetic tenants passed in the networkless guest |
| `python3 -B tenant/drills.py` | 1 | 0/7 gates completed successfully. Six reported permission errors and the reboot setup subprocess exited 1 |

A separate in-memory probe passed using the Chat handler with synthetic
SQLite cards. An earlier decoy supplied different rows and an operation
that stayed outside the selected invoice card. Missing and duplicate
card matches failed. Removing the visible label or replacing the input
email failed acceptance even with copies elsewhere. Forcing the selector
to return the whole page also failed as expected. Full loopback regression
verification remains outstanding.

This test-only change has no user-visible effect. No release note or
knowledge base article change is needed. Rendering, authentication,
schema and data paths are unchanged.

## Sweep verification (January 1, 2027)

The sweep independently re-ran the full regression set from a clean clone
(/tmp/i62-verify, HEAD 5128ec9, Go 1.23.4 on PATH, persisted drill kernel):
acceptance exit 0, reference_suite exit 0, connector_conformance exit 0,
drills exit 0 (7/7 gates), controller_acceptance exit 0 on re-run — the
first controller attempt failed only in finally-cleanup guest shutdown
("Guest shutdown failed" in host.stop, exercise body passed), the same
environmental flake recorded for B-14. Logs: i62-verify-*.log in the
sweep's hidden_files.
