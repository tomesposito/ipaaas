# Issue #42 · Slack history and directory reads

December 29, 2026 · Verified against a local double built from the vendor's published API — live interoperability untested.

## Failure and fix

After the double changed in `fa03139`, the old adapter raised `Slack history refused: not_in_channel` for C-OTHER and `Invalid Slack history page` for a message with metadata. The double now applies the same channel membership rules to history and posting. It returns the newest posts first and continues before the oldest row on each page. Each message includes a type and user, and the double preserves stored edit details.

The adapter in `dbea4a5` skips a channel when history returns `not_in_channel` or `channel_not_found`. If access changes between pages, it keeps any marker already observed so losing access cannot erase a known match. A refusal from the post itself still reports the channel error. Auth failures raise `PermissionError`. Other history errors and malformed messages stop the scan. A message needs a nonempty string timestamp, the queried channel and string text. Additional fields do not affect matching.

The directory read compares members by ID across all pages before filtering out missing or blank email addresses. A repeated member must agree with the first copy, even if the first copy had no email. A missing profile or email is allowed. A supplied profile must be an object and a supplied email must be a string. ID, real name and integer update time remain required. The batch count covers the contacts returned to the job.

## Evidence

The broker cases in [connector conformance](../tenant/connector_conformance.py) exercise the following behavior.

| Case | Observed outcome |
| --- | --- |
| Post to C-GENERAL | Before and after dispatch, C-OTHER returned `not_in_channel` and the stale C-NOPE ID returned `channel_not_found`. The post succeeded. Both channels refused direct posts by name. |
| Replay after an edit | History included `type`, `user` and an `edited` object. With the text and marker intact, the retry returned the same receipt. One dispatch POST and one stored effect remained. |
| Seven visible messages | Four newest-first pages contained 2, 2, 2 and 1 messages. Replay found its marker on page three, read through the edited message on page four and sent no new POST. |
| Refusals | Three auth errors, an internal error and malformed messages blocked posting. Even a valid match followed by a malformed message failed the scan. |
| Directory overlap | The pages contained IDs 1 and 2, 2 and 3, then 4 and 5. ID 4 lacked an email. The result was 1, 2, 3 and 5 with `expected=4`. IDs 1 and 2 shared an email. Conflicting copies and missing or mistyped required fields failed the read. |
| Signed webhook | The adapter skipped one blank email. The job fetched three contacts, reconciled one duplicate email and committed two contacts. The shared webhook test now accepts explicit counts so the reference workloads retain their original expectations. |

Separate in-memory probes checked all 120 orders of five messages across three pages and both channel refusals after a visible match. Directory probes covered omitted profiles, missing email fields, empty strings, whitespace and conflicting copies in either order. A new post inserted between history calls did not shift the next page.

Retry protection depends on visibility. Inaccessible history, a removed marker or concurrent writes can still allow a duplicate. The existing race and marker-removal cases continue to demonstrate those limits.

## Clean-clone regression

The clean local clone at `8ec97c9` contained the double, adapter and conformance changes. The run used Python 3.12.3, Go 1.23.4, the supplied drill kernel and a private temporary directory on the workspace volume. Later edits cover documentation and the Slack template's descriptive text.

| Command from the clone root | Exit | Result |
| --- | ---: | --- |
| `python3 tenant/acceptance.py` | 0 | Tenant acceptance passed |
| `python3 tenant/reference_suite.py` | 0 | 4/4 workloads on each of two fixture pairs |
| `python3 tenant/connector_conformance.py` | 0 | 3/3 local contracts and all six library connectors passed |
| `python3 tenant/controller_acceptance.py` | 0 | Both synthetic tenants passed |
| `python3 tenant/drills.py` | 0 | 7/7 gates passed, including reboot, restore and workload envelope |

The clone remained clean after the run. Its Python files match the final local code. The template check confirmed that only `completeness` and `notes` changed.

## Help and handoff

The December 29 Fixed entry in the [release notes](help/release-notes.html) covers posting and contact sync. No knowledge-base article describes Slack history internals, so no article needed a change. The [contract](CONNECTOR-CONTRACT.md), [catalog](CONNECTORS.md) and [template](../tenant/workloads/slack-messages-manifest.json) describe the same limits. The verification label is unchanged.

All work stayed local on `main` for Muse's independent review. Publication, remote tree verification and the evidence comment closing #42 remain with the sweep. Testing used synthetic data only, with no vendor accounts, live credentials, deployment or spend.
