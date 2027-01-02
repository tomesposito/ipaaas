# Issue #63 — Published counts and 'reboot' evidence labels

The published surfaces described only the B-06 baseline subset of the
connector conformance harness, and called a simulated recovery drill a
reboot. Both are fixed in the current published claims; historical
evidence reports are snapshots and were not rewritten.

## Connector counts

`tenant/connector_conformance.py` was run before editing (exit 0). Its
main flow prints five baseline PASS lines (the CASES table), then the
pinned-recovery checks, then one broker probe per library connector;
several probes print additional sub-check PASS lines, so a single total
PASS-line count would be unstable and misleading. The harness's own
final summary already separates the parts: 3/3 local connector
contracts, 6/6 pinned recoveries, the read-only Stripe pin, and all six
library broker probes passed.

- README's What-passed table now reads: 5 baseline cases passed across
  3 connectors, and all 6 library connector probes passed (GitHub,
  Slack, Google Sheets, Stripe, HubSpot, Airtable).
- README's conformance runbook paragraph now describes the five
  baseline cases and, separately, the pinned recoveries and the six
  library probes, and says the harness summary reports them separately.
- The site (`docs/index.html`, "What you can test today") now says the
  same: five baseline cases across three adapters, plus a broker probe
  for each of the six library connectors. The live-vendor disclaimer is
  unchanged.
- The help center carried no connector counts, so nothing changed
  there.

## 'Reboot' label

`tenant/drills.py`'s reboot probe ends processes, snapshots and
restores a directory, and activates a fenced standby — no VM or kernel
reboots. Observed guest boots belong to the separate storage probes
(`tenant/storage_guest.py`, QEMU), as `tenant/ACCEPTANCE.md` already
distinguishes.

- The drills gate is now named "Reboot (simulated: process loss +
  snapshot recovery, no VM reboot)" in the harness, and the generated
  drills report preamble states the distinction.
- README's What-passed table lists a "simulated reboot", and the
  drills runbook paragraph states plainly that the gate is simulated
  and that the real guest boots belong to the storage probes.

This is a claims-and-labels correction. No feature changed, so no
release-note entry or knowledge-base article change is needed.
Rendering, authentication, schema and data paths are unchanged; the
only code change is the drills gate label and report preamble text.

## Verification

Baseline, before editing: `python3 -B tenant/connector_conformance.py`
exit 0 on the pre-change tree; its summary line separates the baseline
contracts, pinned recoveries and library probes, as quoted above.

Sweep verification from a clean clone of the fixed tree (Go 1.23.4 on
PATH, persisted drill kernel): acceptance exit 0, reference_suite
exit 0, connector_conformance exit 0 (summary: 3/3 local connector
contracts, 6/6 pinned recoveries, the read-only Stripe pin and all six
library broker probes passed), controller_acceptance exit 0, drills
exit 0 — 7/7 gates, with gate 4 printed as "Reboot (simulated: process
loss + snapshot recovery, no VM reboot) — PASS".
