# Issue #60 · Shared connector retries, batch checks and revocation

January 1, 2027 · Local checkpoints on `main` from `ae963c7`

## Correction for the issue

The two-second cap described in #60 was already gone after #44.
Slack, Sheets, Stripe reads, HubSpot and GitHub wait the full `Retry-After`.
If the delay leaves no time for another attempt, `Throttled.wait()` surfaces
throttling without shortening the wait. Airtable sleeps for the entire
cooldown directly. The broker still checks the execution identity before
each wire attempt.

## What changed

- **Retries** (`ca5d095`). The six send functions in
  [sandbox_connectors.py](../tenant/sandbox_connectors.py) pass their own
  attempt limit and wait policy to one loop. Only a throttled wire call is
  retried. Airtable rechecks the records before every PATCH, including
  after a cooldown. A failed recheck propagates immediately. GitHub's
  403/429 classification and Stripe's separate write path stay in place.
- **Batch checks** (`6ba18c8`). Slack, Sheets, HubSpot and Airtable now
  index rows by business key in input order. An identical repeat keeps
  the first row. A different payload under the same key rejects the batch
  before any lookup or write. HubSpot and Airtable also reject distinct
  keys for one email because only one current record can hold the marker.
  GitHub still scans for each row in turn. A later conflict can follow a
  successful write, and replaying two identical rows returns two receipts.
- **Revocation** (`46326d7`). [The broker](../tenant/broker.py) removes
  the key, verifier and applicable grant and refresh token in one shared
  transaction. GitHub, Slack, Sheets and HubSpot return early if the key
  is missing. Stripe, Airtable and the legacy fixtures still remove orphaned
  records. Airtable alone ensures its grant table exists before revocation.

The named rotation methods already delegate to `_enroll`. They remain
separate entry points so callers keep the same interface. Sheets and
HubSpot verify the retained refresh token and renew expiry. Slack renews
expiry alone. Stripe leaves its grant untouched, Airtable preserves the
exact stored grant if present, and GitHub has no grant table. The distinct
grant operations and initial scope assignments stay in the broker.

## Local evidence

The interrupted edit contained the retry helper but had dropped
`STRIPE_ID_SUFFIX`, `HUBSPOT_STAMP` and `SearchCeiling`. All three were
restored from `ae963c7`. A syntax-tree comparison at the retry checkpoint
confirmed that only the send functions changed.

The [conformance cases](../tenant/connector_conformance.py) now exercise
Airtable's 30-second cooldown with five seconds left in the worker's wait
budget, refusal before any wire call for the four batch checks, GitHub
preview and partial dispatch, OAuth grant and refresh-token cleanup, and
Airtable revocation before enrollment.

Two additional local comparisons used `ae963c7` as the baseline.
With the writers stubbed, 39,050 combinations of input rows, connector
and preview mode produced the same ordered inputs or conflicts. In 56
synthetic broker scenarios, rotation, revocation and repeat revocation
produced matching exceptions and SQLite dumps of both databases. These
included missing keys, absent and narrowed grants, and invalid refresh data.

## Working-tree regression

All checks used synthetic data, local doubles and networkless guests.
The runs used Python 3.12.3, Go 1.23.4, Node 24.22.1 and the supplied
6.8.0-151-generic guest kernel.

| Command | Result |
| --- | --- |
| `python3 tenant/acceptance.py` | Passed, including drift, discrepancy and recovery |
| `python3 tenant/reference_suite.py` | 4/4 workloads on each of two fixture pairs |
| `python3 tenant/connector_conformance.py` | 3/3 contracts, 6/6 pinned recoveries, read-only Stripe pin and all six broker probes passed |
| `python3 tenant/controller_acceptance.py` | Both synthetic tenants passed |
| `python3 tenant/drills.py` | 7/7 gates passed, including handover and restore |

The first conformance run timed out on a loopback GET during the concurrent
GitHub comment test. The full suite passed with `TMPDIR=/dev/shm` and the
original three-second timeout.

The first drill run used a temporary directory under the checkout. The
group-writable guest copy of `broker.py` inherited group 65534, the
simulated operator's group. Handover and restore both detected that the
operator could write the file. The full rerun with `TMPDIR=/dev/shm` passed
without changing permissions or test assertions.

Cold review, independent clean-clone verification and publication remain
with the sweep. No knowledge base article changed.

## Draft release note

**Improved**

We simplified how Errand checks for duplicate entries and retries requests
when a service asks it to wait. Your jobs still follow the same rules.
