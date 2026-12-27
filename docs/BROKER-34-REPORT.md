# Issue 34 · Keeping connection permissions through refresh and rotation

**Verification scope** — Verified against local doubles built from the vendors' published APIs. Live interoperability remains untested. Under [D-10](AGENTIC-IPAAS-RULING-SHEET-v1.md#d-10-connector-library--ruled-a-dec-14-2026), all checks used synthetic data. No vendor accounts, live credentials, vendor network calls or spend were involved.

## What changed

`Broker._enroll` used to write the full default scopes when replacing a credential. That could give a read-only connection permission to write again. Slack, Stripe, Google Sheets and HubSpot now follow Airtable's rule that rotation preserves the stored grant verbatim. Fresh enrollment still supplies the full default scopes.

- Slack updates only the expiry of an existing grant. Stripe has no expiry and leaves the grant untouched. Neither creates a missing row on rotation.
- Sheets and HubSpot still require the retained refresh token to match the hash on the grant. A missing grant or mismatched hash prevents the exchange and leaves the access token unchanged. A successful exchange updates only the expiry and refresh hash on the grant.
- Airtable, GitHub and the CRM and warehouse reference fixtures are unchanged.

## Regression evidence

Each revised probe ran separately against the original `tenant/broker.py` from `2947646`. All four caught a previously refused operation succeeding after rotation or refresh. The old Slack and Stripe cases expected that widening. The Sheets and HubSpot cases needed a second write attempt under the refreshed read-only grant. Each probe now checks both the operation and the exact stored scope string.

| Connection | Observed with the fix |
| --- | --- |
| Slack | With only `users:read`, the directory read still fails after rotation. Explicit re-enrollment restores it. Expiry is tested separately while the grant allows reads. |
| Stripe | With `charges:read` removed, charges stay blocked and all five subscriptions remain readable. The case tests throttling and drift before narrowing, then restores charge access through the final re-enrollment. |
| Google Sheets | An expired token cannot read. Refresh under `spreadsheets.readonly` restores the five-contact read and the same append still fails. |
| HubSpot | Refresh restores reads under the two read scopes. The double refuses the upsert both before and after refresh. The later full-grant test still adds write access explicitly. |

Separate local checks covered scope strings with extra whitespace, empty strings, SQL `NULL`, missing grants and fresh enrollment for all four connectors. The existing tampered-hash checks for Sheets and HubSpot remain in place.

## Regression runs

The runs used Go 1.23.4, a private temporary directory, loopback fixtures and the supplied Linux 6.8.0-151 guest kernel for networkless QEMU.

| Command | Exit | Evidence |
| --- | ---: | --- |
| `python3 tenant/acceptance.py` | 0 | Tenant acceptance passed. |
| `python3 tenant/reference_suite.py` | 0 | All four workloads passed on each of two fixture pairs. |
| `python3 tenant/connector_conformance.py` | 0 | All three local contracts and six library connectors passed. |
| `python3 tenant/controller_acceptance.py` | 0 | Both synthetic tenants were provisioned and claimed. |
| `python3 tenant/drills.py` | 0 | All seven gates passed. |

The first conformance run stopped at the old HubSpot request count. The revised case checks that each refused upsert reaches the double and counts nine requests at that checkpoint, seven successful and two refused. The full rerun passed.

The first controller run timed out in QEMU while other tests were running. It passed on its own with the same kernel and 480-second timeout.

## Help center

The [December 26, 2026 (CT) release notes](help/release-notes.html) include a Fixed entry. [Add a key](help/add-a-key.html) explains how to replace a key. No knowledge base article describes how rotation affects narrowed permissions, so no article needed a change.
