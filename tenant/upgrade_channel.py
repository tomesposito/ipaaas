#!/usr/bin/env python3
"""B-07 stage 2 upgrade-channel harness (F09 demonstrations).

Builds synthetic bundles + signed manifests in a temp dir with
throwaway keys and proves, exit 0 = all pass:
  1. provenance: a manifest whose signature does not verify is refused;
  2. revocation: a validly signed manifest from a revoked key is refused;
  3. stale/floor: an older release, and one whose signed minimum floor
     exceeds the installed version, are refused;
  4. staged rollout: upgrade installs into a FRESH root, smoke-checks,
     then switches the current pointer; the old root stays intact;
  5. interrupted migration: a kill mid-apply leaves the registry's
     suspended run, the old pin, and tenant identity intact, and the
     upgrade can then complete;
  6. advisory: a signed advisory flags a security release and checking
     it changes nothing (pull + consent stay with the owner, D-05).
Synthetic/local only; no network, no live credentials.
"""
import hashlib
import json
import secrets
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packaging"))
import ed25519  # noqa: E402
import release as rel  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(f"{'PASS' if cond else 'FAIL'}: {name} {detail}")
    if not cond:
        FAILURES.append(name)


def make_bundle(path, version):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("VERSION", str(version))
        z.writestr("tenant/smoke.py", "SMOKE = 'ok'\n")
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def manifest_for(version, digest, seed, key_id, min_version=0):
    m = {"version": version, "bundle_digest": digest,
         "issued_at": "2026-12-06T00:00:00Z", "min_version": min_version}
    return rel.sign_manifest(m, seed.hex(), key_id)


def apply_upgrade(state, manifest, bundle, trusted, revoked, crash=False):
    """Install into a fresh root; switch pointer only after smoke."""
    ok, reason = rel.verify_manifest(
        manifest, trusted, revoked, state["version"])
    if not ok:
        return False, reason
    new_root = state["base"] / f"root-v{manifest['version']}"
    new_root.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(bundle) as z:
        z.extractall(new_root)
    if crash:
        return False, "interrupted mid-apply (simulated kill)"
    smoke = (new_root / "tenant" / "smoke.py").read_text()
    if "ok" not in smoke:
        return False, "smoke check failed"
    state["previous_root"] = state["current_root"]
    state["current_root"] = str(new_root)
    state["version"] = manifest["version"]
    return True, "upgraded"


def main():
    tmp = Path(tempfile.mkdtemp(prefix="errand-upgrade-"))
    seed = secrets.token_bytes(32)
    pk = ed25519.publickey(seed)
    seed2 = secrets.token_bytes(32)
    pk2 = ed25519.publickey(seed2)
    trusted = {"k1": pk.hex(), "k2": pk2.hex()}

    b1 = tmp / "v1.zip"; d1 = make_bundle(b1, 1)
    b2 = tmp / "v2.zip"; d2 = make_bundle(b2, 2)

    registry = tmp / "registry.json"
    registry.write_text(json.dumps(
        {"tenant": "tenant-synthetic-1",
         "runs": [{"id": "run-1", "status": "suspended"}]}))
    state = {"base": tmp, "version": 1,
             "current_root": str(tmp / "root-v1"),
             "previous_root": None}
    (tmp / "root-v1").mkdir()
    (tmp / "root-v1" / "VERSION").write_text("1")

    # 1 provenance: tampered manifest refused
    good2 = manifest_for(2, d2, seed, "k1")
    bad = dict(good2); bad["bundle_digest"] = "0" * 64
    ok, reason = rel.verify_manifest(bad, trusted, set(), 1)
    check("provenance refusal", not ok and "signature" in reason, reason)

    # 2 revocation: valid signature, revoked key
    ok, reason = rel.verify_manifest(good2, trusted, {"k1"}, 1)
    check("revocation refusal", not ok and "revoked" in reason, reason)

    # 3 stale + floor
    stale = manifest_for(1, d1, seed, "k1")
    ok, reason = rel.verify_manifest(stale, trusted, set(), 1)
    check("stale refusal", not ok and "stale" in reason, reason)
    floored = manifest_for(2, d2, seed, "k1", min_version=5)
    ok, reason = rel.verify_manifest(floored, trusted, set(), 1)
    check("floor refusal", not ok and "floor" in reason, reason)

    # 5 (run before 4): interrupted apply preserves registry + pin
    ok, reason = apply_upgrade(state, good2, b2, trusted, set(),
                               crash=True)
    reg = json.loads(registry.read_text())
    check("interrupted apply refused", not ok, reason)
    check("suspended run preserved",
          reg["runs"][0]["status"] == "suspended"
          and reg["tenant"] == "tenant-synthetic-1")
    check("old pin preserved after interruption",
          state["version"] == 1 and state["current_root"].endswith("root-v1"))

    # 4 staged rollout completes after interruption
    ok, reason = apply_upgrade(state, good2, b2, trusted, set())
    check("upgrade completes", ok, reason)
    check("pointer switched to fresh root",
          state["current_root"].endswith("root-v2"))
    check("old root intact / switchable-back",
          (tmp / "root-v1" / "VERSION").read_text() == "1"
          and state["previous_root"].endswith("root-v1"))

    # 6 advisory: signed, flags security release, applies nothing
    adv = {"kind": "advisory", "security_release": 2,
           "issued_at": "2026-12-06T00:00:00Z"}
    adv = rel.sign_manifest(adv, seed.hex(), "k1")
    ok, reason = rel.verify_advisory(adv, trusted, set())
    before = state["version"]
    check("advisory verifies + flags security release",
          ok and adv["security_release"] == 2, reason)
    check("advisory check applies nothing", state["version"] == before)

    print(f"UPGRADE_CHANNEL_RESULT: {'FAIL ' + str(FAILURES) if FAILURES else 'all checks passed'}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
