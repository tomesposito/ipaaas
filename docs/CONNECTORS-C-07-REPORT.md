# C-07 — Library catalog + persona journey J-Library · report

Dec 15, 2026. Phase 4, D-10 A (doubles-first). GitHub issue #22.
Built by Muse direct (docs slice — no code, auth, schema, or data-path
change), registered `ipaaas-C-07`, from base `d4d28b0`
(tree `2e042424`, == remote tip at pre-flight).

## What shipped

- **`docs/CONNECTORS.md`** — the library catalog. One entry per connector
  C-01..C-06 (GitHub, Slack, Google Sheets, Stripe full read, HubSpot,
  Airtable): operations, effect classes, auth shape, the quirks it absorbs
  (summarized from that connector's shipped report and the connector
  contract), its manifest template, and its report. The catalog states the
  shared verification label once, as true of every entry: *verified
  against a local double built from the vendor's published API — live
  interoperability untested.* No entry claims more than its label. The
  intro notes the B-06 generic REST/webhook connector covers any plain
  API not in the library.
- **README** links the catalog from the connector-conformance runbook,
  with the label repeated.
- **J-Library** added to the persona journey set
  (`journeys/J-Library.md` in the goal's personas-journeys set, listed in
  its README): the tenant owner picks a connector from the catalog, asks
  in chat, connects in Keys in the catalogued auth shape, tests against
  the double with a visible sample, approves & pins, and the job runs off
  the shelf — a replay lands no second durable effect, and an operation
  outside the job's grants fails closed at the broker. J-Library was also
  added to the weekly persona & journey loop's journey list (cron
  `errand-persona-journey-weekly`, verified by re-read after update); the
  weekly loop walks it from its next run.

## Acceptance evidence

Sweep independently re-ran the full regression set from a clean clone
(`/tmp/c07-verify`, Go 1.23.4 on PATH, persisted drill kernel):

- `tenant/acceptance.py` — exit 0
- `tenant/reference_suite.py` — exit 0 (4/4 workloads × 2 vendor pairs)
- `tenant/connector_conformance.py` — exit 0 (3/3 local connector
  contracts; GitHub, Slack, Sheets, Stripe, HubSpot, and Airtable library
  connectors passed)
- `tenant/controller_acceptance.py` — exit 0
- `tenant/drills.py` — exit 0 (7/7 gates)

Environment note: qemu/gocryptfs/fuse3/busybox/cpio had been wiped by a
silent system reset and were restored via apt before the controller and
drills passes (the cogentco mirror line was removed and the sources file's
URIs line restored, per the standing repair note).

No vendor account, live credential, vendor network call, or spend.
