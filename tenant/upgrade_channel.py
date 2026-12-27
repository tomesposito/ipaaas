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
import fcntl
import hashlib
import json
import os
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
from install import MARKER, install  # noqa: E402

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
         "issued_at": "2026-12-06T00:00:00Z", "min_version": min_version,
         "security_fix": True}
    return rel.sign_manifest(m, seed.hex(), key_id)


def tree_digest(root):
    """Digest of an installed tree (minus the install marker), used to
    authenticate a retained root against the operator-owned state file
    before any code from that root is executed. Symlinks or unreadable
    entries make the tree unauthenticated."""
    root = Path(root)
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if rel == MARKER:
            continue
        if "__pycache__" in path.relative_to(root).parts:
            # Derived bytecode, not source: platform subprocesses can
            # create it inside an installed root, and its presence must
            # not invalidate an otherwise byte-identical tree. The .py
            # sources it derives from are still digested above/below.
            # packaging/install.py applies the same rule.
            continue
        if path.is_symlink():
            raise ValueError(f"unauthenticated entry in release root: {rel}")
        digest.update(rel.encode())
        digest.update(b"\0")
        if path.is_dir():
            digest.update(b"dir\0")
        elif path.is_file():
            digest.update(path.read_bytes())
            digest.update(b"\0")
        else:
            raise ValueError(f"unauthenticated entry in release root: {rel}")
    return digest.hexdigest()


def load_state(path):
    return json.loads(Path(path).read_text())


def save_state(path, state):
    with tempfile.NamedTemporaryFile(mode="w", dir=Path(path).parent, delete=False) as staged:
        json.dump(state, staged, indent=2)
        staged.write("\n")
    os.replace(staged.name, path)


def apply_upgrade(state_path, manifest, bundle, trusted, revoked, crash=False):
    with Path(state_path).with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return stage(state_path, manifest, bundle, trusted, revoked, crash)


def stage(state_path, manifest, bundle, trusted, revoked, crash):
    state = load_state(state_path)
    ok, reason = rel.verify_manifest(manifest, trusted, revoked, state["version"])
    if not ok:
        return False, reason
    if manifest["version"] <= state.get("highest_version", state["version"]):
        return False, "release is stale after rollback"
    base = Path(state["base"])
    new_root = base / f"root-v{manifest['version']}"
    if str(new_root) in [state["current_root"], *state.get("retained_roots", [])]:
        return False, "release root already in use"
    with tempfile.TemporaryDirectory(dir=base) as scratch:
        staged = Path(scratch) / "platform"
        try:
            install(bundle, manifest["bundle_digest"], staged)
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            return False, str(exc)
        smoke = subprocess.run(
            [sys.executable, "-B", staged / "tenant/smoke.py"], capture_output=True, text=True)
        if smoke.returncode or smoke.stdout.strip() != "smoke-ok":
            return False, "smoke check failed"
        # A terminated apply can leave an unpublished directory at this slot.
        if new_root.exists():
            marker = new_root / MARKER
            if not marker.is_file() or load_state(marker).get("digest") != manifest["bundle_digest"].lower():
                return False, "staging slot occupied by another installation"
            shutil.rmtree(new_root)
        staged.rename(new_root)
    if crash:
        return False, "interrupted mid-apply (simulated kill)"
    state["previous_root"] = state["current_root"]
    state["previous_version"] = state["version"]
    state.setdefault("retained_roots", []).insert(0, state["current_root"])
    state["current_root"] = str(new_root)
    state["version"] = state["highest_version"] = manifest["version"]
    state.setdefault("root_digests", {})[str(new_root)] = tree_digest(new_root)
    save_state(state_path, state)
    return True, "upgraded"


def rollback(state_path):
    with Path(state_path).with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = load_state(state_path)
        if not state.get("previous_root") or "previous_version" not in state:
            return False, "no recorded rollback version"
        state["current_root"], state["previous_root"] = state["previous_root"], state["current_root"]
        state["version"], state["previous_version"] = state["previous_version"], state["version"]
        save_state(state_path, state)
        return True, "rolled back"


