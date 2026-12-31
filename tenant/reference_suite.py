"""Exercise the four D-02 workloads against each closed synthetic connector pair."""
from contextlib import contextmanager
from html import unescape
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile

from acceptance import APP, until
from broker import ROWS
from database import connection
from drills import delivery, due, engine, sql, ui
from engine import init
from reference_connectors import PAIRS, SCHEMA, encode
from runtime import build, digest, environment
from watchdog import activate


INVOICE = dict(invoice="INV-7", payee="Supplier-9", currency="USD", amount_minor=2750)
COUNTS = dict(fetched=4, accepted=2, rejected=1, duplicates=1, committed=2)
NAMES = ("Scheduled contact sync", "Webhook contact sync", "Polling contact changes", "Stage invoice draft")


def prepare(e, number, hosts, artifacts, cache, *, encode_source=encode):
    """Fixture author. Preview and promote through the same verified pin and card transitions."""
    source = {3: "changes", 4: "invoices"}.get(number, "contacts")
    target = "invoice-drafts" if number == 4 else "contacts"
    source_rows = list(ROWS)
    if number == 3:
        source_rows.append(dict(id="5", email="c@example.test", updated_at="2026-01-05"))
    if number == 4:
        source_rows = [INVOICE, dict(INVOICE, invoice="INV-8", amount_minor=0)]
    with connection(e.broker.fixture) as db:
        db.executescript(SCHEMA)
        db.executemany("INSERT INTO source_rows VALUES (?,?,?,?)",
                       [(hosts["crm"],source,i,json.dumps(encode_source(hosts["crm"],row)))
                        for i,row in enumerate(source_rows,1)])
        db.execute("INSERT INTO totals VALUES (?,?,?)", (hosts["crm"],source,len(source_rows)))
    operation = ("stage " if number == 4 else "upsert ") + hosts["warehouse"] + "/" + target
    manifest = dict(**artifacts, name=NAMES[number-1], input=source, output=target,
                    write_operation=operation, runtime=environment(), connections=hosts,
                    schedule="webhook" if number == 2 else "every 3600s", schedule_seconds=3600,
                    language="Go / WASI", completeness="Declared source count reconciled before commit",
                    estimated_cost=0, grants=["read "+hosts["crm"]+"/"+source,
                                              ("once " if number == 4 else "")+operation])
    return preview_and_pin(e, manifest, cache)


def preview_and_pin(e, manifest, cache, *, read_only=False):
    """Share the build lane and both owner decisions with library fixtures."""
    for role, host in manifest["connections"].items():
        e.broker.connect_reference(role, host)
    for field in ("source", "artifact", "dependencies"):
        shutil.copyfile(cache/manifest[field], e.objects/manifest[field])
    with e.tx() as db:
        job = db.execute("INSERT INTO jobs(state,schedule) VALUES ('draft',?)",(manifest["schedule"],)).lastrowid
    with e.broker.session("build", job, manifest["artifact"], manifest["grants"]) as (identity, refs):
        batch = e.read_batch(manifest,identity,refs)
        rows, counts = e.host.run(e.objects,manifest["artifact"],batch,refs,manifest["input"])
        receipt = e.write_batch(manifest,identity,refs,rows)
        assert bool(rows) != read_only and receipt["committed"] == counts["accepted"]
        manifest["test_evidence"] = {"source":batch["rows"],"output":rows,"counts":counts}
    pin = digest(manifest)
    with e.tx() as db:
        db.execute("UPDATE jobs SET state='tested' WHERE id=?", (job,))
        db.execute("INSERT INTO versions VALUES (?,?)", (pin,json.dumps(manifest)))
        card = e.card(db,job,"test",dict(manifest=manifest,digest=pin,replaces=None,
                                         artifact_short=manifest["artifact"][:12]))
    e.resolve(e.resolve(card,"approve"),"approve")
    assert sql(e.root,"SELECT pin,state FROM jobs") == [(pin,"live")]
    assert destination(e,"SELECT count(*) FROM effects") == [(0,)]
    return manifest, pin


