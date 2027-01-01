"""Pinned Phase 4 workloads against the loopback recording doubles."""
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import partial
import hashlib
from http.client import RemoteDisconnected
import json
import multiprocessing
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

from acceptance import until
from database import connection
from drills import due, engine, sql
from engine import Engine, init
import recording_doubles
from reference_suite import destination, preview_and_pin, runs
import runtime
from sandbox_connectors import AIRTABLE, GITHUB, HUBSPOT, SHEETS, SLACK, STRIPE
import watchdog
from watchdog import activate, eligible, lock, worker


TEMPLATES = (
    ("github-issues", GITHUB),
    ("slack-messages", SLACK),
    ("sheets-append", SHEETS),
    ("stripe-read", STRIPE),
    ("hubspot-sync", HUBSPOT),
    ("airtable-records", AIRTABLE),
)
EPOCH = 1767225600  # 2026-01-01 UTC
HUBSPOT_SEARCH = "/crm/v3/objects/contacts/search"
TIME_SCALE = 10


def stamp(n):
    return datetime.fromtimestamp(EPOCH + n, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def seed(e, m, n):
    """Add one source event. Leave all prior effects visible to the next read."""
    host = m["connections"]["crm"]
    email, name = f"member{n}@example.test", f"Member {n}"
    if host == SHEETS:
        cells = [str(n), email, name, stamp(n)]
        with connection(e.broker.fixture) as db:
            db.executemany("INSERT INTO sheets_cells VALUES ('Contacts',?,?,?)",
                           [(n, col, json.dumps(cell)) for col, cell in enumerate(cells, 1)])
        return
    if host == GITHUB:
        # The double assigns the next number to the newly created open issue.
        row = dict(number=10 * n, title=name, body="Closed", state="closed", updated_at=stamp(n))
    elif host == SLACK:
        row = dict(id=str(n), real_name=name, profile=dict(email=email), updated=EPOCH + n)
    elif host == STRIPE:
        row = dict(id=f"ch_{n}", object="charge", amount=1000 * n, currency="usd",
                   customer="cus_fixture_1", livemode=False, paid=True, created=EPOCH + n)
    elif host == HUBSPOT:
        row = dict(id=str(n), createdAt=stamp(n), updatedAt=stamp(n), archived=False,
                   properties=dict(email=email, firstname="Member", lastname=str(n),
                                   hs_lastmodifieddate=stamp(n)))
    else:
        assert host == AIRTABLE
        row = dict(id=f"rec{n}", createdTime=stamp(n),
                   fields=dict(Name=name, Email=email, Updated=stamp(n)))
    destination(e, "INSERT INTO source_rows VALUES (?,?,?,?)", (host, m["input"], n, json.dumps(row)))


class LibraryHost(runtime.Host):
    """Fixture mappings around the same compiled contact and invoice jobs as B-06.

    The templates describe connector operations. These test transforms carry
    the source time as a batch cursor for writes without an updated_at field.
    """

    def __init__(self, output):
        super().__init__()
        self.output = output

    def run(self, root, artifact, batch, refs, workload):
        source = batch["rows"]
        if workload == "charges":
            # Under the read-only pin no charge is an invoice draft. Only
            # the separately approved staging workload maps charges to drafts.
            if self.output == "invoice-drafts":
                drafts = [dict(invoice=r["id"], payee=r["customer"], amount_minor=r["amount"],
                               currency=r["currency"].upper()) for r in source]
                batch["cursor"] = max(r["created"] for r in source)
                batch = dict(batch, rows=drafts)
            return super().run(root, artifact, batch, refs, "invoices")

        contacts = source
        if workload == "issues":
            # Only closed sources generate follow-ups. The contact job rejects
            # blank emails, so it also accounts for open issues on reread.
            contacts = [dict(id=str(r["number"]), name=r["title"], updated_at=r["updated_at"],
                             email=f'{r["number"]}@example.test' if r["state"] == "closed" else "")
                        for r in source]
        rows, counts = super().run(root, artifact, dict(batch, rows=contacts), refs, "contacts")
        if self.output in ("issues", "messages"):
            batch["cursor"] = max(int(datetime.fromisoformat(r["updated_at"].replace("Z", "+00:00")).timestamp())
                                  for r in rows)
        return [self.project(row) for row in rows], counts

    def project(self, row):
        key = "sync-" + row["id"]
        if self.output == "issues":
            return dict(key=key, title="Follow up " + row["name"], body="Source " + row["id"])
        if self.output == "messages":
            return dict(key=key, channel="C-GENERAL", text="Welcome " + row["name"])
        if self.output == "values":
            return dict(row, key=key, sheet="Appends")
        assert self.output in ("contacts", "records")
        return dict(key=key, email=row["email"], name=row["name"], updated_at=row["updated_at"])


def approve_drafts(e, m, pin, n):
    [(card, raw)] = sql(e.root, """SELECT id,checkpoint FROM cards
                                    WHERE parent_pin=? AND step='effect' AND state='waiting'""", (pin,))
    checkpoint = json.loads(raw)
    assert checkpoint["operation"] == m["write_operation"]
    assert checkpoint["rows"] == [dict(invoice=f"ch_{i}", payee="cus_fixture_1",
                                       currency="USD", amount_minor=1000 * i) for i in range(1, n + 1)]
    e.resolve(card, "approve")


def receipt(m, n):
    host = m["connections"]["warehouse"]
    key = {GITHUB: f"sync-{10 * n}", AIRTABLE: f"sync-rec{n}", STRIPE: f"ch_{n}"}.get(host, f"sync-{n}")
    return json.dumps([host, m["output"], key], separators=(",", ":"))


def check_pin(e, m, pin):
    assert runtime.digest(m) == pin
    assert sql(e.root, "SELECT pin,artifact FROM jobs") == [(pin, m["artifact"])]
    assert sql(e.root, "SELECT DISTINCT pin,artifact,cost FROM runs") == [(pin, m["artifact"], 0)]
    assert sql(e.root, "SELECT calls FROM model_meter") == [(0,)]
    assert sql(e.root, "SELECT wakes FROM tenant") == [(0,)]


def check_checkpoint(e, m, pin, statuses):
    """Only complete occurrences can own receipts or move the watermark."""
    check_pin(e, m, pin)
    host = m["connections"]["crm"]
    history = sql(e.root, "SELECT occurrence,status,counts FROM runs ORDER BY occurrence")
    assert [status for _, status, _ in history] == statuses, history
    saved = []
    for occurrence, status, raw in history:
        counts = json.loads(raw)
        n = len(saved) + 1
        assert counts["accepted"] == n
        assert counts.get("committed", 0) == (n if status == "complete" else 0)
        if status == "complete":
            cursor = EPOCH + n if host in (GITHUB, SLACK, STRIPE) else None
            receipts = [receipt(m, i) for i in range(1, n + 1)]
            saved.append((1, occurrence, json.dumps(receipts), cursor))
    assert sql(e.root, "SELECT job,occurrence,receipts,cursor FROM run_receipts ORDER BY occurrence") == saved
    state = ("paused", "effect unknown") if statuses[-1] == "effect unknown" else ("live", None)
    watermark = saved[-1][-1] or stamp(len(saved))
    assert sql(e.root, "SELECT state,incident,watermark FROM jobs") == [(*state, watermark)]
    assert not sql(e.root, "SELECT * FROM pending")
    if host == STRIPE:
        assert sql(e.root, "SELECT state FROM cards WHERE step='effect'") == [("spent",)] * len(statuses)
    if host == AIRTABLE:
        # Recovery must rebuild the lost PATCH's local binding from the table.
        bindings = sql(e.root, "SELECT marker,record_id FROM airtable_receipts ORDER BY record_id",
                       database="vault.db")
        assert bindings == [(marker(m, i), f"rec{i}") for i in range(1, len(saved) + 1)]


def marker(m, i):
    return hashlib.sha256(receipt(m, i).encode()).hexdigest()


def effects(e, m):
    host = m["connections"]["warehouse"]
    log = destination(e, "SELECT origin,resource,business_key,payload FROM effects ORDER BY rowid")
    for i, (origin, resource, key, raw) in enumerate(log, 1):
        assert origin == host and resource == ("appends" if host == SHEETS else m["output"])
        payload = json.loads(raw)
        expected = marker(m, i)
        if host in (GITHUB, SLACK):
            text = payload["body" if host == GITHUB else "text"]
            assert text.endswith(f"\n<!-- errand-effect:{expected} -->")
        elif host == SHEETS:
            assert payload["values"][4] == "errand-effect:" + expected
        elif host == HUBSPOT:
            assert payload["properties"]["errand_effect"] == expected
        elif host == AIRTABLE:
            assert payload["fields"]["ErrandEffect"] == expected
        else:
            assert host == STRIPE and key == receipt(m, i)
            assert payload["metadata[errand_effect]"] == expected
    return log


def mutations(e):
    return destination(e, """SELECT method,path,replay_key FROM requests r JOIN wire_headers h
                             ON r.rowid=h.request_id WHERE preview=0 AND method IN ('POST','PATCH')
                             AND path!=? ORDER BY r.rowid""", (HUBSPOT_SEARCH,))


def lose_ack(e, m, pin):
    """Close the HTTP request after the double commits, before sending headers."""
    seed(e, m, 2)
    due(e.root, 1)
    stripe = m["connections"]["crm"] == STRIPE
    if stripe:
        e.dispatch()
        approve_drafts(e, m, pin, 2)
    handler = e.broker.server.RequestHandlerClass
    reply = handler.reply
    dropped = []

    def disconnect(request, value, code=200):
        # Stripe sends the prior item again first. A second connection to
        # the fixture DB must see both effects before we drop the new reply.
        if (not dropped and code in (200, 201) and request.command in ("POST", "PATCH")
                and request.path != HUBSPOT_SEARCH and request.headers["X-Fixture-Preview"] == "0"
                and destination(e, "SELECT count(*) FROM effects") == [(2,)]):
            dropped.append((request.command, request.path))
            request.close_connection = True
            return
        reply(request, value, code)

    with patch.object(handler, "reply", disconnect), \
            patch.object(recording_doubles, "hubspot_write_stamp", return_value=stamp(2)):
        try:
            e.dispatch()
        except RemoteDisconnected:
            # resume_effect persists the pause in finally and propagates the error.
            if not stripe:
                raise
    attempts = mutations(e)
    assert len(attempts) == (3 if stripe else 2) and dropped == [attempts[-1][:2]]
    if stripe:
        assert [key for _, _, key in attempts] == [marker(m, i) for i in (1, 1, 2)]
    assert len(effects(e, m)) == 2
    check_checkpoint(e, m, pin, ["complete", "effect unknown"])


def fixture_host(m):
    assert m["fixture_source"] == runtime.digest(Path(__file__).read_bytes())
    return patch.object(runtime, "Host", partial(LibraryHost, m["output"]))


def replacement(root, authority):
    """Start the watchdog's worker in a fresh interpreter, using the persisted pin."""
    with lock(authority):
        assert eligible(root, authority)
        e = Engine(root)
        with e.tx() as db:
            pin, = db.execute("SELECT pin FROM jobs").fetchone()
            m = e.manifest(db, pin)
        with fixture_host(m):
            worker(root, time.monotonic())


@contextmanager
def restarted(root, authority):
    proc = multiprocessing.get_context("spawn").Process(target=replacement, args=(root, authority))
    proc.start()

    def wait_for(predicate):
        def check():
            assert proc.is_alive(), f"Replacement worker exited with {proc.exitcode}"
            return predicate()
        until(check)

    try:
        wait_for(lambda: (root / "worker-alive").exists())
        yield wait_for
    finally:
        proc.terminate()
        proc.join(timeout=10)
        assert not proc.is_alive()


def recover(e, authority, m, pin):
    before = effects(e, m)
    attempts = mutations(e)
    traffic = destination(e, "SELECT count(*) FROM requests")
    due(e.root, 1)  # Even overdue work must stay paused across a restart.
    with restarted(e.root, authority) as wait_for:
        check_checkpoint(e, m, pin, ["complete", "effect unknown"])
        assert destination(e, "SELECT count(*) FROM requests") == traffic
        assert effects(e, m) == before

        # Fixture owner reconciled both markers. Reapprove the tested version
        # for a new occurrence, leaving the uncertain run and spent cards alone.
        with e.tx() as db:
            card = e.card(db, 1, "test", dict(manifest=m, digest=pin, replaces=pin,
                                             artifact_short=m["artifact"][:12]))
        e.resolve(e.resolve(card, "approve"), "approve")
        due(e.root, 1)
        host = m["connections"]["crm"]
        if host == STRIPE:
            wait_for(lambda: runs(e)[-1][0] == "awaiting approval")
            assert mutations(e) == attempts
            approve_drafts(e, m, pin, 2)
        wait_for(lambda: [status for status, _ in runs(e)] == ["complete", "effect unknown", "complete"])
        check_checkpoint(e, m, pin, ["complete", "effect unknown", "complete"])
        assert effects(e, m) == before
        if host == STRIPE:
            # This endpoint accepts an idempotency key. Re-approval resends
            # both requests, with exactly the original keys.
            assert mutations(e) == attempts + attempts[-2:]
        else:
            assert mutations(e) == attempts


def cooldown_worker(root, authority):
    """Run the real pinned dispatch, then hang on the next dispatch."""
    dispatch = Engine.dispatch
    sleep, monotonic = time.sleep, time.monotonic

    def stuck():
        (root / "stuck").touch()
        signal.pause()

    def once(engine):
        dispatch(engine)
        engine.dispatch = stuck

    with patch.object(Engine, "dispatch", once), \
            patch("time.monotonic", lambda: monotonic() * TIME_SCALE), \
            patch("time.sleep", lambda delay: sleep(delay / TIME_SCALE)):
        replacement(root, authority)


def supervised_airtable(e, authority, m, pin):
    """Scale the worker clock and supervisor polling together. Keep Retry-After at 30."""
    root = e.root
    seed(e, m, 3)
    destination(e, "INSERT INTO airtable_rate VALUES ('upsert', 1)")
    destination(e, "INSERT INTO airtable_meta VALUES ('retry_after', '30')")
    due(root, 1)
    before = len(mutations(e))
    timeout = watchdog.HEARTBEAT_TIMEOUT / TIME_SCALE
    alive = root / "worker-alive"
    previous = alive.stat().st_mtime_ns
    beats = set()
    sleep = time.sleep
    limit = time.monotonic() + 4 * timeout

    def sample(delay):
        assert time.monotonic() < limit, "Supervisor left stalled worker running"
        if len(mutations(e)) == before + 1:
            stamp = alive.stat().st_mtime_ns
            if stamp > previous:
                beats.add(stamp)
        sleep(delay / TIME_SCALE)

    with patch.object(watchdog, "HEARTBEAT_TIMEOUT", timeout), patch("time.sleep", sample):
        child = subprocess.Popen([sys.executable, "-B", __file__, root, authority])
        watchdog.monitor(root, child)
    assert child.returncode == -signal.SIGTERM and (root / "stuck").exists()
    assert time.time() - alive.stat().st_mtime > timeout
    assert len(beats) >= 2 and (root / "heartbeat").exists()
    assert len(mutations(e)) == before + 2 and len(effects(e, m)) == 3
    # Both pages must be read again between the refused and accepted PATCH.
    assert destination(e, "SELECT method FROM requests WHERE preview=0 ORDER BY rowid DESC LIMIT 4") == [
        ("PATCH",), ("GET",), ("GET",), ("PATCH",)]
    assert sql(root, "SELECT duration FROM runs ORDER BY occurrence DESC LIMIT 1")[0][0] >= 30
    check_checkpoint(e, m, pin, ["complete", "effect unknown", "complete", "complete"])
    print("PASS Airtable | supervised 30s PATCH wait advanced worker-alive, one new effect, "
          "stalled next dispatch terminated", flush=True)


def exercise(root, authority, m, cache):
    with fixture_host(m), engine(root) as e, \
            patch.object(recording_doubles, "hubspot_write_stamp", return_value=stamp(1)):
        host = m["connections"]["crm"]
        recording_doubles.initialize(e.broker.fixture)
        seed(e, m, 1)
        read_only = m["output"] == "charges"
        m, pin = preview_and_pin(e, m, cache, read_only=read_only)
        if not read_only:
            [sample] = m["test_evidence"]["output"]
            assert set(sample) == set(m["write_rows"][m["output"]])
        due(root, 1)
        e.dispatch()
        if read_only:
            assert runs(e) == [("complete", dict(fetched=1, accepted=0, rejected=1, duplicates=0, committed=0))]
            assert destination(e, "SELECT method,path,preview FROM requests ORDER BY rowid") == [
                ("GET", "/v1/charges?limit=2", preview) for preview in (1, 0)]
            assert not destination(e, "SELECT * FROM effects")
            assert sql(root, "SELECT receipts,cursor FROM run_receipts") == [("[]", None)]
            assert sql(root, "SELECT watermark FROM jobs") == [(None,)]
            check_pin(e, m, pin)
            print("PASS Stripe read-only pin | one charge, no drafts or wire writes", flush=True)
            return
        if host == STRIPE:
            approve_drafts(e, m, pin, 1)
            e.dispatch()
        assert runs(e) == [("complete", dict(fetched=1, accepted=1, rejected=0, duplicates=0, committed=1))]
        assert len(effects(e, m)) == len(mutations(e)) == 1
        check_checkpoint(e, m, pin, ["complete"])
        lose_ack(e, m, pin)
    with engine(root) as owner:
        recover(owner, authority, m, pin)
        if host == AIRTABLE:
            supervised_airtable(owner, authority, m, pin)
    print(f"PASS {host} pinned dispatch | lost reply held checkpoint 1, restarted worker "
          "confirmed both receipts at checkpoint 2, zero calls and wakes", flush=True)


def pinned_library(cache, artifacts):
    for name, host in TEMPLATES:
        path = Path(__file__).with_name("workloads") / f"{name}-manifest.json"
        template = json.loads(path.read_text())
        assert template["connections"] == dict(crm=host, warehouse=host)
        cases = [template]
        if host == STRIPE:
            assert template["grants"] == [f"read stripe.test/{r}" for r in ("charges", "subscriptions", "invoices")]
            cases.append(dict(template, name="Approved Stripe staging", output="invoice-drafts",
                              grants=[*template["grants"], "once " + template["write_operation"]]))
        for case in cases:
            job = artifacts["invoices" if host == STRIPE else "contacts"]
            m = dict(case, **job, runtime=runtime.environment(), schedule="every 3600s",
                     fixture_source=runtime.digest(Path(__file__).read_bytes()),
                     schedule_seconds=3600, estimated_cost=0, language="Go / WASI")
            with tempfile.TemporaryDirectory(dir=cache.parent) as folder:
                root, authority = Path(folder) / "tenant", Path(folder) / "authority"
                init(root, 3600)
                activate(root, authority)
                exercise(root, authority, m, cache)


if __name__ == "__main__":
    cooldown_worker(*map(Path, sys.argv[1:]))
