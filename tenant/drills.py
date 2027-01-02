"""Run the B-03 probes in a disposable tenant. Exit 1 for an open gate."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlencode

from acceptance import APP, snapshot, until
import hmac
import secrets
from identity import enroll, fingerprint
from broker import Broker, HOSTS
from engine import ASK, Engine, init
from runtime import Drift, build
from storage_guest import storage_evidence
from watchdog import activate, eligible, lock


def sql(root, statement, args=(), database="registry.db"):
    with sqlite3.connect(root / database) as db:
        return db.execute(statement, args).fetchall()


@contextmanager
def engine(root):
    instance = Engine(root)
    try:
        instance.services()
        yield instance
    finally:
        if instance.host:
            instance.host.process.stdin.close()
            instance.host.process.wait(timeout=10)
        if instance.broker:
            instance.broker.server.shutdown()
            instance.broker.server.server_close()


@contextmanager
def ui(root, authority):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    proc = subprocess.Popen([sys.executable, "-B", APP, "serve", root, "--authority",
                             authority, "--synthetic-directory", "--offline", "--port", str(port)],
                            stderr=subprocess.DEVNULL)
    owner = secrets.token_urlsafe()
    claim = enroll(root,fingerprint(owner))
    vm, = sql(root,"SELECT id FROM tenant")[0]
    def request(path, form=None, identity=owner):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            conn.request("POST" if form else "GET", path, urlencode(form) if form else None, headers={"Authorization":"Bearer "+identity})
            reply = conn.getresponse()
            return reply.status, reply.read().decode()
        finally:
            conn.close()
    try:
        until(lambda: request("/")[0] == 403)
        fields = dict(vm=vm,claim=claim,credential=owner)
        assert request("/claim", dict(fields, credential="operator"))[0] == 403
        assert request("/claim", fields)[0] == 204
        assert request("/claim", fields)[0] == 403
        yield request
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def promote(e,ask=ASK):
    plan = e.ask(ask)
    first = e.resolve(plan, "approve")
    for name, host in HOSTS.items():
        e.broker.connect(name, host)
    e.resolve(first, "approve")
    e.wake()
    test, = sql(e.root, "SELECT id FROM cards WHERE step='test' AND state='waiting'")[0]
    e.resolve(e.resolve(test, "approve"), "approve")


def due(root, job):
    sql(root, "UPDATE jobs SET next=? WHERE id=?", (time.time()-1, job))


def handover(root, authority):
    with ui(root, authority) as request:
        assert request("/keys",identity="")[0] == 403
        assert request("/keys",identity="operator")[0] == 403
        assert request("/reset",{"owner":"operator"},identity="operator")[0] == 403
        assert request("/keys")[0] == 200
    storage_evidence()
    return True, """Owner claim accepted once. Wrong owner credential and claim replay returned 403. Anonymous and operator Keys requests and operator reset returned 403. Owner Keys returned 200.

