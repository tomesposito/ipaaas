# Airtable replay protection (C-06, issue #37)

## Findings before changes

At `1cd7d38`, `tenant/sandbox_connectors.py` required a synthetic list version and marker history. Its PATCH included a collection version, expected ID and creation time, and an existing-binding flag for replays. `tenant/recording_doubles.py` reconstructed records from effects, replacement expectations and invalidated overlay chains. It kept historical bindings, checked the snapshot inside the transaction and derived new creation times from the supplied Updated field.

One correction to the issue is that the adapter already checked duplicate matches, current markers, payloads, supersession and reply identities. The missing independent protections were historical evidence and revalidation after traversal. A reply check alone comes too late to prevent a write.
