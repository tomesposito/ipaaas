"""Guest volume lifecycle. The owner supplies a key file from outside the snapshot."""
import argparse
import hashlib
import secrets
from contextlib import contextmanager
from pathlib import Path
import os
import subprocess


def software_digest(image):
    digest = hashlib.sha256()
    for name in ("app.py","broker.py","reference_connectors.py","sandbox_connectors.py","recording_doubles.py",
                 "build_sandbox.py","engine.py","host.mjs",
                 "database.py","identity.py","runtime.py","watchdog.py","volume.py"):
        digest.update(name.encode()+b"\0"+hashlib.sha256((image/name).read_bytes()).digest())
    return digest.hexdigest()


def authorize(key, image):
    # This record and the wrapping key belong to the owner, outside the disk.
    expected = key.with_name(key.name+".image").read_text()
    if not secrets.compare_digest(expected,software_digest(image)):
        raise PermissionError("Guest software differs from the owner-approved installation")


def crypt(action, disk, key, *extra):
    disk, key = disk.resolve(), key.resolve(strict=True)
    if key.is_relative_to(disk) or key.stat().st_mode & 0o077:
        raise PermissionError("Tenant key must be private and external to the volume")
    # gocryptfs creates a random master key and wraps it with the tenant key.
    # Suppress its interactive recovery output, including the printed master key.
    subprocess.run(["gocryptfs", *action, "-q", "-passfile", key, disk, *extra],
                   check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=60)


def create(disk, key, image=None):
    image = image or Path(__file__).resolve().parent
    record = key.with_name(key.name+".image")
    if record.exists():
        authorize(key,image)
    else:
        with record.open("x") as handle:
            handle.write(software_digest(image))
    disk.mkdir(mode=0o700)
    crypt(["-init"],disk,key)


@contextmanager
def unlocked(disk, key, mount):
    authorize(key,Path(__file__).resolve().parent)
    mount.mkdir(mode=0o700, exist_ok=True)
    crypt([],disk,key,mount)
    try:
        yield mount
    finally:
        subprocess.run(["umount",mount],check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["create","unlock","lock"])
    parser.add_argument("path",type=Path)
    parser.add_argument("--key",type=Path)
    parser.add_argument("--mount",type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "lock":
        subprocess.run(["umount",args.path],check=True)
    elif not args.key:
        parser.error("--key is required")
    elif args.action == "create":
        create(args.path,args.key)
    elif args.mount:
        args.mount.mkdir(mode=0o700,exist_ok=True)
        authorize(args.key,Path(__file__).resolve().parent)
        crypt([],args.path,args.key,args.mount)
    else:
        parser.error("--mount is required")
