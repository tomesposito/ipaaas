"""Synthetic operator console. Run IDs identify lifecycle records only."""
import base64
import json
import time
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
import secrets
import uuid
from urllib.parse import parse_qs, quote, urlsplit

from controller import SIZE, VERSION, STEPS

STYLE = """:root{--errand-cobalt:#344BD4;--errand-midnight:#18223B;--errand-canvas:#EEF0F5;--errand-steel:#A6B3D5;
--errand-white:#FFFFFF;--errand-muted:#526078;--errand-border:#D5DBE8;--errand-success:#087A55;--errand-warning:#925500;
--errand-danger:#B42336;--errand-focus:#344BD4;--font-display:Manrope,Inter,system-ui,sans-serif;
--font-body:Inter,system-ui,sans-serif;--font-mono:"IBM Plex Mono",ui-monospace,monospace}
body{margin:3rem auto;padding:0 1.5rem;max-width:72rem;background:var(--errand-canvas);color:var(--errand-midnight);
font:17px/1.5 var(--font-body)}h1,h2,h3{font-family:var(--font-display)}
header.brand{display:flex;align-items:center;margin-bottom:1rem}header.brand svg{height:2.75rem;width:auto}
a{color:var(--errand-cobalt)}
.status{display:inline-block;padding:.3rem .6rem;border-radius:8px;border:1px solid;font-weight:600;white-space:nowrap}
.status-ok{color:var(--errand-success);border-color:var(--errand-success)}
.status-warn{color:var(--errand-warning);border-color:var(--errand-warning)}
.status-bad{color:var(--errand-danger);border-color:var(--errand-danger)}
.status-neutral{color:var(--errand-muted);border-color:var(--errand-border)}
.mono{font-family:var(--font-mono);font-size:.87rem;overflow-wrap:anywhere}
button,input,select{font:inherit;padding:.5rem;box-sizing:border-box}
button{color:#FFFFFF;background:var(--errand-cobalt);border:0;border-radius:8px;margin:.3rem;min-height:40px;cursor:pointer}
input,select{min-height:40px;border:1px solid var(--errand-border);border-radius:8px;background:var(--errand-white);
color:var(--errand-midnight)}label{display:block;margin:.5rem 0}
:focus-visible{outline:2px solid var(--errand-focus);outline-offset:2px}
.btnlink{display:inline-flex;align-items:center;min-height:40px;padding:.5rem .9rem;border:1px solid var(--errand-cobalt);
border-radius:8px;text-decoration:none;font-weight:600;box-sizing:border-box}
.tblwrap{overflow-x:auto}table.tbl{border-collapse:collapse;width:100%;background:var(--errand-white);
border:1px solid var(--errand-border);border-radius:12px;margin:1rem 0}
.tbl th,.tbl td{padding:.5rem .75rem;border-bottom:1px solid var(--errand-border);text-align:left;vertical-align:top}
.tbl th{font-family:var(--font-display);white-space:nowrap}.tbl td .status{margin:0}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--errand-canvas:#18223B;--errand-white:#222E48;
--errand-midnight:#F4F6FC;--errand-muted:#B8C3DA;--errand-border:#43516E;--errand-focus:#A9B6FF;
--errand-success:#4ADE80;--errand-warning:#FBBF24;--errand-danger:#F87171}
a{color:var(--errand-focus)}.btnlink{border-color:var(--errand-focus)}
header.brand svg g[fill="#18223B"]{fill:var(--errand-midnight)}
header.brand svg rect[fill="#18223B"]{fill:var(--errand-midnight)}}"""

# B-14: lifecycle states get the guide's status colors, always with the
# status text itself as the label — never color alone.
STATUS_CLASS = {"Running": "ok", "Ready for claim": "warn", "Failed": "bad"}


def status_badge(status):
    cls = STATUS_CLASS.get(status, "neutral")
    return f'<span class="status status-{cls}">{escape(str(status))}</span>'


def shell_open(title):
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{escape(title)} · Errand fleet</title>"
            '<link rel="icon" href="' + FAVICON + '"><style>' + STYLE.replace("\n", " ") + "</style></head>"
            '<body><header class="brand">' + LOGO + "</header><main>")