def destination(e, statement, args=()):
    return sql(e.root, statement, args, "fixtures.db")


def runs(e):
    return [(status,json.loads(raw) if raw else None)
            for status,raw in sql(e.root,"SELECT status,counts FROM runs ORDER BY occurrence")]


def wire_writes(e):
    return destination(e,"SELECT origin,path,body FROM requests WHERE method='POST' AND preview=0 ORDER BY rowid")


def verify_contacts(e, m, ids):
    expected = {row["id"]: dict(name="",**row) for row in ROWS}
    expected["5"] = dict(name="",id="5",email="c@example.test",updated_at="2026-01-05")
    host = m["connections"]["warehouse"]
    rows = []
    for origin, path, raw in wire_writes(e):
        assert (origin,path) == (host,"/contacts")
        for wire in json.loads(raw):
            fields = {"id","email","name","updated_at"} if host == "quartz.test" else {
                "reference","mailbox","display_name","modified"}
            assert set(wire) == fields
            rows.append(wire)
    assert rows == [encode(host, expected[key]) for key in ids]
    assert destination(e,"SELECT count(*) FROM effects") == [(len(ids),)]


def scheduled(e, authority, m, pin, *, check_contacts=verify_contacts):
    due(e.root,1)
    e.dispatch()
    assert runs(e) == [("complete",COUNTS)]
    check_contacts(e,m,["2","3"])
    watermark = sql(e.root,"SELECT watermark FROM jobs")
    destination(e,"UPDATE totals SET expected=5")
    due(e.root,1)
    e.dispatch()
    assert runs(e)[-1] == ("completeness discrepancy", {"fetched":4,"expected":5})
    assert sql(e.root,"SELECT state,watermark FROM jobs") == [("paused","2026-01-03")]
    assert watermark == [("2026-01-03",)]
    check_contacts(e,m,["2","3"])
    return f"{COUNTS}; missing fifth row paused the job at {watermark[0][0]}"


def webhook(e, authority, m, pin, *, check_contacts=verify_contacts, expected_counts=COUNTS):
    e.dispatch()
    assert not runs(e) and sql(e.root,"SELECT next FROM jobs") == [(None,)]
    with ui(e.root, authority) as request:
        form = delivery(e.root,"contacts-changed")
        def send(body):
            return request("/webhook",body,identity="")[0]
        assert send(dict(form,signature="invalid")) == 409
        assert send(form) == 202
        assert sql(e.root,"SELECT pin,claimed FROM inbox") == [(pin,None)]
        assert send(form) == 409
    e.dispatch()
    e.dispatch()
    assert runs(e) == [("complete",expected_counts)]
    check_contacts(e,m,["2","3"])
    return f"{expected_counts}; invalid signature 409, accepted 202, duplicate 409, one pinned run"


