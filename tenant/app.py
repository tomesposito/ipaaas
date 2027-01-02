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
from urllib.parse import parse_qs, quote, urlsplit

from identity import authenticated, enroll, redeem
from broker import HOSTS
from engine import ASK, Engine, init
from watchdog import EFFECT_UNKNOWN, activate, eligible, supervise

# Brand foundation (B-09): tokens and type stacks are the values in
# docs/brand/tokens/brand.css, inlined so the app renders correctly offline
# with no webfont fetch; the named stacks fall back to system fonts.
STYLE = """:root{--errand-cobalt:#344BD4;--errand-midnight:#18223B;--errand-canvas:#EEF0F5;--errand-steel:#A6B3D5;
--errand-white:#FFFFFF;--errand-muted:#526078;--errand-border:#D5DBE8;--errand-success:#087A55;--errand-warning:#925500;
--errand-danger:#B42336;--errand-focus:#344BD4;--font-display:Manrope,Inter,system-ui,sans-serif;
--font-body:Inter,system-ui,sans-serif;--font-mono:"IBM Plex Mono",ui-monospace,monospace}
body{margin:3rem auto;padding:0 1.5rem;max-width:72rem;background:var(--errand-canvas);color:var(--errand-midnight);
font:17px/1.5 var(--font-body)}h1,h2,h3{font-family:var(--font-display)}
header.brand{display:flex;align-items:center;margin-bottom:1rem}header.brand svg{height:2.75rem;width:auto}
.layout{display:flex;gap:1.5rem;align-items:flex-start}main{flex:1;min-width:0}main>:first-child{margin-top:0}
.sidebar{flex:0 0 13rem;background:var(--errand-white);border:1px solid var(--errand-border);border-radius:12px;
padding:1rem;position:sticky;top:1rem}
.sidebar nav{display:flex;flex-direction:column;gap:.25rem}
.sidebar nav a{display:block;padding:.55rem .75rem;border-radius:8px;color:var(--errand-midnight);
text-decoration:none;font-weight:500;min-height:40px;box-sizing:border-box}
.sidebar nav a:hover{background:var(--errand-canvas)}
.sidebar nav a.active{background:color-mix(in srgb,var(--errand-cobalt) 14%,var(--errand-white));
color:var(--errand-cobalt);font-weight:600}
.health{border-top:1px solid var(--errand-border);margin-top:1rem;padding-top:1rem;font-size:.92rem}
.health p{margin:.35rem 0}.health .dot{display:inline-block;width:.65rem;height:.65rem;border-radius:50%;margin-right:.45rem}
.health .dot.ok{background:var(--errand-success)}.health .dot.warn{background:var(--errand-warning)}
.health .dot.bad{background:var(--errand-danger)}
@media (max-width:640px){.layout{flex-direction:column}.sidebar{flex:none;width:100%;box-sizing:border-box;position:static}
.sidebar nav{flex-direction:row;flex-wrap:wrap}.sidebar nav a{flex:1;text-align:center}}
a{color:var(--errand-cobalt)}section,details,aside{background:var(--errand-white);border:1px solid var(--errand-border);
padding:1.25rem;margin:1rem 0;border-radius:12px}aside{border-left:4px solid var(--errand-steel)}
.card h3{margin:1rem 0 .4rem}.card ul{margin:.3rem 0;padding-left:1.2rem}
.status{display:inline-block;padding:.3rem .6rem;border-radius:8px;border:1px solid;font-weight:600;margin:.3rem 0}
.status-waiting{color:var(--errand-warning);border-color:var(--errand-warning)}
.status-approved{color:var(--errand-success);border-color:var(--errand-success)}
.status-denied{color:var(--errand-danger);border-color:var(--errand-danger);background:var(--errand-canvas)}
.status-failure{color:var(--errand-danger);border-color:var(--errand-danger)}
.status-unknown{color:var(--errand-warning);border-color:var(--errand-warning);border-style:dashed;background:var(--errand-canvas)}
.mono{font-family:var(--font-mono);font-size:.87rem;overflow-wrap:anywhere}
button,input{font:inherit;padding:.5rem;box-sizing:border-box}
button{color:#FFFFFF;background:var(--errand-cobalt);border:0;border-radius:4px;margin:.3rem;min-height:40px}
button.secondary{background:var(--errand-white);color:var(--errand-cobalt);border:1px solid var(--errand-cobalt)}
button.danger{background:var(--errand-white);color:var(--errand-danger);border:1px solid var(--errand-danger)}
input{min-height:40px;border:1px solid var(--errand-border);border-radius:4px;background:var(--errand-white);
color:var(--errand-midnight)}input[type=text],input[type=password]{width:min(94%,34rem)}label{display:block;margin:.5rem 0}
:focus-visible{outline:2px solid var(--errand-focus);outline-offset:2px}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font-family:var(--font-mono);font-size:.87rem}summary{cursor:pointer}
.tblwrap{overflow-x:auto}table.tbl{border-collapse:collapse;width:100%;background:var(--errand-white);
border:1px solid var(--errand-border);border-radius:12px;margin:1rem 0}
.tbl th,.tbl td{padding:.5rem .75rem;border-bottom:1px solid var(--errand-border);text-align:left;vertical-align:top}
.tbl th{font-family:var(--font-display);white-space:nowrap}.tbl td .status{margin:0}
.tbl form{display:inline-block}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--errand-canvas:#18223B;--errand-white:#222E48;
--errand-midnight:#F4F6FC;--errand-muted:#B8C3DA;--errand-border:#43516E;--errand-focus:#A9B6FF;
--errand-success:#4ADE80;--errand-warning:#FBBF24;--errand-danger:#F87171}
a{color:var(--errand-focus)}.sidebar nav a.active{color:var(--errand-focus)}
button.secondary{color:var(--errand-focus);border-color:var(--errand-focus)}
header.brand svg g[fill="#18223B"]{fill:var(--errand-midnight)}
header.brand svg rect[fill="#18223B"]{fill:var(--errand-midnight)}}"""

