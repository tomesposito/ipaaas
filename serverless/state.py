"""One personal workspace, committed atomically with its fixture effects."""
from contextlib import contextmanager
import hashlib
import hmac
import os
from pathlib import Path
import struct
import tempfile
import time
import uuid
import zlib

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import engine
import runner

# Only these databases ever cross an invocation boundary. Objects come from the
# immutable deployment. Unpack fixed filenames, never names supplied by a caller.
FILES = ("registry.db", "vault.db", "fixtures.db")
WORKSPACE = {"id": {"S": "workspace"}}
HEARTBEAT = {"id": {"S": "scheduler"}}
MAX_ITEM = 360 * 1024
RUN_HISTORY = 50


class Conflict(Exception):
    """A different invocation already published an updated snapshot."""


class WorkspaceFull(Exception):
    pass


class PersonalEngine(engine.Engine):
    def __init__(self, root):
        super().__init__(root, execution=runner)

    def reschedule(self, manifest, previous):
        # EventBridge ticks can arrive partway through a minute. Advance from
        # the approved cadence and coalesce missed intervals into one run.
        now = time.time()
        if manifest["schedule"] == "daily 07:00 UTC":
            return engine.next_fire(manifest, now)
        period = manifest["schedule_seconds"]
        intervals = max(1, int((now - previous) // period) + 1)
        return previous + period * intervals

    def write_intent(self, job):
        # The only permitted destination is the local warehouse fixture. The
        # durable write IS the conditional snapshot commit, including the run.
        # Live destinations would need an independent durable intent journal.
        with self.tx() as db:
            pin, = db.execute("SELECT pin FROM jobs WHERE id=?", (job,)).fetchone()
            self.manifest(db, pin)  # runner.verify enforces the closed fixture pair.

    def close(self):
        if self.broker:
            self.broker.server.shutdown()
            self.broker.server.server_close()

    def remove(self, job, pin, creation_nonce):
        with self.tx() as db:
            if not db.execute("DELETE FROM jobs WHERE id=? AND pin=? AND creation_nonce=?",
                              (job, pin, creation_nonce)).rowcount:
                raise ValueError("This delete form is out of date. Reload Jobs and check the job before deleting it.")
            for table in ("cards", "inbox", "runs", "run_receipts", "effect_heads", "hooks",
                          "pending", "incidents"):
                db.execute(f"DELETE FROM {table} WHERE job=?", (job,))
            prune_versions(db)


def prune_versions(db):
    db.execute("""DELETE FROM versions WHERE pin NOT IN
        (SELECT pin FROM jobs WHERE pin IS NOT NULL UNION SELECT json_extract(checkpoint,'$.digest')
         FROM cards WHERE step IN ('test','patch','pin'))""")


def trim_abandoned(root):
    # An unpinned workspace may never have runnable work to trigger trim_history.
    with PersonalEngine(root).tx() as db:
        if not db.execute("SELECT 1 FROM jobs WHERE state='abandoned' AND pin IS NULL").fetchone():
            return
        # pack() includes SQLite free pages. Clear their old contents even on
        # builds where secure_delete defaults to off.
        db.execute("PRAGMA secure_delete=ON")
        db.execute("""CREATE TEMP TABLE abandoned AS
            SELECT id FROM jobs WHERE state='abandoned' AND pin IS NULL
            AND id NOT IN (SELECT job FROM cards WHERE state='waiting' OR step='effect')""")
        db.execute("DELETE FROM cards WHERE job IN (SELECT id FROM abandoned)")
        db.execute("DELETE FROM jobs WHERE id IN (SELECT id FROM abandoned)")
        prune_versions(db)


def pack(root):
    data = bytearray()
    for name in FILES:
        path = root / name
        raw = path.read_bytes() if path.exists() else b""
        data.extend(struct.pack(">I", len(raw)))
        data.extend(raw)
    return zlib.compress(data)


def unpack(root, data):
    raw = zlib.decompress(data)
    for name in FILES:
        n, = struct.unpack_from(">I", raw)
        raw = raw[4:]
        if n > len(raw) or (not n and name == "registry.db"):
            raise ValueError("Invalid workspace")
        if n:
            (root / name).write_bytes(raw[:n])
        raw = raw[n:]
    if raw:
        raise ValueError("Unexpected workspace data")


class Store:
    def __init__(self, db, table, key):
        self.db, self.table = db, table
        self.cipher = AESGCM(key)
        self.csrf = hmac.new(key, ("csrf:" + table).encode(), hashlib.sha256).hexdigest()

    def _aad(self, revision):
        return f"errand:1:{self.table}:{revision}".encode()

    def save(self, root, previous):
        trim_abandoned(root)
        revision = uuid.uuid4().hex
        nonce = os.urandom(12)
        body = nonce + self.cipher.encrypt(nonce, pack(root), self._aad(revision))
        if len(body) > MAX_ITEM:
            raise WorkspaceFull()
        guard = {"ConditionExpression": "attribute_not_exists(id)"}
        if previous is not None:
            guard = dict(ConditionExpression="revision = :old",
                         ExpressionAttributeValues={":old": {"S": previous}})
        try:
            self.db.put_item(TableName=self.table, Item={**WORKSPACE, "revision": {"S": revision},
                                                       "snapshot": {"B": body}}, **guard)
        except self.db.exceptions.ConditionalCheckFailedException as exc:
            raise Conflict() from exc

    def initialize(self, seconds):
        """Explicit provisioning only. Missing data is never silently reset."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "tenant"
            engine.init(root, seconds)
            self.save(root, None)

    @contextmanager
    def load(self):
        item = self.db.get_item(TableName=self.table, Key=WORKSPACE, ConsistentRead=True)["Item"]
        revision = item["revision"]["S"]
        body = item["snapshot"]["B"]
        snapshot = self.cipher.decrypt(body[:12], body[12:], self._aad(revision))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            unpack(root, snapshot)
            (root / "objects").symlink_to(runner.ASSETS / "objects", target_is_directory=True)
            workspace = PersonalEngine(root)
            try:
                with workspace.tx() as db:
                    engine.migrate_job_identity(db)
                yield workspace, revision
            finally:
                workspace.close()

    def heartbeat(self):
        self.db.put_item(TableName=self.table, Item={**HEARTBEAT, "seen": {"N": str(int(time.time()))}})

    def active(self):
        item = self.db.get_item(TableName=self.table, Key=HEARTBEAT, ConsistentRead=True).get("Item")
        return bool(item and time.time() - int(item["seen"]["N"]) < 180)


def trim_history(workspace):
    """Retain the latest settled runs, never drop an unresolved approval."""
    with workspace.tx() as db:
        db.execute("""DELETE FROM runs WHERE rowid IN (
            SELECT rowid FROM (SELECT rowid, row_number() OVER (
                PARTITION BY job ORDER BY occurrence DESC) AS position FROM runs
                WHERE status IN ('complete','rejected','expired')) WHERE position > ?)""", (RUN_HISTORY,))
        db.execute("""DELETE FROM cards WHERE step='effect' AND state IN ('spent','reject','expired')
                      AND NOT EXISTS (SELECT 1 FROM runs WHERE runs.job=cards.job AND
                        runs.occurrence=json_extract(cards.checkpoint,'$.occurrence'))""")
        db.execute("""DELETE FROM inbox WHERE claimed IS NOT NULL AND claimed<?""", (time.time()-600,))
