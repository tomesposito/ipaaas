#!/usr/bin/env python3
"""Errand install bundle: assemble and install by verified digest.

Two modes, standard library only:

  assemble [repo_root] [out.zip]
      Build platform.zip from the repo's tracked files (git ls-files —
      the locked input set) and print its SHA-256 digest.

  install <bundle.zip> <expected_sha256> <install_root>
      Verify the bundle digest (fail closed on mismatch), extract into
      install_root rejecting any path that escapes the root, and print
      the installed platform path. Re-running with the same digest is
      a no-op; a different digest in a non-empty root is refused.

No downloads, no writes outside the install root.
"""
import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

MARKER = ".errand-install.json"
SKIP_PREFIXES = (".git/",)


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def assemble(repo_root, out_path):
    repo_root = Path(repo_root).resolve()
    names = subprocess.check_output(
        ["git", "ls-files"], cwd=repo_root, text=True).splitlines()
    names = sorted(n for n in names if not n.startswith(SKIP_PREFIXES))
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        for name in names:
            z.write(repo_root / name, name)
    print(sha256_of(out_path))
    return 0


def install(bundle, expected, root):
    root = Path(root).resolve()
    actual = sha256_of(bundle)
    if actual.lower() != expected.lower():
        print(f"digest mismatch: expected {expected}, got {actual}",
              file=sys.stderr)
        return 1
    marker = root / MARKER
    if marker.exists():
        recorded = json.loads(marker.read_text()).get("digest")
        if recorded == actual:
            print(root)
            return 0
        print("install root already holds a different bundle digest; "
              "refusing to overwrite", file=sys.stderr)
        return 1
    root.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(bundle) as z:
        for info in z.infolist():
            target = (root / info.filename).resolve()
            if not str(target).startswith(str(root)):
                print(f"unsafe path in bundle: {info.filename}",
                      file=sys.stderr)
                return 1
        z.extractall(root)
    marker.write_text(json.dumps({"digest": actual}, indent=2) + "\n")
    print(root)
    return 0


def main(argv):
    if len(argv) >= 2 and argv[1] == "assemble":
        repo = argv[2] if len(argv) > 2 else Path(__file__).resolve().parent.parent
        out = argv[3] if len(argv) > 3 else "platform.zip"
        return assemble(repo, out)
    if len(argv) == 5 and argv[1] == "install":
        return install(argv[2], argv[3], argv[4])
    # Positional form used by the operator guide:
    #   install.py platform.zip <digest> <root>
    if len(argv) == 4:
        return install(argv[1], argv[2], argv[3])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
