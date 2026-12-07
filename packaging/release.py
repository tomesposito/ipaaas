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
    out = dict(manifest)
    out["key_id"] = key_id
    out["signature"] = ed25519.signature(canonical(out), seed).hex()
    return out


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _signer_check(doc, trusted, revoked):
    """Shared signer validation. Revocation binds to key MATERIAL:
    if any trusted alias of the signer's public key is revoked, the
    signer is revoked. Always returns (ok, reason); never raises."""
    if not isinstance(doc, dict):
        return False, "document is not an object"
    key_id = doc.get("key_id")
    if not isinstance(key_id, str):
        return False, "key_id missing or not a string"
    if key_id in revoked:
        return False, "signer key revoked"
    if key_id not in trusted:
        return False, "signer key not trusted"
    # Revocation binds to key MATERIAL, compared as decoded bytes:
    # the same key written with different hex capitalization is the
    # same key, for trust, signature checks, and revocation alike.
    try:
        pk = bytes.fromhex(trusted[key_id])
    except Exception as exc:
        return False, f"trusted key malformed: {exc}"
    if len(pk) != 32:
        return False, "trusted key malformed: not an Ed25519 public key"
    for alias in revoked:
        if alias == key_id:
            continue
        alias_pk = trusted.get(alias)
        if not isinstance(alias_pk, str):
            continue
        try:
            if bytes.fromhex(alias_pk) == pk:
                return False, "signer key revoked (alias of revoked key)"
        except Exception:
            continue
    try:
        sig = bytes.fromhex(doc.get("signature", ""))
        ok = ed25519.checkvalid(sig, canonical(doc), pk)
    except Exception as exc:  # malformed signature
        return False, f"signature malformed: {exc}"
    if not ok:
        return False, "signature does not verify"
    return True, "ok"


def verify_manifest(manifest, trusted, revoked, installed_version):
    """trusted: {key_id: public_key_hex}; revoked: set of key_id.
    Returns (ok, reason); never raises on malformed input."""
    if not isinstance(manifest, dict) or manifest.get("kind") != "release":
        return False, "not a release manifest (kind must be 'release')"
    for field in ("version", "bundle_digest", "issued_at"):
        if field not in manifest:
            return False, f"manifest missing required field: {field}"
    if not _is_int(manifest["version"]):
        return False, "version must be an integer"
    if not _is_int(manifest.get("min_version", 0)):
        return False, "min_version must be an integer"
    if "security_fix" in manifest and type(manifest["security_fix"]) is not bool:
        return False, "security_fix must be boolean"
    digest = manifest["bundle_digest"]
    if not (isinstance(digest, str) and len(digest) == 64
            and all(c in "0123456789abcdef" for c in digest.lower())):
        return False, "bundle_digest must be a sha256 hex string"
    ok, reason = _signer_check(manifest, trusted, revoked)
    if not ok:
        return False, reason
    if manifest["version"] <= int(installed_version):
        return False, "release is not newer than installed version (stale)"
    if int(installed_version) < manifest.get("min_version", 0):
        return False, "installed version below signed minimum floor"
    return True, "ok"


def verify_advisory(advisory, trusted, revoked):
    """A signed advisory flags security releases; checking it never
    applies anything. Returns (ok, reason); never raises."""
    if not isinstance(advisory, dict) or advisory.get("kind") != "advisory":
        return False, "not an advisory (kind must be 'advisory')"
    if not _is_int(advisory.get("security_release")):
        return False, "advisory missing integer security_release"
    return _signer_check(advisory, trusted, revoked)
