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

## Remaining (stage 3)

`tenant/install_acceptance.py` (clean-install harness from the guide
alone) + `docs/INSTALL-B-07-REPORT.md`. B-07 acceptance is the full
clean-environment install from the guide ending with the reference
suite green.