# Primary logo lockup, verbatim from docs/brand/logos/errand-primary.svg.
LOGO = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 406 88" width="406" height="88" role="img" aria-label="Errand"><g transform="translate(4 9)"><path fill="#344BD4" d="M0 8H20L47 35 20 62H0L27 35ZM39 8H59L86 35 59 62H39L66 35Z"/><rect x="81" y="53" width="45" height="12" rx="4" fill="#18223B"/></g><g fill="#18223B" transform="translate(148 68) scale(0.0419921875 -0.0419921875)"><path transform="translate(0 0)" d="M586 -24C842 -24 1046 122 1085 332H816C789 250 710 197 595 197C440 197 350 298 345 454H1096V533C1096 855 887 1080 576 1080C273 1080 58 849 58 527C58 206 266 -24 586 -24ZM347 642C363 774 450 856 582 856C715 856 803 774 818 642Z"/><path transform="translate(1105 0)" d="M104 0H399V572C399 731 488 815 609 815C659 815 714 811 736 810V1061C712 1062 683 1063 649 1063C510 1063 430 1003 391 876H388V1056H104Z"/><path transform="translate(1824 0)" d="M104 0H399V572C399 731 488 815 609 815C659 815 714 811 736 810V1061C712 1062 683 1063 649 1063C510 1063 430 1003 391 876H388V1056H104Z"/><path transform="translate(2543 0)" d="M427 -18C589 -18 680 46 736 149H740V0H1028V716C1028 942 862 1078 573 1078C283 1078 111 940 98 722H375C382 803 454 859 564 859C672 859 737 805 737 727V720C737 652 669 643 476 624C256 604 64 536 64 298C64 87 216 -18 427 -18ZM509 187C410 187 346 231 346 306C346 390 426 429 527 444C622 459 705 473 739 492V386C739 272 651 187 509 187Z"/><path transform="translate(3630 0)" d="M399 587C399 751 484 824 606 824C729 824 800 749 800 607V0H1094V661C1094 928 949 1078 724 1078C572 1078 465 1010 394 890V1056H104V0H399Z"/><path transform="translate(4784 0)" d="M515 -22C654 -22 767 39 828 162H829V0H1119V1490H825V910H824C756 1024 650 1078 513 1078C243 1078 58 853 58 529C58 198 239 -22 515 -22ZM591 218C448 218 355 331 355 529C355 727 448 840 591 840C740 840 839 717 839 529C839 340 740 218 591 218Z"/></g></svg>"""

