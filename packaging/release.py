#!/usr/bin/env python3
"""Errand signed release channel (D-05 pull model, F09 trust rules).

A release is a stage-1 bundle plus a signed manifest:
  {version, bundle_digest, issued_at, min_version, key_id, signature}
The signature is Ed25519 (vendored packaging/ed25519.py, RFC 8032)
over the canonical JSON of the manifest without the signature field.

Trust rules enforced by verify_manifest:
  - key_id must be in the trusted key set and not revoked;
  - signature must verify against that key;
  - version must be newer than the installed version;
  - installed version must be >= the manifest's min_version floor.

Nothing here pushes: the operator/VM pulls a release and verifies it
locally. Test keypair only in this repo's fixtures; the private key
is never committed (see .gitignore: *.privkey).
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ed25519  # noqa: E402


def canonical(manifest):
    body = {k: v for k, v in manifest.items() if k != "signature"}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


def sign_manifest(manifest, seed_hex, key_id):
    seed = bytes.fromhex(seed_hex)
    pk = ed25519.publickey(seed)
    out = dict(manifest)
    out["key_id"] = key_id
    out["signature"] = ed25519.signature(canonical(out), seed, pk).hex()
    return out


def verify_manifest(manifest, trusted, revoked, installed_version):
    """trusted: {key_id: public_key_hex}; revoked: set of key_id.
    Returns (ok, reason)."""
    key_id = manifest.get("key_id")
    if key_id in revoked:
        return False, "signer key revoked"
    if key_id not in trusted:
        return False, "signer key not trusted"
    try:
        sig = bytes.fromhex(manifest.get("signature", ""))
        pk = bytes.fromhex(trusted[key_id])
        ok = ed25519.checkvalid(sig, canonical(manifest), pk)
    except Exception as exc:  # malformed signature/key material
        return False, f"signature malformed: {exc}"
    if not ok:
        return False, "signature does not verify"
    if int(manifest["version"]) <= int(installed_version):
        return False, "release is not newer than installed version (stale)"
    if int(installed_version) < int(manifest.get("min_version", 0)):
        return False, "installed version below signed minimum floor"
    return True, "ok"


def verify_advisory(advisory, trusted, revoked):
    """A signed advisory flags security releases; checking it never
    applies anything. Returns (ok, reason)."""
    key_id = advisory.get("key_id")
    if key_id in revoked:
        return False, "signer key revoked"
    if key_id not in trusted:
        return False, "signer key not trusted"
    try:
        sig = bytes.fromhex(advisory.get("signature", ""))
        pk = bytes.fromhex(trusted[key_id])
        ok = ed25519.checkvalid(sig, canonical(advisory), pk)
    except Exception as exc:
        return False, f"signature malformed: {exc}"
    return (ok, "ok" if ok else "signature does not verify")
