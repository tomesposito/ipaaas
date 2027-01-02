"""Exercise the actual HTTP owner flow, watchdog and scheduled WASM lane."""
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import secrets
from identity import enroll, fingerprint, redeem

from broker import HOSTS, Broker
from engine import ASK, Engine, init
from watchdog import activate, eligible

APP = Path(__file__).with_name("app.py")


def until(fn, seconds=45):
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        try:
            result = fn()
            if result:
                return result
        except ConnectionError:
            pass
        except OSError as e:
            if isinstance(e, HTTPError):
                raise
        time.sleep(.12)
    raise AssertionError(f"Timed out: {fn}")


def card_section(screen, card):
    """Select one card by its resolve form before decoding any escaped data."""
    matches = []
    for part in screen.split("<section")[1:]:
        if not part.startswith(' class="card"'):
            continue
        section = part.split("</section>", 1)[0]
        forms = re.findall(r'<form [^>]*action="/resolve"[^>]*>(.*?)</form>', section, re.S)
        if any(f'name="id" value="{card}"' in form for form in forms):
            matches.append(section)
    section, = matches
    return section


def check_test_card(screen, card):
    section = card_section(screen, card)
    # The earlier first-use card also mentions test connections.
    assert 'data-step="first use"' in screen and 'data-step="first use"' not in section
    visible, disclosure, rest = section.partition("<details><summary>Details</summary>")
    assert 'data-step="test"' in visible and "<h2>Job 1 · Test results</h2>" in visible
    details, end, _ = rest.partition("</details>")
    assert disclosure and end and "<details" not in visible
    assert "test connection" in visible.split("<h3>Summary</h3>", 1)[1]
    sample = details.split("<h4>test connection</h4><p>Input</p>", 1)[1]
    assert "a@example.test" in re.match(r"<pre>(.*?)</pre>", sample, re.S)[1]


def snapshot(root, destination):
    # Both fixture scenarios take snapshots at a paused job boundary.
    destination.mkdir()
    shutil.copytree(root/"objects", destination/"objects")
    shutil.copy2(root/"epoch", destination/"epoch")
    for name in ("registry.db","fixtures.db","vault.db"):
        with sqlite3.connect(root/name) as source, sqlite3.connect(destination/name) as target:
            source.backup(target)


