# Issue #10 — Keys rotation/revocation controls for fixture connections

Dec 12, 2026. Follow-up from B-12 (Jobs and Keys as tables): the brand guide
and the B-12 queue line ask Keys to show rotation/revocation controls per
connection, but only the Slack sandbox pair had such operations. This build
adds them for the crm/warehouse fixture connections.

## What shipped

- `tenant/broker.py`: `rotate(name)` and `revoke(name)` for the fixture
  connections in `HOSTS`. Rotation re-enrolls with a fresh token and verifier
  (the old token is rejected by the fixture, verified with a raw request).
  Revocation deletes the vault key row and the fixture verifier row in one
  transaction; later broker requests fail with "Missing fixture connection"
  and `connected()` no longer lists the connection. Unknown names raise
  `ValueError`; rotating a connection that is not connected raises
  `PermissionError`. `rotate_slack()`/`revoke_slack()` are unchanged.
  No secret is ever returned or rendered.
- `tenant/app.py`: each connected fixture row in the Keys table now carries
  a "Rotate key" form and a danger-styled "Revoke key" form, posting to new
  `/rotate` and `/revoke` routes behind the same owner-session and CSRF
  checks as `/connect`, redirecting back to `/keys`.

## The pinned-closure question (the issue's open point)

`broker.py` is hashed into `runtime.environment()`, so this change alters
the execution closure: a manifest pinned before the change fails validation
on an in-place upgrade with "Execution closure changed". No new migration
mechanism was invented. The ruled path is the B-07 signed upgrade channel
(D-05/F09): prior roots are retained, and the stage-3 fix proved a suspended
run resumes on its original pin via the retained runtime. Existing pins keep
running on the retained old root; new pins are created on the new root.

## Cold Codex review finding, and the fix

The pre-publish cold Codex review (gpt-6.3-astra, review-only) returned one
high finding: after a signed upgrade, `pinned_service.py` runs the current
`app.py` with the retained runtime's engine and broker, which predate
`rotate`/`revoke` — the new controls would have rendered but any POST raised
an uncaught `AttributeError`, leaving the credential unchanged. Fixed in
commit f002103: the controls render only when the loaded broker supports
them (`callable(getattr(engine.broker, "rotate", None))`), and both routes
refuse cleanly with a displayed 409 message under a retained runtime. The
review's one low finding (a stale comment about vault reads) was also fixed:
`connected()` reads only connection names from the vault, never secrets.
All other review checks passed: owner auth, CSRF, name validation, rotation
invalidation, revocation completeness, no new secret exposure.

## Evidence

Dedicated drill (`issue10_keys_drill.py`, sweep hidden files) PASS, including
the new mixed-runtime regression: a server run through `pinned_service.py`
with a pre-#10 broker hides the controls, refuses a posted `/rotate` with
the runtime message, and stays healthy. The drill also proves, through the
real UI server: controls render for connected rows and no token appears in
any page; rotation changes the token, the old token gets a 403 from the
fixture itself, and reads keep working; revocation cuts a write with
"Missing fixture connection", rotate-of-revoked is refused, the connect
control returns, and re-connect works.

Full regression from a clean clone of the final tree (Go 1.23.4 on PATH,
persisted drill kernel): acceptance exit 0, reference suite 4/4 workloads x
2 vendor pairs, connector conformance 3/3 (the Slack rotate/revoke pair
included), controller acceptance exit 0, drills 7/7 gates.

Screenshots in `docs/issue10-screenshots/`: `before-keys.png` (controls
column shows "—" for both connections) and `after-keys.png` (Rotate key and
Revoke key on both connected rows), captured from the real app on synthetic
tenants.

## Side effect on issue #12

Issue #12's fix direction was "ship #10 or soften the README wording". The
README sentence "Keys to connect, rotate, and revoke credentials" is now
true for the fixture connections, so #12 closes with this build.

Synthetic fixture data only. No live credentials, no spend.
