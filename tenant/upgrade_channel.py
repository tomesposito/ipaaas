#!/usr/bin/env python3
"""B-07 stage 2 upgrade channel (F09 demonstrations + operator CLI).

Harness mode (no args) builds synthetic bundles + signed manifests
in a temp dir with throwaway keys and proves, exit 0 = all pass:
  1. provenance: a manifest whose signature does not verify is
     refused, AND a bundle whose digest differs from the signed
     manifest's bundle_digest is refused (the ZIP is authenticated,
     not just the manifest);
  2. revocation: a validly signed manifest from a revoked key (or an
     alias of the same key material) is refused;
  3. stale/floor: an equal and a strictly older release, and one
     whose signed minimum floor exceeds the installed version, are
     refused;
  4. staged rollout: upgrade installs into a FRESH root (leftovers
     from an interrupted attempt are cleared), executes the staged
     smoke module, then switches the persisted current pointer; the
     old root stays intact and a rollback switches back to it;
  5. interrupted migration: a kill mid-apply leaves the persisted
     state, the registry's suspended run, the old pin, and tenant
     identity intact when re-read from disk, and the upgrade can
     then complete;
  6. advisory: a signed advisory flags a security release and
     checking it changes nothing (state captured before the check).

Operator CLI mode:
  upgrade_channel.py upgrade <state.json> <manifest.json> <bundle.zip>
                             <trust.json>
  trust.json: {"trusted": {key_id: pk_hex}, "revoked": [key_id]}
  state.json: {"base": dir, "version": n, "current_root": path,
               "previous_root": path|null}
Applies one verified release to the persisted state, or refuses.
Synthetic/local only; no network, no live credentials.
"""
import hashlib
import json
import secrets
import shutil
import subprocess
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
        z.writestr("tenant/smoke.py", "RESULT = 'smoke-ok'\nprint(RESULT)\n")
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def manifest_for(version, digest, seed, key_id, min_version=0):
    m = {"kind": "release", "version": version, "bundle_digest": digest,
         "issued_at": "2026-12-06T00:00:00Z", "min_version": min_version}
    return rel.sign_manifest(m, seed.hex(), key_id)


def load_state(path):
    return json.loads(Path(path).read_text())


def save_state(path, state):
    Path(path).write_text(json.dumps(state, indent=2) + "\n")


def apply_upgrade(state_path, manifest, bundle, trusted, revoked,
                  crash=False):
    """Verify, authenticate the bundle, stage fresh, smoke, switch."""
    state = load_state(state_path)
    ok, reason = rel.verify_manifest(
        manifest, trusted, revoked, state["version"])
    if not ok:
        return False, reason
    actual = hashlib.sha256(Path(bundle).read_bytes()).hexdigest()
    if actual.lower() != manifest["bundle_digest"].lower():
        return False, "bundle digest does not match signed manifest"
    new_root = Path(state["base"]) / f"root-v{manifest['version']}"
    if new_root.exists():
        shutil.rmtree(new_root)  # fresh root: no leftovers survive
    new_root.mkdir(parents=True)
    with zipfile.ZipFile(bundle) as z:
        z.extractall(new_root)
    if crash:
        return False, "interrupted mid-apply (simulated kill)"
    smoke = subprocess.run(
        [sys.executable, str(new_root / "tenant" / "smoke.py")],
        capture_output=True, text=True)
    if smoke.returncode != 0 or "smoke-ok" not in smoke.stdout:
        return False, "smoke check failed"
    state["previous_root"] = state["current_root"]
    state["current_root"] = str(new_root)
    state["version"] = manifest["version"]
    save_state(state_path, state)
    return True, "upgraded"


def rollback(state_path):
    state = load_state(state_path)
    if not state.get("previous_root"):
        return False, "no previous root"
    state["current_root"], state["previous_root"] = (
        state["previous_root"], state["current_root"])
    state["version"] -= 1
    save_state(state_path, state)
    return True, "rolled back"