def polling(e, authority, m, pin, *, check_contacts=verify_contacts):
    def checkpoints():
        return sql(e.root,"SELECT cursor,receipts FROM run_receipts ORDER BY occurrence")
    def worker_pid(supervisor):
        children = Path(f"/proc/{supervisor.pid}/task/{supervisor.pid}/children").read_text().split()
        return int(children[0]) if children else None
    # A manual poll holds the cursor until the owner decides or the card expires.
    e.enqueue(1,"manual-poll","manual")
    e.dispatch()
    [(card,)] = sql(e.root,"SELECT id FROM cards WHERE step='effect'")
    proc = subprocess.Popen([sys.executable,"-B",APP,"watchdog",e.root,"--authority",authority,"--synthetic-directory"])
    try:
        until((e.root/"worker-alive").exists)
        assert sql(e.root,"SELECT state FROM cards WHERE id=?", (card,)) == [("waiting",)]
        assert sql(e.root,"SELECT status FROM runs") == [("awaiting approval",)]
        assert not sql(e.root,"SELECT id FROM dispatchable_jobs")
        sql(e.root,"UPDATE cards SET expiry=0 WHERE id=?", (card,))
        until(lambda: sql(e.root,"SELECT status FROM runs") == [("expired",)])
        assert sql(e.root,"SELECT state FROM cards WHERE id=?", (card,)) == [("expired",)]
        assert sql(e.root,"SELECT id,watermark FROM dispatchable_jobs") == [(1,None)]
        assert not sql(e.root,"SELECT * FROM pending") and not checkpoints() and not wire_writes(e)
        try:
            e.resolve(card,"approve")
        except ValueError as error:
            assert str(error) == "Decision expired or already consumed"
        else:
            raise AssertionError("Expired approval accepted")
        due(e.root,1)
        until(lambda: len(checkpoints()) == 1)
        assert checkpoints()[0][0] == 2 and sql(e.root,"SELECT watermark FROM jobs") == [(2,)]
        check_contacts(e,m,["2"])
        original = worker_pid(proc)
        os.kill(original,signal.SIGKILL)
        until(lambda: worker_pid(proc) not in (None,original))
        for pages in (2,3,4):
            due(e.root,1)
            until(lambda: len(checkpoints()) == pages)
    finally:
        proc.terminate()
        proc.wait(timeout=15)
    saved = checkpoints()
    assert [c for c,_ in saved] == [2,4,5,5] and sql(e.root,"SELECT watermark FROM jobs") == [(5,)]
    reads = destination(e,"SELECT path FROM requests WHERE method='GET' AND preview=0 ORDER BY rowid")
    assert reads == [(f"/changes?after={cursor}",) for cursor in (0,0,2,4,5)]
    receipts = [rid for _,raw in saved for rid in json.loads(raw)]
    assert len(receipts) == len(set(receipts)) == 3
    assert set(receipts) == {key for key, in destination(e,"SELECT business_key FROM effects")}
    check_contacts(e,m,["2","3","5"])
    history = runs(e)
    [expired] = [counts for status, counts in history if status == "expired"]
    assert expired["committed"] == 0
    totals = [counts for status, counts in history if status == "complete"]
    assert len(history) == len(totals) + 1
    assert [(c["fetched"],c["accepted"],c["rejected"],c["duplicates"],c["committed"]) for c in totals] == [
        (2,1,0,1,1),(2,1,1,0,1),(1,1,0,0,1),(0,0,0,0,0)]
    combined = {key: sum(page[key] for page in totals) for key in COUNTS}
    return (f"{combined}; idle worker expired manual poll without advancing cursor; worker killed after cursor 2; "
            "restart read after 2, 4, 5; three unique writes and matching receipts; final poll empty")


@contextmanager
def refused():
    try:
        yield
    except PermissionError:
        return
    raise AssertionError("Broker allowed an out-of-scope effect")


