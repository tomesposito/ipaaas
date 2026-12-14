# C-02 — Slack connector (full) · report

Phase 4 connector library, D-10 A (doubles-first). GitHub issue #17.

**Verification label: verified against a local double built from the vendor's published API — live interoperability untested.** No vendor account was created, no live credential used, no vendor network call made, no spend.

## What shipped

The B-06 Slack-style fixture (`slack.test`, directory read) is extended to the named Slack connector:

- **Read** (existing, now under the named connector): `users.list` directory read over cursor pagination, completeness established by the terminal page (Slack declares no directory total).
- **Write** (new): `chat.postMessage` message posting. Posting is a standing-grant write (`post slack.test/messages`), not money-adjacent. A read grant cannot post and a post grant cannot read; the broker enforces the exact grant, role, origin, and resource before any wire call, and validates the message fields (`key`, `channel`, `text`) as classified data.
- **Auth**: scoped, expiring OAuth bearer held in the vault (scopes `users:read`, `users:read.email`, `chat:write`, `channels:history`), modeled as in B-06. The existing `rotate_slack` / `revoke_slack` are reused unchanged — no new credential mechanism. The adapter never sees the token.
- **Manifest template**: `tenant/workloads/slack-messages-manifest.json`, same shape as the C-01 GitHub template.
- **Contract**: `docs/CONNECTOR-CONTRACT.md` gains the named Slack rows and the dedupe / throttling / channel-error rules below.

## Vendor quirks absorbed

Built from Slack's published Web API documentation:

- **Cursor pagination** (`users.list`, `conversations.history`): the adapter follows `response_metadata.next_cursor` until the empty terminal cursor, refuses a repeated or malformed cursor, and validates every member/message shape.
- **No idempotency keys on writes**: `chat.postMessage` accepts none, so the adapter owns the business-key guarantee per the contract. The receipt's SHA-256 travels as an `errand-effect` marker at the end of the message text; before posting, the adapter searches the channel history for that marker. An identical replay returns the existing receipt without a second POST (proven on the wire in conformance); a changed payload under the same key is refused as a conflict. The double's own marker ledger is the backstop.
- **Tiered rate limits**: modeled as HTTP 429 with a `Retry-After` header, classified as **throttling** per the contract's error taxonomy — distinct from a generic refusal. The adapter retries a bounded number of times (3 attempts) and then surfaces the throttling error. The double throttles one channel for its first two attempts (post succeeds on the third) and another channel on every attempt (adapter stops and surfaces throttling; no durable effect).
- **Channel failures**: `channel_not_found` and `not_in_channel` arrive in Slack's `ok: false` reply shape and are classified under those names by the adapter, never surfaced as generic failures. Auth-shaped errors (`invalid_auth`, `token_expired`, `missing_scope`) refuse as authorization failures.

## Published API documents the double was built from

- Slack Web API — `users.list` method reference (cursor pagination, `response_metadata.next_cursor`, member object shape).
- Slack Web API — `chat.postMessage` method reference (channel + text parameters, `ok`/`ts`/`message` reply shape, `channel_not_found` / `not_in_channel` errors).
- Slack Web API — `conversations.history` method reference (channel history reads over cursor pagination).
- Slack Web API — pagination documentation (cursor-based paging, terminal empty cursor).
- Slack Web API — rate limits documentation (tiered limits, HTTP 429 with `Retry-After`).

## Conformance evidence

`tenant/connector_conformance.py`, dedicated Slack case (plus the pre-existing B-06 directory case, unchanged and green):

- 5 members over 3 cursor pages reconciled; wire paths verified.
- Preview (build lane) post produced zero durable effects at the double.
- Repeated dispatch post: one durable effect, exactly one `chat.postMessage` POST on the wire; changed payload under the same key refused as a conflict.
- Grant separation: read grant cannot post, post grant cannot read, wrong role cannot do either.
- `channel_not_found` and `not_in_channel` classified by name; no effects written.
- Throttling: rate-limited channel posted on the third attempt (3 wire POSTs); always-throttled channel surfaced the throttling error after 3 bounded attempts with no durable effect.
- Rotation: old bearer refused at the double (403), new bearer works; revocation cuts both read and post; re-enrollment is explicit and the old bearer stays invalid.
- Drift: a member with a corrupted field type is rejected.
- No bearer token appears in the double's recorded data.

Full regression (acceptance, reference suite, connector conformance, controller acceptance, drills 7/7) re-run from a clean clone by the sweep before publish; results recorded in the sweep state and the issue #17 closing comment.
