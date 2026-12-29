# Issue #43 · Canceled subscriptions in Stripe full reads

December 29, 2026 · Verified against a local double built from the vendor's published API — live interoperability untested.

## Failure and fix

Stripe omits canceled subscriptions from the default list. Errand used that default on every page. The read could reconcile successfully while silently losing canceled rows. The recording double returned every seeded subscription, and the conformance fixture contained only active subscriptions.

The [adapter](../tenant/sandbox_connectors.py) now sends `status=all` on every subscription request, including continuations. The [double](../tenant/recording_doubles.py) filters canceled subscriptions out of the default list before cursor lookup, page selection and calculation of `collection_version`. With `status=all` it uses the entire collection in seed order.

## Evidence

The [C-04 conformance case](../tenant/connector_conformance.py) seeds five subscriptions in order with statuses `active`, `trialing`, `canceled`, `past_due` and `canceled`. Each page holds at most two rows.

| Case | Observed result |
| --- | --- |
| Default list, no status parameter | Page one returned `sub_1` and `sub_2`. Page two returned only `sub_4` and ended the list. Both pages carried the fingerprint of those three rows. |
| Old adapter against the corrected double | The new five-row assertion failed before the request-path check. |
| Full read with `status=all` | The broker returned all five rows in seed order. Canceled `sub_3` appeared on page two and canceled `sub_5` on page three. The adapter reconciled the five-row fingerprint. |
| Recorded requests | All three subscription paths included `status=all`. Continuations used `starting_after=sub_2` and `starting_after=sub_4`. Charge and invoice paths matched their original strings on all three pages. |
| Separate query validation probes | The double returned HTTP 400 for `status=all` on charges or invoices and for blank, repeated or `active` status filters on subscriptions. |

## Clean-clone regression

The local clone at `9985169` contained all code and conformance changes. The run used Python 3.12.3, Go 1.23.4, the supplied drill kernel and a private temporary directory on the workspace volume.

| Command from the clone root | Exit | Result |
| --- | ---: | --- |
| `python3 tenant/acceptance.py` | 0 | Tenant acceptance passed |
| `python3 tenant/reference_suite.py` | 0 | 4/4 workloads passed on both fixture pairs |
| `python3 tenant/connector_conformance.py` | 0 | 3/3 local contracts and all six library connectors passed, including Stripe drift, throttling and rotation cases |
| `python3 tenant/controller_acceptance.py` | 0 | Both synthetic tenants passed |
| `python3 tenant/drills.py` | 0 | 7/7 gates passed |

The clone stayed clean. Subsequent changes cover only documentation and the December 29 Fixed entry in the [release notes](help/release-notes.html).

## Live-untested limits for issue #24

The adapter still requires exact object field sets and a customer ID on every charge. It requires the double's synthetic `collection_version`, which Stripe does not supply. These checks protect against drift locally and remain open for Tom's sandbox ruling in #24.

The accepted subscription statuses remain `active`, `past_due`, `canceled`, `trialing` and `incomplete`. A returned status outside that set, including `paused`, still stops the read. Expanding the set requires a separate decision.

Testing used synthetic data and local doubles only. Cold review, independent clean-clone verification and publication remain with the sweep.