# App tile, verbatim from docs/brand/icons/app-cobalt.svg, served as the
# favicon via a data URI so it works offline and from the installed bundle.
APP_ICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256"><rect width="256" height="256" rx="52" fill="#344BD4"/><g transform="translate(34 78) scale(1.5)"><path fill="#FFFFFF" d="M0 8H20L47 35 20 62H0L27 35ZM39 8H59L86 35 59 62H39L66 35Z"/><rect x="81" y="53" width="45" height="12" rx="4" fill="#FFFFFF"/></g></svg>"""
FAVICON = "data:image/svg+xml," + quote(APP_ICON, safe="")


def pre(value):
    return "<pre>" + escape(json.dumps(value, indent=2, ensure_ascii=False)) + "</pre>"


STEP_LABELS = {
    "plan": "Job plan",
    "first use": "Test connections",
    "test": "Test results",
    "pin": "Job version",
    "patch": "Proposed fix",
    "effect": "One write",
}


# B-11: status is always a labeled badge — an icon glyph plus text, with the
# guide's status color as a third signal, never color alone. Denied (owner or
# broker refused the operation), effect-unknown (the effect may have happened;
# outcome unconfirmed), and ordinary failure are three distinct renderings.
STATUS_BADGES = {
    "waiting": ("waiting", "◷", "Awaiting approval"),
    "approved": ("approved", "✓", "Approved"),
    "denied": ("denied", "⊘", "Denied — operation denied"),
    "rejected": ("denied", "✕", "Rejected"),
    "failure": ("failure", "✕", "Failed"),
    "unknown": ("unknown", "?", "Effect unknown — outcome not confirmed"),
    "expired": ("failure", "✕", "Expired"),
}


def badge(kind):
    cls, icon, label = STATUS_BADGES[kind]
    return f'<p class="status status-{cls}"><span aria-hidden="true">{icon}</span> {label}</p>'


def counts_line(counts):
    return ", ".join(f"{escape(str(k))} {escape(str(v))}" for k, v in counts.items())


def evidence_items(evidence):
    # Two recorded shapes: the author's per-batch map {label: {input,
    # output, counts}} and the reference suite's single batch
    # {source, output, counts}. Normalize to (label, {input, output, counts}).
    if isinstance(evidence, dict) and "counts" in evidence and "output" in evidence:
        return [("test", {"input": evidence.get("source", evidence.get("input", [])),
                          "output": evidence["output"], "counts": evidence["counts"]})]
    return [(label, entry) for label, entry in evidence.items()
            if isinstance(entry, dict) and "output" in entry and "counts" in entry]


# B-16: plain-language summaries, rendered by template from the card's own
# structured fields — no model prose at render time and no new stored
# fields, so a summary cannot drift from the artifact it describes. Every
# grant, schedule, and count named here is copied verbatim from the
# underlying JSON; the JSON itself stays one tap away behind a Details
# disclosure (the Review code pattern), byte-identical via pre().
def schedule_sentence(schedule):
    if schedule == "webhook":
        return "It runs when a webhook arrives."
    if schedule == "daily 07:00 UTC":
        return "It runs every day at 07:00 UTC."
    if isinstance(schedule, str) and schedule.startswith("every "):
        return f"It runs {schedule}."
    return f"It runs on this schedule: {schedule}."


def grants_sentence(grants):
    if not grants:
        return "It has no permissions yet."
    return "It may use these permissions: " + "; ".join(str(g) for g in grants) + "."


def manifest_summary(m):
    out = f'<p>This job is {escape(str(m["name"]))}. {escape(schedule_sentence(m["schedule"]))}</p>'
    if m.get("input") and m.get("output"):
        out += f'<p>It moves {escape(str(m["input"]))} to {escape(str(m["output"]))}.</p>'
    out += f'<p>{escape(grants_sentence(m["grants"]))}</p>'
    out += f'<p>Estimated cost ${escape(str(m.get("estimated_cost", 0)))}</p>'
    if m.get("completeness"):
        out += f'<p>Before anything is saved, it checks: {escape(str(m["completeness"]))}</p>'
    evidence = evidence_items(m.get("test_evidence", {}))
    if evidence:
        out += "<p>What the test did:</p><ul>" + "".join(
            f"<li>{escape(label)}: {counts_line(entry['counts'])}</li>"
            for label, entry in evidence) + "</ul>"
    return out


