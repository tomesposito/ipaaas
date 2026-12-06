#!/usr/bin/env python3
"""Assemble committed release inputs, or install an offline ZIP by SHA-256."""
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile

MARKER = ".errand-install.json"


def sha256_of(path):
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def assemble(repo_root, out_path):
    # HEAD fixes both the file list and its contents across clean checkouts.
    archive = subprocess.check_output(["git", "archive", "--format=tar", "HEAD"], cwd=repo_root)
    with tarfile.open(fileobj=io.BytesIO(archive)) as source, zipfile.ZipFile(out_path, "w") as bundle:
        for entry in sorted(source, key=lambda item: item.name):
            if entry.isdir():
                continue
            if not entry.isfile():
                raise ValueError(f"unsupported release input: {entry.name}")
            info = zipfile.ZipInfo(entry.name)
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | (0o755 if entry.mode & 0o111 else 0o644)) << 16
            bundle.writestr(info, source.extractfile(entry).read(), zipfile.ZIP_DEFLATED)
    print(sha256_of(out_path))
    return 0


def install(bundle, expected, root):
    root = Path(root).absolute()
    if root.is_symlink():
        raise ValueError("install root is a symlink")
    with open(bundle, "rb") as handle:
        actual = hashlib.file_digest(handle, "sha256").hexdigest()
        if actual != expected.lower():
            raise ValueError(f"digest mismatch: expected {expected}, got {actual}")
        marker = root / MARKER
        if marker.is_file() and not marker.is_symlink():
            if json.loads(marker.read_text())["digest"] == actual:
                return root
            raise ValueError("install root already holds a different bundle digest")
        root.mkdir(parents=True, exist_ok=True)
        if any(root.iterdir()):
            raise ValueError("install root must be empty")
        with zipfile.ZipFile(handle) as archive:
            for info in archive.infolist():
                path = PurePosixPath(info.filename)
                if (path.is_absolute() or not path.parts or ".." in path.parts
                        or path.parts[0] == MARKER or "\\" in info.filename
                        or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFDIR, stat.S_IFREG)):
                    raise ValueError(f"unsafe path in bundle: {info.filename}")
            # An interrupted extraction cannot be mistaken for a completed install.
            with tempfile.TemporaryDirectory(dir=root) as scratch:
                staged = Path(scratch)
                archive.extractall(staged)
                for child in staged.iterdir():
                    child.rename(root / child.name)
        marker.write_text(json.dumps({"digest": actual}) + "\n")
    return root


def main(argv):
    if len(argv) >= 2 and argv[1] == "assemble":
        repo = argv[2] if len(argv) > 2 else Path(__file__).resolve().parent.parent
        return assemble(repo, argv[3] if len(argv) > 3 else "platform.zip")
    args = argv[2:] if argv[1:2] == ["install"] else argv[1:]
    if len(args) != 3:
        print("usage: install.py [install] platform.zip SHA256 ROOT | assemble [REPO [ZIP]]", file=sys.stderr)
        return 2
    try:
        print(install(*args))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