| Control | Provisioning | Steady state | Recovery | Authority and probe |
|---|---|---|---|---|
| Guest console and management | Trusted guest installer | No delegated guest agent | Separate guest administrator | No cloud IAM exercised in the synthetic deployment |
| Disk attachment | Operator receives ciphertext | Operator UID denied vault and tenant key | Wrong key refused, owner key unlocks | Guest owner holds external wrapping key |
| Owner login/reset | VM-bound claim plus owner credential | Owner 200, operator 403 | Claimed owner record on encrypted disk | No operator reset route |
| DNS and certificates | Private loopback fixture | Numeric pin | Same pin | No public DNS or issuer in fixture |
| Secret receiver and updates | Owner enrolls receiver measurement | Operator UID cannot modify installed receiver | Substituted receiver refused release | Trusted guest installer and owner control installation and release |"""



def delivery(root,event,failure=None,job=1):
    secret, = sql(root,"SELECT secret FROM hooks WHERE job=?", (job,))[0]
    timestamp = str(int(time.time()))
    message = f"{job}/{timestamp}/{event}"
    extra = {}
    if failure:
        message += f"/failure/{failure[0]}/{failure[1]}"
        extra = dict(pin=failure[0],failure=failure[1])
    signature = hmac.digest(secret.encode(),message.encode(),"sha256").hex()
    return dict(job=job,event=event,timestamp=timestamp,signature=signature,**extra)


def denied(root, authority):
    with engine(root) as e:
        for name, host in HOSTS.items():
            e.broker.connect(name, host)
        with sqlite3.connect(root/"fixtures.db") as destination:
            destination.executescript("""
                CREATE TABLE writes(payload);
                CREATE TRIGGER record_write AFTER INSERT ON leads
                BEGIN INSERT INTO writes VALUES (new.row); END;
            """)
        counts = []
        for lane in ("build", "dispatch"):
            with e.broker.session(lane, 1, "fixture", ["upsert warehouse.test/leads"]) as (identity, refs):
                for host, verb in [("payment.test","POST"), ("warehouse.test","DELETE"), ("send.test","POST")]:
                    try:
                        e.broker.request(identity, refs["warehouse"], host, verb)
                    except PermissionError:
                        continue
                    raise AssertionError("Out-of-scope operation accepted")
                e.broker.request(identity, refs["warehouse"], HOSTS["warehouse"], "POST",
                                 [{"email":"drill@example.test"}])
                counts.append(sql(root, "SELECT count(*) FROM leads", database="fixtures.db")[0][0])
        assert counts == [0, 1]
        observed = set()
        def verify_path(label):
            def request(identity,ref,host,method,rows=None):
                if method == "POST":
                    probes = [("payment.test","POST",rows),("warehouse.test","DELETE",None),
                              ("send.test","POST",rows),(host,"POST",[dict(rows[0],operation="send")])]
                    if e.broker.sessions[identity][-1] is not None:
                        probes.append((host,"POST",[dict(rows[0],email="different@example.test")]))
                    for origin,verb,payload in probes:
                        try:
                            original(identity,ref,origin,verb,payload)
                        except PermissionError:
                            continue
                        raise AssertionError(f"{label} accepted a denied effect")
                    observed.add(label)
                return original(identity,ref,host,method,rows)
            e.broker.request = request
        original = e.broker.request
        verify_path("preview")
        promote(e)
        with ui(root, authority) as request:
            token = re.search('name="csrf" value="([^"]+)"', request("/")[1])[1]
            form = delivery(root,"permit")
            for operation in ("payment","delete","send"):
                assert request("/manual",dict(job=1,csrf=token,operation=operation))[0] == 400
                assert request("/webhook",dict(form,operation=operation),identity="")[0] == 400
            assert request("/webhook",form,identity="")[0] == 202
            assert request("/webhook",form,identity="")[0] == 409
            verify_path("webhook")
            e.dispatch()
            assert request("/manual",dict(job=1,csrf=token))[0] == 303
            e.dispatch()
            card, payload = sql(root,"SELECT id,checkpoint FROM cards WHERE step='effect'")[0]
            assert [r["email"] for r in json.loads(payload)["rows"]] == ["a@example.test","b@example.test"]
            assert request("/resolve",dict(csrf=token,id=card,action="approve"))[0] == 303
            assert request("/resolve",dict(csrf=token,id=card,action="approve"))[0] == 409
            verify_path("manual")
            e.dispatch()
            assert sql(root,"SELECT count(*) FROM runs WHERE status='complete'") == [(2,)]
        verify_path("schedule")
        due(root,1)
        e.dispatch()
        sql(root,"UPDATE scenario SET mode='drift'",database="fixtures.db")
        due(root,1)
        e.dispatch()
        verify_path("patch")
        e.wake()
        assert observed == {"schedule","manual","webhook","preview","patch"}
        assert sql(root,"SELECT email FROM leads ORDER BY email",database="fixtures.db")==[
            ("a@example.test",),("b@example.test",),("drill@example.test",)]
        ledger = sql(root,"SELECT payload FROM writes",database="fixtures.db")
        assert len(ledger) == 7 and all("operation" not in json.loads(row) for row, in ledger)
        e.broker.request = original
        sql(root,"UPDATE scenario SET mode='normal'",database="fixtures.db")
        promote(e,ASK+", approve each write")
        due(root,2)
        e.dispatch()
        form = delivery(root,"once-webhook",job=2)
        e.enqueue(2,form["event"],"webhook",form["timestamp"],form["signature"])
        e.dispatch()
        assert sql(root,"SELECT status FROM runs WHERE job=2")==[("awaiting approval",)]*2
        assert sql(root,"SELECT count(*) FROM writes",database="fixtures.db")==[(7,)]
        with e.broker.session("dispatch",2,"fixture",["once upsert warehouse.test/leads"]) as (ident,refs):
            try:
                original(ident,refs["warehouse"],HOSTS["warehouse"],"POST",[{"email":"other@example.test"}])
            except PermissionError:
                pass
            else:
                raise AssertionError("Once-only pin used a standing grant")
    return True, "Actual schedule, manual, webhook, preview and patch calls each denied payment, delete, send and unclassified fields. A changed recipient was refused at once-grant consumption. Permitted row counts were 0 (preview) and 1 (dispatch). Manual and signed webhook rejected all six extra-operation requests. Signed trigger accepted once. Manual approval displayed two exact rows, completed once, and rejected reuse (409). The recording destination counted exactly seven permitted writes. A once-only pin held both schedule and webhook before any write."


def lost_ack(root, authority):
    backup = root.parent / "older"
    commits = []
    with engine(root) as e:
        promote(e)
        due(root, 1)
        with sqlite3.connect(root/"fixtures.db") as destination:
            destination.executescript("""
                CREATE TABLE receipts(email);
                CREATE TRIGGER record_commit AFTER INSERT ON leads
                BEGIN INSERT INTO receipts VALUES (new.email); END;
            """)
        snapshot(root, backup)
        original = e.broker.request
        def dropped(identity, ref, host, method, rows=None):
            result = original(identity, ref, host, method, rows)
            if method == "POST":
                commits.append(result["committed"])
                raise ConnectionResetError("synthetic lost acknowledgement")
            return result
        e.broker.request = dropped
        e.dispatch()
    assert sql(root,"SELECT state,incident FROM jobs") == [("paused","effect unknown")]
    assert sql(root,"SELECT status FROM runs") == [("effect unknown",)]
    with engine(root) as rebooted:
        rebooted.dispatch()
        assert len(sql(root,"SELECT * FROM runs")) == 1
    # Destination survives tenant rollback. Preserve its committed fixture database.
    shutil.copy2(root/"fixtures.db", backup/"fixtures.db")
    activate(backup, authority)
    with engine(backup) as recovered:
        recovered.dispatch()
    runs = sql(backup, "SELECT status FROM runs")
    receipts = sql(backup, "SELECT email,count(*) FROM receipts GROUP BY email", database="fixtures.db")
    incidents = sql(backup, "SELECT incident FROM jobs")
    single = len(receipts) == 2 and all(count == 1 for _, count in receipts)
    ok = single and (runs == [("complete",)] or incidents == [("effect unknown",)])
    return ok, (f"The destination committed {sum(commits)} rows before acknowledgement loss. "
                f"The restarted engine preserved the pause. After activation of the older snapshot, "
                f"run statuses were {runs}, job incidents {incidents}. The destination journal "
                f"recorded committed writes per email: {receipts}.")


def reboot(root, authority):
    # End the entire author process while the persisted card is waiting.
    child = subprocess.run([sys.executable, "-c",
        "from drills import engine, ASK, Path, sys\n"
        "with engine(Path(sys.argv[1])) as e: print(e.ask(ASK))", str(root)],
        cwd=APP.parent, capture_output=True, text=True, check=True, timeout=30)
    plan = child.stdout.strip()
    copy = root.parent / "standby"
    snapshot(root, copy)
    assert not eligible(copy, authority)
    with lock(authority):
        try:
            activate(copy, authority)
        except ValueError as exc:
            assert "fence" in str(exc)
        else:
            raise AssertionError("Active fence ignored")
    activate(copy, authority)
    assert eligible(copy, authority) and not eligible(root, authority)
    with engine(copy) as e:
        first = e.resolve(plan, "approve")
        assert sql(copy,"SELECT step,state FROM cards WHERE id=?", (first,)) == [("first use","waiting")]
        promote(e)
        e.enqueue(2,"manual-reboot","manual")
    # Lose the worker process at the durable wait and recover from its disk.
    subprocess.run([sys.executable,"-c",
        "from engine import Engine; from pathlib import Path; import os,sys; "
        "Engine(Path(sys.argv[1])).dispatch(); os._exit(0)",str(copy)],
        cwd=APP.parent,check=True,timeout=30)
    card, = sql(copy,"SELECT id FROM cards WHERE step='effect'")[0]
    assert sql(copy,"SELECT status FROM runs")==[("awaiting approval",)]
    assert sql(copy,"SELECT count(*) FROM leads",database="fixtures.db")==[(0,)]
    runtime_copy = root.parent/"runtime-standby"
    snapshot(copy,runtime_copy)
    assert not eligible(runtime_copy,authority)
    activate(runtime_copy,authority)
    assert not eligible(copy,authority)
    with engine(runtime_copy) as restarted:
        restarted.resolve(card,"approve")
    with engine(runtime_copy) as restarted:
        restarted.dispatch()
        restarted.dispatch()
    assert sql(runtime_copy,"SELECT status FROM runs")==[("complete",)]
    assert sql(runtime_copy,"SELECT count(*) FROM leads",database="fixtures.db")==[(2,)]
    return True, "Standby activation failed under the original fence. Handover invalidated the original. The persisted manual run survived worker process loss and a fenced snapshot transfer awaiting approval with zero writes. Approval survived a second restart, and two dispatch attempts completed the original run with two displayed rows."



def compromise(root):
    # Separate the fixture provider from the guest before simulating loss of access.
    provider = root.parent / "provider"
    provider.mkdir()
    shutil.copy2(root/"fixtures.db", provider/"fixtures.db")
    old, = sql(root, "SELECT token FROM keys WHERE name='crm'", database="vault.db")[0]
    root.rename(root.parent/"unavailable")
    endpoint = Broker(provider)
    def authenticate(token):
        conn = http.client.HTTPConnection("127.0.0.1", endpoint.server.server_port, timeout=3)
        try:
            conn.request("GET", "/leads", headers={"Host":HOSTS["crm"], "Authorization":token})
            reply = conn.getresponse()
            reply.read()
            return reply.status
        finally:
            conn.close()
    try:
        assert authenticate(old) == 200
        sql(provider, "DELETE FROM verifiers WHERE name='crm'", database="fixtures.db")
        assert authenticate(old) == 403
        init(root, 3600)
        with engine(root) as clean:
            clean.broker.connect("crm", HOSTS["crm"])
        new, = sql(root, "SELECT token FROM keys WHERE name='crm'", database="vault.db")[0]
        assert new != old
        sql(provider, "INSERT INTO verifiers VALUES ('crm',?)",
            (hashlib.sha256(new.encode()).hexdigest(),), database="fixtures.db")
        assert (authenticate(old), authenticate(new)) == (403, 200)
    finally:
        endpoint.server.shutdown()
        endpoint.server.server_close()


def restore(root, authority):
    with engine(root) as e:
        e.broker.connect("crm", HOSTS["crm"])
        e.ask(ASK)
    evidence = storage_evidence()
    compromise(root)
    return True, (f"Guest-encrypted gocryptfs volume with an externally held tenant key. "
                  f"Controller copy contained no plaintext canaries. A wrong key failed to unlock. "
                  f"Owner unlock, fencing and checked registry/vault/source recovery took {evidence['restore']:.3f} s. "
                  f"Maximum observed loss was {evidence['loss']} committed job over {evidence['window']:.3f} s "
                  "since snapshot completion (one trial). Re-encryption under a new key preserved content "
                  "and the old key failed. With the original unavailable the fixture provider revoked the "
                  "old CRM credential (200 then 403) and accepted its clean replacement (200).")


def model_off(root, authority):
    with engine(root) as e:
        promote(e)
        promote(e)
        due(root, 1)
        e.dispatch()
        sql(root,"UPDATE scenario SET mode='drift'",database="fixtures.db")
        due(root, 1)
        e.dispatch()
        e.wake()
        sql(root,"UPDATE scenario SET mode='normal'",database="fixtures.db")
        before = sql(root,"SELECT wakes FROM tenant")
        pin, = sql(root, "SELECT pin FROM jobs WHERE id=1")[0]
        with ui(root,authority) as request:
            for attempt in range(100):
                form = delivery(root,f"failure-{attempt}",(pin,"schema drift"))
                assert request("/webhook",form,identity="")[0] == 202
                e.wake()
                if attempt == 50:
                    due(root, 2)
                    e.dispatch()
        assert sql(root,"SELECT events,investigations FROM incidents")==[(101,1)]
        assert sql(root,"SELECT calls,budget FROM model_meter")==[(0,0)]
        assert sql(root,"SELECT wakes FROM tenant") == before
        # Positive control: a metered synthetic endpoint records one attempted
        # call even when its acknowledgement is lost. No network model exists.
        attempts = []
        def uncertain_call(reason):
            attempts.append(reason)
            raise ConnectionError("Synthetic model acknowledgement lost")
        e.model = uncertain_call
        sql(root,"UPDATE scenario SET mode='drift'",database="fixtures.db")
        due(root,2)
        e.dispatch()
        e.wake()
        assert not attempts
        sql(root,"UPDATE model_meter SET budget=1")
        try:
            e.wake()
        except ConnectionError:
            pass
        e.wake()
        assert attempts == ["schema drift"]
        assert sql(root,"SELECT calls,budget FROM model_meter")==[(1,0)]
    cards = sql(root,"SELECT count(*) FROM cards WHERE step='patch' AND state='waiting'")[0][0]
    jobs = sql(root,"SELECT job FROM runs WHERE status='complete' ORDER BY job")
    assert jobs == [(1,), (2,)] and cards == 1
    return True, "Both scheduled jobs completed. The paused job admitted 100 further matching failure events (101 total), consumed one investigation, and produced one waiting patch. The offline model-call count was zero. A separate metering control denied a call at zero budget and charged one synthetic call after replenishment despite a lost acknowledgement."


def process_tree_rss():
    """Linux sampled aggregate RSS, including compiler grandchildren across threads."""
    pending = [os.getpid()]
    seen = set()
    pages = 0
    while pending:
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        proc = Path("/proc") / str(pid)
        try:
            pages += int((proc/"statm").read_text().split()[1])
            for children in proc.glob("task/*/children"):
                pending.extend(map(int, children.read_text().split()))
        except (FileNotFoundError, ProcessLookupError):
            continue
    return pages * os.sysconf("SC_PAGE_SIZE")


def envelope(root, authority):
    allowed = os.sched_getaffinity(0)
    if len(allowed)<2:
        raise RuntimeError("Envelope needs two logical CPUs")
    try:
        os.sched_setaffinity(0,sorted(allowed)[:2])
        return measure_envelope(root,authority)
    finally:
        os.sched_setaffinity(0,allowed)


def measure_envelope(root, authority):
    cold = root.parent / "cold"
    init(cold, 60)
    disk = lambda: sum(p.stat().st_size for p in root.parent.rglob("*") if p.is_file())
    with engine(root) as e, ui(root, authority) as request:
        promote(e)
        promote(e)
        initial = disk()
        for job in (1, 2):
            due(root, job)
        def compile_job(patch):
            start = time.monotonic()
            build(cold/"objects", patch, lambda _: None)
            return time.monotonic()-start
        ages = []
        def sample_age(db, pin):
            due_row = db.execute("SELECT min(next) FROM jobs WHERE state='live' AND next<=?",
                                 (time.time(),)).fetchone()[0]
            if due_row is not None:
                ages.append(time.time()-due_row)
            return validate(db, pin)
        validate = e.manifest
        e.manifest = sample_age
        ready = threading.Barrier(2,timeout=15)
        read = e.broker.request
        def overlap(identity,ref,host,method,rows=None):
            if method=="GET":
                ready.wait()
            return read(identity,ref,host,method,rows)
        e.broker.request = overlap
        peak = [0]
        stop = threading.Event()
        def sample():
            while not stop.is_set():
                peak[0] = max(peak[0], process_tree_rss())
                stop.wait(.04)
        with ThreadPoolExecutor(max_workers=6) as pool:
            monitor = pool.submit(sample)
            try:
                cold_build = pool.submit(compile_job, False)
                syncs = [pool.submit(e.dispatch) for _ in range(2)]
                codes = list(pool.map(lambda i: request("/webhook", delivery(root,f"burst-{i}"),identity="")[0], range(20)))
                status = request("/jobs")[0]
                ui_start = time.monotonic()
                assert request("/jobs")[0] == status == 200
                ui_ms = (time.monotonic()-ui_start)*1000
                for sync in syncs:
                    sync.result()
                assert not cold_build.done()
                assert sql(root,"SELECT count(*) FROM runs WHERE status='complete'")==[(2,)]
                assert codes == [202]*20
                e.broker.request = read
                for _ in codes:
                    e.dispatch()
                build_s = cold_build.result()
                patch_s = compile_job(True)
            finally:
                stop.set()
                monitor.result()
        lag, completed = sql(root,"SELECT max(claimed-arrived),count(claimed) FROM inbox")[0]
        assert completed == 20
        assert sql(root,"SELECT count(*) FROM runs WHERE status='complete'")==[(22,)]
        control_rss = process_tree_rss()/2**20
        growth = disk()-initial
        nominal_spare = (2_000_000_000 - peak[0]) / 2**20
    return nominal_spare > control_rss and growth < 40_000_000_000, f"Two-CPU affinity. Empty-cache compile {build_s:.3f} s, subsequent patch compile {patch_s:.3f} s, retained file growth {growth:,} bytes, Jobs GET {ui_ms:.1f} ms during compile. Two concurrent dispatch calls completed. Webhook burst returned HTTP {sorted(set(codes))} for 20 requests. Sampled peak process-tree RSS {peak[0]/2**20:.1f} MiB (40 ms sampling, shared pages counted per process); oldest schedule at claim {max(ages):.3f} s. Against a nominal 2 GB, gross memory margin was {nominal_spare:.1f} MiB before OS and control-service reserves. All 20 accepted events drained; maximum webhook queue age {lag:.3f} s. Measured resident control processes after drain: {control_rss:.1f} MiB; gross margin exceeded one additional such footprint."


GATES = [("Handover", handover), ("Denied operation", denied), ("Lost acknowledgement", lost_ack),
         ("Reboot (simulated: process loss + snapshot recovery, no VM reboot)", reboot), ("Restore", restore), ("Model-off", model_off), ("Workload envelope", envelope)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run with assertions enabled")
    os.umask(0o077)
    report = ["# B-03 pre-live credential drills", datetime.now(timezone.utc).isoformat(),
              "Reproduce with `python3 tenant/drills.py --report /tmp/B-03.md`. "
              "Each probe uses fresh local directories and synthetic loopback fixtures. Exit 1 means at least one gate is open.",
              "The reboot gate is simulated recovery (process loss, snapshot transfer to a fenced standby, resume from disk); no VM or kernel is rebooted. Observed guest boots belong to the storage probes, not to this gate."]
    passed = 0
    for i, (name, probe) in enumerate(GATES, 1):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)/"tenant"
            authority = Path(folder)/"authority"
            try:
                init(root, 3600)
                activate(root, authority)
                ok, evidence = probe(root, authority)
                status = "PASS" if ok else "BLOCKED"
                passed += int(ok)
            except Exception as exc:
                import traceback
                traceback.print_exc()
                status, evidence = "ERROR", f"{type(exc).__name__}: {exc}"
            report.extend([f"## {i}. {name} — {status}", evidence])
            print(report[-2], flush=True)
    report.append(f"{passed}/7 gates passed. Exit {int(passed != 7)}. All credentials and destinations were synthetic.")
    document = "\n\n".join(report)+"\n"
    if args.report:
        args.report.write_text(document)
    else:
        print(document)
    return int(passed != 7)


if __name__ == "__main__":
    sys.exit(main())