def effect_row_sentence(row):
    # Issue #52: the material effect belongs in the summary, not only
    # behind Details. Sentences are built by template from the row's own
    # structured fields (the B-16 rule), so a summary cannot drift from
    # the artifact it describes.
    if not isinstance(row, dict):
        return None
    if {"invoice", "payee", "currency", "amount_minor"} <= set(row) \
            and type(row["amount_minor"]) is int:
        minor = row["amount_minor"]
        amount = f"{'-' if minor < 0 else ''}{abs(minor) // 100}.{abs(minor) % 100:02d}"
        shown = f"${amount}" if row["currency"] == "USD" else f'{row["currency"]} {amount}'
        return (f'Create a draft invoice item for {shown} for {row["payee"]} '
                f'against invoice {row["invoice"]}.')
    if row.get("email"):
        return f'Save the contact for {row["email"]}.'
    return None


def effect_summary(data):
    out = (f'<p>This step needs your approval before it runs. Operation '
           f'<span class="mono">{escape(str(data.get("operation", "")))}</span>.</p>')
    rows = data.get("rows")
    if isinstance(rows, list):
        for row in rows:
            sentence = effect_row_sentence(row)
            if sentence:
                out += f'<p>{escape(sentence)}</p>'
        out += f'<p>It will send {len(rows)} row{"s" if len(rows) != 1 else ""}. The full rows are under Details below.</p>'
    if data.get("counts"):
        out += f'<p>Counts so far: {counts_line(data["counts"])}</p>'
    return out


def details_block(value):
    return "<details><summary>Details</summary>" + pre(value) + "</details>"


# B-12: the Keys table's scope column is the broker's own operation string
# for each fixture connection (broker.request's operations map) — the one
# effect the connection's key can perform. Display only; grants are still
# enforced by the broker per execution.
KEY_SCOPES = {"crm": f"read {HOSTS['crm']}/leads",
              "warehouse": f"upsert {HOSTS['warehouse']}/leads"}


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

    class Server(ThreadingHTTPServer):
        def server_close(self):
            closing.set()
            if not offline:
                author.join()
            super().server_close()

    handler = tenant_handler(engine, token, authority=authority, offline=offline,
                             vm_identity=vm_identity, session=session, login_csrf=login_csrf)
    return Server(("127.0.0.1", port), handler)


