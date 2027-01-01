"""Tenant registry, continuation transitions, scheduler and exception author."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import secrets
import hmac
import json
import re
from pathlib import Path
import sqlite3
from database import connection
import time
import uuid
import threading

from broker import Broker, Failure, HOSTS
import runtime
from runtime import Drift, Incomplete, digest

ASK = "Sync CRM leads to the warehouse, dedupe on email"
SCHEMA = """
CREATE TABLE tenant(id PRIMARY KEY, interval INTEGER, wakes INTEGER DEFAULT 0, agent DEFAULT 'idle');
CREATE TABLE jobs(id INTEGER PRIMARY KEY, state, pin, artifact, schedule, next REAL, watermark, incident, failed, once_only INTEGER DEFAULT 0, creation_nonce TEXT);
CREATE TABLE versions(pin PRIMARY KEY, manifest NOT NULL);
CREATE TABLE cards(id PRIMARY KEY, job, step, version, request_digest, effect_id UNIQUE,
 parent_pin, principal, account, policy_revision, expiry, checkpoint, state);
CREATE TABLE runs(job, occurrence REAL, pin, artifact, status, counts, duration, cost, PRIMARY KEY(job, occurrence));
"""


SUPPORT_SCHEMA = """
CREATE VIEW IF NOT EXISTS dispatchable_jobs AS
 SELECT j.* FROM jobs j WHERE j.state='live' AND NOT EXISTS (
   SELECT 1 FROM runs r WHERE r.job=j.id AND (r.status='claimed' OR
     (r.status IN ('awaiting approval','approved') AND EXISTS (
       SELECT 1 FROM versions v WHERE v.pin=j.pin AND json_extract(v.manifest,'$.input')='changes'))));
CREATE TABLE IF NOT EXISTS run_receipts(job, occurrence REAL, receipts NOT NULL, cursor INTEGER, PRIMARY KEY(job,occurrence));
CREATE TABLE IF NOT EXISTS hooks(job PRIMARY KEY, secret);
CREATE TABLE IF NOT EXISTS inbox(event, job, pin, lane, arrived REAL, claimed REAL, PRIMARY KEY(job,lane,event));
CREATE TABLE IF NOT EXISTS pending(job, occurrence REAL, pin, rows, counts, card, PRIMARY KEY(job,occurrence));
CREATE TABLE IF NOT EXISTS owner(vm PRIMARY KEY, credential, claim, expiry REAL, active INTEGER);
CREATE TABLE IF NOT EXISTS effect_heads(job PRIMARY KEY, nonce NOT NULL);
CREATE TABLE IF NOT EXISTS incidents(job, pin, reason, events INTEGER, investigations INTEGER DEFAULT 0,
 PRIMARY KEY(job,pin,reason));