def launch(state_path, service, tenant, options):
    """Select a retained installation that verifies this tenant's registered pins.

    Restore activation (service "activate") additionally authenticates
    the current platform itself before resuming any work: the service
    entry that runs is the current root's, so a current root whose tree
    no longer matches its recorded digest is refused even when a
    retained runtime would verify the pins."""
    state = load_state(state_path)
    roots = [state["current_root"], *state.get("retained_roots", [])]
    recorded = state.get("root_digests", {})
    if service == "activate":
        current_root = state["current_root"]
        try:
            current_verified = recorded.get(str(current_root)) == tree_digest(current_root)
        except (OSError, ValueError):
            current_verified = False
        if not current_verified:
            raise ValueError("current platform does not match its recorded digest")
    for root in dict.fromkeys(roots):
        # Authenticate the root against the operator-owned state file
        # BEFORE executing any code from it against tenant data: a
        # retained root whose tree no longer matches the digest
        # recorded when it was installed/upgraded is never probed.
        try:
            if recorded.get(str(root)) != tree_digest(root):
                continue
        except (OSError, ValueError):
            continue
        modules = Path(root) / "tenant"
        probe = subprocess.run([sys.executable, "-B", modules / "smoke.py", tenant],
                               capture_output=True, text=True)
        if probe.returncode == 0 and probe.stdout.strip() == "smoke-ok":
            current = Path(state["current_root"]) / "tenant"
            print(f"Starting {service} from {current.parent} with verified runtime {root}", flush=True)
            os.execv(sys.executable, [sys.executable, "-B", str(current / "pinned_service.py"),
                                      str(modules), "app.py", service, tenant, *options])
    raise ValueError("no retained platform verifies the registered pins")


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
    # Same key material, different hex capitalization, revoked under
    # the other spelling: revocation compares decoded key bytes.
    case_trusted = {"k1": pk.hex(), "k1-case": pk.hex().upper()}
    ok, reason = rel.verify_manifest(good2, case_trusted, {"k1-case"}, 1)
    check("revocation refusal (case-variant alias)", not ok and "revoked" in reason, reason)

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

    # 7 launch(): fall back to a retained root that verifies the pins.
    # Current root's runtime legitimately cannot verify v1 pins (its
    # smoke fails); the retained root's can. launch() must authenticate
    # each root's tree digest BEFORE probing it, tolerate derived
    # __pycache__ bytecode written by earlier platform subprocesses,
    # and still refuse a retained root whose source bytes changed.
    ltmp = tmp / "launch"
    tenant_dir = ltmp / "tenant-data"
    tenant_dir.mkdir(parents=True)
    (tenant_dir / "runtime.txt").write_text("v1")
    def launch_root(name, smoke_src):
        r = ltmp / name
        (r / "tenant").mkdir(parents=True)
        (r / "tenant" / "smoke.py").write_text(smoke_src)
        (r / "tenant" / "pinned_service.py").write_text(
            "import sys\nfrom pathlib import Path\n"
            "print(f\"PINNED_SERVICE runtime={Path(sys.argv[1]).parent.name} "
            "service={sys.argv[3]}\")\n")
        (r / MARKER).write_text(json.dumps({"digest": "0" * 64}) + "\n")
        return r
    v1 = launch_root("root-v1",
                     "import sys\nfrom pathlib import Path\n"
                     "ok = len(sys.argv) > 1 and Path(sys.argv[1], 'runtime.txt')"
                     ".read_text().strip() == 'v1'\n"
                     "print('smoke-ok' if ok else 'bad')\n"
                     "raise SystemExit(0 if ok else 1)\n")
    v2 = launch_root("root-v2", "print('bad')\nraise SystemExit(1)\n")
    lstate = ltmp / "state.json"
    save_state(lstate, {"base": str(ltmp), "version": 2,
                        "current_root": str(v2), "previous_root": str(v1),
                        "retained_roots": [str(v1)],
                        "root_digests": {str(v1): tree_digest(v1),
                                         str(v2): tree_digest(v2)}})
    def run_launch(service="serve"):
        return subprocess.run([sys.executable, "-B", Path(__file__).resolve(),
                               "launch", lstate, service, tenant_dir],
                              capture_output=True, text=True)
    # Derived bytecode appearing inside the retained root (written by a
    # platform subprocess launched without -B) must not invalidate it.
    cache = v1 / "tenant" / "__pycache__"
    cache.mkdir()
    (cache / "smoke.cpython-312.pyc").write_bytes(b"derived bytecode")
    got = run_launch()
    check("launch falls back to retained root verifying the pins",
          got.returncode == 0 and "PINNED_SERVICE runtime=root-v1" in got.stdout
          and "with verified runtime" in got.stdout,
          (got.stdout + got.stderr).strip()[:200])
    got = run_launch("activate")
    check("activation selects the retained runtime",
          got.returncode == 0 and "PINNED_SERVICE runtime=root-v1 service=activate" in got.stdout)
    current_service = v2 / "tenant" / "pinned_service.py"
    original = current_service.read_bytes()
    current_service.write_bytes(original + b"# changed\n")
    got = run_launch("activate")
    check("activation refuses a changed current service even with a valid fallback",
          got.returncode != 0 and "current platform" in got.stderr and "PINNED_SERVICE" not in got.stdout)
    current_service.write_bytes(original)
    # A genuinely tampered retained root is still refused, never probed.
    (v1 / "tenant" / "smoke.py").write_text(
        (v1 / "tenant" / "smoke.py").read_text() + "# tampered\n")
    got = run_launch()
    check("launch refuses a tampered retained root",
          got.returncode != 0
          and "no retained platform verifies" in (got.stdout + got.stderr),
          (got.stdout + got.stderr).strip()[:200])
    got = run_launch("activate")
    check("activation refuses a changed retained runtime",
          got.returncode != 0 and "no retained platform verifies" in got.stderr)

    print(f"UPGRADE_CHANNEL_RESULT: {'FAIL ' + str(FAILURES) if FAILURES else 'all checks passed'}")
    return 1 if FAILURES else 0


