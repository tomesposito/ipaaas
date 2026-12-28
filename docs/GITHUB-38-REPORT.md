# GitHub markers on closed issues (C-01, issue #38)

## Findings before changes

At `12c85a9`, `github_page` sent only page size and number. GitHub defaults to open issues. Closing an issue could hide its creation marker and exclude its comments from the cross-issue search. One correction is that a same-issue comment replay already fetched the target's comments directly. The missing check was reuse of that key on another issue.

The recording double returned every state and had its own marker ledger for both POST routes. Either behavior could mask the defect in a test that only counted effects. The original conformance case left every issue open. The five-field issue validator would reject a pull request carrying GitHub's extra field, and the double had no example of one. The broker validates write inputs and expects a JSON object in reply. The reduced rows, declared total and modeled continuation are local conventions.

**Verification** · verified against a local double built from the vendor's published API — live interoperability untested. Only synthetic data and loopback fixtures are in scope. The disposable repository check remains gated under #24.

## What changed

The adapter sends `state=all` on every repository issues page. Comment URLs keep their original pagination parameters. The double applies the state filter before counting and slicing, with open as the default. It serves the fixture's nested `pull_request` object alongside the five shared fields.

Issue reads and marker scans reconcile every page against the first total and check for duplicate numbers across the entire list. Pull requests still consume traversal capacity and reserve numbers for create reply checks. Only real issues contribute to the returned rows and expected count. Before posting a fresh comment the adapter checks that the target is among those issues. This keeps new comments within the set searched for later conflicts.

The broker and its grants are unchanged. GitHub lists use arrays and Link headers. The double supplies a JSON object with reduced items, a synthetic `total_count` and a modeled `link_next`. See the [contract](CONNECTOR-CONTRACT.md), [catalog](CONNECTORS.md) and [Fixed entry](help/release-notes.html).

## Local evidence

The GitHub case in `tenant/connector_conformance.py` closes the created issue and the separate issue holding the comment by changing their stored states. The recorded dispatch traffic contains exactly two POSTs in total, one for each original write.

| Scenario | Result |
| --- | --- |
| Closed issue | The marker on page four recovered the original receipt. One issue effect remained. |
| Comment on a closed issue | The original receipt returned with one comment effect. Reusing the key on another issue failed before POST. |
| Changed content | A different issue title and a different comment body each raised a conflict. |
| Mixed list | Seven entries over four pages yielded six distinct issues in order. The pull request on page two was excluded and a fresh comment targeting it was refused. |
| State selection | Omitted state and explicit open each returned a total of four. Closed returned three and all returned seven. |

Additional in-memory probes rejected a short list, a number shared by an issue and a pull request, and a null pull request field. A pull-request-only list returned zero issues. With the traversal limit lowered to two, one issue plus one pull request carrying a matching marker reached capacity without acknowledging that marker or sending a POST.

## Limits

A marker must remain intact and visible. The modeled total cannot detect every same-size change during pagination. Searches and creates are separate operations, so concurrent writers can still race. The double's marker ledger is local test behavior. No live exactly-once guarantee follows from these results. No new product decision arose.

## Full regression

I ran these commands sequentially from a clean local clone of `b80c1ff` with Go 1.23.4, the local drill kernel selected by `IPAAS_DRILL_KERNEL`, and a private temporary directory. The sandbox blocked the initial focused test's loopback socket. The successful runs used local sockets and networkless QEMU guests. The clone stayed clean. Only documentation changed after this revision.

| Command | Exit | Result |
| --- | ---: | --- |
| `python3 tenant/acceptance.py` | 0 | Owner flow, discrepancy handling, watchdog and recovery passed. |
| `python3 tenant/reference_suite.py` | 0 | 4/4 workloads passed on each of two fixture pairs. |
| `python3 tenant/connector_conformance.py` | 0 | 3/3 contracts and all six library connectors passed, including the GitHub cases above. |
| `python3 tenant/controller_acceptance.py` | 0 | Both synthetic tenants passed. |
| `python3 tenant/drills.py` | 0 | 7/7 gates passed. |

All commits stayed local on main. No vendor accounts, live credentials, external GitHub calls or spend were involved. Cold Muse review and independent verification remain with the sweep before publication.
