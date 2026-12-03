"""Closed synthetic connector network. The broker alone opens the vault."""
import hashlib
import hmac
import http.client
import json
import secrets
import socket
import sqlite3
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
        self.vault = root / "vault.db"
        self.fixture = root / "fixtures.db"
        with sqlite3.connect(self.vault) as db:
            db.execute("CREATE TABLE IF NOT EXISTS keys(name PRIMARY KEY,token, verifier)")
        with sqlite3.connect(self.fixture) as db:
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
                with sqlite3.connect(broker.vault) as vault:
                    key = vault.execute("SELECT verifier FROM keys WHERE name=?", (name,)).fetchone()
                token = self.headers.get("Authorization", "")
                if (self.headers.get("Host") != HOSTS[name] or self.path != "/leads"
                        or not key or not hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), key[0])):
                    return self.reply({}, 403)
                with sqlite3.connect(broker.fixture) as db:
                    if name == "crm":
                        mode, = db.execute("SELECT mode FROM scenario").fetchone()
                        rows = [dict(r) for r in ROWS]
                        if mode == "drift":
                            for row in rows:
                                row["email_address"] = row.pop("email")
                        return self.reply({"rows": rows, "expected": len(rows) + int(mode == "discrepancy")})
                    rows = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    db.executemany("INSERT OR REPLACE INTO leads VALUES (?,?)",
                                   [(r["email"], json.dumps(r)) for r in rows])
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
        secret = "Fixture " + secrets.token_urlsafe(32)
        with sqlite3.connect(self.vault) as db:
            db.execute("INSERT OR IGNORE INTO keys VALUES (?,?,?)",
                       (name, secret, hashlib.sha256(secret.encode()).hexdigest()))

    def connected(self):
        with sqlite3.connect(self.vault) as db:
            return [r[0] for r in db.execute("SELECT name FROM keys")]

    def request(self, identity, ref, host, method, rows=None):
        # Identity and reference are assigned by the trusted caller. No arbitrary URLs.
        name = ref.removeprefix("ref:")
        if (ref != "ref:" + name or host != HOSTS.get(name) or name not in HOSTS
                or (name, method) not in {("crm", "GET"), ("warehouse", "POST")}
                or identity not in {"build", "dispatch"}):
            raise PermissionError("Effect denied")
        # Private fixture DNS zone maps exactly the two reserved names to localhost.
        addresses = {a[4][0] for a in socket.getaddrinfo("127.0.0.1", self.server.server_port,
                                                         type=socket.SOCK_STREAM)}
        if addresses != {"127.0.0.1"}:
            raise PermissionError("Fixture address changed")
        if identity == "build" and method == "POST":
            return {"committed": len(rows)}  # isolated preview sink
        with sqlite3.connect(self.vault) as db:
            token = db.execute("SELECT token FROM keys WHERE name=?", (name,)).fetchone()
        if not token:
            raise PermissionError("Missing fixture connection")
        conn = http.client.HTTPConnection(addresses.pop(), self.server.server_port, timeout=3)
        try:
            conn.request(method, "/leads", json.dumps(rows) if rows is not None else None,
                         {"Host": host, "Authorization": token[0]})
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError("Test connector refused effect")
            return json.load(response)
        finally:
            conn.close()