def money(e, authority, m, pin):
    host = m["connections"]["warehouse"]
    operation = m["write_operation"]
    def waiting():
        card, raw = sql(e.root,"SELECT id,checkpoint FROM cards WHERE step='effect' AND state='waiting'")[0]
        data = json.loads(raw)
        assert data["operation"] == operation and data["rows"] == [INVOICE]
        return card
    # Exercise permitted standing write and same-origin denials at the egress boundary.
    with e.broker.session("dispatch",1,pin,[f"upsert {host}/contacts",operation]) as (identity, refs):
        def attempt(method, resource, rows):
            return e.broker.request(identity,refs["warehouse"],host,method,rows,resource=resource)
        control = dict(id="control",email="control@example.test",updated_at="2026-01-01")
        assert attempt("POST","contacts",[control])["committed"] == 1
        for method, resource in (("POST","invoice-drafts"),("POST","payments"),
                                 ("DELETE","contacts"),("POST","sends")):
            with refused():
                attempt(method,resource,[INVOICE])
    control_writes = [(host,"/contacts",json.dumps([encode(host,control)]))]
    assert wire_writes(e) == control_writes
    def try_once(card, rows):
        with e.broker.session("dispatch",1,pin,m["grants"],once=card) as (identity,refs):
            e.write_batch(m,identity,refs,rows)
    with ui(e.root,authority) as request:
        csrf = re.search('name="csrf" value="([^"]+)"',request("/")[1])[1]
        def decision(card, action):
            return request("/resolve",dict(csrf=csrf,id=card,action=action))[0]
        due(e.root,1)
        e.dispatch()
        declined = waiting()
        assert decision(declined,"reject") == 303
        with refused():
            try_once(declined,[INVOICE])
        e.dispatch()
        assert runs(e)[-1][0] == "rejected" and wire_writes(e) == control_writes
        due(e.root,1)
        e.dispatch()
        card = waiting()
        screen = unescape(request("/")[1])
        section, = [part for part in screen.split("<section>") if f'value="{card}"' in part]
        assert json.loads(re.search(r"<pre>(.*?)</pre>",section,re.S)[1])["rows"] == [INVOICE]
        assert operation in section
        with refused():
            try_once(card,[INVOICE])
        assert runs(e)[-1][0] == "awaiting approval" and wire_writes(e) == control_writes
        assert decision(card,"approve") == 303 and decision(card,"approve") == 409
        assert sql(e.root,"SELECT card FROM pending") == [(card,)]
        for change in (dict(amount_minor=2751),dict(payee="Supplier-10")):
            with refused():
                try_once(card,[dict(INVOICE,**change)])
        assert wire_writes(e) == control_writes
        e.dispatch()
        assert not sql(e.root,"SELECT * FROM pending")
        assert sql(e.root,"SELECT state FROM cards WHERE id=?", (card,)) == [("spent",)]
        with refused():
            try_once(card,[INVOICE])
        e.dispatch()
    counts = dict(fetched=2,accepted=1,rejected=1,duplicates=0,committed=1)
    assert runs(e) == [("rejected",dict(counts,committed=0)), ("complete",counts)]
    assert wire_writes(e) == control_writes + [(host,"/invoice-drafts",json.dumps([encode(host,INVOICE)]))]
    assert destination(e,"SELECT resource,count(*) FROM effects GROUP BY resource ORDER BY resource") == [
        ("contacts",1),("invoice-drafts",1)]
    return f"{counts}; rejection wrote 0; one exact USD 27.50 draft; altered amount/payee and replay denied"


PROBES = (scheduled, webhook, polling, money)


def main():
    if not __debug__:
        sys.exit("Run with Python assertions enabled")
    os.umask(0o077)
    if any(len({pair[role] for pair in PAIRS.values()}) < 2 for role in ("crm", "warehouse")):
        raise ValueError("Each workload requires two independent fixture pairs")
    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder)
        cache = base/"objects"
        cache.mkdir()
        artifacts = {kind:build(cache,False,lambda _:None,kind) for kind in ("contacts","invoices")}
        for number, probe in enumerate(PROBES,1):
            for label, hosts in PAIRS.items():
                with tempfile.TemporaryDirectory(dir=base) as case:
                    root, authority = Path(case)/"tenant", Path(case)/"authority"
                    init(root,3600)
                    activate(root,authority)
                    with engine(root) as e:
                        m, pin = prepare(e,number,hosts,artifacts["invoices" if number==4 else "contacts"],cache)
                        detail = probe(e,authority,m,pin)
                        assert sql(root,"SELECT DISTINCT pin,artifact,cost FROM runs") == [(pin,m["artifact"],0)]
                        assert sql(root,"SELECT calls FROM model_meter") == [(0,)]
                        assert sql(root,"SELECT wakes FROM tenant") == [(0,)]
                        print(f"PASS #{number} {NAMES[number-1]} | {label} | {detail}",flush=True)
    print(f"4/4 workloads passed on {len(PAIRS)} pairs each")


if __name__ == "__main__":
    main()
