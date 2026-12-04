"""Closed synthetic connector network. The broker alone opens the vault."""
from contextlib import contextmanager
import time
import hashlib
import hmac
import http.client
import json
import secrets
import socket
from database import connection
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOSTS = {"crm": "crm.test", "warehouse": "warehouse.test"}
ROWS = [
    {"id": "1", "email": "a@example.test", "updated_at": "2026-01-01"},
    {"id": "2", "email": "a@example.test", "updated_at": "2026-01-02"},
    {"id": "3", "email": "b@example.test", "updated_at": "2026-01-03"},
    {"id": "4", "email": "", "updated_at": "2026-01-04"},
]


class Broker:
    def __init__(self, root):
        self.root = root
        self.sessions = {}
        self.vault = root / "vault.db"
        self.fixture = root / "fixtures.db"
        with connection(self.vault) as db:
            db.execute("CREATE TABLE IF NOT EXISTS keys(name PRIMARY KEY,token, address)")
        with connection(self.fixture) as db:
            db.execute("CREATE TABLE IF NOT EXISTS verifiers(name PRIMARY KEY, verifier)")
            db.execute("CREATE TABLE IF NOT EXISTS leads(email PRIMARY KEY, row)")
            db.execute("CREATE TABLE IF NOT EXISTS scenario(mode)")
            if not db.execute("SELECT 1 FROM scenario").fetchone():
                db.execute("INSERT INTO scenario VALUES ('normal')")
        broker = self

        class Fixture(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, value, code=200):
                raw = json.dumps(value).encode()
                self.send_response(code)
                self.end_headers()
                self.wfile.write(raw)

            def handle_effect(self, name):
                with connection(broker.fixture) as fixture:
                    key = fixture.execute("SELECT verifier FROM verifiers WHERE name=?", (name,)).fetchone()
                token = self.headers.get("Authorization", "")
                if (self.headers.get("Host") != HOSTS[name] or self.path != "/leads"
                        or not key or not hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), key[0])):
                    return self.reply({}, 403)
                with connection(broker.fixture) as db:
                    if name == "crm":
                        mode, = db.execute("SELECT mode FROM scenario").fetchone()
                        rows = [dict(r) for r in ROWS]
                        if mode == "discrepancy":
                            rows[0]["updated_at"] = "2027-01-01"
                        if mode == "drift":
                            for row in rows:
                                row["email_address"] = row.pop("email")
                        return self.reply({"rows": rows, "expected": len(rows) + int(mode == "discrepancy")})
                    rows = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    db.executemany("INSERT OR REPLACE INTO leads VALUES (?,?)",
                                   [(r["email"], json.dumps(r)) for r in rows])
                    if self.headers.get("X-Fixture-Preview") == "1":
                        db.rollback()
                    else:
                        db.commit()
                    self.reply({"committed": len(rows)})

            def do_GET(self):
                self.handle_effect("crm")

            def do_POST(self):
                self.handle_effect("warehouse")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def connect(self, name, confirmed):
        if HOSTS.get(name) != confirmed or name not in HOSTS:
            raise ValueError("Confirm the fixture host")
        # The private .test zone has two CNAMEs to localhost. Resolve the
        # target once at enrollment and connect only to that numeric pin.
        answers = socket.getaddrinfo("localhost", None, socket.AF_INET, socket.SOCK_STREAM)
        addresses = {a[4][0] for a in answers}
        if addresses != {"127.0.0.1"}:
            raise PermissionError("Fixture DNS outside reserved loopback")
        secret = "Fixture " + secrets.token_urlsafe(32)
        with connection(self.vault) as db:
            db.execute("ATTACH DATABASE ? AS fixture", (str(self.fixture),))
            created = db.execute("INSERT OR IGNORE INTO keys VALUES (?,?,?)",
                                 (name, secret, addresses.pop())).rowcount
            if created:
                db.execute("INSERT INTO fixture.verifiers VALUES (?,?)",
                           (name, hashlib.sha256(secret.encode()).hexdigest()))

    def connected(self):
        with connection(self.vault) as db:
            return [r[0] for r in db.execute("SELECT name FROM keys")]

    @contextmanager
    def session(self, lane, job, pin, grants, once=None):
        # Only the trusted host issues sessions; neither WASM nor the browser
        # can invoke this method. References are local to this occurrence.
        if lane not in {"build", "dispatch"}:
            raise PermissionError("Invalid execution identity")
        identity = secrets.token_urlsafe()
        refs = {name: "ref:" + secrets.token_urlsafe() for name in HOSTS}
        self.sessions[identity] = (lane, job, pin, set(grants), refs.copy(), time.monotonic()+60, once)
        try:
            yield identity, refs
        finally:
            self.sessions.pop(identity, None)

    def request(self, identity, ref, host, method, rows=None):
        session = self.sessions.get(identity)
        if not session or session[5] < time.monotonic():
            raise PermissionError("Execution identity expired")
        lane, job, pin, grants, refs, expiry, once = session
        name = next((name for name in refs if refs[name] == ref), None)
        operations = {("crm", "GET"): "read crm.test/leads",
                      ("warehouse", "POST"): "upsert warehouse.test/leads"}
        operation = operations.get((name,method))
        once_allowed = operation and "once "+operation in grants and (lane=="build" or once is not None)
        if name not in HOSTS or host != HOSTS[name] or (operation not in grants and not once_allowed):
            raise PermissionError("Effect denied")
        with connection(self.vault) as db:
            token = db.execute("SELECT token,address FROM keys WHERE name=?", (name,)).fetchone()
        if not token:
            raise PermissionError("Missing fixture connection")
        if token[1] != "127.0.0.1":
            raise PermissionError("Invalid address pin")
        if method == "POST":
            if not isinstance(rows,list) or any(not isinstance(row,dict) or
                    not set(row) <= {"id","email","name","updated_at"} or
                    not isinstance(row.get("email"),str) or
                    any(not isinstance(value,str) for value in row.values()) for row in rows):
                raise PermissionError("Unclassified warehouse fields")
            if once is not None:
                with connection(self.root / "registry.db") as db:
                    db.execute("BEGIN IMMEDIATE")
                    card = db.execute("""SELECT checkpoint,expiry FROM cards WHERE id=? AND job=?
                        AND parent_pin=? AND state='approve' AND step='effect'""",
                        (once,job,pin)).fetchone()
                    if not card or card[1] <= time.time():
                        raise PermissionError("Once grant expired or consumed")
                    checkpoint = json.loads(card[0])
                    if checkpoint["rows"] != rows or checkpoint["operation"] != operations[(name,method)]:
                        raise PermissionError("Once grant parameters differ")
                    db.execute("UPDATE cards SET state='spent' WHERE id=?",(once,))
        conn = http.client.HTTPConnection(token[1], self.server.server_port, timeout=3)
        try:
            conn.request(method, "/leads", json.dumps(rows) if rows is not None else None,
                         {"Host": host, "Authorization": token[0], "X-Fixture-Preview": str(int(lane=="build"))})
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError("Test connector refused effect")
            return json.load(response)
        finally:
            conn.close()
