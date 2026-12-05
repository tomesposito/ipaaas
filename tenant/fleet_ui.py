"""Synthetic operator console. Run IDs identify lifecycle records only."""
import base64
import json
import time
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
import secrets
import uuid
from urllib.parse import parse_qs, urlsplit

from controller import SIZE, VERSION, STEPS


def console(fleet, operator):
    basic = "Basic "+base64.b64encode(("operator:"+operator).encode()).decode()
    bearer = "Bearer "+operator
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def form(self, action, body, run=""):
            return (f'<form method=post action="/{action}"><input type=hidden name=run value="{run}">'
                    +body+"</form>")

        def headers_ok(self):
            self.send_response(200)
            self.send_header("Content-Type","text/html; charset=utf-8")
            self.send_header("Cache-Control","no-store")
            self.end_headers()

        def progress(self, row):
            # Persist each step before displaying it. A closed browser may retry the run.
            try:
                if self.displayed is None:
                    self.headers_ok()
                    self.displayed = set()
                    self.wfile.write(("<h1>"+escape(row["name"])+"</h1><ol>\n").encode())
                for step in STEPS:
                    if step in row["events"] and step not in self.displayed:
                        self.wfile.write(("<li>"+step+" · done</li>\n").encode())
                        self.displayed.add(step)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                self.disconnected = True

        def handle_page(self):
            self.displayed = None
            self.disconnected = False
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                return self.send_error(403)
            auth = self.headers.get("Authorization", "")
            if not (secrets.compare_digest(auth,bearer) or secrets.compare_digest(auth,basic)):
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="Local fleet"')
                self.end_headers()
                return
            if self.headers.get("Origin") not in (None,"http://"+self.headers.get("Host","")):
                return self.send_error(403)
            url = urlsplit(self.path)
            route = url.path.strip("/")
            try:
                if self.command == "GET" and not route:
                    rows = []
                    for run in fleet.runs():
                        row = fleet.apply(run, "status")
                        rows.append(f'<li><a href="/progress?run={run}">{escape(row["name"])}</a> '+
                                    escape(str([row[k] for k in ("status","version","heartbeat","resources")]))+"</li>")
                    body = '<h1>Tenant fleet</h1><a href="/new">New tenant</a><ul>'+"".join(rows)+"</ul>"
                elif self.command == "GET" and route == "new":
                    body = self.form("create", '<label>Tenant name <input name=name required></label>'
                        '<label>Owner email <input type=email name=email required></label>'
                        f'<label>VM size <select name=size><option>{SIZE}</option></select></label>'
                        f'<label>Agent image <select name=version><option>{VERSION}</option></select></label>'
                        '<button>Create</button><a href="/">Cancel</a>', str(uuid.uuid4()))
                else:
                    raw = self.rfile.read(min(int(self.headers.get("Content-Length",0)),8192)).decode() if self.command=="POST" else url.query
                    fields = {k:v[0] for k,v in parse_qs(raw).items()}
                    run = str(uuid.UUID(fields.pop("run")))
                    if self.command == "GET" and route=="progress":
                        row = fleet.apply(run,"status")
                    elif self.command == "POST" and route in ("create","retry","resend","revoke","start","stop","destroy"):
                        if route == "create":
                            if set(fields) != {"name","email","version","size"}:
                                return self.send_error(400)
                            row = fleet.apply(run,route,**fields,on_step=self.progress)
                        else:
                            row = fleet.apply(run,route,on_step=self.progress if route=="retry" else None)
                    else:
                        return self.send_error(404)
                    if self.disconnected:
                        return
                    body = "<h1>"+escape(row["name"])+"</h1><ol>" if self.displayed is None else ""
                    for step in STEPS:
                        if self.displayed is None or step not in self.displayed:
                            body += "<li>"+step+(" · done" if step in row["events"] else " · pending")+"</li>"
                    body += "</ol><p>"+row["status"]+"</p>"
                    actions = []
                    if row["status"]=="Failed":
                        body += escape(row["events"][-1])
                        actions.append("retry")
                    if row["status"]=="Ready for claim":
                        latest = next((e for e in reversed(row["events"]) if e.startswith("Invitation")), "")
                        body += (latest if latest in ("Invitation revoked","Invitation expired") else
                                 "Invitation sent to "+escape(fleet.machines.recipient(run))+" · expires in 48h · not yet claimed")
                        actions.extend(["resend","revoke"])
                    if row["status"] in ("Ready for claim","Running"):
                        actions.append("stop")
                    if row["status"]=="Stopped":
                        actions.append("start")
                    if row["status"]!="Destroyed":
                        actions.append("destroy")
                    body += "".join(self.form(action,"<button>"+action.title()+"</button>",run) for action in actions)
            except (TypeError, ValueError, KeyError, PermissionError):
                return self.send_error(403)
            except (OSError, RuntimeError):
                return self.send_error(503, "Lifecycle operation unavailable")
            if self.displayed is None:
                self.headers_ok()
            self.wfile.write(body.encode())

        do_GET = do_POST = handle_page

    class ConsoleServer(HTTPServer):
        next_poll = 0

        def service_actions(self):
            if time.monotonic() < self.next_poll:
                return
            self.next_poll = time.monotonic()+5
            for run in fleet.runs():
                row = json.loads(fleet.record(run).read_text())
                if row["status"] in ("Ready for claim", "Running"):
                    try:
                        fleet.apply(run,"status")
                    except (OSError, ValueError, RuntimeError):
                        # Preserve the last successful heartbeat when the guest is unavailable.
                        continue

    return ConsoleServer(("127.0.0.1",0),Handler)

if __name__ == "__main__":
    import argparse
    import os
    from pathlib import Path
    from controller import Machines
    from fleet_host import operator_console

    parser = argparse.ArgumentParser(description="Start the synthetic loopback fleet console on a FUSE host")
    parser.add_argument("state", type=Path)
    parser.add_argument("--mailboxes", type=Path, required=True)
    parser.add_argument("--operator-key", type=Path, required=True)
    parser.add_argument("--scan-address", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    key = args.operator_key.read_text().strip()
    if not key or args.operator_key.stat().st_mode & 0o077:
        parser.error("Supply a private synthetic operator credential file")
    state = args.state.resolve()
    state.mkdir(exist_ok=True)
    machines = Machines(state/"machines", state/"guest-custody", args.mailboxes.resolve(), args.scan_address)
    try:
        import signal
        with operator_console(state/"fleet", machines, key) as url:
            print(f"Fleet console {url}/", flush=True)
            signal.pause()
    except KeyboardInterrupt:
        pass
    finally:
        for run in list(machines.processes):
            machines.stop(run)
