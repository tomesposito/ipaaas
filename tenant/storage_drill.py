"""Probe the guest filesystem with disposable owner and operator credentials."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import shutil
from database import connection
import subprocess
import sys
import tarfile
import tempfile
import time

from broker import Broker, HOSTS
from engine import Engine, init
from identity import enroll, fingerprint, redeem
from volume import authorize, create, unlocked
from watchdog import activate, eligible


def query(root, statement, database="registry.db"):
    with connection(root / database) as db:
        return db.execute(statement).fetchall()


def operator_access(path, mode):
    # The fixture controller has a disk copy and its own unprivileged Unix UID.
    def operator():
        os.setgroups([])
        os.setgid(65534)
        os.setuid(65534)
    result = subprocess.run(["/bin/sh","-c",'exec 3<"$1"' if mode=="read" else 'exec 3>>"$1"',
                             "operator",str(path)],preexec_fn=operator,stderr=subprocess.DEVNULL)
    return result.returncode == 0


def provision(base):
    base.chmod(0o755)
    custody = base/"owner"
    custody.mkdir(mode=0o700)
    key = custody/"key"
    key.write_text(secrets.token_hex(32))
    key.chmod(0o600)
    disk = base/"disk"
    mount = base/"guest"
    authority = custody/"fence"
    assert not operator_access(key,"read")
    # The secret receiver is installed by a trusted image maintainer. Check the
    # operator cannot modify that receiver, or release a key to a changed copy.
    receiver = Path(__file__).with_name("broker.py")
    assert not operator_access(receiver,"write")
    create(disk,key)
    replacement = base/"substituted"
    shutil.copytree(receiver.parent,replacement,ignore=shutil.ignore_patterns("__pycache__"))
    (replacement/"broker.py").write_text("print('synthetic substituted receiver')")
    try:
        authorize(key,replacement)
    except PermissionError:
        pass
    else:
        raise AssertionError("Owner released key to substituted receiver")
    owner = secrets.token_urlsafe()
    with unlocked(disk,key,mount):
        root = mount/"tenant"
        init(root,3600)
        activate(root,authority)
        vm, = query(root,"SELECT id FROM tenant")[0]
        assert redeem(root,vm,enroll(root,fingerprint(owner)),owner)
        broker = Broker(root)
        try:
            broker.connect("crm",HOSTS["crm"])
        finally:
            broker.server.shutdown()
            broker.server.server_close()
        token, = query(root,"SELECT token FROM keys", "vault.db")[0]
        canary = secrets.token_hex(24)
        (root/"objects"/"source").write_text(canary)
        with Engine(root).tx() as db:
            db.execute("INSERT INTO jobs(state) VALUES ('draft')")
        assert not operator_access(root/"vault.db","read")
    backup = base/"controller-copy"
    shutil.copytree(disk,backup)
    boundary = time.monotonic()
    for file in backup.rglob("*"):
        if file.is_file():
            raw = file.read_bytes()
            assert all(value.encode() not in raw for value in (token,canary,owner,key.read_text()))
    # A snapshot holder can actually read every copied block under its own UID.
    backup.chmod(0o755)
    for path in backup.iterdir():
        path.chmod(0o755 if path.is_dir() else 0o644)
    assert operator_access(backup/"gocryptfs.conf","read")
    with unlocked(disk,key,mount):
        with Engine(root).tx() as db:
            db.execute("INSERT INTO jobs(state) VALUES ('draft')")
        before = query(root,"SELECT count(*) FROM jobs")[0][0]
    lost_at = time.monotonic()
    return dict(before=before,window=lost_at-boundary,token=hashlib.sha256(token.encode()).hexdigest(),
                source=hashlib.sha256(canary.encode()).hexdigest())


GUIDE = Path(__file__).with_name("OPERATOR-GUIDE.md")
if not GUIDE.is_file():
    GUIDE = Path(__file__).resolve().parent.parent/"docs"/"OPERATOR-GUIDE.md"


def restore_commands():
    """The operator guide's restore commands, extracted verbatim from
    the 'Back up and restore' section so the drill executes the
    documented commands themselves, never paraphrased equivalents."""
    section = GUIDE.read_text().split("## Back up and restore",1)[1]
    return [line.strip() for line in section.splitlines()
            if line.startswith("    ") and line.strip()]


def recover(base,state):
    custody = base/"owner"
    authority = custody/"fence"
    key = custody/"key"
    backup = base/"controller-copy"
    fresh = base/"fresh-disk"
    start = time.monotonic()
    wrong = custody/"other-key"
    wrong.write_text(secrets.token_hex(32))
    wrong.chmod(0o600)
    shutil.copy2(custody/"key.image",custody/"other-key.image")
    # A directory on a fresh VM needs its own mount and a new fence binding.
    restored = base/"recovered"
    measured = base/"measured-platform"
    (measured/"tenant").mkdir(parents=True)
    (measured/"tenant").rmdir()
    (measured/"tenant").symlink_to(Path(__file__).resolve().parent,target_is_directory=True)
    commands = restore_commands()
    assert len(commands) == 4 and commands[0].startswith('cp -a -- "$VOLUME"') \
        and commands[2].startswith('python3 -B "$MEASURED_PLATFORM/tenant/volume.py" unlock') \
        and commands[3].startswith('python3 -B "$MEASURED_PLATFORM/tenant/app.py" activate'), \
        f"operator guide restore commands not found verbatim: {commands}"
    # The guide's prerequisites put python3 on the operator's PATH; in
    # the guest the interpreter may only exist under its versioned
    # name, so give the command shell a python3 alias for it.
    shim = base/"guide-bin"
    shim.mkdir()
    (shim/"python3").symlink_to(sys.executable)
    env = dict(os.environ, PATH=f"{shim}:{os.environ.get('PATH','/usr/bin:/bin')}",
               VOLUME=str(backup), BACKUP=str(base/"backup-copy"),
               RESTORED=str(fresh), KEY=str(key), MOUNT=str(restored),
               FENCE=str(authority), MEASURED_PLATFORM=str(measured))
    def run_guide_command(index):
        subprocess.run(["/bin/sh","-eu","-c",commands[index]],env=env,check=True)
    run_guide_command(0)
    run_guide_command(1)
    try:
        with unlocked(fresh,wrong,restored):
            raise AssertionError("Unrelated tenant key unlocked the controller copy")
    except subprocess.CalledProcessError:
        pass
    run_guide_command(2)
    copy = restored/"tenant"
    assert not eligible(copy,authority)
    run_guide_command(3)
    assert eligible(copy,authority)
    after = query(copy,"SELECT count(*) FROM jobs")[0][0]
    assert state["before"]-after == 1
    assert hashlib.sha256((copy/"objects"/"source").read_bytes()).hexdigest()==state["source"]
    token, = query(copy,"SELECT token FROM keys","vault.db")[0]
    assert hashlib.sha256(token.encode()).hexdigest()==state["token"]
    elapsed = time.monotonic()-start
    subprocess.run(["umount",restored],check=True)
    # Rekey onto a new encrypted generation so the old tenant key cannot open it.
    rotated = base/"rotated"
    create(rotated,wrong)
    with unlocked(fresh,key,restored), unlocked(rotated,wrong,base/"rotation") as dest:
        shutil.copytree(restored/"tenant",dest/"tenant")
    try:
        with unlocked(rotated,key,base/"rotation"):
            raise AssertionError("Old key opened rotated volume")
    except subprocess.CalledProcessError:
        pass
    with unlocked(rotated,wrong,base/"rotation") as dest:
        assert query(dest/"tenant","SELECT token FROM keys","vault.db")==[(token,)]
    return dict(loss=state["before"]-after,window=state["window"],restore=elapsed)


def exercise(base):
    return recover(base,provision(base))


if __name__ == "__main__":
    os.umask(0o077)
    incoming = Path("/handoff.tgz")
    owner_incoming = Path("/owner.tgz")
    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder)
        if incoming.exists():
            # The two custodians' material arrives on separate channels:
            # the controller handoff carries ciphertext and state only;
            # the owner channel carries the key custody directory. The
            # recovery refuses to proceed if either is missing.
            if not owner_incoming.exists():
                raise RuntimeError("owner channel material missing; refusing recovery")
            with tarfile.open(incoming) as archive:
                archive.extractall(base,filter="data")
            with tarfile.open(owner_incoming) as archive:
                archive.extractall(base,filter="data")
            state = json.loads((base/"state.json").read_text())
            print("STORAGE_RESULT "+json.dumps(recover(base,state)),flush=True)
        else:
            state = provision(base)
            (base/"state.json").write_text(json.dumps(state))
            data = io.BytesIO()
            # Controller channel: ciphertext and state only. The owner
            # key never travels with the ciphertext it protects.
            with tarfile.open(fileobj=data,mode="w:gz") as archive:
                for name in ("controller-copy","state.json"):
                    archive.add(base/name,arcname=name)
            raw = data.getvalue()
            key_text = (base/"owner"/"key").read_text()
            with tarfile.open(fileobj=io.BytesIO(raw)) as check_archive:
                assert not any(name.startswith("owner") for name in check_archive.getnames()), \
                    "owner custody leaked into the controller handoff"
                for member in check_archive.getmembers():
                    if member.isfile():
                        assert key_text.encode() not in check_archive.extractfile(member).read(), \
                            "owner key leaked into the controller handoff"
            print("STORAGE_HANDOFF "+base64.b64encode(raw).decode(),flush=True)
            # Owner channel: a physically separate serial port carries
            # the custody directory to the host, which hands it to the
            # recovery guest as its own input, never bundled with the
            # controller handoff.
            owner_data = io.BytesIO()
            with tarfile.open(fileobj=owner_data,mode="w:gz") as archive:
                archive.add(base/"owner",arcname="owner")
            channel = Path("/dev/ttyS1")
            if not channel.exists():
                raise RuntimeError("owner channel (second serial port) unavailable; "
                                   "refusing to send the owner key with the ciphertext")
            with channel.open("wb") as out:
                out.write(b"OWNER_HANDOFF "+base64.b64encode(owner_data.getvalue())+b"\n")