SHELL_CLOSE = "</main></body></html>"
LOGO = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 406 88" width="406" height="88" role="img" aria-label="Errand"><g transform="translate(4 9)"><path fill="#344BD4" d="M0 8H20L47 35 20 62H0L27 35ZM39 8H59L86 35 59 62H39L66 35Z"/><rect x="81" y="53" width="45" height="12" rx="4" fill="#18223B"/></g><g fill="#18223B" transform="translate(148 68) scale(0.0419921875 -0.0419921875)"><path transform="translate(0 0)" d="M586 -24C842 -24 1046 122 1085 332H816C789 250 710 197 595 197C440 197 350 298 345 454H1096V533C1096 855 887 1080 576 1080C273 1080 58 849 58 527C58 206 266 -24 586 -24ZM347 642C363 774 450 856 582 856C715 856 803 774 818 642Z"/><path transform="translate(1105 0)" d="M104 0H399V572C399 731 488 815 609 815C659 815 714 811 736 810V1061C712 1062 683 1063 649 1063C510 1063 430 1003 391 876H388V1056H104Z"/><path transform="translate(1824 0)" d="M104 0H399V572C399 731 488 815 609 815C659 815 714 811 736 810V1061C712 1062 683 1063 649 1063C510 1063 430 1003 391 876H388V1056H104Z"/><path transform="translate(2543 0)" d="M427 -18C589 -18 680 46 736 149H740V0H1028V716C1028 942 862 1078 573 1078C283 1078 111 940 98 722H375C382 803 454 859 564 859C672 859 737 805 737 727V720C737 652 669 643 476 624C256 604 64 536 64 298C64 87 216 -18 427 -18ZM509 187C410 187 346 231 346 306C346 390 426 429 527 444C622 459 705 473 739 492V386C739 272 651 187 509 187Z"/><path transform="translate(3630 0)" d="M399 587C399 751 484 824 606 824C729 824 800 749 800 607V0H1094V661C1094 928 949 1078 724 1078C572 1078 465 1010 394 890V1056H104V0H399Z"/><path transform="translate(4784 0)" d="M515 -22C654 -22 767 39 828 162H829V0H1119V1490H825V910H824C756 1024 650 1078 513 1078C243 1078 58 853 58 529C58 198 239 -22 515 -22ZM591 218C448 218 355 331 355 529C355 727 448 840 591 840C740 840 839 717 839 529C839 340 740 218 591 218Z"/></g></svg>"""

APP_ICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256"><rect width="256" height="256" rx="52" fill="#344BD4"/><g transform="translate(34 78) scale(1.5)"><path fill="#FFFFFF" d="M0 8H20L47 35 20 62H0L27 35ZM39 8H59L86 35 59 62H39L66 35Z"/><rect x="81" y="53" width="45" height="12" rx="4" fill="#FFFFFF"/></g></svg>"""
FAVICON = "data:image/svg+xml," + quote(APP_ICON, safe="")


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
                    self.wfile.write((shell_open(row["name"])+"<h1>"+escape(row["name"])+"</h1><ol>\n").encode())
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
                        rows.append('<tr><td><a href="/progress?run='+run+'">'+escape(row["name"])+"</a></td>"
                                    "<td>"+status_badge(row["status"])+'</td><td class="mono">'+escape(str(row["version"]))
                                    +'</td><td class="mono">'+escape(str(row["heartbeat"]))+"</td><td>"
                                    +escape(str(row["resources"]))+"</td></tr>")
                    body = ('<h1>Tenant fleet</h1><p><a class="btnlink" href="/new">New tenant</a></p>'
                            '<div class="tblwrap"><table class="tbl"><thead><tr><th>Tenant</th><th>Status</th>'
                            "<th>Build label</th><th>Heartbeat</th><th>Resources</th></tr></thead><tbody>"
                            +"".join(rows)+"</tbody></table></div>")
                elif self.command == "GET" and route == "new":
                    body = self.form("create", '<label>Tenant name <input name=name required></label>'
                        '<label>Owner email <input type=email name=email required></label>'
                        f'<label>VM size <select name=size><option>{SIZE}</option></select></label>'
                        f'<label>Build label <select name=version><option>{VERSION}</option></select></label>'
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
                    body += "</ol><p>"+status_badge(row["status"])+"</p>"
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
                body = shell_open("Fleet console") + body
            self.wfile.write((body+SHELL_CLOSE).encode())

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
