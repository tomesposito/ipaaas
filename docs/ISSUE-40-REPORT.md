# Issue #40 — Refuse deletion from an outdated Jobs page

December 29, 2026 · Local synthetic verification on main

## What changed

A job number can be reused after deletion. An identical configuration can also produce the same pin. I chose a per-job creation nonce because it distinguishes those two jobs without rebuilding the SQLite jobs table or changing how job numbers are assigned. Switching to AUTOINCREMENT would require migrating existing primary keys and would leave old forms without a way to distinguish a number already reused before the upgrade.

The shared engine stores 16 fresh random bytes as hex when creating a job. The Jobs form sends that value with the job number and pin. Serverless checks all three in one DELETE inside the transaction. Only a matched row permits cleanup of history, cards and related records. A missing or mismatched token returns HTTP 409 with “This delete form is out of date. Reload Jobs and check the job before deleting it.”

The VM uses the shared registry and form handler. It passes no scheduler flag, so the handler omits the delete control and rejects removal. The VM engine has no remove method. VM acceptance verified that even an authenticated POST with current values received HTTP 400 and left the job intact.

## Existing data and rollout

VM activation and serverless snapshot loading add the column to older registries. Existing rows get a stable digest of the tenant identifier and job number. Serverless discards its temporary database after a GET, so this gives the next request the same value until a successful save persists the migration. New jobs use a fresh 32-character token, distinct from the 64-character legacy digest. The token identifies the job. Owner, session, confirmation and form security checks remain in place.

The schema test uses a current pin with an older table shape. Execution files contribute to the pin in both editions. The [existing deployment checks](../serverless/README.md#build-test-and-deploy) still refuse incompatible pins. No existing approvals were rewritten. No deployment was attempted.

## Reproduction and evidence

The backend test captured the rendered form for the only and therefore highest-numbered job, deleted it, then created and pinned the same configuration again in the same session. All form fields except the creation token matched. With the replacement awaiting approval, replay returned 409 and the entire saved snapshot was byte-identical. The waiting card could still be approved and the run completed. The current form returned 303 and cleared the job, runs, cards and pending work.

A second test removed the column to simulate a legacy registry. A form missing the token was refused, repeated page loads produced the same values, and a current form worked. A separate local VM probe ran migration twice over two legacy rows and verified unchanged IDs and states with distinct, stable tokens.

## Clean-clone regression

I ran the five tenant suites in a clean local clone of `cb118be`. I reran acceptance in a fresh clone of `1bcde8b` after adding the VM assertions. The second commit changed only the acceptance test. Go reported 1.23.4. Commands below use the private temporary directory created alongside the clones.

```bash
work=$(mktemp -d "$HOME/workspace/issue40.XXXXXXXX")
mkdir "$work/tmp"
git clone --quiet --local . "$work/clean"
cd "$work/clean"
export PATH="$HOME/workspace/tools/go1.23.4/bin:$PATH"
export IPAAS_DRILL_KERNEL="$HOME/workspace/tools/drill-kernel/vmlinuz"
export TMPDIR="$work/tmp"
```

| Command from clone root | Exit | Evidence |
| --- | ---: | --- |
| `python3 tenant/acceptance.py` | 0 | Owner flow, watchdog, recovery and VM deletion boundary |
| `python3 tenant/reference_suite.py` | 0 | 4/4 workloads on each of two fixture pairs |
| `python3 tenant/connector_conformance.py` | 0 | 3/3 local contracts and all six library connectors |
| `python3 tenant/controller_acceptance.py` | 0 | Both synthetic tenants passed |
| `python3 tenant/drills.py` | 0 | 7/7 gates including restore and workload envelope |

I used a separate clean clone of `cb118be` for the serverless tests. The following commands exited 0. All 10 backend and browser tests passed using synthetic fixtures and local doubles.

```bash
python3 -m venv /tmp/i40env
/tmp/i40env/bin/pip install -r serverless/requirements-dev.txt
cd serverless
/tmp/i40env/bin/python build.py --jobs-only
/tmp/i40env/bin/python -m unittest -v test_backend test_browser
```

## Help and handoff

The December 29 Fixed section in [release notes](help/release-notes.html) explains what happens in an old browser tab. No knowledge-base article describes delete form behavior or needs a change. The current deletion instructions still apply.

All changes stayed local on main for independent cold review by Muse and publication by the sweep. No live credentials, vendor accounts, cloud operations or spend were used.
