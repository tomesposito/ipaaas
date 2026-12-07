"""Local fleet management. The adapter owns machine handles and fixed synthetic delivery routes."""
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import time
import uuid

from volume import create

IMAGE = Path(__file__).resolve().parent
VERSION = "B-05"
SIZE = "Standard 2 vCPU / 2 GB / 40 GB"
STEPS = ("VM created", "Image applied", "Encrypted volume initialized", "Agent bootstrapped",
         "Loopback-only scan passed", "Invitation issued")


def write(path, value):
    temp = path.with_suffix(".new")
    temp.write_text(json.dumps(value))
    os.replace(temp, path)


def measurement(image):
    digest = hashlib.sha256()
    for path in sorted(image.iterdir()):
        if path.suffix in {".py", ".mjs"}:
            digest.update(path.name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return digest.digest()


class Machines:
    """Trusted local host adapter. Paths, PIDs and mail routing stay outside fleet storage."""
    def __init__(self, host, external, mail, scan_address):
        self.host, self.external, self.mail = host, external, mail
        for folder in (host, external, mail):
            folder.mkdir(exist_ok=True, mode=0o700)
        self.scan_address = scan_address
        self.processes = {}
        self.approved = measurement(IMAGE)

    def vm(self, run):
        return self.host / str(uuid.UUID(run))

    def step(self, index, run, email):
        vm = self.vm(run)
        custody = self.external/run
        if index < 3 and (custody/"owner-key").exists():
            raise PermissionError("Bootstrap has ended")
        if index == 0:
            # Mailboxes are supplied by the synthetic identity provider.
            if email not in {p.name for p in self.mail.iterdir() if p.is_dir()}:
                raise ValueError("Unknown recipient")
            vm.mkdir(mode=0o700, exist_ok=True)
            custody.mkdir(mode=0o700, exist_ok=True)
            if not (vm/"identity").exists():
                (vm/"identity").write_bytes(secrets.token_bytes(32))
            if (custody/"recipient").exists():
                if self.recipient(run) != email:
                    raise PermissionError("Run recipient already bound")
            else:
                write(custody/"recipient", email)
        elif index == 1:
            templates = IMAGE.parent/"spike/workload"
            if templates.is_dir():
                shutil.copytree(templates, vm/"spike/workload", dirs_exist_ok=True)
            shutil.copytree(IMAGE, vm/"image", dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__"))
            self.verify(vm)
        elif index == 2:
            key = custody/"bootstrap"
            if not key.exists():
                key.write_text(secrets.token_hex(32))
                key.chmod(0o600)
            if not (vm/"disk").exists():
                pending = vm/"empty-volume"
                if pending.exists():
                    shutil.rmtree(pending)
                create(pending, key, vm/"image")
                pending.rename(vm/"disk")
        elif index == 3:
            self.start(run)
        elif index == 4:
            self.start(run)
            port = int((vm/"port").read_text())
            with socket.create_connection(("127.0.0.1", port), timeout=2):
                pass
            if self.scan_address.startswith("127."):
                raise ValueError("Expected a local non-loopback probe address")
            with socket.socket() as local:
                local.bind((self.scan_address, 0))
            with socket.socket() as scan:
                scan.settimeout(2)
                if scan.connect_ex((self.scan_address, port)) != errno.ECONNREFUSED:
                    raise RuntimeError("External scan inconclusive or exposed")
        elif index == 5:
            self.command(run, "issue", 1)

    def verify(self, vm):
        if not secrets.compare_digest(measurement(vm/"image"), self.approved):
            raise PermissionError("Unapproved image")

    def start(self, run):
        vm = self.vm(run)
        if run in self.processes and self.processes[run].poll() is None:
            return
        self.verify(vm)
        custody = self.external/run
        mailbox = self.mail/json.loads((custody/"recipient").read_text())
        proc = subprocess.Popen([sys.executable, "-B", "-E", "-s", vm/"image/claim_guest.py", vm, custody, mailbox],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        if not proc.stdout.readline().strip().isdigit():
            proc.wait()
            raise RuntimeError("Guest boot failed")
        self.processes[run] = proc

    def command(self, run, op, generation=0):
        self.start(run)
        proc = self.processes[run]
        proc.stdin.write(json.dumps([op, generation])+"\n")
        proc.stdin.flush()
        reply = json.loads(proc.stdout.readline())
        if reply == "denied":
            raise PermissionError("Claim handover completed")
        if reply not in ("claimed", "unclaimed", "expired"):
            raise ValueError("Invalid lifecycle reply")
        return reply

    def resources(self, run):
        pid = self.processes[run].pid
        stat = Path(f"/proc/{pid}/stat").read_text().split()
        blocks = 0
        for path in (self.vm(run)/"disk").rglob("*"):
            try:
                blocks += path.stat().st_blocks
            except FileNotFoundError:
                continue
        return dict(cpu_seconds=int((int(stat[13])+int(stat[14]))/os.sysconf("SC_CLK_TCK")),
                    memory_mib=int(stat[23])*os.sysconf("SC_PAGE_SIZE")//2**20,
                    disk_kib=blocks//2)

    def recipient(self, run):
        return json.loads((self.external/run/"recipient").read_text())

    def stop(self, run):
        proc = self.processes.pop(run, None)
        if proc and proc.poll() is None:
            proc.stdin.close()
            if proc.wait(timeout=60):
                raise RuntimeError("Guest shutdown failed")

    def destroy(self, run):
        self.stop(run)
        for path in (self.vm(run), self.external/run):
            if path.exists():
                shutil.rmtree(path)


class Fleet:
    def __init__(self, store, machines):
        self.store, self.machines = store, machines
        store.mkdir(exist_ok=True, mode=0o700)

    def runs(self):
        return sorted(path.stem for path in self.store.glob("*.json"))

    def record(self, run):
        return self.store/(str(uuid.UUID(run))+".json")

    def apply(self, run, action, name=None, email=None, version=VERSION, size=SIZE, *, on_step=None):
        path = self.record(run)
        with (self.store/".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if path.exists():
                row = json.loads(path.read_text())
            elif action == "create" and size == SIZE and version == VERSION and name and len(name)<=80:
                row = dict(name=name, status="Provisioning", version=version, heartbeat=None,
                           resources={}, events=[])
                self.machines.step(0, run, email)
                row["events"].append(STEPS[0])
                write(path, row)
            else:
                raise ValueError("Unknown run or configuration")
            events = row["events"]
            if action in ("retry", "create") and row["status"] in ("Provisioning", "Failed"):
                if on_step:
                    on_step(row)
                for index, step in enumerate(STEPS):
                    if step in events:
                        continue
                    try:
                        self.machines.step(index, run, email)
                    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                        row["status"] = "Failed"
                        events.append(f"Failed at {step} ({type(error).__name__})")
                        break
                    events.append(step)
                    row["status"] = "Ready for claim" if index == 5 else "Provisioning"
                    write(path, row)
                    if on_step:
                        on_step(row)
            elif action == "destroy" and row["status"] != "Destroyed":
                self.machines.destroy(run)
                row["status"] = "Destroyed"
                events.append("Destroyed")
            elif action == "stop" and row["status"] in ("Ready for claim", "Running"):
                self.machines.stop(run)
                row["status"] = "Stopped"
                events.append("Stopped")
            elif action == "start" and row["status"] == "Stopped":
                self.machines.start(run)
                row["status"] = "Running" if "Claimed" in events else "Ready for claim"
                events.append("Started")
            if row["status"] in ("Ready for claim", "Running"):
                state = self.machines.command(run, "status")
                if state == "claimed" and "Claimed" not in events:
                    row["status"] = "Running"
                    events.append("Claimed")
                if state == "expired" and events[-1] != "Invitation expired":
                    events.append("Invitation expired")
                if action in ("resend", "revoke"):
                    if state == "claimed":
                        raise PermissionError("Already claimed")
                    generation = 2 + events.count("Invitation resent")
                    self.machines.command(run, "issue" if action=="resend" else "revoke", generation)
                    events.append("Invitation resent" if action=="resend" else "Invitation revoked")
                row["resources"] = self.machines.resources(run)
                row["heartbeat"] = int(time.time())
            write(path, row)
            return row
