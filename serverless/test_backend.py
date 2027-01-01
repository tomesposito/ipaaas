"""Run after build.py --jobs-only. No AWS connection or vendor account required."""
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from cryptography.exceptions import InvalidTag

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tenant"))
import backend
from broker import Broker, HOSTS
from engine import ASK, Engine
from state import Conflict, MAX_ITEM, Store, WorkspaceFull, pack


class MemoryTable:
    class exceptions:
        class ConditionalCheckFailedException(Exception):
            pass

    def __init__(self):
        self.items = {}
        self.unavailable = False

    def get_item(self, *, Key, **kwargs):
        item = self.items.get(Key["id"]["S"])
        return {"Item": item} if item else {}

    def delete_item(self, *, Key, **kwargs):
        self.items.pop(Key["id"]["S"], None)

    def put_item(self, *, Item, **kwargs):
        if self.unavailable:
            raise TimeoutError
        key = Item["id"]["S"]
        previous = self.items.get(key, {})
        if key == "workspace":
            expected = kwargs.get("ExpressionAttributeValues", {}).get(":old")
            if expected != previous.get("revision"):
                raise self.exceptions.ConditionalCheckFailedException
        self.items[key] = Item


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.table = MemoryTable()
        self.store = Store(self.table, "local", secrets.token_bytes(32))
        self.store.initialize(300)
        for scope in (patch.dict(os.environ, OWNER_ARN="owner", QUEUE_ARN="queue", QUEUE_URL="url"),
                      patch.object(backend, "storage", return_value=self.store),
                      patch.object(backend.boto3, "client")):
            scope.start()
            self.addCleanup(scope.stop)

    def request(self, path, status=200, user="owner", **data):
        method = "POST" if data else "GET"
        event = {"requestContext": {"authorizer": {"iam": {"userArn": user}},
                                    "http": {"method": method}}, "rawPath": path,
                 "body": urlencode({"csrf": self.store.csrf, **data}) if data else ""}
        response = backend.web(event, None)
        self.assertEqual(response["statusCode"], status, path)
        return response["body"]

    def tick(self, message="tick"):
        backend.worker({"Records": [{"eventSource": "aws:sqs", "eventSourceARN": "queue",
                                     "body": message}]}, None)

    @contextmanager
    def transaction(self):
        with self.store.load() as (workspace, revision):
            with workspace.tx() as db:
                yield db
            self.store.save(workspace.root, revision)

    def rows(self, query, database="registry.db"):
        with self.store.load() as (workspace, _):
            db = sqlite3.connect(workspace.root / database)
            try:
                return db.execute(query).fetchall()
            finally:
                db.close()

    def approve(self, step):
        [(ident,)] = self.rows("SELECT id FROM cards WHERE state='waiting' AND step='" + step + "'")
        self.request("/resolve", 303, id=ident, action="approve")
        return ident

    def pin(self):
        self.request("/ask", 303, ask=ASK)
        self.approve("plan")
        for name, host in HOSTS.items():
            self.request("/connect", 303, name=name, host=host)
        first = self.approve("first use")
        self.tick("wake")
        self.assertEqual(self.rows("SELECT count(*) FROM leads", "fixtures.db"), [(0,)])
        self.request("/resolve", 409, id=first, action="approve")
        self.assertIn("Approve & pin", self.request("/"))
        self.approve("test")
        self.approve("pin")

    def test_rejected_plans_stay_bounded(self):
        with self.store.load() as (workspace, revision):
            waiting = workspace.ask(ASK)
            for _ in range(25):
                for _ in range(100):
                    workspace.resolve(workspace.ask(ASK), "reject")
                self.store.save(workspace.root, revision)
                item = self.table.items["workspace"]
                revision = item["revision"]["S"]
                self.assertLess(len(item["snapshot"]["B"]), 16 * 1024)
        self.assertEqual(self.rows("SELECT state FROM jobs"), [("draft",)])
        self.assertEqual(self.rows("SELECT id FROM cards"), [(waiting,)])
        self.assertEqual(self.approve("plan"), waiting)

    def test_full_unpinned_workspace_recovers_on_unrelated_save(self):
        with self.store.load() as (workspace, revision):
            for _ in range(2500):
                workspace.resolve(workspace.ask(ASK), "reject")
            legacy = pack(workspace.root)
            self.assertGreater(len(legacy), MAX_ITEM)
            # Simulate a pre-upgrade snapshot exactly at its configured limit.
            with patch("state.pack", return_value=legacy), patch("state.MAX_ITEM", len(legacy) + 28):
                self.store.save(workspace.root, revision)
        self.assertEqual(self.rows("SELECT count(*), count(pin) FROM jobs"), [(2500, 0)])
        self.request("/connect", 303, name="crm", host=HOSTS["crm"])
        self.assertFalse(self.rows("SELECT * FROM jobs"))
        self.assertFalse(self.rows("SELECT * FROM cards"))
        self.assertLess(len(self.table.items["workspace"]["snapshot"]["B"]), 16 * 1024)

    def test_waiting_card_protects_even_an_abandoned_job(self):
        with self.store.load() as (workspace, revision):
            plan = workspace.ask(ASK)
            with workspace.tx() as db:
                job, = db.execute("SELECT id FROM jobs").fetchone()
                waiting = workspace.card(db, job, "first use", {})
            workspace.resolve(plan, "reject")
            self.store.save(workspace.root, revision)
        self.assertEqual(self.rows("SELECT id FROM jobs"), [(job,)])
        self.assertEqual(self.rows("SELECT id FROM cards WHERE state='waiting'"), [(waiting,)])

    def test_delivery_after_failed_commit_and_duplicate_tick(self):
        self.pin()
        due = time.time() - 640  # two missed ticks plus a 40 second delay
        with self.transaction() as db:
            db.execute("UPDATE jobs SET next=?", (due,))
        self.table.unavailable = True
        with self.assertRaises(TimeoutError):
            self.tick()
        self.table.unavailable = False
        self.assertFalse(self.rows("SELECT * FROM runs"))
        self.assertFalse(self.rows("SELECT * FROM leads", "fixtures.db"))
        self.tick()
        self.tick()
        self.assertEqual(self.rows("SELECT next FROM jobs"), [(due + 900,)])
        [(status, counts, pin)] = self.rows("SELECT status,counts,pin FROM runs")
        self.assertEqual(status, "complete")
        self.assertEqual(json.loads(counts), dict(fetched=4, accepted=2, rejected=1, duplicates=1, committed=2))
        self.assertEqual(self.rows("SELECT count(*) FROM leads", "fixtures.db"), [(2,)])
        self.assertIn("scheduler active", self.request("/jobs"))
        self.request("/manual", 303, job=1)
        self.tick()
        self.assertIn(("awaiting approval",), self.rows("SELECT status FROM runs"))
        self.approve("effect")
        self.tick()
        self.tick()
        self.assertEqual(self.rows("SELECT status FROM runs"), [("complete",), ("complete",)])
        self.request("/remove", 303, **self.delete_form())
        self.assertFalse(self.rows("SELECT * FROM jobs"))
        self.assertFalse(self.rows("SELECT * FROM cards"))
        self.assertIn("No pinned jobs yet", self.request("/jobs"))

    def test_idle_tick_expires_only_the_due_effect(self):
        self.pin()
        now = int(time.time())
        with patch("time.time", return_value=now - 3600):
            self.request("/ask", 303, ask=ASK)
            self.request("/manual", 303, job=1)
            self.tick("wake")
        with patch("time.time", return_value=now - 60):
            self.request("/manual", 303, job=1)
            self.tick("wake")
        self.assertEqual(self.rows("SELECT status FROM runs"), [("awaiting approval",)] * 2)
        with patch("time.time", return_value=now):
            self.tick()
        self.assertEqual(self.rows("SELECT status FROM runs ORDER BY occurrence"),
                         [("expired",), ("awaiting approval",)])
        self.assertEqual(self.rows("SELECT state FROM cards WHERE step='effect' ORDER BY expiry"),
                         [("expired",), ("waiting",)])
        self.assertEqual(self.rows("SELECT state FROM cards WHERE step='plan' AND job=2"), [("waiting",)])
        self.assertFalse(self.rows("SELECT * FROM pending"))
        self.assertFalse(self.rows("SELECT * FROM leads", "fixtures.db"))
        self.approve("effect")
        self.tick()
        self.assertEqual(self.rows("SELECT status FROM runs ORDER BY occurrence"), [("expired",), ("complete",)])

    def delete_form(self):
        form = self.request("/jobs").split('action="/remove">', 1)[1].split("</form>", 1)[0]
        return dict(re.findall(r'name="([^"]+)" value="([^"]*)"', form))

    def test_stale_delete_preserves_recreated_job(self):
        self.pin()
        stale = self.delete_form()
        self.request("/remove", 303, **stale)
        self.pin()
        current = self.delete_form()
        self.assertNotEqual(stale["creation_nonce"], current["creation_nonce"])
        self.assertEqual({**stale, "creation_nonce": current["creation_nonce"]}, current)

        self.request("/manual", 303, job=current["job"])
        self.tick()
        self.assertEqual(self.rows("SELECT status FROM runs"), [("awaiting approval",)])
        self.assertEqual(self.rows("SELECT state FROM cards WHERE step='effect'"), [("waiting",)])
        before = self.table.items["workspace"]["snapshot"]["B"]
        self.assertIn("out of date", self.request("/remove", 409, **stale))
        self.assertEqual(self.table.items["workspace"]["snapshot"]["B"], before)
        self.approve("effect")
        self.tick()
        self.assertEqual(self.rows("SELECT status FROM runs"), [("complete",)])
        self.request("/remove", 303, **current)
        for table in ("jobs", "runs", "cards", "pending"):
            self.assertFalse(self.rows(f"SELECT * FROM {table}"))

    def test_delete_after_registry_upgrade(self):
        self.pin()
        with self.transaction() as db:
            db.execute("ALTER TABLE jobs DROP COLUMN creation_nonce")
        current = self.delete_form()
        old = current.copy()
        del old["creation_nonce"]
        self.assertIn("out of date", self.request("/remove", 409, **old))
        self.assertEqual(current, self.delete_form())
        self.request("/remove", 303, **current)
        self.assertFalse(self.rows("SELECT * FROM jobs"))

    def test_batched_triggers_and_revoked_pending_effect(self):
        self.pin()
        for _ in range(2):
            self.request("/manual", 303, job=1)
        self.tick()
        self.assertEqual(self.rows("SELECT status FROM runs"), [("awaiting approval",)] * 2)
        [(card,)] = self.rows("SELECT id FROM cards WHERE step='effect' LIMIT 1")
        self.request("/resolve", 303, id=card, action="approve")
        self.request("/revoke", 303, name="warehouse")
        self.tick()
        self.tick()
        self.assertCountEqual(self.rows("SELECT status FROM runs"),
                              [("not attempted",), ("awaiting approval",)])
        self.check_failure("not attempted")

    def check_failure(self, status, committed=0):
        self.assertEqual(self.rows("SELECT state,incident,watermark FROM jobs"),
                         [("paused", status, None)])
        self.assertEqual(self.rows("SELECT status FROM runs WHERE status != 'awaiting approval'"),
                         [(status,)])
        self.assertEqual(self.rows("SELECT count(*) FROM leads", "fixtures.db"), [(committed,)])
        page = self.request("/jobs")
        badge = "unknown" if status == "effect unknown" else "failure"
        self.assertIn(f'class="status status-{badge}"', page)
        self.assertIn(f"Job 1 · {status}", page)

    def test_scheduled_write_refused_before_send(self):
        self.pin()
        self.request("/revoke", 303, name="warehouse")
        with self.transaction() as db:
            db.execute("UPDATE jobs SET next=0")
        with patch.object(http.client.HTTPConnection, "putrequest", autospec=True,
                          side_effect=http.client.HTTPConnection.putrequest) as wire:
            self.tick()
        self.assertEqual([call.args[1] for call in wire.call_args_list], ["GET"])
        self.check_failure("not attempted")

    def test_read_failure_before_write(self):
        self.pin()
        with self.transaction() as db:
            db.execute("UPDATE jobs SET next=0")
        with patch.object(Engine, "read_batch", side_effect=TimeoutError):
            self.tick()
        self.check_failure("not attempted")

    def test_resumed_connection_refused(self):
        self.pin()
        self.request("/manual", 303, job=1)
        self.tick()
        self.approve("effect")
        with patch.object(http.client.HTTPConnection, "connect", side_effect=ConnectionRefusedError):
            self.tick()
        self.check_failure("failed safely")

    def test_resumed_reply_lost_after_commit(self):
        self.pin()
        self.request("/manual", 303, job=1)
        self.tick()
        self.approve("effect")
        original = Broker.request

        def drop_reply(*args, **kwargs):
            original(*args, **kwargs)
            raise ConnectionResetError

        with patch.object(Broker, "request", drop_reply):
            self.tick()
        self.check_failure("effect unknown", committed=2)

    def test_owner_boundary_and_queue(self):
        self.request("/", 403, user="someone else")
        self.request("/claim", 404, claim="unavailable")
        self.request("/ask", 403, csrf="invalid", ask=ASK)
        with self.assertRaises(ValueError):
            self.tick("run arbitrary operation")
        self.assertFalse(self.rows("SELECT * FROM jobs"))

    def test_conflicts_never_overwrite_or_reinitialize(self):
        with self.store.load() as (stale, revision):
            with self.transaction() as db:
                db.execute("UPDATE tenant SET interval=900")
            with self.assertRaises(Conflict):
                self.store.save(stale.root, revision)
        with self.assertRaises(Conflict):
            self.store.initialize(60)
        self.assertEqual(self.rows("SELECT interval FROM tenant"), [(900,)])
        with patch("state.MAX_ITEM", 20), self.assertRaises(WorkspaceFull):
            with self.transaction() as db:
                db.execute("UPDATE tenant SET interval=300")
        self.assertEqual(self.rows("SELECT interval FROM tenant"), [(900,)])
        self.table.items["workspace"]["revision"]["S"] = "tampered"
        with self.assertRaises(InvalidTag):
            self.tick()


if __name__ == "__main__":
    unittest.main()
