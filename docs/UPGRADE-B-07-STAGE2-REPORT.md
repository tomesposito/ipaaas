# B-07 Stage 2 Report — Signed Release / Upgrade Channel

Dec 6, 2026. Built by Muse directly (medium slice, commit-early),
per the stage 2 brief. Synthetic/local only; no live credentials,
no spend, no network beyond localhost.

## Signature scheme choice

Ed25519 via a vendored pure-Python implementation
(`packaging/ed25519.py`, written from RFC 8032; verified against the
RFC 8032 test vector 1). Why: Python's stdlib has no Ed25519; HMAC
cannot do public verification; a vendored implementation adds no
install-time dependency and no pip/network step. It is slow, but it
only signs/verifies small manifests. A throwaway TEST keypair is
used: the public key ships as `packaging/test-signing-key.pub.json`
(labeled TEST ONLY); the private key was never committed
(`*.privkey` is gitignored and the key lives in run scratch only).

## What shipped

- `packaging/ed25519.py` — RFC 8032 Ed25519 sign/verify.
- `packaging/release.py` — signed manifest (version, bundle digest,
  issued-at, minimum-version floor, key id) and verification:
  trusted + unrevoked signer, valid signature, newer than installed,
  installed >= signed floor. Plus signed advisory verification.
- `tenant/upgrade_channel.py` — F09 harness, exit 0: provenance
  refusal, revocation refusal, stale refusal, floor refusal,
  interrupted apply preserving the registry's suspended run / old
  pin / tenant identity, staged rollout into a fresh root with
  smoke check and switch-back, and an advisory check that flags a
  security release and applies nothing.
- `docs/OPERATOR-GUIDE.md` — real upgrade section and a
  backup/restore section (guest-encrypted volume, tenant key held
  outside the snapshot, wrong-key rejection, B-03 restore numbers).

## Cold Codex review (gpt-6.2-astra) and fixes

Review of eec020c..b31bfb3: critical=0 high=2 medium=6 low=5.
Fixed before publish: bundle digest is now checked against the
signed manifest in apply_upgrade (was: manifest only); interrupted
migration is now proven against persisted state re-read from disk,
with a rollback switch-back check and leftover clearing; point
decoding rejects non-canonical y and the x==0 sign bit, and
verification rejects identity/small-order keys; verify_manifest /
verify_advisory validate required fields and integer types, enforce
the signed document kind (release vs advisory), and never raise on
malformed input; revocation binds to key material, not just the key
id alias; the signing API derives the public key from the seed;
the advisory no-apply check captures state before the call; the
stale test covers a strictly older release; the guide gained the
real upgrade CLI and the restore prerequisites (`.image`
measurement, fence activation). Noted, not fixed: the vendored
Ed25519 scalar multiplication is not constant-time (low) — signing
happens offline with a custodian key, never on a tenant VM in this
design, and constant-time pure Python is not achievable; recorded
here as an accepted limitation for the test-key stage.

## Remaining (stage 3)

`tenant/install_acceptance.py` (clean-install harness from the guide
alone) + `docs/INSTALL-B-07-REPORT.md`. B-07 acceptance is the full
clean-environment install from the guide ending with the reference
suite green.