CREATE TABLE IF NOT EXISTS model_meter(calls INTEGER, budget INTEGER);
INSERT INTO model_meter SELECT 0,1 WHERE NOT EXISTS (SELECT 1 FROM model_meter);
"""


def migrate_job_identity(db):
    if "creation_nonce" in {row[1] for row in db.execute("PRAGMA table_info(jobs)")}:
        return
    db.execute("ALTER TABLE jobs ADD COLUMN creation_nonce TEXT")
    # Serverless GETs discard the unpacked database. Derive a stable identity
    # for pre-upgrade rows until the next save. New jobs always get fresh randomness.
    tenant, = db.execute("SELECT id FROM tenant").fetchone()
    for job, in db.execute("SELECT id FROM jobs").fetchall():
        db.execute("UPDATE jobs SET creation_nonce=? WHERE id=?", (digest([tenant, job]), job))


def migrate(root):
    with connection((root / "registry.db").resolve().as_uri()+"?mode=rw",uri=True) as db:
        db.executescript("BEGIN IMMEDIATE;"+SUPPORT_SCHEMA)
        migrate_job_identity(db)
        if "once_only" not in {row[1] for row in db.execute("PRAGMA table_info(jobs)")}:
            db.execute("ALTER TABLE jobs ADD COLUMN once_only INTEGER DEFAULT 0")


def next_fire(m, now):
    if m["schedule"] == "webhook":
        return None
    if m["schedule"] == "daily 07:00 UTC":
        day = datetime.fromtimestamp(now, timezone.utc).replace(hour=7, minute=0, second=0, microsecond=0)
        return (day if day.timestamp() > now else day + timedelta(days=1)).timestamp()
    return now + m["schedule_seconds"]


def init(root, interval):
    if interval < 1:
        raise ValueError("Schedule must be at least one second")
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    (root / "objects").mkdir()
    with connection(root / "registry.db") as db:
        db.executescript(SCHEMA + SUPPORT_SCHEMA)
        db.execute("INSERT INTO tenant(id, interval) VALUES (?,?)", (uuid.uuid4().hex, interval))


class Engine:
    def __init__(self, root, model=None, *, execution=runtime):
        self.execution = execution
        self.model = model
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
                self.host = self.execution.Host()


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
        self.execution.verify(self.objects, m)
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
            job = db.execute("INSERT INTO jobs(state,creation_nonce) VALUES ('draft',?)",
                             (secrets.token_hex(16),)).lastrowid
            return self.plan(db, job, ask)

    def plan(self, db, job, ask):
        seconds = db.execute("SELECT interval FROM tenant").fetchone()[0]
        db.execute("UPDATE tenant SET wakes=wakes+1")
        # A closed grammar keeps extra effect requests visibly unclassified.
        pattern = (r"(?:(every morning|daily)[, ]+)?sync (?:new )?(?:crm leads|leads from (?:the )?crm) "
                   r"to (?:the )?warehouse[, ]+(?:dedupe|deduplicate) (?:on|by) email[.!]?")
        once_only = bool(re.search(r",\s*approve each write[.!]?$",ask.strip(),re.I))
        request = re.sub(r",\s*approve each write[.!]?$","",ask.strip(),flags=re.I)
        match = re.fullmatch(pattern, request, re.IGNORECASE)
        schedule = "daily 07:00 UTC" if match and match[1] else f"every {seconds}s"
        db.execute("UPDATE jobs SET schedule=?,once_only=? WHERE id=?", (schedule,once_only,job))
        return self.card(db, job, "plan", {
            "reads": "CRM leads", "writes": "Warehouse leads", "transform": "Newest lead per email",
            "trigger": schedule + (" for the requested morning sync" if match and match[1] else " for the scheduled fixture"),
            "language": "Go for repeated batch work, compiled to WASM",
            "connections": {k: k in self.broker.connected() for k in HOSTS},
            "effects": ["read CRM", "upsert warehouse"], "write approval": "once per effect" if once_only else "standing", "estimated cost": 0,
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
        artifact = self.execution.build(self.objects, patch, progress)
        m = dict(**artifact, name="CRM leads sync", language="Go / WASI", runtime=self.execution.environment(),
                 connections=HOSTS, grants=["read crm.test/leads",
                    ("once " if snapshot["once_only"] else "")+"upsert warehouse.test/leads"],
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


    def expire(self, now=None):
        """Close overdue effect approvals and return the number of runs expired."""
        with self.tx() as db:
            if now is None:
                now = time.time()
            # Match the runs while their cards are still waiting.
            expired = db.execute("""UPDATE runs SET status='expired' WHERE status='awaiting approval'
                AND EXISTS (SELECT 1 FROM cards c WHERE c.job=runs.job AND c.step='effect'
                  AND c.state='waiting' AND c.expiry<=?
                  AND json_extract(c.checkpoint,'$.occurrence')=runs.occurrence)""", (now,)).rowcount
            db.execute("UPDATE cards SET state='expired' WHERE step='effect' AND state='waiting' AND expiry<=?",
                       (now,))
            return expired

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
                    (current["state"] != "live" if step == "effect" else
                     current["state"] not in {"draft","tested","paused"}) or
                    (step == "patch" and current["incident"] != "schema drift")):
                raise ValueError("Stale authority")
            if action not in {"approve", "reject", "change"}:
                raise ValueError("Unknown decision")
            db.execute("UPDATE cards SET state=? WHERE id=?", (action, ident))
            if step == "effect":
                if action == "change":
                    raise ValueError("Exact effect approval required")
                key = (job,payload["occurrence"])
                status = "approved" if action == "approve" else "rejected"
                if not db.execute("""UPDATE runs SET status=? WHERE job=? AND occurrence=?
                              AND status='awaiting approval'""",(status,*key)).rowcount:
                    raise ValueError("Run is no longer awaiting approval")
                if action == "approve":
                    db.execute("INSERT INTO pending VALUES (?,?,?,?,?,?)",
                               (*key,current["pin"],json.dumps(payload["rows"]),json.dumps(payload["counts"]),ident))
                return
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
            db.execute("INSERT OR IGNORE INTO hooks VALUES (?,?)",(job,secrets.token_hex(32)))
            db.execute("UPDATE jobs SET pin=?,artifact=?,state='live',incident=NULL,failed=NULL,next=? WHERE id=?",
                       (pin, m["artifact"], next_fire(m, time.time()), job))

    def write_intent(self, job):
        # The fencing authority survives disk rollback. Commit there first so a
        # crash between the two commits fails closed at the next activation.
        authority = Path((self.root / "authority-path").read_text())
        with self.tx() as db:
            nonce = uuid.uuid4().hex
            with connection((authority / "effect-heads.db").as_uri()+"?mode=rw",uri=True) as journal:
                journal.execute("INSERT OR REPLACE INTO heads VALUES (?,?)", (job, nonce))
            db.execute("INSERT OR REPLACE INTO effect_heads VALUES (?,?)", (job, nonce))

    def enqueue(self, job, event, lane, timestamp=None, signature=None, failure=None):
        if lane not in {"webhook","manual"} or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}",event):
            raise ValueError("Invalid trigger")
        now = time.time()
        with self.tx() as db:
            j = db.execute("SELECT pin,state,incident FROM jobs WHERE id=?",(job,)).fetchone()
            if not j:
                raise ValueError("Inactive job")
            if lane == "webhook":
                hook = db.execute("SELECT secret FROM hooks WHERE job=?", (job,)).fetchone()
                if not hook:
                    raise PermissionError("Webhook not enrolled")
                secret, = hook
                message = f"{job}/{timestamp}/{event}".encode()
                if failure is not None:
                    message += f"/failure/{failure[0]}/{failure[1]}".encode()
                if abs(now-int(timestamp)) > 300 or not hmac.compare_digest(
                        hmac.digest(secret.encode(),message,"sha256").hex(),signature):
                    raise PermissionError("Webhook authentication failed")
            if db.execute("SELECT 1 FROM inbox WHERE job=? AND lane=? AND event=?", (job,lane,event)).fetchone():
                raise ValueError("Duplicate event")
            if db.execute("SELECT count(*) FROM inbox WHERE claimed IS NULL OR arrived>?",(now-60,)).fetchone()[0]>=128:
                raise ValueError("Trigger capacity reached")
            if failure is not None:
                if lane!="webhook" or j["state"]!="paused" or failure != (j["pin"],j["incident"]):
                    raise ValueError("Failure does not match the paused incident")
                if not db.execute("""UPDATE incidents SET events=events+1 WHERE job=? AND pin=? AND reason=?""",
                                  (job,*failure)).rowcount:
                    raise ValueError("Unknown incident")
            elif j["state"]!="live":
                raise ValueError("Inactive job")
            db.execute("INSERT INTO inbox VALUES (?,?,?,?,?,?)",(event,job,j["pin"],lane,now,now if failure else None))

    def read_batch(self, m, identity, refs, cursor=None):
        source = m.get("input", "leads")
        options = {"resource": source} if "input" in m else {}
        if source == "changes":
            options["after"] = int(cursor or 0)
        return self.broker.request(identity, refs["crm"], m["connections"]["crm"], "GET", **options)

    def write_batch(self, m, identity, refs, rows):
        options = {"resource": m["output"]} if "output" in m else {}
        if options and not rows:
            return {"committed": 0, "receipts": []}
        return self.broker.request(identity, refs["warehouse"], m["connections"]["warehouse"],
                                   "POST", rows, **options)

    def finish_batch(self, db, key, m, rows, cursor, receipt):
        if "output" in m:
            db.execute("INSERT INTO run_receipts VALUES (?,?,?,?)",
                       (*key,json.dumps(receipt["receipts"]),cursor))
        if cursor is not None:
            db.execute("UPDATE jobs SET watermark=? WHERE id=?", (cursor,key[0]))
        elif rows and m.get("input") != "invoices":
            db.execute("UPDATE jobs SET watermark=max(coalesce(watermark,''),?) WHERE id=?",
                       (max(r["updated_at"] for r in rows),key[0]))

    def _pending_effect(self, db):
        # An approved write can resume even when its run blocks a new poll.
        return db.execute("""SELECT p.*,c.checkpoint FROM pending p JOIN cards c ON c.id=p.card JOIN jobs j ON j.id=p.job
            AND j.pin=p.pin WHERE j.state='live' LIMIT 1""").fetchone()

    def runnable_work(self, db, *, pending_checked=False):
        """Return the next (kind, row) in dispatch order, or None without claiming it."""
        if not pending_checked:
            effect = self._pending_effect(db)
            if effect:
                return "effect", effect
        job = db.execute("SELECT * FROM dispatchable_jobs WHERE next<=? ORDER BY next LIMIT 1",
                         (time.time(),)).fetchone()
        if job:
            return "due", job
        event = db.execute("""SELECT i.* FROM inbox i JOIN dispatchable_jobs j ON j.id=i.job AND j.pin=i.pin
            WHERE i.claimed IS NULL ORDER BY arrived LIMIT 1""").fetchone()
        if event:
            return "inbox", event

    def resume_effect(self):
        with self.tx() as db:
            effect = self._pending_effect(db)
            if not effect:
                return False
            key = (effect["job"],effect["occurrence"])
            m = self.manifest(db,effect["pin"])
            db.execute("DELETE FROM pending WHERE job=? AND occurrence=?",key)
            db.execute("UPDATE runs SET status='claimed' WHERE job=? AND occurrence=?",key)
        status = Failure.NOT_ATTEMPTED
        counts = {}
        try:
            counts = json.loads(effect["counts"])
            rows = json.loads(effect["rows"])
            self.write_intent(key[0])
            with self.broker.session("dispatch",key[0],effect["pin"],m["grants"],once=effect["card"]) as (identity,refs):
                status = Failure.UNKNOWN
                receipt = self.write_batch(m, identity, refs, rows)
                counts["committed"] = receipt["committed"]
            if counts["committed"] == counts["accepted"]:
                status = "complete"
        except Exception as exc:
            status = getattr(exc, "failure_status", status)
            raise
        finally:
            with self.tx() as db:
                db.execute("UPDATE runs SET status=?,counts=? WHERE job=? AND occurrence=?",
                           (status,json.dumps(counts),*key))
                if status != "complete":
                    db.execute("UPDATE jobs SET state='paused',incident=? WHERE id=?",(status,key[0]))
                else:
                    self.finish_batch(db, key, m, rows, json.loads(effect["checkpoint"]).get("cursor"), receipt)
        return True

    def reschedule(self, manifest, previous):
        return next_fire(manifest, time.time())

    def dispatch(self, *, expiry_checked=False):
        # The VM calls dispatch even when idle. Check before either early return.
        if not expiry_checked:
            self.expire()
        self.services()
        if self.resume_effect():
            return
        with self.tx() as db:
            work = self.runnable_work(db, pending_checked=True)
            if not work:
                return
            kind, row = work
            if kind == "inbox":
                event = row
                j = db.execute("SELECT * FROM jobs WHERE id=?", (event["job"],)).fetchone()
                db.execute("UPDATE inbox SET claimed=? WHERE job=? AND lane=? AND event=?",
                           (time.time(),event["job"],event["lane"],event["event"]))
            else:
                j, event = row, None
            m = self.manifest(db, j["pin"])
            key = (j["id"], event["arrived"] if event else j["next"])
            db.execute("INSERT INTO runs VALUES (?,?,?,?,'claimed',NULL,NULL,0)",
                       (*key, j["pin"], m["artifact"]))
            if not event:
                db.execute("UPDATE jobs SET next=? WHERE id=?", (self.reschedule(m, j["next"]), j["id"]))
        start = time.monotonic()
        counts = {}
        batch = None
        status = Failure.NOT_ATTEMPTED
        try:
            with self.broker.session("dispatch", j["id"], j["pin"], m["grants"]) as (identity, refs):
                batch = self.read_batch(m, identity, refs, j["watermark"])
                output, counts = self.host.run(self.objects, m["artifact"], batch, refs, m.get("input", "leads"))
                operation = m.get("write_operation", "upsert warehouse.test/leads")
                needs_approval = "once "+operation in m["grants"] or (event and event["lane"] == "manual")
                if needs_approval and (output or "output" not in m):
                    with self.tx() as db:
                        self.card(db,j["id"],"effect",dict(operation=operation,
                                  rows=output,occurrence=key[1],counts=counts,cursor=batch.get("cursor")))
                        db.execute("UPDATE runs SET status='awaiting approval',counts=? WHERE job=? AND occurrence=?",
                                   (json.dumps(dict(counts, committed=0)), *key))
                    return
                if output or "output" not in m:
                    self.write_intent(j["id"])
                    status = Failure.UNKNOWN
                receipt = self.write_batch(m, identity, refs, output)
                counts["committed"] = receipt["committed"]
            if counts["committed"] != counts["accepted"]:
                raise Incomplete()
            status = "complete"
        except Drift:
            status = "schema drift"
        except Incomplete:
            counts.update(fetched=len(batch["rows"]), expected=batch["expected"])
            status = "completeness discrepancy"
        except Exception as exc:
            status = getattr(exc, "failure_status", status)
        with self.tx() as db:
            db.execute("UPDATE runs SET status=?,counts=?,duration=? WHERE job=? AND occurrence=?",
                       (status, json.dumps(counts), time.monotonic()-start, *key))
            if status == "complete":
                self.finish_batch(db, key, m, output, batch.get("cursor"), receipt)
            else:
                db.execute("UPDATE jobs SET state='paused',incident=?,failed=? WHERE id=?",
                           (status,json.dumps(batch),j["id"]))

                if status == "schema drift":
                    db.execute("""INSERT INTO incidents(job,pin,reason,events) VALUES (?,?,?,1)
                        ON CONFLICT(job,pin,reason) DO UPDATE SET events=events+1""",(j["id"],j["pin"],status))

    def author_candidate(self, db):
        """Select the first eligible job. Only wake() can claim an investigation."""
        return db.execute("""SELECT * FROM jobs WHERE state='build queued' OR
            (incident='schema drift'
             AND NOT EXISTS (SELECT 1 FROM cards WHERE job=jobs.id AND step='patch' AND parent_pin=jobs.pin)
             AND EXISTS (SELECT 1 FROM incidents WHERE job=jobs.id AND pin=jobs.pin
                         AND reason=jobs.incident AND investigations=0)
             AND (SELECT budget FROM model_meter)>0)
            ORDER BY id LIMIT 1""").fetchone()

    def wake(self):
        # A crash releases this kernel lock. Queued work is then retried from its
        # persisted step without consuming another approval or blocking dispatch.
        with (self.root / "author.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            with self.tx() as db:
                j = self.author_candidate(db)
                if not j:
                    return
                patch = j["incident"] == "schema drift"
                if patch:
                    admitted = db.execute("""UPDATE incidents SET investigations=1
                        WHERE job=? AND pin=? AND reason=? AND investigations=0 AND
                        (SELECT budget FROM model_meter)>0""", (j["id"],j["pin"],j["incident"]))
                    if not admitted.rowcount:
                        return
                    db.execute("UPDATE model_meter SET budget=budget-1")
                    db.execute("UPDATE tenant SET wakes=wakes+1")
                    if self.model is not None:
                        # Reserve a call before crossing the model boundary. An
                        # uncertain failure still counts against the reservation.
                        db.execute("UPDATE model_meter SET calls=calls+1")
            self.services()
            try:
                if patch and self.model is not None:
                    self.model("schema drift")
                self.preview(j["id"], patch)
            except Exception:
                with self.tx() as db:
                    db.execute("UPDATE jobs SET state='paused',incident='authoring test failed' WHERE id=?", (j["id"],))
                raise
            finally:
                with self.tx() as db:
                    db.execute("UPDATE tenant SET agent='idle'")
