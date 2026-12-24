# Issue 41 · Reading Google Sheets across blank rows

**Verification label** — verified against a local double built from the vendor's published API — live interoperability untested.

## What changed

The recording double stores allocated dimensions separately from cells keyed by sheet, row and column. It checks the requested A1 bounds, row orientation and unformatted rendering. It rejects offset and limit parameters. Each response identifies the entire requested rectangle even when the values end early.

The adapter reads grid dimensions once per scan. It requests the full width in two-row windows and advances past each requested end. It retains physical positions before dropping rows containing only empty strings or no cells. A failed or malformed window aborts the scan. The contact count comes from validated rows after all windows succeed.

The existing 2,048-row limit bounds a sheet to 1,024 windows. A separate budget of 53,248 cells allows 26 columns at that height and wider sheets with fewer rows. Both limits apply before reading values. A new append must leave the grid scannable. An existing receipt can still be acknowledged at capacity. The quota retry limit remains three attempts per call.

## Conformance evidence

The C-03 case in `tenant/connector_conformance.py` checks the decoded Contacts requests and the positions returned by the reader.

| Requested range | Populated physical rows | Response detail |
| --- | --- | --- |
| A1:D2 | 1 | Trailing blank row trimmed |
| A3:D4 | 4 | Leading blank row retained |
| A5:D6 | None | No `values` field |
| A7:D8 | None | Empty `values` array |
| A9:D10 | 9, 10 | Empty email at row 10 preserved |
| A11:D11 | 11 | Final one-row range |

The broker returns all five contacts in order with `expected=5`. Separate probes distinguish integer zero from Boolean false, reject a duplicate ID and a missing timestamp, and detect extra data in column AA. Invalid ranges, dimensions, shapes, error envelopes and an HTTP 503 on the final read all fail the request.

Moving the first append to row 5 leaves two empty windows before its marker. Replay sends no second POST. A conflicting marker on Quota still refuses after a match on Appends. A sixth target cell also refuses. A final-window failure on Quota blocks both replay and a new append without a POST.

## Limits of the evidence

These checks establish coverage of a fixed grid. A valid response can silently omit data. Concurrent edits or grid resizing can change what later requests see, and the marker scan and append are separate operations. Live OAuth, quota costs, retry behavior, locale and formula rendering, and interoperability with Google remain unverified.

## Clean-clone regression

With Go 1.23.4 and the supplied drill kernel, tenant acceptance, the reference suite (four workloads on two pairs each), connector conformance, controller acceptance and all seven gates exited 0. Tenant and controller acceptance passed on rerun with a larger temporary directory after the initial temporary filesystem filled.
