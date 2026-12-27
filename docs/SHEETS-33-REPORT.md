# Issue 33 · Confirming Google Sheets appends

**Verification label** — verified against a local double built from the vendor's published API — live interoperability untested.

## What changed

Google Sheets describes the table before the append in `tableRange`. That field can be empty or absent on the first write. Errand now verifies the spreadsheet ID and checks that `updates.updatedRange` covers columns A through E on one positive row of the requested sheet. The response must confirm one row, five columns and five cells.

## Local conformance evidence

| Scenario | Table before the write | Reported write | Result |
| --- | --- | --- | --- |
| Preview on an empty sheet | Field omitted | A1:E1 | Accepted, no effect stored |
| First append | Empty string | A1:E1 | Accepted |
| Second append | A1:E1 | A2:E2 | Accepted |
| Third append | A1:E2 | A3:E3 with a simulated zero row count | Row stored, acknowledgement rejected |

Replaying all three business keys returned all three receipts. The recording database held IDs 6, 7 and 8 in order, one row each. There were three non-preview append requests to the target sheet in total. The marker scan prevented a second request for any of the rows.

## Help center

The draft Fixed entry is in [Release notes](help/release-notes.html). No knowledge base article describes the previous acknowledgement check, and the steps for users are unchanged.

## Regression results · December 26, 2026

All five commands exited 0 with local fixtures, Go 1.23.4 and the supplied Linux 6.8.0-151 guest kernel.

| Command | Result |
| --- | --- |
| `python3 tenant/acceptance.py` | Passed |
| `python3 tenant/reference_suite.py` | Passed all eight workload and fixture combinations |
| `python3 tenant/connector_conformance.py` | Passed all three local contracts and six library connectors |
| `python3 tenant/controller_acceptance.py` | Passed both tenant provisions and claims |
| `python3 tenant/drills.py` | Passed all seven gates |

The tests required loopback sockets. The first loopback-enabled drills run failed handover and restore because the guest image inherited the workspace temporary directory's operator group. The full rerun used a private temporary directory with group inheritance disabled. This preserved the operator write-denial check.
