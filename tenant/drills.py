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
from broker import Broker, HOSTS
from engine import ASK, Engine, init
from runtime import Drift, build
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
    proc = subprocess.Popen([sys.executable, APP, "serve", root, "--authority",
                             authority, "--offline", "--port", str(port)],
                            stderr=subprocess.DEVNULL)
    def request(path, form=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            conn.request("POST" if form else "GET", path, urlencode(form) if form else None)
            reply = conn.getresponse()
            return reply.status, reply.read().decode()
        finally:
            conn.close()
    try:
        until(lambda: request("/")[0] == 200)
        yield request
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def promote(e):
    plan = e.ask(ASK)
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
        status, body = request("/keys")
        assert status == 200 and "synthetic test key" in body
    return False, f"""Fresh loopback client opened Keys (HTTP {status}) without presenting an identity.
No owner claim or separate operator account exists in this deployment.

| Control | Provisioning | Steady state | Recovery | Who can change it here |
|---|---|---|---|---|
| Cloud account, console, guest agent | Absent | Absent | Absent | No cloud control plane exercised |
| Disk attachment | Local directory | Process UID can read | Snapshot holder can read | Filesystem administrator |
| Login and identity reset | No account store | Loopback client can open owner UI | Same UI | No delegated identity administrator |
| DNS | localhost fixture | Loopback pin | Copied pin | Host administrator |
| Certificate issuance | No TLS | No TLS | No TLS | No issuer configured |
| Update signing keys | No enrolled signer | Local runtime hashes | Same local verifier | Host filesystem administrator |

Operator login/reset denial and software provenance at secret release cannot be certified."""


def denied(root, authority):
    with engine(root) as e:
        for name, host in HOSTS.items():
            e.broker.connect(name, host)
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
    with ui(root, authority) as request:
        token = re.search('name="csrf" value="([^"]+)"', request("/")[1])[1]
        statuses = [request(route, {"csrf":token})[0] for route in ("/manual","/webhook")]
    return False, f"Build and dispatch broker lanes each denied payment, delete and send probes. Durable lead counts after permitted upsert: {counts}. Manual/webhook POST returned {statuses}. Preview and patch share the build lane. B-02 has no manual/webhook dispatch or displayed, effect-bound once grant."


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
    assert sql(root,"SELECT incident FROM jobs") == [("effect unknown",)]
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
    return False, "Recovered authoring plan resumed its stored approval and advanced to first use. Standby was ineligible, activation under the original lock was rejected, and transfer invalidated the original. Runtime dispatch has no awaiting-approval run state or point-of-effect checkpoint to resume."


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
    backup = root.parent / "backup"
    snapshot(root, backup)
    boundary = time.monotonic()
    with engine(root) as e:
        e.ask(ASK)
    loss_window = time.monotonic() - boundary
    start = time.monotonic()
    copy = root.parent / "fresh"
    shutil.copytree(backup, copy)
    activate(copy, authority)
    actual = sql(copy, "SELECT count(*) FROM jobs")[0][0]
    elapsed = time.monotonic()-start
    lost = sql(root,"SELECT count(*) FROM jobs")[0][0] - actual
    assert lost == 1
    tokens = sql(copy, "SELECT count(*) FROM keys WHERE token LIKE 'Fixture %'", database="vault.db")[0][0]
    compromise(root)
    return False, f"Fresh directory copy, activation and registry read took {elapsed:.4f} s. Maximum observed loss in this single trial: {lost} committed job over {loss_window:.3f} s from snapshot completion to simulated loss. Controller copy exposed {tokens} synthetic vault token without a tenant key. With the original directory unavailable, a clean tenant issued a replacement synthetic CRM key. At a separate recording provider the old credential returned HTTP 200 before revocation and 403 afterward; after rotation only the new credential returned 200. Revocation used the fixture administrator database. Owner-verified unlock, tenant encryption-key rotation and lost-key irrecoverability remain blocked. These are local copy measurements only; D-08 remains open."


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
        artifact, failed = sql(root, "SELECT artifact,failed FROM jobs WHERE id=1")[0]
        with e.broker.session("dispatch", 1, artifact, []) as (_, refs):
            for attempt in range(100):
                if attempt == 50:
                    due(root, 2)
                    e.dispatch()
                try:
                    e.host.run(e.objects, artifact, json.loads(failed), refs)
                except Drift:
                    e.wake()
                else:
                    raise AssertionError("Expected repeated schema failure")
        assert sql(root,"SELECT wakes FROM tenant") == before
    cards = sql(root,"SELECT count(*) FROM cards WHERE step='patch' AND state='waiting'")[0][0]
    jobs = sql(root,"SELECT job FROM runs WHERE status='complete' ORDER BY job")
    assert jobs == [(1,), (2,)] and cards == 1
    return False, "Two scheduled jobs completed without an external model service. Schema drift created one persisted patch card. During 100 identical WASM schema failures, each followed by an author poll, the wake count stayed fixed and job 2 completed. Paused jobs cannot ingest 100 identical failure events; there is no investigation budget or model-call meter. Host-level fault injections do not establish dispatch-level failure admission or a spending bound."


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
    cold = root.parent / "cold"
    init(cold, 60)
    disk = lambda: sum(p.stat().st_size for p in root.parent.rglob("*") if p.is_file())
    with engine(root) as e, ui(root, authority) as request:
        promote(e)
        promote(e)
        initial = disk()
        token = re.search('name="csrf" value="([^"]+)"', request("/")[1])[1]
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
                codes = list(pool.map(lambda _: request("/webhook", {"csrf":token})[0], range(20)))
                status = request("/jobs")[0]
                ui_start = time.monotonic()
                assert request("/jobs")[0] == status == 200
                ui_ms = (time.monotonic()-ui_start)*1000
                for sync in syncs:
                    sync.result()
                build_s = cold_build.result()
                patch_s = compile_job(True)
            finally:
                stop.set()
                monitor.result()
        assert sql(root,"SELECT count(*) FROM runs WHERE status='complete'")==[(2,)]
        growth = disk()-initial
        nominal_spare = (2_000_000_000 - peak[0]) / 2**20
    return False, f"Empty-cache compile {build_s:.3f} s, subsequent patch compile {patch_s:.3f} s, retained file growth {growth:,} bytes, Jobs GET {ui_ms:.1f} ms during compile. Two concurrent dispatch calls completed. Webhook burst returned HTTP {sorted(set(codes))} for 20 requests. Sampled peak process-tree RSS {peak[0]/2**20:.1f} MiB (40 ms sampling, shared pages counted per process); oldest schedule at claim {max(ages):.3f} s. Against a nominal 2 GB, gross memory margin was {nominal_spare:.1f} MiB before OS and control-service reserves. Rejected webhook traffic cannot establish queue age or headroom for admitted work. D-06 remains provisional."


GATES = [("Handover", handover), ("Denied operation", denied), ("Lost acknowledgement", lost_ack),
         ("Reboot", reboot), ("Restore", restore), ("Model-off", model_off), ("Workload envelope", envelope)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run with assertions enabled")
    os.umask(0o077)
    report = ["# B-03 pre-live credential drills", datetime.now(timezone.utc).isoformat(),
              "Reproduce with `python3 tenant/drills.py --report /tmp/B-03.md`. "
              "Each probe uses fresh local directories and synthetic loopback fixtures. Exit 1 means at least one gate is open."]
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
    report.append(f"{passed}/7 gates passed. Live credentials remain gated.")
    document = "\n\n".join(report)+"\n"
    if args.report:
        args.report.write_text(document)
    else:
        print(document)
    return int(passed != 7)


if __name__ == "__main__":
    sys.exit(main())
