"""The authority directory is shared by original and recovery processes, outside snapshots."""
import fcntl
import json
import os
from pathlib import Path
import sqlite3
from database import connection
import subprocess
import sys
import time
import uuid

import broker
from engine import Engine, migrate

# pinned_service can pair today's UI and supervisor with a pre-#54 broker.
EFFECT_UNKNOWN = broker.Failure.UNKNOWN if hasattr(broker, "Failure") else "effect unknown"
HEARTBEAT_TIMEOUT = 30


def lock(authority):
    fd = (authority / "dispatch.lock").open("a")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fd.close()
        raise ValueError("Original dispatcher still holds the fence")
    return fd


def binding(root, epoch):
    # A restored VM can have exactly the same absolute paths and disk contents.
    # The boot nonce comes from the running kernel, outside the restored volume.
    return [str(root.resolve()), Path("/proc/sys/kernel/random/boot_id").read_text().strip(), epoch]


def activate(root, authority):
    if root.resolve() == authority.resolve() or root.resolve() in authority.resolve().parents:
        raise ValueError("Keep fencing authority outside recovered state")
    authority.mkdir(parents=True, exist_ok=True)
    with lock(authority):
        engine = Engine(root)
        migrate(root)
        engine.validate()
        journal_path = authority / "effect-heads.db"
        if (root / "epoch").exists() and not journal_path.exists():
            raise ValueError("External effect journal unavailable; recovery inhibited")
        with connection(journal_path) as journal, engine.tx() as db:
            tenant, = db.execute("SELECT id FROM tenant").fetchone()
            journal.execute("CREATE TABLE IF NOT EXISTS identity(tenant PRIMARY KEY)")
            prior = journal.execute("SELECT tenant FROM identity").fetchone()
            if prior and prior[0] != tenant:
                raise ValueError("Fencing authority belongs to another tenant")
            journal.execute("INSERT OR IGNORE INTO identity VALUES (?)",(tenant,))
            journal.execute("CREATE TABLE IF NOT EXISTS heads(job PRIMARY KEY, nonce)")
            for job, nonce in journal.execute("SELECT job,nonce FROM heads"):
                if not db.execute("SELECT 1 FROM effect_heads WHERE job=? AND nonce=?", (job,nonce)).fetchone():
                    if not db.execute("UPDATE jobs SET state='paused',incident=? WHERE id=?",
                                      (EFFECT_UNKNOWN,job)).rowcount:
                        raise ValueError("Effect journal newer than recovered job registry; reconcile before activation")
        (root / "authority-path").write_text(str(authority.resolve()))
        epoch = uuid.uuid4().hex
        (root / "epoch").write_text(epoch)
        new = authority / "next"
        new.write_text(json.dumps(binding(root, epoch)))
        os.replace(new, authority / "active")


def eligible(root, authority):
    return json.loads((authority / "active").read_text()) == binding(root, (root / "epoch").read_text())


def worker(root, last_heartbeat):
    engine = Engine(root)
    engine.validate()
    with engine.tx() as db:
        db.execute("""UPDATE jobs SET state='paused',incident=? WHERE id IN
                      (SELECT job FROM runs WHERE status='claimed')""", (EFFECT_UNKNOWN,))
        db.execute("UPDATE runs SET status=? WHERE status='claimed'", (EFFECT_UNKNOWN,))
    engine.services()

    def heartbeat():
        engine.broker.worker_deadline = time.monotonic() + HEARTBEAT_TIMEOUT
        (root / "worker-alive").touch()
        return HEARTBEAT_TIMEOUT / 3

    # Keep the original deadline until dispatch finishes or a connector
    # explicitly reports progress from inside a bounded wait.
    engine.broker.worker_deadline = last_heartbeat + HEARTBEAT_TIMEOUT
    engine.broker.wait_heartbeat = heartbeat
    while True:
        engine.dispatch()
        heartbeat()
        time.sleep(.15)


def supervise(root, authority):
    while True:
        try:
            with lock(authority) as fence:
                if not eligible(root, authority):
                    raise ValueError("Recovered copy inhibited")
                Engine(root).validate()
                # Child inherits the fence so supervisor loss cannot overlap dispatch.
                runtime = Path(sys.modules[Engine.__module__].__file__).resolve().parent
                here = Path(__file__).resolve().parent
                entry = [__file__] if runtime == here else [here / "pinned_service.py", runtime, "watchdog.py"]
                child = subprocess.Popen([sys.executable, "-B", *entry, str(root), str(fence.fileno()),
                                          str(time.monotonic())],
                                         pass_fds=(fence.fileno(),))
                try:
                    started = time.time()
                    while child.poll() is None:
                        alive = root / "worker-alive"
                        last = alive.stat().st_mtime if alive.exists() else 0
                        if time.time() - max(started,last) > HEARTBEAT_TIMEOUT:
                            break
                        if last >= started:
                            (root / "heartbeat").touch()
                        time.sleep(1)
                finally:
                    if child.poll() is None:
                        child.terminate()
                    child.wait()
        except (OSError, ValueError, RuntimeError, sqlite3.DatabaseError, IndexError) as error:
            print(f"Dispatch inhibited: {error}", file=sys.stderr, flush=True)
        time.sleep(1)


if __name__ == "__main__":
    os.fstat(int(sys.argv[2]))
    worker(Path(sys.argv[1]), float(sys.argv[3]))
