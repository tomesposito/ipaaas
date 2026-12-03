"""Tenant registry, continuation transitions, scheduler and exception author."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import time
import uuid

from broker import Broker, HOSTS, ROWS
from runtime import Host, Drift, Incomplete, build, digest, environment, verify

ASK = "Sync CRM leads to the warehouse, dedupe on email"
SCHEMA = """
CREATE TABLE tenant(id PRIMARY KEY, interval INTEGER, wakes INTEGER DEFAULT 0, agent DEFAULT 'idle');
CREATE TABLE jobs(id INTEGER PRIMARY KEY, state, pin, next REAL, watermark, incident, failed);
CREATE TABLE versions(pin PRIMARY KEY, manifest NOT NULL);
CREATE TABLE cards(id PRIMARY KEY, job, step, version, request_digest, effect_id UNIQUE,
 parent_pin, principal, account, policy_revision, expiry, checkpoint, state);
CREATE TABLE runs(job, occurrence REAL, pin, artifact, status, counts, duration, cost, PRIMARY KEY(job, occurrence));
"""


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

    def services(self):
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
                self.manifest(db, job["pin"])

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
            seconds = db.execute("SELECT interval FROM tenant").fetchone()[0]
            db.execute("UPDATE tenant SET wakes=wakes+1")
            return self.card(db, job, "plan", {
                "reads": "CRM leads", "writes": "Warehouse leads", "transform": "Newest lead per email",
                "trigger": f"Every {seconds}s to exercise the scheduled fixture",
                "language": "Go for repeated batch work, compiled to WASM",
                "connections": {k: k in self.broker.connected() for k in HOSTS},
                "effects": ["read CRM", "upsert warehouse"], "estimated cost": 0,
                "unclassified": [] if ask.strip().casefold() == ASK.casefold() else
                ["Request outside reference workload. Change the plan before building."]})

    def preview(self, db, job, patch=False):
        artifact = build(self.objects, patch)
        m = dict(**artifact, name="CRM leads sync", language="Go / WASI", runtime=environment(),
                 connections=HOSTS, grants=["read crm.test/leads", "upsert warehouse.test/leads"],
                 schedule_seconds=db.execute("SELECT interval FROM tenant").fetchone()[0],
                 completeness="Expected count and distinct accepted emails reconcile before watermark",
                 estimated_cost=0, skills=[], schema="email or email_address" if patch else "email")
        tests = {}
        if patch:
            failed, parent = db.execute("SELECT failed,pin FROM jobs WHERE id=?", (job,)).fetchone()
            batches = {"failed payload": json.loads(failed),
                       "regression fixture": {"rows": ROWS, "expected": len(ROWS)}}
        else:
            batches = {"test connection": self.broker.request("build", "ref:crm", HOSTS["crm"], "GET")}
        for label, batch in batches.items():
            output, counts = self.host.run(self.objects, m["artifact"], batch)
            if not output:
                raise ValueError("No visible sample output")
            counts.update(self.broker.request("build", "ref:warehouse", HOSTS["warehouse"], "POST", output))
            if counts["committed"] != counts["accepted"]:
                raise Incomplete()
            tests[label] = dict(input=batch["rows"][:2], output=output[:2], counts=counts)
        m["test_evidence"] = tests
        pin = digest(m)
        db.execute("INSERT OR IGNORE INTO versions VALUES (?,?)", (pin, json.dumps(m)))
        data = dict(manifest=m, digest=pin)
        if patch:
            old = self.manifest(db, parent)
            data["delta"] = {k: [old[k], v] for k, v in m.items() if old[k] != v and k != "test_evidence"}
        return self.card(db, job, "patch" if patch else "test", data)

    def resolve(self, ident, action):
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
                    c["policy_revision"] != 1 or current["pin"] != c["parent_pin"]):
                raise ValueError("Stale authority")
            if action not in {"approve", "reject"}:
                raise ValueError("Unknown decision")
            db.execute("UPDATE cards SET state=? WHERE id=?", (action, ident))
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
                return self.preview(db, job)
            if step == "test":
                return self.card(db, job, "pin", payload)
            if step not in {"patch", "pin"}:
                raise ValueError("Unknown checkpoint")
            pin = payload["digest"]
            m = self.manifest(db, pin)
            if digest(payload["manifest"]) != pin:
                raise ValueError("Promotion digest mismatch")
            db.execute("UPDATE jobs SET pin=?,state='live',incident=NULL,failed=NULL,next=? WHERE id=?",
                       (pin, time.time()+m["schedule_seconds"], job))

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
            db.execute("UPDATE jobs SET next=? WHERE id=?", (time.time()+m["schedule_seconds"], j["id"]))
        start = time.monotonic()
        counts = {}
        batch = None
        try:
            batch = self.broker.request("dispatch", "ref:crm", HOSTS["crm"], "GET")
            output, counts = self.host.run(self.objects, m["artifact"], batch)
            counts.update(self.broker.request("dispatch", "ref:warehouse", HOSTS["warehouse"], "POST", output))
            if counts["committed"] != counts["accepted"]:
                raise Incomplete()
            status = "complete"
        except Drift:
            status = "schema drift"
        except Incomplete:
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
        with self.tx() as db:
            j = db.execute("""SELECT id FROM jobs WHERE incident='schema drift' AND NOT EXISTS
                (SELECT 1 FROM cards WHERE job=jobs.id AND step='patch' AND parent_pin=jobs.pin) LIMIT 1""").fetchone()
            if j:
                self.services()
                db.execute("UPDATE tenant SET wakes=wakes+1")
                self.preview(db, j[0], True)