def drill(base):
    root = base / "tenant"
    authority = base / "authority"
    init(root, 1)
    activate(root, authority)
    credential = secrets.token_urlsafe()
    claim = enroll(root, fingerprint(credential))
    with sqlite3.connect(root / "registry.db") as db:
        vm, = db.execute("SELECT id FROM tenant").fetchone()
    assert redeem(root, vm, claim, credential)
    headers = {"Authorization":"Bearer " + credential}
    children = []
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"

    def start(cmd, path=root, extra=()):
        proc = subprocess.Popen([sys.executable, "-B", APP, cmd, path, "--authority", authority,
                                 "--synthetic-directory","--port", str(port), *extra], stdout=subprocess.DEVNULL)
        children.append(proc)
        return proc

    def stop(proc):
        proc.terminate()
        proc.wait(timeout=10)

    def query(sql, args=(), path=root):
        with sqlite3.connect(path / "registry.db") as db:
            return db.execute(sql,args).fetchall()

    def get(route="/"):
        return urlopen(Request(url+route,headers=headers),timeout=120).read().decode()

    def post(route, **kw):
        raw = urlencode(dict(csrf=csrf, **kw)).encode()
        return urlopen(Request(url+route,raw,headers=headers), timeout=200).read().decode()

    def decision(step, action="approve", job=1):
        card, = until(lambda: query("SELECT id FROM cards WHERE step=? AND job=? AND state='waiting'",
                                    (step,job)))[0]
        post("/resolve", id=card, action=action)
        return card

    def scenario(mode):
        with sqlite3.connect(root / "fixtures.db") as db:
            db.execute("UPDATE scenario SET mode=?", (mode,))

    try:
        web = start("serve")
        screen = until(get)
        csrf = re.search('name="csrf" value="([^"]+)"',screen)[1]
        post("/ask",ask=ASK)
        decision("plan")
        assert "Connect missing test keys" in get()
        for name, host in HOSTS.items():
            assert host in get("/keys")
            post("/connect",name=name,host=host)
        first_use = decision("first use")
        try:
            post("/resolve",id=first_use,action="approve")
            raise AssertionError("Duplicate approval accepted")
        except HTTPError as e:
            assert e.code == 409
        [(card,)] = until(lambda: query("SELECT id FROM cards WHERE step='test' AND job=1 AND state='waiting'"))
        check_test_card(get(), card)
        post("/resolve", id=card, action="approve")
        decision("pin")
        pin1, nonce = query("SELECT pin,creation_nonce FROM jobs")[0]
        assert nonce and 'action="/remove"' not in get("/jobs")
        try:
            post("/remove", job=1, pin=pin1, creation_nonce=nonce, confirm="yes")
            raise AssertionError("VM accepted a serverless delete request")
        except HTTPError as e:
            assert e.code == 400
        assert query("SELECT pin,creation_nonce FROM jobs") == [(pin1, nonce)]
        with sqlite3.connect(root/"fixtures.db") as fixtures:
            assert fixtures.execute("SELECT COUNT(*) FROM leads").fetchone() == (0,)
        stop(web)
        web = start("serve",extra=("--offline",))
        assert "Agent offline" in until(get)
        watcher = start("watchdog")
        runs = until(lambda: query("SELECT counts, duration FROM runs WHERE status='complete'"))
        counts, duration = runs[0]
        assert json.loads(counts) == dict(fetched=4,rejected=1,duplicates=1,accepted=2,committed=2)
        assert query("SELECT wakes FROM tenant")==[(1,)]
        print("Scheduled while author offline:",counts, "duration",round(duration,3),"cost 0",flush=True)
        with sqlite3.connect(root/"vault.db") as vault:
            tokens = [r[0] for r in vault.execute("SELECT token FROM keys")]
        surfaces = get()+get("/jobs")+get("/keys")+str(query("SELECT * FROM cards"))
        assert all(t not in surfaces for t in tokens)
        broker = Broker(root)
        try:
            with broker.session("dispatch",1,pin1,["read crm.test/leads"]) as (identity,refs):
                broker.request(identity,refs["crm"],"other.test","GET")
            raise AssertionError("Non-allowlisted egress allowed")
        except PermissionError:
            pass
        broker.server.shutdown()
        print("Fixture accepted substituted credentials; owner surfaces secret-free; other.test denied.",flush=True)
        with broker.session("build",1,pin1,["read crm.test/leads"]) as (ida, a):
            with broker.session("dispatch",2,pin1,["read crm.test/leads"]) as (idb, b):
                try:
                    broker.request(idb,a["crm"],HOSTS["crm"],"GET")
                    raise AssertionError("Cross-job reference accepted")
                except PermissionError:
                    pass
        scenario("drift")
        until(lambda: query("SELECT incident FROM jobs")==[("schema drift",)])
        assert query("SELECT pin FROM jobs")==[(pin1,)]
        stop(web)
        web = start("serve")
        csrf = re.search('name="csrf" value="([^"]+)"',until(get))[1]
        until(lambda: query("SELECT 1 FROM cards WHERE step='patch'"))
        assert "failed payload" in get() and "regression fixture" in get()
        # A separate restored registry exercises rejection against the same trusted card.
        reject = base/"reject"
        snapshot(root,reject)
        rejected = Engine(reject)
        card = query("SELECT id FROM cards WHERE step='patch'")[0][0]
        rejected.resolve(card,"reject")
        assert query("SELECT state,pin FROM jobs",path=reject)==[("paused",pin1)]
        decision("patch")
        pin2, = query("SELECT pin FROM jobs")[0]
        assert pin1 != pin2
        until(lambda: query("SELECT 1 FROM runs WHERE status='complete' AND pin=?",(pin2,)))
        print("Drift paused",pin1[:12],"→ approved",pin2[:12],"; both fixtures passed; rejection retained original pin.",flush=True)
        watermark = query("SELECT watermark FROM jobs")
        scenario("discrepancy")
        until(lambda: query("SELECT incident FROM jobs")==[("completeness discrepancy",)])
        assert query("SELECT watermark FROM jobs")==watermark
        assert all("completeness discrepancy" in get(path) for path in ("/","/jobs"))
        print("Discrepancy held watermark",watermark[0][0],"and alerted on Chat and Jobs.",flush=True)
        recovered = base/"restore"
        snapshot(root,recovered)
        assert not eligible(recovered,authority)
        before = query("SELECT COUNT(*) FROM runs", path=recovered)
        with sqlite3.connect(recovered/"registry.db") as db:
            db.execute("UPDATE jobs SET state='live', next=?, incident=NULL",(time.time()-10,))
        with sqlite3.connect(recovered/"fixtures.db") as db:
            db.execute("UPDATE scenario SET mode='normal'")
        standby = start("watchdog",recovered)
        try:
            activate(recovered,authority)
            raise AssertionError("Active dispatcher was not fenced")
        except ValueError as e:
            assert "fence" in str(e)
        stop(watcher)
        time.sleep(1.3)
        assert not eligible(recovered,authority)
        assert query("SELECT COUNT(*) FROM runs", path=recovered) == before
        completed = "SELECT COUNT(*) FROM runs WHERE status='complete'"
        before_activation = query(completed, path=recovered)
        activate(recovered,authority)
        until(lambda: time.time()-(recovered/"heartbeat").stat().st_mtime < 1)
        assert not eligible(root,authority)
        # This probe tests an idle dispatcher restart. A newly inserted run
        # can still be claimed. Killing it mid-write must pause the job as
        # effect unknown, which would prevent the next scheduled occurrence.
        until(lambda: query(completed, path=recovered) > before_activation)
        def worker_pid():
            children = Path(f"/proc/{standby.pid}/task/{standby.pid}/children").read_text().split()
            return int(children[0]) if children else None
        old_pid = until(worker_pid)
        os.kill(old_pid, signal.SIGKILL)
        until(lambda: worker_pid() and worker_pid()!=old_pid)
        after_restart = query(completed, path=recovered)
        until(lambda: query(completed, path=recovered) > after_restart)
        stop(standby)
        m = json.loads(query("SELECT manifest FROM versions WHERE pin=?",(pin2,),path=recovered)[0][0])
        (recovered/"objects"/m["artifact"]).write_bytes(b"corrupt")
        try:
            activate(recovered,authority)
            raise AssertionError("Corrupt recovery allowed")
        except ValueError:
            pass
        (recovered/"registry.db").rename(recovered/"missing.db")
        try:
            Engine(recovered).validate()
            raise AssertionError("Missing registry accepted")
        except sqlite3.OperationalError:
            assert not (recovered/"registry.db").exists()
        print("Watchdog replaced killed scheduler and ran next occurrence; missing registry stayed missing.")
        print("Recovery inhibited before validation and original fencing; corrupted artifact refused.",flush=True)
    finally:
        for proc in reversed(children):
            if proc.poll() is None:
                stop(proc)


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as folder:
        drill(Path(folder))
