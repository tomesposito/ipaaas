"""Loopback owner handover service in the locally installed tenant image."""
from contextlib import ExitStack
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import hashlib
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time

from app import tenant_server
from database import connection
from engine import init
from identity import fingerprint
from volume import unlocked
from watchdog import activate

WARNING = "Store the recovery key outside this machine. Losing it makes backups unrecoverable."


def atomic(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(value)
    os.replace(tmp, path)


class Guest:
    def __init__(self, vm, custody, mailbox, stack):
        self.vm, self.custody, self.mailbox = vm, custody, mailbox
        self.bootstrap = custody / "bootstrap"
        self.key = custody / "owner-key"
        self.proof = hashlib.sha256((vm / "identity").read_bytes()).hexdigest()
        self.slot = None
        self.guard = threading.RLock()
        # A claim interrupted after rewrapping can resume with the staged key.
        for key in (self.key, self.bootstrap):
            if key.exists():
                try:
                    mount = stack.enter_context(unlocked(vm/"disk", key, vm/"mount"))
                    break
                except subprocess.CalledProcessError:
                    continue
        else:
            raise PermissionError("Volume locked")
        self.root = mount/"tenant"
        if not self.root.exists():
            init(self.root, 3600)
        with self.db() as db:
            db.executescript("""CREATE TABLE IF NOT EXISTS invite(digest, expires, generation);
                CREATE TABLE IF NOT EXISTS claim_audit(event);
                CREATE TABLE IF NOT EXISTS enrollment(owner_email);""")
        if self.claimed():
            self.finish()
        self.worker = None
        self.workspace = None

    def db(self):
        return connection(self.root/"registry.db")

    def claimed(self):
        with self.db() as db:
            return bool(db.execute("SELECT 1 FROM owner WHERE active=1").fetchone())

    def status(self):
        if self.claimed():
            return "claimed"
        with self.db() as db:
            row = db.execute("SELECT expires FROM invite").fetchone()
        if row and row[0] <= time.time():
            return "expired"
        return "unclaimed"

    def finish(self):
        staged = self.vm/"rewrapped.conf"
        if staged.exists():
            os.replace(staged, self.vm/"disk/gocryptfs.conf")
        for path in [self.bootstrap, self.bootstrap.with_name("bootstrap.image")]:
            path.unlink(missing_ok=True)
        self.slot = None

    def dispatch(self):
        if self.claimed() and self.worker is None:
            authority = self.custody/"fence"
            activate(self.root, authority)
            self.workspace = tenant_server(self.root, authority, 0, vm_identity=self.proof)
            threading.Thread(target=self.workspace.serve_forever, daemon=True).start()
            self.worker = subprocess.Popen([sys.executable, "-B", "-c",
                "from pathlib import Path; from watchdog import supervise; import sys; supervise(*map(Path,sys.argv[1:]))",
                self.root, authority], cwd=Path(__file__).parent, start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)

    def invitation(self, op, generation, port):
        if self.claimed() or not self.bootstrap.exists():
            raise PermissionError()
        delivery = self.mailbox / (self.vm.name + "-" + str(generation))
        with self.db() as db:
            if op == "revoke":
                db.execute("DELETE FROM invite")
                self.slot = None
                return
            if delivery.exists():
                return
            token = secrets.token_urlsafe(32)
            db.execute("DELETE FROM invite")
            expires = time.time() + 48 * 3600
            db.execute("INSERT INTO invite VALUES (?,?,?)", (fingerprint(token), expires, generation))
        self.slot = None
        atomic(delivery, json.dumps(dict(url=f"http://127.0.0.1:{port}/claim?t={token}",
                                         fingerprint=self.proof, expires=expires)))

    def valid(self, token):
        with self.db() as db:
            return bool(db.execute("SELECT 1 FROM invite WHERE digest=? AND expires>?",
                                   (fingerprint(token), time.time())).fetchone())

    def request(self, route, fields, method, auth):
        token = fields.get("t", "")
        heading = f"<p>{self.proof} identifies your machine. Expect this same fingerprint at every login.</p>"
        if self.claimed() and route in ("/claim", "/prepare"):
            with self.db() as db:
                db.execute("INSERT INTO claim_audit VALUES ('repeat claim refused')")
            return 409, "Already claimed"
        if route in ("/claim", "/prepare"):
            if not self.valid(token):
                return 403, "Invitation invalid or expired"
            hidden = f'<input type=hidden name=t value="{escape(token, quote=True)}">'
            if method == "GET" and route == "/claim":
                return 200, heading + f'<form method=post action=/prepare>{hidden}<label>Set owner credential <input type=password name=credential required></label><button>Show backup key</button></form>'
            if method == "POST" and route == "/prepare" and fields.get("credential"):
                if self.slot:
                    return 409, "Recovery key already displayed"
                recovery = secrets.token_hex(32)
                self.slot = (fingerprint(token), fingerprint(fields["credential"]), recovery)
                return 200, heading + f'<p>{WARNING}</p><code>{recovery}</code><form method=post action=/claim>{hidden}<button>Claim</button></form>'
            if method == "POST" and route == "/claim" and self.slot and self.slot[0] == fingerprint(token):
                _, credential, recovery = self.slot
                atomic(self.key, recovery)
                atomic(self.key.with_name("owner-key.image"), self.bootstrap.with_name("bootstrap.image").read_text())
                staged = self.vm/"rewrapped.conf"
                shutil.copyfile(self.vm/"disk/gocryptfs.conf", staged)
                subprocess.run(["gocryptfs", "-q", "-passwd", "-config", staged, self.vm/"disk"],
                               input=(self.bootstrap.read_text()+"\n"+recovery+"\n").encode(),
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
                with self.db() as db:
                    db.execute("INSERT INTO owner SELECT id,?,NULL,0,1 FROM tenant", (credential,))
                    db.execute("INSERT INTO enrollment VALUES (?)", (self.mailbox.name,))
                    db.execute("DELETE FROM invite")
                self.finish()
                self.dispatch()
                return 200, "Claimed "+self.login_link()
            return 409, "Complete the backup key step"
        if method == "GET" and self.workspace:
            return 200, heading + self.login_link()
        return 403, "Owner invitation required"

    def login_link(self):
        return f'<a href="http://127.0.0.1:{self.workspace.server_port}/">Owner sign in</a>'


def main(vm, custody, mailbox):
    # Reserve a private reply channel. Guest/application diagnostics cannot enter it.
    replies = os.fdopen(os.dup(sys.stdout.fileno()), "w", buffering=1)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    os.umask(0o077)
    with ExitStack() as stack:
        guest = Guest(vm, custody, mailbox, stack)
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def handle_request(self):
                if self.headers.get("Origin") not in (None, "http://"+self.headers.get("Host","")):
                    return self.send_error(403)
                url = urlsplit(self.path)
                if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                    return self.send_error(403)
                raw = url.query if self.command == "GET" else self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 8192)).decode()
                fields = {k: v[0] for k, v in parse_qs(raw).items()}
                with guest.guard:
                    status, body = guest.request(url.path, fields, self.command, self.headers.get("Authorization", ""))
                self.send_response(status)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body.encode())

            do_GET = do_POST = handle_request

        port_file = vm/"port"
        server = HTTPServer(("127.0.0.1", int(port_file.read_text()) if port_file.exists() else 0), Handler)
        atomic(port_file, str(server.server_port))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        guest.dispatch()
        print(server.server_port, file=replies)
        for line in sys.stdin:
            op, generation = json.loads(line)
            with guest.guard:
                if op == "stop":
                    break
                if op in ("issue", "revoke"):
                    try:
                        guest.invitation(op, generation, server.server_port)
                    except PermissionError:
                        print(json.dumps("denied"), file=replies)
                        continue
                print(json.dumps(guest.status()), file=replies)
        server.shutdown()
        server.server_close()
        if guest.workspace:
            guest.workspace.shutdown()
            guest.workspace.server_close()
        if guest.worker:
            os.killpg(guest.worker.pid, signal.SIGTERM)
            guest.worker.wait()


if __name__ == "__main__":
    main(*(Path(arg) for arg in sys.argv[1:]))