def main():
    tmp = Path(tempfile.mkdtemp(prefix="errand-upgrade-"))
    seed = secrets.token_bytes(32)
    pk = ed25519.publickey(seed)
    trusted = {"k1": pk.hex(), "k1-alias": pk.hex()}

    b1 = tmp / "v1.zip"; d1 = make_bundle(b1, 1)
    b2 = tmp / "v2.zip"; d2 = make_bundle(b2, 2)
    bx = tmp / "vx.zip"; make_bundle(bx, 99)  # swapped bundle

    registry = tmp / "registry.json"
    registry.write_text(json.dumps(
        {"tenant": "tenant-synthetic-1",
         "runs": [{"id": "run-1", "status": "suspended"}]}))
    (tmp / "root-v1").mkdir()
    (tmp / "root-v1" / "VERSION").write_text("1")
    state_path = tmp / "state.json"
    save_state(state_path, {"base": str(tmp), "version": 1,
                            "current_root": str(tmp / "root-v1"),
                            "previous_root": None})

    good2 = manifest_for(2, d2, seed, "k1")

    # 1a provenance: tampered manifest refused
    bad = dict(good2); bad["bundle_digest"] = "0" * 64
    ok, reason = rel.verify_manifest(bad, trusted, set(), 1)
    check("provenance refusal (manifest)", not ok and "signature" in reason,
          reason)
    # 1b provenance: valid manifest, swapped bundle refused
    ok, reason = apply_upgrade(state_path, good2, bx, trusted, set())
    check("provenance refusal (bundle digest)", not ok and "digest" in reason,
          reason)

    # 2 revocation, including alias of the same key material
    ok, reason = rel.verify_manifest(good2, trusted, {"k1"}, 1)
    check("revocation refusal", not ok and "revoked" in reason, reason)
    alias = manifest_for(2, d2, seed, "k1-alias")
    ok, reason = rel.verify_manifest(alias, trusted, {"k1"}, 1)
    check("revocation refusal (alias)", not ok and "revoked" in reason, reason)

    # 3 stale (equal + strictly older) and floor
    stale = manifest_for(1, d1, seed, "k1")
    ok, reason = rel.verify_manifest(stale, trusted, set(), 1)
    check("stale refusal (equal)", not ok and "stale" in reason, reason)
    ok, reason = rel.verify_manifest(stale, trusted, set(), 2)
    check("stale refusal (strictly older)", not ok and "stale" in reason,
          reason)
    floored = manifest_for(2, d2, seed, "k1", min_version=5)
    ok, reason = rel.verify_manifest(floored, trusted, set(), 1)
    check("floor refusal", not ok and "floor" in reason, reason)
    # document-type confusion: a release is not an advisory and back
    ok, reason = rel.verify_advisory(good2, trusted, set())
    check("release refused as advisory", not ok, reason)

    # 5 interrupted apply: state re-read FROM DISK after the kill
    ok, reason = apply_upgrade(state_path, good2, b2, trusted, set(),
                               crash=True)
    disk = load_state(state_path)
    reg = json.loads(registry.read_text())
    check("interrupted apply refused", not ok, reason)
    check("suspended run preserved on disk",
          reg["runs"][0]["status"] == "suspended"
          and reg["tenant"] == "tenant-synthetic-1")
    check("old pin preserved on disk after interruption",
          disk["version"] == 1 and disk["current_root"].endswith("root-v1"))

    # 4 staged rollout completes; leftover in the crashed root cleared
    (tmp / "root-v2" / "LEFTOVER").write_text("stale")
    ok, reason = apply_upgrade(state_path, good2, b2, trusted, set())
    disk = load_state(state_path)
    check("upgrade completes", ok, reason)
    check("pointer switched to fresh root",
          disk["current_root"].endswith("root-v2"))
    check("interrupted leftovers cleared",
          not (tmp / "root-v2" / "LEFTOVER").exists())
    check("old root intact", (tmp / "root-v1" / "VERSION").read_text() == "1")
    ok, reason = rollback(state_path)
    disk = load_state(state_path)
    check("rollback switches back",
          ok and disk["current_root"].endswith("root-v1")
          and disk["version"] == 1, reason)

    # 6 advisory: state captured BEFORE the check
    before = load_state(state_path)
    adv = {"kind": "advisory", "security_release": 2,
           "issued_at": "2026-12-06T00:00:00Z"}
    adv = rel.sign_manifest(adv, seed.hex(), "k1")
    ok, reason = rel.verify_advisory(adv, trusted, set())
    after = load_state(state_path)
    check("advisory verifies + flags security release",
          ok and adv["security_release"] == 2, reason)
    check("advisory check applies nothing", before == after)

    print(f"UPGRADE_CHANNEL_RESULT: {'FAIL ' + str(FAILURES) if FAILURES else 'all checks passed'}")
    return 1 if FAILURES else 0


def cli(argv):
    if len(argv) == 6 and argv[1] == "upgrade":
        state_path, manifest_path, bundle, trust_path = argv[2:6]
        manifest = json.loads(Path(manifest_path).read_text())
        trust = json.loads(Path(trust_path).read_text())
        ok, reason = apply_upgrade(
            state_path, manifest, bundle,
            trust.get("trusted", {}), set(trust.get("revoked", [])))
        print(reason)
        return 0 if ok else 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    if len(sys.argv) > 1:
        raise SystemExit(cli(sys.argv))
    raise SystemExit(main())
