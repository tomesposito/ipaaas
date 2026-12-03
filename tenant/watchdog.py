"""The authority directory is shared by original and recovery processes, outside snapshots."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

from engine import Engine


def lock(authority):
    fd = (authority / "dispatch.lock").open("a")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fd.close()
        raise ValueError("Original dispatcher still holds the fence")
    return fd


def activate(root, authority):
    if root.resolve() == authority.resolve() or root.resolve() in authority.resolve().parents:
        raise ValueError("Keep fencing authority outside recovered state")
    authority.mkdir(parents=True, exist_ok=True)
    with lock(authority):
        engine = Engine(root)
        engine.validate()
        epoch = uuid.uuid4().hex
        (root / "epoch").write_text(epoch)
        new = authority / "next"
        new.write_text(json.dumps([str(root.resolve()), epoch]))
        os.replace(new, authority / "active")


def eligible(root, authority):
    return json.loads((authority / "active").read_text()) == [str(root.resolve()), (root / "epoch").read_text()]


def worker(root):
    engine = Engine(root)
    engine.validate()
    with engine.tx() as db:
        db.execute("""UPDATE jobs SET state='paused',incident='effect unknown' WHERE id IN
                      (SELECT job FROM runs WHERE status='claimed')""")
        db.execute("UPDATE runs SET status='effect unknown' WHERE status='claimed'")
    while True:
        engine.dispatch()
        time.sleep(.15)


def supervise(root, authority):
    while True:
        try:
            with lock(authority) as fence:
                if not eligible(root, authority):
                    raise ValueError("Recovered copy inhibited")
                Engine(root).validate()
                # Child inherits the fence so supervisor loss cannot overlap dispatch.
                child = subprocess.Popen([sys.executable, __file__, str(root), str(fence.fileno())],
                                         pass_fds=(fence.fileno(),))
                try:
                    while child.poll() is None:
                        (root / "heartbeat").write_text(str(time.time()))
                        time.sleep(1)
                finally:
                    if child.poll() is None:
                        child.terminate()
                    child.wait()
        except (OSError, ValueError, RuntimeError) as error:
            print(f"Dispatch inhibited: {error}", file=sys.stderr, flush=True)
        time.sleep(1)


if __name__ == "__main__":
    os.fstat(int(sys.argv[2]))
    worker(Path(sys.argv[1]))
