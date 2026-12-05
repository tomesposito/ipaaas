import argparse
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from http.cookies import SimpleCookie
import os
from pathlib import Path
import secrets
import signal
from database import connection
import subprocess
import threading
import time
from urllib.parse import parse_qs, urlsplit

from identity import authenticated, enroll, redeem
from broker import HOSTS
from engine import ASK, Engine, init
from watchdog import activate, eligible, supervise

STYLE = """body{margin:3rem auto;padding:0 1.5rem;max-width:58rem;background:#f6f6f1;color:#182d26;font:17px/1.5 system-ui}
nav{display:flex;gap:2rem;border-bottom:2px solid #295649;padding-bottom:1rem}a{color:#12614a}section,details,aside{
background:white;border:1px solid #cbd6cd;padding:1rem;margin:1rem 0;border-radius:8px}button,input{font:inherit;padding:.5rem}
button{color:white;background:#205744;border:0;border-radius:4px;margin:.3rem}input[type=text]{width:min(94%,34rem)}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:.87rem}summary{cursor:pointer}aside{background:#fff1c3}"""


def pre(value):
    return "<pre>" + escape(json.dumps(value, indent=2, ensure_ascii=False)) + "</pre>"


def tenant_server(root, authority, port, offline=False, vm_identity=None):
    engine = Engine(root)
    token = secrets.token_urlsafe(24)
    session = secrets.token_urlsafe(32)
    login_csrf = secrets.token_urlsafe(24)

    closing = threading.Event()

    def agent():
        while not closing.is_set():
            try:
                engine.wake()
            except Exception as exc:
                print("Author unavailable:", type(exc).__name__, flush=True)
            closing.wait(.5)

    if not offline:
        author = threading.Thread(target=agent, daemon=True)
        author.start()

    class UI(BaseHTTPRequestHandler):
        def form(self, route, content):
            return (f'<form method="post" action="/{route}"><input type="hidden" name="csrf" '
                    f'value="{login_csrf if route in {"login","claim"} else token}">{content}</form>')

        def display(self, body, status=200):
            page = ('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
                    '<title>Tenant workspace</title><style>'+STYLE+'</style><nav><a href="/">Chat</a>'
                    '<a href="/jobs">Jobs</a><a href="/keys">Keys</a></nav>'+body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(page)

        def allowed(self):
            return self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}

        def owner(self):
            if authenticated(root,self.headers.get("Authorization","")):
                return True
            cookies = SimpleCookie(self.headers.get("Cookie",""))
            return "owner_session" in cookies and secrets.compare_digest(
                cookies["owner_session"].value,session)

        def do_GET(self):
            if not self.allowed():
                return self.send_error(403)
            if not self.owner():
                if self.path == "/claim":
                    return self.display('<h1>Claim this tenant</h1>'+self.form("claim",
                        '<label>Provisioned VM identity <input name="vm" required></label>'
                        '<label>One-time claim <input type="password" name="claim" required></label>'
                        '<label>Owner credential <input type="password" name="credential" required></label>'
                        '<button>Claim</button>'))
                return self.display('<h1>Owner sign in</h1>'+self.form("login",
                    '<label>Owner credential <input type="password" name="credential" required></label>'
                    '<button>Sign in</button>')+(f"<p>{escape(vm_identity)} identifies your machine. Expect the same fingerprint at every login.</p>"
                        if vm_identity else '<p><a href="/claim">Claim this tenant</a></p>'),403)
            route = urlsplit(self.path).path
            if route not in {"/", "/jobs", "/keys"}:
                return self.send_error(404)
            try:
                engine.validate()
                engine.services()
                with engine.tx() as db:
                    jobs = db.execute("SELECT * FROM jobs ORDER BY id DESC").fetchall()
                    alerts = [f'Job {j["id"]} · {j["incident"]}' for j in jobs if j["incident"]]
                    cards = db.execute("SELECT * FROM cards ORDER BY rowid DESC").fetchall()
                    waits = sum(c["state"]=="waiting" and time.time()<c["expiry"]<time.time()+3600 for c in cards)
                    try:
                        active = eligible(root, authority) and time.time()-(root/"heartbeat").stat().st_mtime<4
                    except OSError:
                        active = False
                    state = "offline" if offline else db.execute("SELECT agent FROM tenant").fetchone()[0]
                    body = (f'<aside>Agent {escape(state)} · {len(alerts)} paused incidents · '
                            f'{waits} approvals expiring within an hour · '
                            f'{"dispatcher online" if active else "dispatch inhibited or stale"}</aside>')
                    if route == "/" and (state in {"writing","compiling","test run"} or
                                         any(j["state"]=="build queued" for j in jobs)):
                        body += '<meta http-equiv="refresh" content="2"><p>Building and testing your draft…</p>'
                    if alerts:
                        body += "<aside>"+escape(" / ".join(alerts))+"</aside>"
                    if route == "/keys":
                        body += "<h1>Keys</h1>"
                        if vm_identity:
                            body += "<p>Store the recovery key outside this machine. Losing it makes backups unrecoverable.</p>"
                        for name, host in HOSTS.items():
                            connected = name in engine.broker.connected()
                            body += f"<section><h2>{name}</h2>{host} · "
                            body += "Connected" if connected else self.form("connect",
                                f'<input type="hidden" name="name" value="{name}"><label><input type="checkbox" '
                                f'name="host" value="{host}" required> Confirm {host}</label>'
                                '<button>Create synthetic test key</button>')
                            body += "</section>"
                    elif route == "/jobs":
                        body += "<h1>Jobs</h1>"
                        for j in jobs:
                            if not j["pin"]:
                                continue
                            body += self.form("manual", f'<input type="hidden" name="job" value="{j["id"]}"><button>Run job</button>')
                            m = engine.manifest(db, j["pin"])
                            runs = db.execute("SELECT * FROM runs WHERE job=? ORDER BY occurrence DESC",(j["id"],))
                            upcoming = f' · Next {time.ctime(j["next"])} UTC' if j["next"] is not None else ""
                            body += (f'<details><summary>#{j["id"]} {escape(m["name"])} · {escape(j["state"])} · '
                                     f'{j["pin"][:12]}</summary><p>{escape(m["schedule"])}{upcoming}</p>'+pre(m)+"<h3>Runs</h3>"+
                                     "".join(pre(dict(r)) for r in runs)+"</details>")
                    else:
                        body += "<h1>Chat</h1>"
                        if not jobs:
                            body += "<p>Describe the CRM sync to create your first job. I’ll ask for test connections when needed.</p>"
                        body += self.form("ask",f'<input type="text" name="ask" aria-label="Job request" value="{ASK}"><button>Plan job</button>')
                        for c in cards:
                            body += f'<section><h2>Job {c["job"]} · {escape(c["step"])}</h2>'
                            if c["step"] in {"patch", "pin"} and c["state"]=="approve":
                                body += '<p>Version pinned. <a href="/jobs">View schedule and runs</a></p>'
                            data = json.loads(c["checkpoint"])
                            if c["step"] == "plan":
                                data["connections"] = {n:n in engine.broker.connected() for n in HOSTS}
                            if c["step"] in {"patch", "pin", "test"}:
                                m = data["manifest"]
                                body += (f'<p>{escape(m["name"])} · {escape(m["schedule"])} · '
                                         f'{escape(m["language"])} · Artifact {escape(data["artifact_short"])}</p>'
                                         f'<p>{escape(", ".join(m["grants"]))} · Estimated cost $0</p>'
                                         f'<p>{escape(m["completeness"])}</p>'
                                         +pre(m["test_evidence"]))
                                if c["step"] == "patch":
                                    body += "<h3>Manifest changes</h3>"+pre(data["delta"])
                                body += "<details><summary>Approved closure and version history</summary>"+pre(data)+"</details>"
                            else:
                                body += pre(data)
                            if c["state"]=="waiting" and c["expiry"]>time.time():
                                if c["step"]=="first use" and set(engine.broker.connected())!=set(HOSTS):
                                    body += '<a href="/keys">Connect missing test keys</a>'
                                else:
                                    body += self.form("resolve",f'<input type="hidden" name="id" value="{c["id"]}">'
                                        '<button name="action" value="approve">Approve</button>'
                                        '<button name="action" value="reject">Reject</button>')
                                if c["step"] in {"plan", "test"}:
                                    body += self.form("resolve", f'<input type="hidden" name="id" value="{c["id"]}">'
                                        f'<input type="text" aria-label="Revised request" name="revision" value="{ASK}">'
                                        '<button name="action" value="change">Change plan</button>')
                            else:
                                body += escape(c["state"] if c["state"]!="waiting" else "expired")
                            body += "</section>"
                self.display(body)
            except Exception:
                self.display("<aside>Degraded · Registry or artifact unavailable. Dispatch requires validation.</aside>",503)

        def do_POST(self):
            if self.headers.get("Origin") not in (None,"http://"+self.headers.get("Host","")):
                return self.send_error(403)
            if not self.allowed() or not 0<int(self.headers.get("Content-Length",0))<=4096:
                return self.send_error(403)
            try:
                data = {k:v[0] for k,v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
                if self.path == "/webhook":
                    required = {"job","event","timestamp","signature"}
                    if set(data) not in (required, required | {"pin","failure"}):
                        return self.send_error(400)
                    engine.enqueue(int(data["job"]),data["event"],"webhook",data["timestamp"],data["signature"],
                                   (data["pin"],data["failure"]) if "failure" in data else None)
                    self.send_response(202)
                    self.end_headers()
                    return
                if self.path == "/claim":
                    ok = redeem(root,data["vm"],data["claim"],data["credential"])
                    self.send_response(204 if ok else 403)
                    self.end_headers()
                    return
                if self.path == "/login":
                    if not secrets.compare_digest(data.get("csrf",""),login_csrf) or not authenticated(
                            root,"Bearer "+data.get("credential","")):
                        return self.send_error(403)
                    self.send_response(303)
                    self.send_header("Set-Cookie",f"owner_session={session}; HttpOnly; SameSite=Strict; Path=/")
                    self.send_header("Location","/")
                    self.end_headers()
                    return
                if not self.owner():
                    return self.send_error(403)
                if not secrets.compare_digest(data.get("csrf",""),token):
                    return self.send_error(403)
                engine.validate()
                if self.path == "/manual":
                    if set(data) != {"job","csrf"}:
                        return self.send_error(400)
                    engine.enqueue(int(data["job"]),secrets.token_hex(16),"manual")
                elif self.path == "/connect":
                    engine.services()
                    engine.broker.connect(data["name"],data["host"])
                elif self.path == "/ask" and not offline:
                    engine.ask(data["ask"])
                elif self.path == "/resolve":
                    engine.resolve(data["id"],data["action"],data.get("revision",""))
                else:
                    return self.send_error(400)
                self.send_response(303)
                self.send_header("Location","/")
                self.end_headers()
            except (ValueError, KeyError, PermissionError) as exc:
                self.display("<aside>"+escape(str(exc))+"</aside>",409)

    class Server(ThreadingHTTPServer):
        def server_close(self):
            closing.set()
            if not offline:
                author.join()
            super().server_close()

    server = Server(("127.0.0.1",port), UI)
    port = server.server_port
    return server


def serve(root, authority, port, offline=False):
    with tenant_server(root, authority, port, offline) as server:
        server.serve_forever()


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["init","enroll","activate","watchdog","serve"])
    parser.add_argument("root", type=Path)
    parser.add_argument("--owner-fingerprint")
    parser.add_argument("--authority", type=Path)
    parser.add_argument("--interval",type=int,default=60)
    parser.add_argument("--port",type=int,default=8765)
    parser.add_argument("--offline",action="store_true")
    parser.add_argument("--synthetic-directory",action="store_true",
                        help="Use a disposable plaintext test fixture")
    args = parser.parse_args()
    if not args.synthetic_directory:
        path = args.root if args.root.exists() else args.root.parent
        fs = subprocess.check_output(["findmnt","-n","-o","FSTYPE","-T",path],text=True).strip()
        if fs != "fuse.gocryptfs":
            parser.error("Unlock the guest volume before opening the tenant")
    if args.command == "init":
        init(args.root,args.interval)
    elif args.command == "enroll":
        claim = enroll(args.root,args.owner_fingerprint)
        with connection(args.root/"registry.db") as db:
            vm, = db.execute("SELECT id FROM tenant").fetchone()
        print(f"VM {vm}\nOne-time claim {claim}")
    elif not args.authority:
        parser.error("--authority required")
    elif args.command == "activate":
        activate(args.root,args.authority)
    elif args.command == "watchdog":
        signal.signal(signal.SIGTERM, lambda *_: exit(0))
        supervise(args.root,args.authority)
    else:
        serve(args.root,args.authority,args.port,args.offline)