def cli(argv):
    if len(argv) == 5 and argv[1] == "init":
        path, root, version = Path(argv[2]), Path(argv[3]).resolve(), int(argv[4])
        if version < 1 or not (root / MARKER).is_file():
            raise ValueError("expected a digest-verified installation and positive version")
        base = path.resolve().parent / "releases"
        state = dict(base=str(base), version=version, current_root=str(root), previous_root=None,
                     root_digests={str(root): tree_digest(root)})
        if path.exists():
            if state != load_state(path):
                raise ValueError("refusing to overwrite existing release state")
        else:
            base.mkdir(exist_ok=True)
            with path.open("x") as handle:
                json.dump(state, handle)
        return 0
    if len(argv) == 4 and argv[1] == "advisory":
        advisory, trust = (load_state(path) for path in argv[2:])
        if not isinstance(trust.get("trusted"), dict) \
                or not isinstance(trust.get("revoked"), list):
            print("trust document must carry a 'trusted' object and an explicit 'revoked' list",
                  file=sys.stderr)
            return 1
        ok, reason = rel.verify_advisory(advisory, trust["trusted"], set(trust["revoked"]))
        print(f"Signed security release {advisory['security_release']}" if ok else reason)
        return 0 if ok else 1
    if len(argv) >= 5 and argv[1] == "launch" and argv[3] in {"serve", "watchdog", "activate"}:
        launch(argv[2], argv[3], argv[4], argv[5:])
    if len(argv) == 6 and argv[1] == "upgrade":
        state_path, manifest_path, bundle, trust_path = argv[2:6]
        manifest = json.loads(Path(manifest_path).read_text())
        trust = json.loads(Path(trust_path).read_text())
        if not isinstance(trust.get("trusted"), dict) \
                or not isinstance(trust.get("revoked"), list):
            print("trust document must carry a 'trusted' object and an explicit 'revoked' list",
                  file=sys.stderr)
            return 1
        ok, reason = apply_upgrade(
            state_path, manifest, bundle,
            trust["trusted"], set(trust["revoked"]))
        print(reason)
        return 0 if ok else 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    if len(sys.argv) > 1:
        raise SystemExit(cli(sys.argv))
    raise SystemExit(main())
