"""Tenant registry, continuation transitions, scheduler and exception author."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import json
import re
from pathlib import Path
import sqlite3
import time
import uuid
import threading

from broker import Broker, HOSTS
from runtime import Host, Drift, Incomplete, build, digest, environment, verify

ASK = "Sync CRM leads to the warehouse, dedupe on email"
SCHEMA = """
CREATE TABLE tenant(id PRIMARY KEY, interval INTEGER, wakes INTEGER DEFAULT 0, agent DEFAULT 'idle');
CREATE TABLE jobs(id INTEGER PRIMARY KEY, state, pin, artifact, schedule, next REAL, watermark, incident, failed);
CREATE TABLE versions(pin PRIMARY KEY, manifest NOT NULL);
CREATE TABLE cards(id PRIMARY KEY, job, step, version, request_digest, effect_id UNIQUE,
 parent_pin, principal, account, policy_revision, expiry, checkpoint, state);
CREATE TABLE runs(job, occurrence REAL, pin, artifact, status, counts, duration, cost, PRIMARY KEY(job, occurrence));
"""


def next_fire(m, now):
    if m["schedule"] == "daily 07:00 UTC":
        day = datetime.fromtimestamp(now, timezone.utc).replace(hour=7, minute=0, second=0, microsecond=0)
        return (day if day.timestamp() > now else day + timedelta(days=1)).timestamp()
    return now + m["schedule_seconds"]


def init(root, interval):
    if interval < 1:
        raise ValueError("Schedule must be at least one second")
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    (root / "objects").mkdir()
    with sqlite3.connect(root / "registry.db") as db:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO tenant(id, interval) VALUES (?,?)", (uuid.uuid4().hex, interval))


class Engine:
    def __init__(self, root):
        self.root = root.resolve()
        self.objects = self.root / "objects"
        self.host = None
        self.broker = None
        self.service_lock = threading.Lock()

    def services(self):
        with self.service_lock:
            if self.broker is None:
                self.broker = Broker(self.root)
            if self.host is None:
                self.host = Host()


    @contextmanager
    def tx(self):
        db = sqlite3.connect((self.root / "registry.db").as_uri() + "?mode=rw", uri=True, timeout=200)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        finally:
            db.close()

    def validate(self):
        with self.tx() as db:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Registry integrity failure")
            db.execute("SELECT * FROM tenant").fetchall()[0]
            for job in db.execute("SELECT * FROM jobs WHERE pin IS NOT NULL"):
                if self.manifest(db, job["pin"])["artifact"] != job["artifact"]:
                    raise ValueError("Registration artifact mismatch")

    def manifest(self, db, pin):
        row = db.execute("SELECT manifest FROM versions WHERE pin=?", (pin,)).fetchone()
        if not row or digest(json.loads(row[0])) != pin:
            raise ValueError("Invalid manifest")
        m = json.loads(row[0])
        verify(self.objects, m)
        return m

    def card(self, db, job, step, data):
        parent = db.execute("SELECT pin FROM jobs WHERE id=?", (job,)).fetchone()[0]
        effect = uuid.uuid4().hex
        ident = uuid.uuid4().hex
        expiry = int(time.time()) + 3600
        fields = [job, step, 1, effect, parent, "owner", "synthetic", 1, expiry, data]
        db.execute("INSERT INTO cards VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (ident, job, step, 1, digest(fields), effect, parent, "owner", "synthetic",
                    1, expiry, json.dumps(data), "waiting"))
        return ident

    def ask(self, ask):
        self.services()
        with self.tx() as db:
            job = db.execute("INSERT INTO jobs(state) VALUES ('draft')").lastrowid
            return self.plan(db, job, ask)

    def plan(self, db, job, ask):
        seconds = db.execute("SELECT interval FROM tenant").fetchone()[0]
        db.execute("UPDATE tenant SET wakes=wakes+1")
        # A closed grammar keeps extra effect requests visibly unclassified.
        pattern = (r"(?:(every morning|daily)[, ]+)?sync (?:new )?(?:crm leads|leads from (?:the )?crm) "
                   r"to (?:the )?warehouse[, ]+(?:dedupe|deduplicate) (?:on|by) email[.!]?")
        match = re.fullmatch(pattern, ask.strip(), re.IGNORECASE)
        schedule = "daily 07:00 UTC" if match and match[1] else f"every {seconds}s"
        db.execute("UPDATE jobs SET schedule=? WHERE id=?", (schedule,job))
        return self.card(db, job, "plan", {
            "reads": "CRM leads", "writes": "Warehouse leads", "transform": "Newest lead per email",
            "trigger": schedule + (" for the requested morning sync" if match and match[1] else " for the scheduled fixture"),
            "language": "Go for repeated batch work, compiled to WASM",
            "connections": {k: k in self.broker.connected() for k in HOSTS},
            "effects": ["read CRM", "upsert warehouse"], "estimated cost": 0,
            "unclassified": [] if match else
            ["Request outside reference workload. Change the plan before building."]})

    def preview(self, job, patch=False):
        with self.tx() as db:
            snapshot = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
            interval = db.execute("SELECT interval FROM tenant").fetchone()[0]
        def progress(stage):
            with self.tx() as db:
                db.execute("UPDATE tenant SET agent=?", (stage,))
        progress("writing")
        artifact = build(self.objects, patch, progress)
        m = dict(**artifact, name="CRM leads sync", language="Go / WASI", runtime=environment(),
                 connections=HOSTS, grants=["read crm.test/leads", "upsert warehouse.test/leads"],
                 schedule=snapshot["schedule"], schedule_seconds=86400 if snapshot["schedule"]=="daily 07:00 UTC" else interval,
                 completeness="Expected count and distinct accepted emails reconcile before watermark",
                 estimated_cost=0, skills=[], schema="email or email_address" if patch else "email")
        tests = {}
        with self.broker.session("build", job, m["artifact"], m["grants"]) as (identity, refs):
            if patch:
                failed, parent = snapshot["failed"], snapshot["pin"]
                batches = {"failed payload": json.loads(failed),
                           "regression fixture": {"rows": [
                               {"id": "reg-1", "email": "reg@example.test", "updated_at": "2025-06-01"},
                               {"id": "reg-2", "email": "reg@example.test", "updated_at": "2025-06-03"}],
                               "expected": 2}}
            else:
                batches = {"test connection": self.broker.request(identity, refs["crm"], HOSTS["crm"], "GET")}
            progress("test run")
            for label, batch in batches.items():
                output, counts = self.host.run(self.objects, m["artifact"], batch, refs)
                if label == "regression fixture" and [r["id"] for r in output] != ["reg-2"]:
                    raise ValueError("Regression fixture mismatch")
                if not output:
                    raise ValueError("No visible sample output")
                counts.update(self.broker.request(identity, refs["warehouse"], HOSTS["warehouse"], "POST", output))
                if counts["committed"] != counts["accepted"]:
                    raise Incomplete()
                tests[label] = dict(input=batch["rows"][:2], output=output[:2], counts=counts)
        m["test_evidence"] = tests
        pin = digest(m)
        with self.tx() as db:
            latest = db.execute("SELECT state,pin FROM jobs WHERE id=?", (job,)).fetchone()
            if tuple(latest) != (snapshot["state"], snapshot["pin"]):
                raise ValueError("Draft changed during test")
            if not patch:
                db.execute("UPDATE jobs SET state='tested' WHERE id=?", (job,))
            db.execute("INSERT OR IGNORE INTO versions VALUES (?,?)", (pin, json.dumps(m)))
            data = dict(manifest=m, digest=pin, replaces=snapshot["pin"], artifact_short=m["artifact"][:12])
            if patch:
                old = self.manifest(db, parent)
                data["delta"] = {k: [old[k], v] for k, v in m.items() if old[k] != v and k != "test_evidence"}
            return self.card(db, job, "patch" if patch else "test", data)


    def resolve(self, ident, action, revision=""):
        self.services()
        with self.tx() as db:
            c = db.execute("SELECT * FROM cards WHERE id=?", (ident,)).fetchone()
            if not c or c["state"] != "waiting" or c["expiry"] <= time.time():
                raise ValueError("Decision expired or already consumed")
            job, step = c["job"], c["step"]
            payload = json.loads(c["checkpoint"])
            fields = [job, step, c["version"], c["effect_id"], c["parent_pin"], c["principal"],
                      c["account"], c["policy_revision"], c["expiry"], payload]
            current = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
            if (digest(fields) != c["request_digest"] or c["principal"] != "owner" or
                    c["policy_revision"] != 1 or current["pin"] != c["parent_pin"] or
                    current["state"] not in {"draft","tested","paused"} or
                    (step == "patch" and current["incident"] != "schema drift")):
                raise ValueError("Stale authority")
            if action not in {"approve", "reject", "change"}:
                raise ValueError("Unknown decision")
            db.execute("UPDATE cards SET state=? WHERE id=?", (action, ident))
            if action == "change":
                if step not in {"plan", "test"}:
                    raise ValueError("Cannot revise this step")
                db.execute("UPDATE jobs SET state='draft' WHERE id=?", (job,))
                return self.plan(db, job, revision)
            if action == "reject":
                if step != "patch":
                    db.execute("UPDATE jobs SET state='abandoned' WHERE id=?", (job,))
                return
            if step == "plan":
                if payload["unclassified"]:
                    raise ValueError("Unclassified effect")
                return self.card(db, job, "first use", {"confirm use of test connections": HOSTS})
            if step == "first use":
                if set(self.broker.connected()) != set(HOSTS):
                    raise ValueError("Connect missing test keys")
                db.execute("UPDATE jobs SET state='build queued' WHERE id=?", (job,))
                return
            if step == "test":
                return self.card(db, job, "pin", payload)
            if step not in {"patch", "pin"}:
                raise ValueError("Unknown checkpoint")
            pin = payload["digest"]
            m = self.manifest(db, pin)
            if digest(payload["manifest"]) != pin:
                raise ValueError("Promotion digest mismatch")
            db.execute("UPDATE jobs SET pin=?,artifact=?,state='live',incident=NULL,failed=NULL,next=? WHERE id=?",
                       (pin, m["artifact"], next_fire(m, time.time()), job))

    def dispatch(self):
        self.services()
        with self.tx() as db:
            j = db.execute("SELECT * FROM jobs WHERE state='live' AND next<=? ORDER BY next LIMIT 1",
                           (time.time(),)).fetchone()
            if not j:
                return
            m = self.manifest(db, j["pin"])
            key = (j["id"], j["next"])
            db.execute("INSERT INTO runs VALUES (?,?,?,?,'claimed',NULL,NULL,0)",
                       (*key, j["pin"], m["artifact"]))
            db.execute("UPDATE jobs SET next=? WHERE id=?", (next_fire(m, time.time()), j["id"]))
        start = time.monotonic()
        counts = {}
        batch = None
        try:
            with self.broker.session("dispatch", j["id"], j["pin"], m["grants"]) as (identity, refs):
                batch = self.broker.request(identity, refs["crm"], HOSTS["crm"], "GET")
                output, counts = self.host.run(self.objects, m["artifact"], batch, refs)
                counts.update(self.broker.request(identity, refs["warehouse"], HOSTS["warehouse"], "POST", output))
            if counts["committed"] != counts["accepted"]:
                raise Incomplete()
            status = "complete"
        except Drift:
            status = "schema drift"
        except Incomplete:
            counts.update(fetched=len(batch["rows"]), expected=batch["expected"])
            status = "completeness discrepancy"
        except Exception:
            status = "effect unknown"
        with self.tx() as db:
            db.execute("UPDATE runs SET status=?,counts=?,duration=? WHERE job=? AND occurrence=?",
                       (status, json.dumps(counts), time.monotonic()-start, *key))
            if status == "complete":
                watermark = max([j["watermark"] or ""] + [r["updated_at"] for r in output])
                db.execute("UPDATE jobs SET watermark=? WHERE id=?", (watermark,j["id"]))
            else:
                db.execute("UPDATE jobs SET state='paused',incident=?,failed=? WHERE id=?",
                           (status,json.dumps(batch),j["id"]))

    def wake(self):
        # A crash releases this kernel lock. Queued work is then retried from its
        # persisted step without consuming another approval or blocking dispatch.
        with (self.root / "author.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            with self.tx() as db:
                j = db.execute("""SELECT * FROM jobs WHERE state='build queued' OR
                    (incident='schema drift' AND NOT EXISTS (SELECT 1 FROM cards WHERE
                    job=jobs.id AND step='patch' AND parent_pin=jobs.pin)) ORDER BY id LIMIT 1""").fetchone()
                if not j:
                    return
                patch = j["incident"] == "schema drift"
                if patch:
                    db.execute("UPDATE tenant SET wakes=wakes+1")
            self.services()
            try:
                self.preview(j["id"], patch)
            except Exception:
                with self.tx() as db:
                    db.execute("UPDATE jobs SET state='paused',incident='authoring test failed' WHERE id=?", (j["id"],))
                raise
            finally:
                with self.tx() as db:
                    db.execute("UPDATE tenant SET agent='idle'")