def tenant_handler(engine, token, *, authority=None, offline=False, vm_identity=None,
                   session=None, login_csrf=None, scheduled=None, sign_out=False):
    """Share Chat, Jobs, Keys and approval routes across the two transports."""
    root = engine.root

    class UI(BaseHTTPRequestHandler):
        def form(self, route, content):
            return (f'<form method="post" action="/{route}"><input type="hidden" name="csrf" '
                    f'value="{login_csrf if route in {"login","claim"} else token}">{content}</form>')

        def display(self, body, status=200, route=None, health=None):
            # B-10: owner screens get the quiet sidebar (Chat/Jobs/Keys, active
            # destination tinted) plus the instance health indicator, which
            # carries the old status strip's information (S-03: it moves, it
            # is not dropped). Claim/Sign in keep the header alone.
            content = body
            if route in {"/", "/jobs", "/keys"} and health is not None:
                links = ""
                for href, label in (("/", "Chat"), ("/jobs", "Jobs"), ("/keys", "Keys")):
                    current = ' class="active" aria-current="page"' if href == route else ""
                    links += f'<a href="{href}"{current}>{label}</a>'
                if health["state"] == "offline":
                    summary, dot = "Agent offline", "bad"
                elif not health["active"]:
                    summary, dot = "Dispatcher offline", "bad"
                elif health["incidents"] or health["waits"]:
                    summary, dot = "Attention needed", "warn"
                else:
                    summary, dot = "Healthy", "ok"
                dispatch = "dispatcher online" if health["active"] else "dispatch inhibited or stale"
                if scheduled is not None:
                    dispatch = "serverless · " + ("scheduler active" if scheduled else "scheduler heartbeat overdue")
                panel = (f'<div class="health"><p><span class="dot {dot}"></span>'
                         f'<strong>Health: {escape(summary)}</strong></p>'
                         f'<p>Agent {escape(health["state"])} · {health["incidents"]} paused incidents · '
                         f'{health["waits"]} approvals expiring within an hour · '
                         f'{dispatch}</p></div>')
                if scheduled is not None:
                    panel += '<p>Personal workspace · Test connections only</p>'
                if sign_out:
                    panel += self.form("logout", '<button class="secondary">Sign out</button>')
                content = (f'<div class="layout"><div class="sidebar"><nav>{links}</nav>{panel}'
                           '<div class="health"><p><a href="https://tomesposito.github.io/ipaaas/help/" '
                           'target="_blank" rel="noopener">Help</a></p></div></div>'
                           f'<main>{body}</main></div>')
            page = ('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
                    '<title>Errand — Tenant workspace</title><link rel="icon" type="image/svg+xml" href="'
                    +FAVICON+'"><style>'+STYLE+'</style><header class="brand">'+LOGO+'</header>'+content).encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; img-src data:; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(page)

        def allowed(self):
            port = self.server.server_port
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
                        active = scheduled if scheduled is not None else (
                            eligible(root, authority) and time.time()-(root/"heartbeat").stat().st_mtime<4)
                    except OSError:
                        active = False
                    state = "offline" if offline else db.execute("SELECT agent FROM tenant").fetchone()[0]
                    health = {"state": state, "incidents": len(alerts), "waits": waits, "active": active}
                    body = ""
                    if route == "/" and (state in {"writing","compiling","test run"} or
                                         any(j["state"]=="build queued" for j in jobs)):
                        body += '<meta http-equiv="refresh" content="2"><p>Building and testing your draft…</p>'
                    if alerts:
                        rendered = []
                        for j in jobs:
                            if not j["incident"]:
                                continue
                            kind = "unknown" if j["incident"] == EFFECT_UNKNOWN else "failure"
                            rendered.append(badge(kind) + f'<p>Job {j["id"]} · {escape(j["incident"])}</p>')
                        body += "<aside>" + "".join(rendered) + "</aside>"
                    if route == "/keys":
                        # B-12: Keys as a table — connection, destination,
                        # scope, status, and the connect control per
                        # connection. Secret values, prefixes, and hashes
                        # are never rendered (connected() reads only the
                        # connection names from the vault, never secrets).
                        body += "<h1>Keys</h1>"
                        if vm_identity:
                            body += "<p>Store the recovery key outside this machine. Losing it makes backups unrecoverable.</p>"
                        connected_names = engine.broker.connected()
                        rows = ""
                        for name, host in HOSTS.items():
                            connected = name in connected_names
                            status = ('<span class="status status-approved">✓ Connected</span>' if connected
                                      else '<span class="status status-waiting">◷ Not connected</span>')
                            if connected and callable(getattr(engine.broker, "rotate", None)):
                                # Issue #10: rotate/revoke controls for the
                                # fixture connections. broker.py sits inside
                                # the pinned execution closure, so this
                                # arrived as its own build; existing pins
                                # keep running on the retained old root via
                                # the B-07 signed upgrade channel. Under a
                                # retained runtime (pinned_service) the
                                # loaded broker predates these methods, so
                                # the controls render only when the running
                                # broker actually supports them.
                                controls = (
                                    self.form("rotate",
                                        f'<input type="hidden" name="name" value="{name}">'
                                        '<button>Rotate key</button>')
                                    + self.form("revoke",
                                        f'<input type="hidden" name="name" value="{name}">'
                                        '<button class="danger">Revoke key</button>'))
                            elif connected:
                                controls = "—"
                            else:
                                controls = self.form("connect",
                                    f'<input type="hidden" name="name" value="{name}"><label><input type="checkbox" '
                                    f'name="host" value="{host}" required> Confirm {host}</label>'
                                    '<button>Create synthetic test key</button>')
                            rows += (f'<tr><td>{escape(name)}</td><td class="mono">{escape(host)}</td>'
                                     f'<td class="mono">{escape(KEY_SCOPES[name])}</td><td>{status}</td>'
                                     f'<td>{controls}</td></tr>')
                        body += ('<div class="tblwrap"><table class="tbl"><thead><tr><th>Connection</th>'
                                 '<th>Destination</th><th>Scope</th><th>Status</th><th>Controls</th></tr></thead>'
                                 f'<tbody>{rows}</tbody></table></div>')
                    elif route == "/jobs":
                        # B-12: Jobs as a dense table (status, version/digest,
                        # schedule, last run, receipts per job); runs stay
                        # inside the job (S-02) as a table in its details.
                        body += "<h1>Jobs</h1>"
                        pinned = [j for j in jobs if j["pin"]]
                        if scheduled is not None and not pinned:
                            body += '<p>No pinned jobs yet. <a href="/">Plan and test a job in Chat</a>.</p>'
                        if pinned:
                            rows = ""
                            details = ""
                            for j in pinned:
                                m = engine.manifest(db, j["pin"])
                                runs = db.execute("SELECT * FROM runs WHERE job=? ORDER BY occurrence DESC",
                                                  (j["id"],)).fetchall()
                                receipts = {r["occurrence"]: r["receipts"] for r in db.execute(
                                    "SELECT * FROM run_receipts WHERE job=?", (j["id"],)).fetchall()}
                                total_receipts = sum(len(json.loads(v)) for v in receipts.values())
                                last = runs[0] if runs else None
                                last_run = (f'{time.ctime(last["occurrence"])} UTC · {escape(last["status"])}'
                                            if last else "No runs yet")
                                state = escape(j["state"])
                                if j["incident"]:
                                    state += f' · incident: {escape(j["incident"])}'
                                upcoming = f' · Next {time.ctime(j["next"])} UTC' if j["next"] is not None else ""
                                rows += (f'<tr><td>#{j["id"]} {escape(m["name"])}</td><td>{state}</td>'
                                         f'<td class="mono">{escape(j["pin"][:12])}</td>'
                                         f'<td>{escape(m["schedule"])}</td><td>{last_run}</td>'
                                         f'<td>{total_receipts} recorded</td></tr>')
                                run_rows = ""
                                for r in runs:
                                    # Runs are inserted as 'claimed' with NULL
                                    # counts/duration and filled in on
                                    # completion — render in-flight runs
                                    # with placeholders, never fail the page.
                                    run_receipts = receipts.get(r["occurrence"])
                                    run_counts = counts_line(json.loads(r["counts"])) if r["counts"] else "—"
                                    run_duration = f'{r["duration"]:.3f} s' if r["duration"] is not None else "—"
                                    run_rows += (
                                        f'<tr><td>{time.ctime(r["occurrence"])} UTC</td>'
                                        f'<td>{escape(r["status"])}</td>'
                                        f'<td>{run_counts}</td>'
                                        f'<td>{run_duration}</td><td>${escape(str(r["cost"]))}</td>'
                                        f'<td class="mono">{escape(run_receipts) if run_receipts else "—"}</td></tr>')
                                details += (
                                    f'<details><summary>#{j["id"]} {escape(m["name"])} · {escape(j["state"])} · '
                                    f'{j["pin"][:12]}</summary><p>{escape(m["schedule"])}{upcoming}</p>'
                                    + manifest_summary(m)
                                    + self.form("manual", f'<input type="hidden" name="job" value="{j["id"]}">'
                                                '<button>Run job</button>')
                                    + details_block(m) + "<h3>Runs</h3>"
                                    + ('<div class="tblwrap"><table class="tbl"><thead><tr><th>Occurrence</th>'
                                       '<th>Status</th><th>Counts</th><th>Duration</th><th>Cost</th><th>Receipts</th>'
                                       f'</tr></thead><tbody>{run_rows}</tbody></table></div>'
                                       if run_rows else "<p>No runs yet</p>")
                                    + "</details>")
                                if scheduled is not None:
                                    details += self.form("remove",
                                        f'<input type="hidden" name="job" value="{j["id"]}">'
                                        f'<input type="hidden" name="pin" value="{escape(j["pin"])}">'
                                        f'<input type="hidden" name="creation_nonce" value="{escape(j["creation_nonce"])}">'
                                        '<label><input type="checkbox" name="confirm" value="yes" required>'
                                        f' Delete job #{j["id"]}, its schedule and history</label> '
                                        '<button class="danger">Delete job</button>')
                            body += ('<div class="tblwrap"><table class="tbl"><thead><tr><th>Job</th><th>Status</th>'
                                     '<th>Version / digest</th><th>Schedule</th><th>Last run</th><th>Receipts</th>'
                                     f'</tr></thead><tbody>{rows}</tbody></table></div>' + details)
                    else:
                        body += "<h1>Chat</h1>"
                        if not jobs:
                            body += "<p>Describe the CRM sync to create your first job. I’ll ask for test connections when needed.</p>"
                        body += self.form("ask",f'<input type="text" name="ask" aria-label="Job request" value="{ASK}"><button>Plan job</button>')
                        for c in cards:
                            label = STEP_LABELS.get(c["step"], c["step"])
                            body += (f'<section class="card" data-step="{escape(c["step"])}" data-state="{escape(c["state"])}">'
                                     f'<h2>Job {c["job"]} · {escape(label)}</h2>')
                            # B-11: labeled status badge on every card state.
                            if c["state"] == "waiting" and c["expiry"] > time.time():
                                body += badge("waiting")
                            elif c["state"] == "approve":
                                body += badge("approved")
                            elif c["state"] == "reject":
                                body += badge("denied" if c["step"] == "effect" else "rejected")
                            elif c["state"] == "waiting":
                                body += badge("expired")
                            else:
                                body += f'<p>{escape(c["state"])}</p>'
                            if c["step"] in {"patch", "pin"} and c["state"]=="approve":
                                body += '<p>Version pinned. <a href="/jobs">View schedule and runs</a></p>'
                            data = json.loads(c["checkpoint"])
                            if c["step"] == "plan":
                                data["connections"] = {n:n in engine.broker.connected() for n in HOSTS}
                                if data.get("reads") and data.get("writes"):
                                    body += (f'<p>This job will read {escape(str(data["reads"]))} and write '
                                             f'{escape(str(data["writes"]))}. How it combines records: '
                                             f'{escape(str(data.get("transform", "")))}. '
                                             f'It runs {escape(str(data.get("trigger", "")))}.</p>')
                                body += "<h3>Plan</h3><ul>"
                                for key in ("reads", "writes", "transform", "trigger", "language", "write approval"):
                                    if key in data:
                                        body += f"<li>{escape(key)}: {escape(str(data[key]))}</li>"
                                body += "</ul>"
                                if data.get("unclassified"):
                                    body += badge("failure") + details_block(data["unclassified"])
                                body += ("<h3>Grants</h3><ul>" + "".join(
                                    f"<li>{escape(str(e))}</li>" for e in data.get("effects", [])) + "</ul>"
                                    f'<p>Estimated cost ${escape(str(data.get("estimated cost", 0)))}</p>')
                            elif c["step"] in {"patch", "pin", "test"}:
                                m = data["manifest"]
                                # B-16: plain-language summary is the default
                                # view; the digest stays visible here because
                                # approving binds exactly that digest. All of
                                # the B-11 detail blocks move, unchanged,
                                # behind the Details disclosure.
                                body += "<h3>Summary</h3>" + manifest_summary(m)
                                body += f'<p class="mono">Manifest digest {escape(data["digest"])}</p>'
                                detail = (f'<h3>Plan</h3><p>{escape(m["name"])} · {escape(m["schedule"])} · '
                                         f'{escape(m["language"])} · Artifact <span class="mono">{escape(data["artifact_short"])}</span></p>'
                                         f'<p>{escape(m["completeness"])}</p>')
                                detail += ("<h3>Grants</h3><ul>" + "".join(
                                    f"<li>{escape(g)}</li>" for g in m["grants"]) + "</ul>"
                                    f"<p>Estimated cost ${escape(str(m.get('estimated_cost', 0)))}</p>")
                                detail += "<h3>Sample input/output</h3>"
                                for label, evidence in evidence_items(m["test_evidence"]):
                                    detail += (f"<h4>{escape(label)}</h4><p>Input</p>" + pre(evidence["input"])
                                             + "<p>Output</p>" + pre(evidence["output"]))
                                detail += "<h3>Reconciled counts</h3>" + "".join(
                                    f"<p>{escape(label)}: {counts_line(evidence['counts'])}</p>"
                                    for label, evidence in evidence_items(m["test_evidence"]))
                                if c["step"] == "patch":
                                    detail += "<h3>Manifest changes</h3>"+pre(data["delta"])
                                detail += (f'<h3>Exact manifest</h3><p class="mono">Manifest digest {escape(data["digest"])}</p>'
                                         + pre(m))
                                body += "<details><summary>Details</summary>" + detail + "</details>"
                                body += "<details><summary>Review code</summary>"+pre(data)+"</details>"
                            elif c["step"] == "effect":
                                # B-16: summary first (no <pre> before the
                                # Details pre — the suites read the effect
                                # rows from the first <pre> in the card).
                                body += "<h3>Summary</h3>" + effect_summary(data)
                                body += ("<details><summary>Details</summary>"
                                         f'<h3>Plan</h3><p>Operation <span class="mono">{escape(str(data.get("operation", "")))}</span></p>'
                                         "<h3>Sample input/output</h3>" + pre(data)
                                         + "<h3>Reconciled counts</h3><p>" + counts_line(data.get("counts", {})) + "</p>"
                                         + "</details>")
                            elif c["step"] == "first use":
                                hosts = data.get("confirm use of test connections", {})
                                body += ("<p>This step asks you to confirm the test connections before the job is built: "
                                         + ", ".join(f"{escape(str(n))} ({escape(str(h))})" for n, h in hosts.items())
                                         + ".</p>" + details_block(data))
                            else:
                                body += details_block(data)
                            if c["state"]=="waiting" and c["expiry"]>time.time():
                                if c["step"]=="first use" and set(engine.broker.connected())!=set(HOSTS):
                                    body += '<a href="/keys">Connect missing test keys</a>'
                                else:
                                    primary = "Approve & pin" if c["step"] in {"test", "patch", "pin"} else "Approve"
                                    body += self.form("resolve",f'<input type="hidden" name="id" value="{c["id"]}">'
                                        f'<button name="action" value="approve">{primary}</button>'
                                        '<button class="danger" name="action" value="reject">Reject</button>')
                                if c["step"] in {"plan", "test"}:
                                    body += self.form("resolve", f'<input type="hidden" name="id" value="{c["id"]}">'
                                        f'<input type="text" aria-label="Revised request" name="revision" value="{ASK}">'
                                        '<button class="secondary" name="action" value="change">Change plan</button>')
                            body += "</section>"
                self.display(body, route=route, health=health)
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
                elif self.path == "/remove" and scheduled is not None and data.get("confirm") == "yes":
                    engine.remove(int(data["job"]), data["pin"], data.get("creation_nonce"))
                elif self.path == "/connect":
                    engine.services()
                    engine.broker.connect(data["name"],data["host"])
                elif self.path == "/rotate":
                    engine.services()
                    if not callable(getattr(engine.broker, "rotate", None)):
                        raise ValueError("Key rotation is not available on this tenant's current runtime")
                    engine.broker.rotate(data["name"])
                elif self.path == "/revoke":
                    engine.services()
                    if not callable(getattr(engine.broker, "revoke", None)):
                        raise ValueError("Key revocation is not available on this tenant's current runtime")
                    engine.broker.revoke(data["name"])
                elif self.path == "/ask" and not offline:
                    engine.ask(data["ask"])
                elif self.path == "/resolve":
                    engine.resolve(data["id"],data["action"],data.get("revision",""))
                else:
                    return self.send_error(400)
                self.send_response(303)
                self.send_header("Location","/keys" if self.path in {"/connect","/rotate","/revoke"} else "/")
                self.end_headers()
            except (ValueError, KeyError, PermissionError) as exc:
                self.display("<aside>"+escape(str(exc))+"</aside>",409)

    return UI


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
