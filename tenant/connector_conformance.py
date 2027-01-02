"""Run the B-06 reference workloads and boundary probes against local recording doubles."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier
from datetime import datetime, timezone
import hashlib
from html import unescape
import http.client
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

from acceptance import card_section
from broker import Failure, ROWS
from database import connection
import recording_doubles
import sandbox_connectors
from drills import due, engine, sql, ui
from engine import init
from library_conformance import pinned_library
from reference_suite import INVOICE, destination, polling, prepare, refused, runs, scheduled, webhook, wire_writes
from runtime import build
from sandbox_connectors import (AIRTABLE, GITHUB, HUBSPOT, REST, SHEETS, SLACK, STRIPE, Throttled,
                                wire_key)
from watchdog import activate


@contextmanager
def throttled(delay):
    try:
        yield
    except Throttled as err:
        assert err.retry_after == delay
    else:
        raise AssertionError(f"Expected Throttled with retry_after={delay}")


@contextmanager
def batch_conflict():
    """A conflicting batch must fail before even a lookup reaches the double."""
    try:
        yield
    except ValueError as err:
        assert str(err) == "Conflicting sandbox effect"
        assert err.failure_status == Failure.NOT_ATTEMPTED
    else:
        raise AssertionError("Conflicting batch acknowledged")


@contextmanager
def recorded_retries(e, host, delay, expected):
    """Advance the broker's clock by the actual requested sleeps."""
    destination(e, "INSERT INTO retry_delays VALUES (?,?)", (host, delay))
    sleeps = []
    with patch("time.sleep", sleeps.append), patch("time.monotonic", lambda: 100 + sum(sleeps)):
        yield
    assert sleeps == expected, (host, delay, sleeps)
    destination(e, "DELETE FROM retry_delays WHERE origin=?", (host,))
    print(f"PASS {host} Retry-After {delay}s | recorded sleeps {sleeps}", flush=True)


def seed_source(host, row):
    if host == SLACK:
        timestamp = datetime.fromisoformat(row["updated_at"]).replace(tzinfo=timezone.utc)
        return dict(id=row["id"], real_name="Member " + row["id"], updated=int(timestamp.timestamp()),
                    profile={"email": row["email"]})
    return row


def check_contacts(e, manifest, ids):
    source = {row["id"]: row for row in [*ROWS, dict(id="5", email="c@example.test", updated_at="2026-01-05")]}
    events = []
    for row_id in ids:
        row = dict(name="", **source[row_id])
        if manifest["connections"]["crm"] == SLACK:
            row.update(name="Member " + row_id, updated_at=row["updated_at"] + "T00:00:00+00:00")
        receipt = json.dumps([REST, "contacts", [row["email"], row["updated_at"]]], separators=(",", ":"))
        events.append({"id": receipt, "type": "contact.updated", "data": row})
    writes = wire_writes(e)
    assert [(host, path, json.loads(body)) for host, path, body in writes] == [
        (REST, "/hooks/contacts", event) for event in events]
    assert destination(e, """SELECT content_type,replay_key FROM requests r JOIN wire_headers h ON h.request_id=r.rowid
                             WHERE r.method='POST' AND preview=0 ORDER BY r.rowid""") == [
        ("application/json", hashlib.sha256(event["id"].encode()).hexdigest()) for event in events]
    effects = destination(e, "SELECT business_key,payload FROM effects")
    assert {key: json.loads(payload) for key, payload in effects} == {event["id"]: event for event in events}


def rest_schedule(e, authority, m, pin):
    scheduled(e, authority, m, pin, check_contacts=check_contacts)
    return "4 fetched, 2 acknowledged, missing fifth contact held the watermark"


def rest_poll(e, authority, m, pin):
    polling(e, authority, m, pin, check_contacts=check_contacts)
    return "worker replaced at cursor 2, checkpoints 2/4/5/5, three durable webhook events"


def rest_uncertain(e, authority, m, pin):
    # Corrupt the first successful acknowledgement after the real double commits it.
    handler = e.broker.server.RequestHandlerClass
    reply = handler.reply
    def damaged(handler, value, code=200):
        if handler.path == "/hooks/contacts" and code == 200:
            value = dict(value, receipt="wrong-receipt")
        reply(handler, value, code)
    due(e.root, 1)
    with patch.object(handler, "reply", damaged):
        e.dispatch()
    assert sql(e.root, "SELECT state,incident,watermark FROM jobs") == [("paused", "effect unknown", None)]
    assert not sql(e.root, "SELECT * FROM run_receipts")
    check_contacts(e, m, ["2"])
    [(receipt,)] = destination(e, "SELECT business_key FROM effects")
    row = dict(name="", **ROWS[1])
    with e.broker.session("dispatch", 1, pin, m["grants"]) as (identity, refs):
        def write(rows):
            return e.write_batch(m, identity, refs, rows)
        assert write([row]) == {"committed": 1, "receipts": [receipt]}
        try:
            write([dict(row, name="changed")])
        except ValueError as err:
            assert str(err) == "Conflicting sandbox effect"
        else:
            raise AssertionError("Changed webhook payload acknowledged")
        before = wire_writes(e)
        with refused():
            write([row, dict(row, unexpected=True)])
        with refused():
            e.broker.request(identity, refs["crm"], REST, "POST", [row], resource="contacts")
        with refused():
            e.broker.request(identity, refs["warehouse"], REST, "POST", [row], resource="hooks/contacts")
        assert wire_writes(e) == before
    [(saved,)] = destination(e, "SELECT payload FROM effects")
    assert json.loads(saved)["data"] == row
    return "corrupt receipt paused before checkpoint, exact replay acknowledged, changed replay refused"


def slack_directory(e, authority, m, pin):
    # The adapter omits member 4 (blank email) before the job sees the batch.
    webhook(e, authority, m, pin, check_contacts=check_contacts,
            expected_counts=dict(fetched=3, accepted=2, rejected=0, duplicates=1, committed=2))
    assert destination(e, "SELECT path FROM requests WHERE origin=? AND preview=0 ORDER BY rowid", (SLACK,)) == [
        ("/api/users.list?limit=2",), ("/api/users.list?limit=2&cursor=page%3A2",)]
    def bearer():
        [(token,)] = sql(e.root, "SELECT token FROM keys WHERE name=?", (SLACK,), "vault.db")
        assert token.startswith("Bearer fixture-test-")
        return token

    def stale_bearer(token):
        conn = http.client.HTTPConnection("127.0.0.1", e.broker.server.server_port, timeout=3)
        try:
            conn.request("GET", "/api/users.list?limit=2", headers={"Host": SLACK, "Authorization": token})
            assert conn.getresponse().status == 403
        finally:
            conn.close()

    first = bearer()
    with e.broker.session("dispatch", 1, pin, m["grants"]) as (identity, refs):
        def read():
            return e.read_batch(m, identity, refs)
        # Exercise expiry while the directory grant still permits reads.
        destination(e, "UPDATE slack_access SET expires=0")
        with refused():
            read()
        e.broker.rotate_slack()
        renewed = bearer()
        assert renewed != first and read()["expected"] == 3
        stale_bearer(first)
        destination(e, "UPDATE slack_access SET scopes='users:read'")
        with refused():
            read()
        e.broker.rotate_slack()
        current = bearer()
        assert current != renewed
        with refused():
            read()
        assert destination(e, "SELECT scopes FROM slack_access WHERE origin=?", (SLACK,)) == [("users:read",)]
        stale_bearer(renewed)
        e.broker.revoke_slack()
        with refused():
            read()
        stale_bearer(current)
        with refused():
            e.broker.rotate_slack()
        # Re-enrollment is explicit and the old bearer stays invalid.
        e.broker.connect_reference("crm", SLACK)
        assert [row["id"] for row in read()["rows"]] == ["1", "2", "3"]
        stale_bearer(current)
    with connection(e.broker.fixture) as db:
        recording = "\n".join(db.iterdump())
    with connection(e.root / "registry.db") as db:
        registry = "\n".join(db.iterdump())
    assert all(token not in recording + registry for token in (first, renewed, current, bearer()))
    handler = e.broker.server.RequestHandlerClass
    reply = handler.reply
    def repeated_cursor(handler, value, code=200):
        if handler.path.startswith("/api/users.list"):
            value = dict(value, response_metadata={"next_cursor": "page:2"})
        reply(handler, value, code)
    before = wire_writes(e)
    e.enqueue(1, "incomplete-directory", "manual")
    with patch.object(handler, "reply", repeated_cursor):
        e.dispatch()
    assert sql(e.root, "SELECT state FROM jobs") == [("paused",)] and wire_writes(e) == before
    return ("signed webhook, 3 contacts from 2 users.list pages, 1 blank email skipped, expiry and revocation "
            "verified, rotation preserved the narrowed grant and only re-enrollment restored directory reads")


def stripe_approval(e, authority, m, pin):
    op = m["write_operation"]
    def attempt(rows, *, once=None, grants=None, job=1, version=pin, resource="invoice-drafts"):
        with e.broker.session("dispatch", job, version, grants if grants is not None else m["grants"],
                              once=once) as (identity, refs):
            return e.broker.request(identity, refs["warehouse"], STRIPE, "POST", rows, resource=resource)

    def waiting(expected):
        due(e.root, 1)
        e.dispatch()
        [(card, raw)] = sql(e.root, "SELECT id,checkpoint FROM cards WHERE step='effect' AND state='waiting'")
        checkpoint = json.loads(raw)
        assert checkpoint["operation"] == op and checkpoint["rows"] == [expected]
        assert runs(e)[-1][0] == "awaiting approval"
        return card

    with refused():
        attempt([INVOICE], grants=[op])
    with refused():
        attempt([INVOICE])
    with refused():
        attempt([INVOICE], grants=["stage stripe.test/payments"], resource="payments")

    with ui(e.root, authority) as request:
        csrf = re.search('name="csrf" value="([^"]+)"', request("/")[1])[1]
        def decide(card, action):
            return request("/resolve", dict(csrf=csrf, id=card, action=action))[0]

        rejected = waiting(INVOICE)
        assert decide(rejected, "reject") == 303
        with refused():
            attempt([INVOICE], once=rejected)
        card = waiting(INVOICE)
        section = card_section(request("/")[1], card)
        payload = re.search(r"<pre>(.*?)</pre>", section, re.S)[1]
        assert json.loads(unescape(payload))["rows"] == [INVOICE]
        assert op in unescape(section)
        with refused():
            attempt([INVOICE], once=card)
        assert decide(card, "approve") == 303 and decide(card, "approve") == 409
        for changed in (dict(amount_minor=2751), dict(payee="Supplier-10"), dict(currency="EUR"), dict(extra=True)):
            with refused():
                attempt([dict(INVOICE, **changed)], once=card)
        with refused():
            attempt([INVOICE], job=2, once=card)
        with refused():
            attempt([INVOICE], version="other-pin", once=card)
        [(expires,)] = sql(e.root, "SELECT expiry FROM cards WHERE id=?", (card,))
        with patch("broker.time.time", return_value=expires + 1), refused():
            attempt([INVOICE], once=card)
        assert wire_writes(e) == [] and destination(e, "SELECT count(*) FROM effects") == [(0,)]
        e.dispatch()
        with refused():
            attempt([INVOICE], once=card)
        assert runs(e)[-1] == ("complete", dict(fetched=2, accepted=1, rejected=1, duplicates=0, committed=1))

        # A new approval for an identical invoice reuses the business receipt.
        repeat = waiting(INVOICE)
        assert decide(repeat, "approve") == 303
        e.dispatch()
        assert runs(e)[-1][0] == "complete"
        receipt = '["stripe.test","invoice-drafts","INV-7"]'
        key = hashlib.sha256(receipt.encode()).hexdigest()
        assert sql(e.root, "SELECT receipts FROM run_receipts ORDER BY occurrence") == [(json.dumps([receipt]),)] * 2
        expected = {"customer": ["Supplier-9"], "currency": ["usd"], "amount": ["2750"],
                    "metadata[invoice]": ["INV-7"], "metadata[errand_effect]": [key]}
        assert [(host, path, parse_qs(body)) for host, path, body in wire_writes(e)] == [
            (STRIPE, "/v1/invoiceitems", expected)] * 2
        assert destination(e, """SELECT preview,content_type,replay_key FROM requests r JOIN wire_headers h
                              ON r.rowid=h.request_id WHERE r.origin=? ORDER BY r.rowid""", (STRIPE,)) == [
            (preview, "application/x-www-form-urlencoded", key) for preview in (1, 0, 0)]

        changed = dict(INVOICE, amount_minor=2751)
        destination(e, "UPDATE source_rows SET payload=? WHERE resource='invoices' AND seq=1", (json.dumps(changed),))
        conflict = waiting(changed)
        assert decide(conflict, "approve") == 303
        try:
            e.dispatch()
        except ValueError as err:
            assert str(err) == "Conflicting sandbox effect"
        else:
            raise AssertionError("Conflicting approved invoice acknowledged")
        # The first and only write was explicitly rejected with HTTP 409.
        assert sql(e.root, "SELECT state,incident FROM jobs") == [("paused", "failed safely")]
        assert runs(e)[-1][0] == "failed safely"
        with refused():
            attempt([changed], once=conflict)
    [(saved_id, payload)] = destination(e, "SELECT business_key,payload FROM effects")
    assert saved_id == receipt and json.loads(payload) == {name: values[0] for name, values in expected.items()}
    assert len(wire_writes(e)) == 3
    return "rejection wrote zero, two exact approvals produced one USD 27.50 item, changed replay held"


def marker_replays(e, call, grants, host, resource, row):
    """Force both searches to finish before POST and both commits before verification."""
    before, after = Barrier(2, timeout=10), Barrier(2, timeout=10)
    request = sandbox_connectors.request
    stored = "appends" if host == SHEETS else resource

    def interleave(origin, method, target, rows, cursor, send, **kwargs):
        def synchronized(verb, *args):
            if verb != "POST":
                return send(verb, *args)
            before.wait()
            result = send(verb, *args)
            after.wait()
            return result
        return request(origin, method, target, rows, cursor, synchronized, **kwargs)

    def dispatch(key):
        return call("dispatch", grants, "warehouse", "POST", [dict(row, key=key)], resource=resource)

    def conflict():
        try:
            dispatch("race")
        except ValueError as err:
            assert "Conflicting sandbox effect" in str(err)
            return
        raise AssertionError("Duplicate accepted as a single write")

    def posts():
        return destination(e, """SELECT count(*) FROM requests WHERE origin=?
                               AND method='POST' AND preview=0""", (host,))[0][0]

    def effects(key):
        receipt = json.dumps([host, resource, key], separators=(",", ":"))
        return destination(e, """SELECT rowid,payload FROM effects WHERE origin=? AND resource=?
                              AND instr(payload, ?) > 0""", (host, stored, wire_key(receipt)))

    start = posts()
    with patch.object(sandbox_connectors, "request", interleave), ThreadPoolExecutor(2) as pool:
        writers = [pool.submit(conflict) for _ in range(2)]
        for writer in writers:
            writer.result()
    assert len(effects("race")) == 2
    conflict()  # A subsequent replay must refuse before a third POST.
    assert posts() == start + 2

    first = dispatch("hidden")
    [(original, payload)] = effects("hidden")
    data = json.loads(payload)
    with connection(e.broker.fixture) as db:
        if host == SHEETS:
            changed = db.execute("UPDATE sheets_cells SET payload=? WHERE sheet=? AND col=5 AND payload=?",
                                 (json.dumps("edited"), row["sheet"], json.dumps(data["values"][4])))
            assert changed.rowcount == 1
        else:
            field = "text" if host == SLACK else "body"
            data[field] = row[field]
            db.execute("UPDATE effects SET payload=? WHERE rowid=?", (json.dumps(data), original))
    # The invisible marker permits a second write under the very same receipt.
    assert dispatch("hidden") == first
    assert posts() == start + 4
    if host == SHEETS:
        assert len(effects("hidden")) == 2
    else:
        [(replacement, _)] = effects("hidden")
        assert replacement != original
        assert destination(e, "SELECT payload FROM effects WHERE rowid=?", (original,)) == [(json.dumps(data),)]
    print(f"PASS {host}/{resource} | two racing writes persisted, both refused, replay refused, edited marker allowed repeat")


def github_connector(e):
    grants = ["read github.test/issues", "create github.test/issues", "comment github.test/comments"]
    issues = [dict(number=i, title=f"Issue {i}", body=f"Body {i}", state="closed" if i == 5 else "open",
                   updated_at=f"2026-01-0{i}T00:00:00Z") for i in range(1, 7)]
    issues[3]["pull_request"] = {"url": "https://github.test/repos/errand-fixture/demo/pulls/4"}
    e.broker.connect_reference("crm", GITHUB)
    e.broker.connect_reference("warehouse", GITHUB)
    with connection(e.broker.fixture) as db:
        db.executemany("INSERT INTO source_rows VALUES (?,?,?,?)",
                       [(GITHUB, "issues", i, json.dumps(row)) for i, row in enumerate(issues, 1)])
    row = {"key": "alert-42", "title": "Disk full", "body": "Node reports disk full"}
    note = {"key": "alert-42-note", "issue_number": 2, "body": "Investigating"}

    def call(lane, grant_set, ref, method, rows=None, resource="issues"):
        with e.broker.session(lane, 1, "c01", grant_set) as (identity, refs):
            return e.broker.request(identity, refs[ref], GITHUB, method, rows, resource=resource)

    batch = call("dispatch", grants, "crm", "GET")
    assert batch == {"expected": 5, "rows": [issues[i] for i in (0, 1, 2, 4, 5)]}
    assert destination(e, "SELECT path FROM requests WHERE origin=? AND method='GET' AND preview=0 ORDER BY rowid",
                       (GITHUB,)) == [(f"/repos/errand-fixture/demo/issues?state=all&per_page=2&page={n}",) for n in (1, 2, 3)]
    with refused():
        call("dispatch", grants, "crm", "POST", [row])
    with refused():
        call("dispatch", grants, "warehouse", "GET")
    with refused():
        call("dispatch", ["create github.test/issues"], "crm", "GET")

    assert call("build", grants, "warehouse", "POST", [row])["committed"] == 1
    assert call("build", grants, "warehouse", "POST", [note], resource="comments")["committed"] == 1
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=?", (GITHUB,)) == [(0,)]
    first = call("dispatch", grants, "warehouse", "POST", [row])
    assert call("dispatch", grants, "warehouse", "POST", [row]) == first
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='issues'", (GITHUB,)) == [(1,)]
    # The adapter's search-before-create does the dedupe: the replay never
    # reaches the double as a second POST.
    assert destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='POST' AND preview=0
                             AND path='/repos/errand-fixture/demo/issues'""", (GITHUB,)) == [(1,)]
    try:
        call("dispatch", grants, "warehouse", "POST", [dict(row, body="Changed body")])
    except ValueError as err:
        assert "Conflicting" in str(err)
    else:
        raise AssertionError("Changed GitHub payload acknowledged")
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=?", (GITHUB,)) == [(1,)]
    comment = call("dispatch", grants, "warehouse", "POST", [note], resource="comments")
    assert call("dispatch", grants, "warehouse", "POST", [note], resource="comments") == comment
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='comments'", (GITHUB,)) == [(1,)]
    assert destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='POST' AND preview=0
                             AND path='/repos/errand-fixture/demo/issues/2/comments'""", (GITHUB,)) == [(1,)]

    # Close both originals in the destination. The created issue is alone
    # on page four, so losing state=all on later pages also breaks replay.
    with connection(e.broker.fixture) as db:
        [(payload,)] = db.execute("SELECT payload FROM effects WHERE origin=? AND resource='issues'", (GITHUB,))
        created = dict(json.loads(payload), state="closed")
        db.execute("UPDATE effects SET payload=? WHERE origin=? AND resource='issues'", (json.dumps(created), GITHUB))
        issues[1]["state"] = "closed"
        db.execute("UPDATE source_rows SET payload=? WHERE origin=? AND resource='issues' AND seq=2",
                   (json.dumps(issues[1]), GITHUB))
        mixed = recording_doubles.github_issues(db)
    for query, total, numbers in [("", 4, [1, 3]), ("&state=open", 4, [1, 3]),
                                  ("&state=closed", 3, [2, 5]), ("&state=all", 7, [1, 2])]:
        url = urlsplit(f"/repos/errand-fixture/demo/issues?per_page=2&page=1{query}")
        page, status = recording_doubles.github_list(None, url, mixed)
        assert status == 200 and page["total_count"] == total
        assert [item["number"] for item in page["items"]] == numbers

    batch = call("dispatch", grants, "crm", "GET")
    assert batch == {"expected": 6, "rows": [issues[i] for i in (0, 1, 2, 4, 5)] + [created]}
    assert call("dispatch", grants, "warehouse", "POST", [row]) == first
    assert call("dispatch", grants, "warehouse", "POST", [note], resource="comments") == comment
    for resource, changed in [("issues", dict(row, title="Changed")),
                              ("comments", dict(note, body="Changed")),
                              ("comments", dict(note, issue_number=3))]:
        try:
            call("dispatch", grants, "warehouse", "POST", [changed], resource=resource)
        except ValueError as err:
            assert "Conflicting" in str(err)
        else:
            raise AssertionError("Reused a closed issue's key with a different payload or target")
    try:
        call("dispatch", grants, "warehouse", "POST", [dict(note, key="pr", issue_number=4)], resource="comments")
    except ValueError as err:
        assert "Unknown GitHub issue" in str(err)
    else:
        raise AssertionError("Comment posted to a pull request")
    assert destination(e, "SELECT resource, count(*) FROM effects WHERE origin=? GROUP BY resource ORDER BY resource",
                       (GITHUB,)) == [("comments", 1), ("issues", 1)]
    assert destination(e, "SELECT count(*) FROM requests WHERE origin=? AND method='POST' AND preview=0",
                       (GITHUB,)) == [(2,)]

    def bearer():
        [(token,)] = sql(e.root, "SELECT token FROM keys WHERE name=?", (GITHUB,), "vault.db")
        assert token.startswith("Bearer fixture-test-")
        return token

    def stale_bearer(token):
        conn = http.client.HTTPConnection("127.0.0.1", e.broker.server.server_port, timeout=3)
        try:
            conn.request("GET", "/repos/errand-fixture/demo/issues?per_page=2&page=1",
                         headers={"Host": GITHUB, "Authorization": token})
            assert conn.getresponse().status == 403
        finally:
            conn.close()

    first_token = bearer()
    e.broker.rotate_github()
    assert bearer() != first_token and call("dispatch", grants, "crm", "GET")["expected"] == 6
    stale_bearer(first_token)
    current = bearer()
    e.broker.revoke_github()
    with refused():
        call("dispatch", grants, "crm", "GET")
    stale_bearer(current)
    with refused():
        e.broker.rotate_github()
    e.broker.connect_reference("crm", GITHUB)
    assert call("dispatch", grants, "crm", "GET")["expected"] == 6
    stale_bearer(current)

    with connection(e.broker.fixture) as db:
        db.execute("INSERT INTO source_rows VALUES (?,?,?,?)",
                   (GITHUB, "issues", 8, json.dumps(dict(issues[0], number=8, unexpected=True))))
    try:
        call("dispatch", grants, "crm", "GET")
    except ValueError:
        pass
    else:
        raise AssertionError("Drifted GitHub issue accepted")
    with connection(e.broker.fixture) as db:
        db.execute("DELETE FROM source_rows WHERE origin=? AND seq=8", (GITHUB,))
    handler = e.broker.server.RequestHandlerClass
    reply = handler.reply
    def looping(handler, value, code=200):
        if handler.path.startswith("/repos/errand-fixture/demo/issues?") and isinstance(value, dict) \
                and "link_next" in value:
            value = dict(value, link_next="page:2")
        reply(handler, value, code)
    with patch.object(handler, "reply", looping):
        try:
            call("dispatch", grants, "crm", "GET")
        except ValueError:
            pass
        else:
            raise AssertionError("Looping GitHub continuation accepted")
    def restated_total(handler, value, code=200):
        if handler.path.startswith("/repos/errand-fixture/demo/issues?") and "&page=2" in handler.path \
                and isinstance(value, dict) and "total_count" in value:
            value = dict(value, total_count=3)
        reply(handler, value, code)
    with patch.object(handler, "reply", restated_total):
        try:
            call("dispatch", grants, "crm", "GET")
        except ValueError:
            pass
        else:
            raise AssertionError("Restated GitHub total accepted")

    def arm(method, count, status, message, delay=None):
        destination(e, "INSERT OR REPLACE INTO github_refusals VALUES (?,?,?,?,?)",
                    (method, count, status, message, delay))

    secondary = "You have exceeded a secondary rate limit."
    arm("GET", 1, 403, secondary, 5)
    sleeps = []
    with patch("time.sleep", sleeps.append):
        assert call("dispatch", grants, "crm", "GET") == batch
    assert sleeps == [5]

    # Either status can exhaust the bound. A header alone on a 403 is
    # enough, and the third response must retain its full retry delay.
    for status, message in [(403, "Forbidden"), (429, "Too many requests")]:
        arm("GET", 3, status, message, 6)
        [(before,)] = destination(e, "SELECT max(rowid) FROM requests")
        sleeps = []
        with patch("time.sleep", sleeps.append), throttled(6):
            call("dispatch", grants, "crm", "GET")
        assert sleeps == [6, 6]
        assert destination(e, "SELECT path FROM requests WHERE rowid>? ORDER BY rowid", (before,)) == [
            ("/repos/errand-fixture/demo/issues?state=all&per_page=2&page=1",)] * 3

    # Without a usable header, a rate-limit message still identifies a
    # throttle. A one-minute backoff cannot fit this identity.
    with patch("time.sleep") as sleep:
        for status, message in [(403, secondary), (403, "API rate limit exceeded for user."),
                                (429, "Too many requests")]:
            arm("GET", 1, status, message)
            with throttled(60):
                call("dispatch", grants, "crm", "GET")
        arm("GET", 1, 403, "Resource not accessible by personal access token")
        with refused():
            call("dispatch", grants, "crm", "GET")
        with patch.object(handler, "authenticated", return_value=False) as auth, refused():
            call("dispatch", grants, "crm", "GET")
        auth.assert_called_once()
    sleep.assert_not_called()

    for resource, data, status in [("issues", row, 429), ("comments", note, 403)]:
        arm("POST", 1, status, secondary, 4)
        start = len(wire_writes(e))
        sleeps = []
        with patch("time.sleep", sleeps.append):
            result = call("dispatch", grants, "warehouse", "POST", [dict(data, key="limited")], resource)
        assert result["committed"] == 1 and sleeps == [4]
        posts = wire_writes(e)[start:]
        assert len(posts) == 2 and posts[0] == posts[1]
        assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource=?",
                           (GITHUB, resource)) == [(2,)]
    print("PASS GitHub | 403/429 reads and writes retried, Throttled after 3 attempts, "
          "permission and credential 403s refused immediately", flush=True)

    # GitHub processes each row in order. Preview saves neither row, so
    # both pass. In dispatch the second scan sees the first row's write.
    fresh = dict(row, key="sequential")
    clash = [fresh, dict(fresh, title="Changed")]
    expected = {"committed": 2, "receipts": ['["github.test","issues","sequential"]'] * 2}
    assert call("build", grants, "warehouse", "POST", clash) == expected
    start = len(wire_writes(e))
    try:
        call("dispatch", grants, "warehouse", "POST", clash)
    except ValueError as err:
        assert str(err) == "Conflicting sandbox effect"
        assert err.failure_status == Failure.UNKNOWN
    else:
        raise AssertionError("Conflicting second GitHub row acknowledged")
    assert call("dispatch", grants, "warehouse", "POST", [fresh, dict(fresh)]) == expected
    assert len(wire_writes(e)) == start + 1

    marker_replays(e, call, grants, GITHUB, "issues", row)
    marker_replays(e, call, grants, GITHUB, "comments", note)
    with connection(e.broker.fixture) as db:
        recording = "\n".join(db.iterdump())
    assert first_token not in recording and current not in recording and bearer() not in recording
    return "6 open/closed issues over 4 pages reconciled, PR excluded, closed replays and conflicts sent zero new POSTs"


def slack_connector(e):
    grants = ["read slack.test/contacts", "post slack.test/messages"]
    contacts = [*ROWS, dict(id="5", email="c@example.test", updated_at="2026-01-05")]
    members = [seed_source(SLACK, row) for row in contacts]
    missing_email = members[3]
    del missing_email["profile"]["email"]
    members.insert(2, members[1])  # Member 2 closes page one and opens page two.
    e.broker.connect_reference("crm", SLACK)
    e.broker.connect_reference("warehouse", SLACK)
    with connection(e.broker.fixture) as db:
        db.executemany("INSERT INTO source_rows VALUES (?,?,?,?)",
                       [(SLACK, "contacts", i, json.dumps(member)) for i, member in enumerate(members, 1)])

    def call(lane, grant_set, ref, method, rows=None, resource="contacts"):
        with e.broker.session(lane, 1, "c02", grant_set) as (identity, refs):
            return e.broker.request(identity, refs[ref], SLACK, method, rows, resource=resource)

    batch = call("dispatch", grants, "crm", "GET")
    assert batch == {"expected": 4, "rows": [
        dict(row, name="Member " + row["id"], updated_at=row["updated_at"] + "T00:00:00+00:00")
        for row in contacts if row["id"] != "4"]}
    assert destination(e, "SELECT path FROM requests WHERE origin=? AND method='GET' AND preview=0 AND path LIKE '/api/users.list%' ORDER BY rowid",
                       (SLACK,)) == [("/api/users.list?limit=2",), ("/api/users.list?limit=2&cursor=page%3A2",),
                                     ("/api/users.list?limit=2&cursor=page%3A4",)]
    msg = {"key": "standup-1", "channel": "C-GENERAL", "text": "Standup notes are in"}
    with refused():
        call("dispatch", grants, "crm", "POST", [msg], resource="messages")
    with refused():
        call("dispatch", grants, "warehouse", "GET")
    with refused():
        call("dispatch", ["read slack.test/contacts"], "warehouse", "POST", [msg], resource="messages")
    with refused():
        call("dispatch", ["post slack.test/messages"], "crm", "GET")

    assert call("build", grants, "warehouse", "POST", [msg], resource="messages")["committed"] == 1
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=?", (SLACK,)) == [(0,)]
    history = recording_doubles.slack_history
    pages = {}

    def capture_history(db, url):
        page, status = history(db, url)
        channel = parse_qs(url.query)["channel"][0]
        pages.setdefault(channel, []).append(page)
        return page, status

    # The scan includes both an unjoined channel and a stale channel ID.
    with patch.object(sandbox_connectors, "SLACK_CHANNELS", sandbox_connectors.SLACK_CHANNELS | {"C-NOPE"}), \
            patch.object(recording_doubles, "slack_history", capture_history):
        first = call("dispatch", grants, "warehouse", "POST", [msg], resource="messages")
    assert first == {"committed": 1, "receipts": ['["slack.test","messages","standup-1"]']}
    for channel, error in (("C-OTHER", "not_in_channel"), ("C-NOPE", "channel_not_found")):
        assert pages[channel] == [{"ok": False, "error": error}] * 2  # Before and after POST.

    # An edit that leaves the text and marker intact must still allow replay.
    [(payload,)] = destination(e, "SELECT payload FROM effects WHERE origin=?", (SLACK,))
    edited = {"user": "U-ERRAND", "ts": "1767225601.000001"}
    message = dict(json.loads(payload), edited=edited)
    destination(e, "UPDATE effects SET payload=? WHERE origin=?", (json.dumps(message), SLACK))
    pages.clear()
    with patch.object(recording_doubles, "slack_history", capture_history):
        assert call("dispatch", grants, "warehouse", "POST", [msg], resource="messages") == first
    [page] = pages["C-GENERAL"]
    [observed] = page["messages"]
    assert observed["type"] == "message" and observed["user"] and observed["edited"] == edited
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='messages'", (SLACK,)) == [(1,)]

    # Other failures must block a write. A visible match cannot excuse a
    # malformed message later in the same history.
    def replace_general(db, url):
        if parse_qs(url.query)["channel"] == ["C-GENERAL"]:
            return replacement, 200
        return history(db, url)

    with patch.object(recording_doubles, "slack_history", replace_general):
        for error in ("invalid_auth", "token_expired", "missing_scope"):
            replacement = {"ok": False, "error": error}
            with refused():
                call("dispatch", grants, "warehouse", "POST", [msg], resource="messages")
        invalid = [dict(observed, ts=""), dict(observed, ts=1), dict(observed, channel="C-RATE"),
                   dict(observed, text=None), {}]
        for replacement in [{"ok": False, "error": "internal_error"},
                            *(dict(page, messages=[observed, bad]) for bad in invalid)]:
            try:
                call("dispatch", grants, "warehouse", "POST", [msg], resource="messages")
            except ValueError as err:
                assert "Slack history" in str(err)
            else:
                raise AssertionError("Invalid Slack history accepted")

    # Neither replay nor any of the failed scans reached a second POST.
    assert destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='POST' AND preview=0
                             AND path='/api/chat.postMessage'""", (SLACK,)) == [(1,)]
    try:
        call("dispatch", grants, "warehouse", "POST", [dict(msg, text="Changed text")], resource="messages")
    except ValueError as err:
        assert "Conflicting" in str(err)
    else:
        raise AssertionError("Changed Slack payload acknowledged")
    # The business key is global: reusing it in another channel is refused
    # by the adapter's cross-channel search before any POST is sent.
    try:
        call("dispatch", grants, "warehouse", "POST", [dict(msg, channel="C-RATE")], resource="messages")
    except ValueError as err:
        assert "Conflicting" in str(err)
    else:
        raise AssertionError("Slack key replayed across channels")
    assert destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='POST' AND preview=0
                             AND path='/api/chat.postMessage' AND body LIKE '%C-RATE%'""", (SLACK,)) == [(0,)]
    # A batch carrying one key with two payloads is refused whole, in
    # preview and dispatch alike, before the first row can commit.
    clash = [{"key": "batch-1", "channel": "C-GENERAL", "text": "one"},
             {"key": "batch-1", "channel": "C-GENERAL", "text": "two"}]
    for lane in ("build", "dispatch"):
        with batch_conflict():
            call(lane, grants, "warehouse", "POST", clash, resource="messages")
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='messages'", (SLACK,)) == [(1,)]
    dup = {"key": "batch-2", "channel": "C-GENERAL", "text": "Same row twice"}
    assert call("dispatch", grants, "warehouse", "POST", [dup, dict(dup)], resource="messages") == \
        {"committed": 1, "receipts": ['["slack.test","messages","batch-2"]']}
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='messages'", (SLACK,)) == [(2,)]
    for channel, error in (("C-NOPE", "channel_not_found"), ("C-OTHER", "not_in_channel")):
        try:
            call("dispatch", grants, "warehouse", "POST",
                 [{"key": f"bad-{channel}", "channel": channel, "text": "hello"}], resource="messages")
        except ValueError as err:
            assert str(err) == f"Slack post refused: {error}"
        else:
            raise AssertionError(f"Slack {error} not classified")
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='messages'", (SLACK,)) == [(2,)]

    rated = {"key": "rate-1", "channel": "C-RATE", "text": "Deploy finished"}
    # A preview neither lands an effect nor consumes the modeled rate
    # tier: the dispatch below still observes the full throttling.
    assert call("build", grants, "warehouse", "POST", [rated], resource="messages")["committed"] == 1
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='messages'", (SLACK,)) == [(2,)]
    with recorded_retries(e, SLACK, 7, [7, 7]):
        assert call("dispatch", grants, "warehouse", "POST", [rated], resource="messages") == \
            {"committed": 1, "receipts": ['["slack.test","messages","rate-1"]']}
    assert destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='POST' AND preview=0
                             AND path='/api/chat.postMessage' AND body LIKE '%C-RATE%'""", (SLACK,)) == [(3,)]
    with recorded_retries(e, SLACK, 1, [1, 1]), throttled(1):
        call("dispatch", grants, "warehouse", "POST",
             [{"key": "flood-1", "channel": "C-FLOOD", "text": "hello"}], resource="messages")
    assert destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='POST' AND preview=0
                             AND path='/api/chat.postMessage' AND body LIKE '%C-FLOOD%'""", (SLACK,)) == [(3,)]
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='messages'", (SLACK,)) == [(3,)]

    # C-RATE would commit on attempt three. Stop before a single oversized
    # wait or a second wait reaching the same identity's 60-second expiry.
    # The last case has only five seconds left before the worker heartbeat.
    for delay, waits, worker_deadline in [(75, [], float("inf")), (30, [30], float("inf")), (7, [], 105)]:
        destination(e, "DELETE FROM slack_rate WHERE channel='C-RATE'")
        with patch.object(e.broker, "worker_deadline", worker_deadline), \
                patch.object(e.broker, "wait_heartbeat", side_effect=AssertionError("Unexpected Slack heartbeat")):
            with recorded_retries(e, SLACK, delay, waits), throttled(delay):
                call("dispatch", grants, "warehouse", "POST", [dict(rated, key=f"bound-{delay}")], resource="messages")
        assert destination(e, "SELECT attempts FROM slack_rate WHERE channel='C-RATE'") == [(len(waits) + 1,)]
        assert destination(e, "SELECT count(*) FROM effects WHERE origin=?", (SLACK,)) == [(3,)]
    print("PASS Slack | identity and heartbeat limits surfaced Throttled with no new message", flush=True)

    # Multi-page history: five more posts push the channel past three
    # history pages; replaying the first key still resolves from its page
    # with no new POST.
    paged = [{"key": f"pg-{i}", "channel": "C-GENERAL", "text": f"Paged note {i}"} for i in range(1, 6)]
    first_paged = call("dispatch", grants, "warehouse", "POST", [paged[0]], resource="messages")
    for row in paged[1:]:
        call("dispatch", grants, "warehouse", "POST", [row], resource="messages")
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='messages'", (SLACK,)) == [(8,)]
    [(posts_before,)] = destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='POST'
                                           AND preview=0 AND path='/api/chat.postMessage'""", (SLACK,))
    pages.clear()
    with patch.object(recording_doubles, "slack_history", capture_history):
        assert call("dispatch", grants, "warehouse", "POST", [paged[0]], resource="messages") == first_paged
    general = pages["C-GENERAL"]
    assert [len(page["messages"]) for page in general] == [2, 2, 2, 1]
    visible = [item for page in general for item in page["messages"]]
    assert [item["text"].splitlines()[0] for item in visible] == [
        row["text"] for row in [*reversed(paged), dup, msg]]
    assert visible[-1]["edited"] == edited
    assert destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='POST'
                             AND preview=0 AND path='/api/chat.postMessage'""", (SLACK,)) == [(posts_before,)]

    def bearer():
        [(token,)] = sql(e.root, "SELECT token FROM keys WHERE name=?", (SLACK,), "vault.db")
        assert token.startswith("Bearer fixture-test-")
        return token

    def stale_bearer(token):
        conn = http.client.HTTPConnection("127.0.0.1", e.broker.server.server_port, timeout=3)
        try:
            conn.request("GET", "/api/users.list?limit=2", headers={"Host": SLACK, "Authorization": token})
            assert conn.getresponse().status == 403
        finally:
            conn.close()

    first_token = bearer()
    e.broker.rotate_slack()
    assert bearer() != first_token and call("dispatch", grants, "crm", "GET") == batch
    stale_bearer(first_token)
    current = bearer()
    e.broker.revoke_slack()
    with refused():
        call("dispatch", grants, "crm", "GET")
    with refused():
        call("dispatch", grants, "warehouse", "POST", [msg], resource="messages")
    stale_bearer(current)
    e.broker.connect_reference("crm", SLACK)
    e.broker.connect_reference("warehouse", SLACK)
    assert call("dispatch", grants, "crm", "GET") == batch
    stale_bearer(current)

    def reject_member(member, reason):
        destination(e, "INSERT OR REPLACE INTO source_rows VALUES (?,?,?,?)",
                    (SLACK, "contacts", 7, json.dumps(member)))
        try:
            call("dispatch", grants, "crm", "GET")
        except ValueError as err:
            assert reason in str(err)
        else:
            raise AssertionError("Invalid or conflicting Slack member accepted")

    reject_member(dict(members[1], real_name="Changed"), "Conflicting Slack member")
    reject_member(dict(missing_email, profile={"email": "now@example.test"}), "Conflicting Slack member")
    # Required fields are validated even on members that would otherwise be skipped.
    no_email = dict(missing_email, id="bot")
    for field, wrong in (("id", 7), ("real_name", None), ("updated", True)):
        reject_member({k: v for k, v in no_email.items() if k != field}, "Invalid Slack member")
        reject_member(dict(no_email, **{field: wrong}), "Invalid Slack member")
    for profile in ([], {"email": 7}):
        reject_member(dict(no_email, profile=profile), "Invalid Slack member")
    destination(e, "DELETE FROM source_rows WHERE origin=? AND resource='contacts' AND seq=7", (SLACK,))
    marker_replays(e, call, grants, SLACK, "messages", msg)
    with connection(e.broker.fixture) as db:
        recording = "\n".join(db.iterdump())
    assert first_token not in recording and current not in recording and bearer() not in recording
    return ("3 users.list pages yielded 4 contacts, 1 repeated ID collapsed, 1 member without email skipped, "
            "conflicting IDs and malformed members refused, unjoined and unknown histories skipped, "
            "joined post and replay after edit left 1 effect from 1 POST, replay scanned 4 newest-first "
            "pages without a new POST, invalid targets, malformed history and auth errors refused, "
            "conflict, preview, throttling, rotation and revocation checks passed")


def sheets_connector(e):
    grants = ["read sheets.test/values", "append sheets.test/values"]
    members = [*ROWS, dict(id="5", email="c@example.test", updated_at="2026-01-05")]
    e.broker.connect_reference("crm", SHEETS)
    e.broker.connect_reference("warehouse", SHEETS)
    positions = [1, 4, 9, 10, 11]

    def seed(db, sheet, pos, cells):
        db.executemany("INSERT INTO sheets_cells VALUES (?,?,?,?)",
                       [(sheet, pos, i, json.dumps(cell)) for i, cell in enumerate(cells, 1)])

    with connection(e.broker.fixture) as db:
        db.execute("UPDATE sheets_grids SET height=11 WHERE sheet='Contacts'")
        for pos, member in zip(positions, members):
            seed(db, "Contacts", pos, [member["id"], member["email"],
                                       "Member " + member["id"], member["updated_at"]])

    def call(lane, grant_set, ref, method, rows=None, resource="values"):
        with e.broker.session(lane, 1, "c03", grant_set) as (identity, refs):
            return e.broker.request(identity, refs[ref], SHEETS, method, rows, resource=resource)

    handler = e.broker.server.RequestHandlerClass
    reply = handler.reply
    observed = []
    reader = sandbox_connectors.sheets_values

    def capture(*args):
        rows = reader(*args)
        observed.extend(rows)
        return rows

    envelopes = []

    def capture_reply(handler, value, code=200):
        if "/values/" in handler.path:
            envelopes.append(value)
        reply(handler, value, code)

    with patch.object(sandbox_connectors, "sheets_values", capture), patch.object(handler, "reply", capture_reply):
        batch = call("dispatch", grants, "crm", "GET")
    assert [pos for pos, _ in observed] == positions
    assert batch == {"expected": 5, "rows": [dict(m, name="Member " + m["id"]) for m in members]}
    assert batch["rows"][3]["email"] == ""
    paths = destination(e, """SELECT path FROM requests WHERE origin=? AND method='GET'
                             AND path LIKE '/v4/spreadsheets/%/values/%' ORDER BY rowid""", (SHEETS,))
    assert [unquote(urlsplit(path).path.split("/")[-1]) for path, in paths] == [
        f"'Contacts'!{bounds}" for bounds in ("A1:D2", "A3:D4", "A5:D6", "A7:D8", "A9:D10", "A11:D11")]
    assert len(envelopes[0]["values"]) == 1 and envelopes[1]["values"][0] == []
    assert envelopes[2] == {"range": "Contacts!A5:D6", "majorDimension": "ROWS"}
    assert envelopes[3] == {"range": "Contacts!A7:D8", "majorDimension": "ROWS", "values": []}

    # Inspect the unformatted layer before the contact schema rejects non-strings.
    with connection(e.broker.fixture) as db:
        seed(db, "Contacts", 2, [0])
        seed(db, "Contacts", 3, ["", False])
    observed.clear()
    with patch.object(sandbox_connectors, "sheets_values", capture):
        try:
            call("dispatch", grants, "crm", "GET")
        except ValueError as err:
            assert "Invalid Sheets row" in str(err)
        else:
            raise AssertionError("Non-string contact accepted")
    zero, flag = dict(observed)[2][0], dict(observed)[3][1]
    assert type(zero) is int and zero == 0 and flag is False
    destination(e, "DELETE FROM sheets_cells WHERE sheet='Contacts' AND pos IN (2,3)")

    row = {"key": "lead-1", "sheet": "Appends", "id": "6", "email": "d@example.test",
           "name": "Member 6", "updated_at": "2026-01-06"}
    with refused():
        call("dispatch", grants, "crm", "POST", [row])
    with refused():
        call("dispatch", grants, "warehouse", "GET")
    with refused():
        call("dispatch", ["read sheets.test/values"], "warehouse", "POST", [row])
    with refused():
        call("dispatch", ["append sheets.test/values"], "crm", "GET")

    def omit_empty_table(handler, value, code=200):
        if ":append" in handler.path:
            value = dict(value)
            value.pop("tableRange", None)
        reply(handler, value, code)

    with patch.object(handler, "reply", omit_empty_table):
        assert call("build", grants, "warehouse", "POST", [row])["committed"] == 1
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=?", (SHEETS,)) == [(0,)]

    def append_and_check(rows, before, written):
        start = len(envelopes)
        with patch.object(handler, "reply", capture_reply):
            result = call("dispatch", grants, "warehouse", "POST", rows)
        [ack] = [value for value in envelopes[start:] if "updates" in value]
        assert ack["tableRange"] == before
        assert ack["updates"] == dict(updatedRange=written, updatedRows=1, updatedColumns=5, updatedCells=5)
        return result

    first = append_and_check([row], "", "Appends!A1:E1")
    assert first == {"committed": 1, "receipts": ['["sheets.test","values","lead-1"]']}
    # Move the durable marker beyond two completely empty windows.
    with connection(e.broker.fixture) as db:
        db.execute("UPDATE sheets_grids SET height=5 WHERE sheet IN ('Appends','Quota')")
        db.execute("UPDATE sheets_cells SET pos=5 WHERE sheet='Appends'")
    assert call("dispatch", grants, "warehouse", "POST", [row]) == first
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='appends'", (SHEETS,)) == [(1,)]
    # The adapter's search-before-append owns the dedupe: the replay never
    # reaches the double as a second append POST.
    assert destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='POST' AND preview=0
                             AND path LIKE '%:append%'""", (SHEETS,)) == [(1,)]
    try:
        call("dispatch", grants, "warehouse", "POST", [dict(row, email="changed@example.test")])
    except ValueError as err:
        assert "Conflicting" in str(err)
    else:
        raise AssertionError("Changed Sheets payload acknowledged")
    # The business key is global across target sheets.
    try:
        call("dispatch", grants, "warehouse", "POST", [dict(row, sheet="Quota")])
    except ValueError as err:
        assert "Conflicting" in str(err)
    else:
        raise AssertionError("Sheets key replayed across sheets")
    assert destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='POST' AND preview=0
                             AND path LIKE '%/values/Quota:append%'""", (SHEETS,)) == [(0,)]
    # The dedupe scan is exhaustive: an identical match in the target
    # sheet does not excuse a conflicting marker planted in another
    # sheet (a state the double's ledger prevents on the wire, planted
    # here directly to prove the adapter does not stop at the first hit).
    marker = "errand-effect:" + hashlib.sha256(b'["sheets.test","values","lead-1"]').hexdigest()
    with connection(e.broker.fixture) as db:
        seed(db, "Quota", 5, ["6", "other@example.test", "Member 6", "2026-01-06", marker])
    try:
        call("dispatch", grants, "warehouse", "POST", [row])
    except ValueError as err:
        assert "Conflicting" in str(err)
    else:
        raise AssertionError("Sheets dedupe stopped at the first matching row")
    with connection(e.broker.fixture) as db:
        # Widen the physical grid to expose a sixth cell beyond the marker.
        db.execute("UPDATE sheets_grids SET width=6 WHERE sheet='Quota'")
        db.execute("INSERT INTO sheets_cells VALUES ('Quota',5,6,?)", (json.dumps("extra"),))
    try:
        call("dispatch", grants, "warehouse", "POST", [row])
    except ValueError as err:
        assert "Invalid Sheets row in append target" in str(err)
    else:
        raise AssertionError("Malformed Sheets row in append target accepted")
    destination(e, "DELETE FROM sheets_cells WHERE sheet='Quota'")

    with patch.object(sandbox_connectors, "SHEETS_TRAVERSAL_LIMIT", 5):
        assert call("dispatch", grants, "warehouse", "POST", [row]) == first
        try:
            call("dispatch", grants, "warehouse", "POST", [dict(row, key="past-cap")])
        except ValueError as err:
            assert "capacity" in str(err)
        else:
            raise AssertionError("Sparse append exceeded traversal cap")

    def fail_late(handler, value, code=200):
        if value.get("range") in ("Quota!A5:F5", "Contacts!A11:D11"):
            value, code = {"error": "unavailable"}, 503
        reply(handler, value, code)

    with patch.object(handler, "reply", fail_late):
        for ref, method, payload in (("crm", "GET", None), ("warehouse", "POST", [row]),
                                     ("warehouse", "POST", [dict(row, key="unscanned")])):
            try:
                call("dispatch", grants, ref, method, payload)
            except ValueError as err:
                assert "503" in str(err)
            else:
                raise AssertionError("Incomplete Sheets scan accepted")
    assert destination(e, "SELECT count(*) FROM requests WHERE origin=? AND method='POST' AND preview=0",
                       (SHEETS,)) == [(1,)]
    assert call("dispatch", grants, "warehouse", "POST", [row]) == first
    clash = [{"key": "batch-1", "sheet": "Appends", "id": "7", "email": "e@example.test",
              "name": "Member 7", "updated_at": "2026-01-07"},
             {"key": "batch-1", "sheet": "Appends", "id": "8", "email": "f@example.test",
              "name": "Member 8", "updated_at": "2026-01-08"}]
    for lane in ("build", "dispatch"):
        with batch_conflict():
            call(lane, grants, "warehouse", "POST", clash)
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='appends'", (SHEETS,)) == [(1,)]
    dup = {"key": "batch-2", "sheet": "Appends", "id": "7", "email": "e@example.test",
           "name": "Member 7", "updated_at": "2026-01-07"}
    # Restore the contiguous table after the sparse marker tests.
    destination(e, "UPDATE sheets_cells SET pos=1 WHERE sheet='Appends'")
    assert append_and_check([dup, dict(dup)], "Appends!A1:E1", "Appends!A2:E2") == \
        {"committed": 1, "receipts": ['["sheets.test","values","batch-2"]']}
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='appends'", (SHEETS,)) == [(2,)]

    quota = {"key": "quota-1", "sheet": "Quota", "id": "9", "email": "g@example.test",
             "name": "Member 9", "updated_at": "2026-01-09"}
    # A preview neither lands an effect nor consumes the modeled quota.
    assert call("build", grants, "warehouse", "POST", [quota])["committed"] == 1
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='appends'", (SHEETS,)) == [(2,)]
    with recorded_retries(e, SHEETS, 7, [7, 7]):
        assert call("dispatch", grants, "warehouse", "POST", [quota]) == \
            {"committed": 1, "receipts": ['["sheets.test","values","quota-1"]']}
    assert destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='POST' AND preview=0
                             AND path LIKE '%/values/Quota:append%'""", (SHEETS,)) == [(3,)]
    with recorded_retries(e, SHEETS, 1, [1, 1]), throttled(1):
        call("dispatch", grants, "warehouse", "POST",
             [{"key": "flood-1", "sheet": "Flood", "id": "10", "email": "h@example.test",
               "name": "Member 10", "updated_at": "2026-01-10"}])
    assert destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='POST' AND preview=0
                             AND path LIKE '%/values/Flood:append%'""", (SHEETS,)) == [(3,)]
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='appends'", (SHEETS,)) == [(3,)]

    # Lose the acknowledgement after the double commits a third row.
    def bad_count(handler, value, code=200):
        if ":append" in handler.path:
            value = dict(value, updates=dict(value["updates"], updatedRows=0))
        reply(handler, value, code)

    lost = dict(dup, key="lost-3", id="8")
    with patch.object(handler, "reply", bad_count):
        try:
            call("dispatch", grants, "warehouse", "POST", [lost])
        except ValueError as err:
            assert "Unverified Sheets append" in str(err)
        else:
            raise AssertionError("Sheets append accepted a zero row count")

    # Check physical rows and wire calls so the double's ledger cannot mask a retry.
    assert call("dispatch", grants, "warehouse", "POST", [row, dup, lost]) == {
        "committed": 3, "receipts": [f'["sheets.test","values","{item["key"]}"]' for item in (row, dup, lost)]}
    assert destination(e, """SELECT pos,payload FROM sheets_cells WHERE sheet='Appends' AND col=1
                             ORDER BY pos""") == [
        (pos, json.dumps(item["id"])) for pos, item in enumerate((row, dup, lost), 1)]
    assert destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='POST' AND preview=0
                             AND path LIKE '%/values/Appends:append%'""", (SHEETS,)) == [(3,)]

    # Refresh restores reads under the same read-only grant.
    def check_read_only():
        assert call("dispatch", grants, "crm", "GET")["expected"] == 5
        with refused():
            call("dispatch", grants, "warehouse", "POST",
                 [{"key": "scope-1", "sheet": "Appends", "id": "11", "email": "i@example.test",
                   "name": "Member 11", "updated_at": "2026-01-11"}])

    destination(e, "UPDATE sheets_access SET scopes='spreadsheets.readonly'")
    check_read_only()
    destination(e, "UPDATE sheets_access SET expires=0")
    with refused():
        call("dispatch", grants, "crm", "GET")
    e.broker.rotate_sheets()
    check_read_only()
    assert destination(e, "SELECT scopes FROM sheets_access WHERE origin=?", (SHEETS,)) == [("spreadsheets.readonly",)]
    # The refresh exchange is real: if the grant's hash no longer matches
    # the refresh token the broker retains, rotation is refused and the
    # access token is not replaced.
    [(good_hash,)] = destination(e, "SELECT refresh_hash FROM sheets_access WHERE origin=?", (SHEETS,))
    [(token_before,)] = sql(e.root, "SELECT token FROM keys WHERE name=?", (SHEETS,), "vault.db")
    destination(e, "UPDATE sheets_access SET refresh_hash='bogus'")
    with refused():
        e.broker.rotate_sheets()
    [(token_after,)] = sql(e.root, "SELECT token FROM keys WHERE name=?", (SHEETS,), "vault.db")
    assert token_after == token_before
    destination(e, "UPDATE sheets_access SET refresh_hash=?", (good_hash,))
    e.broker.rotate_sheets()
    assert call("dispatch", grants, "crm", "GET")["expected"] == 5

    def bearer():
        [(token,)] = sql(e.root, "SELECT token FROM keys WHERE name=?", (SHEETS,), "vault.db")
        assert token.startswith("Bearer fixture-test-")
        return token

    def stale_bearer(token):
        conn = http.client.HTTPConnection("127.0.0.1", e.broker.server.server_port, timeout=3)
        try:
            conn.request("GET", paths[0][0],
                         headers={"Host": SHEETS, "Authorization": token})
            assert conn.getresponse().status == 403
        finally:
            conn.close()

    first_token = bearer()
    e.broker.rotate_sheets()
    assert bearer() != first_token and call("dispatch", grants, "crm", "GET")["expected"] == 5
    stale_bearer(first_token)
    current = bearer()
    e.broker.revoke_sheets()
    assert not sql(e.root, "SELECT 1 FROM refresh_tokens WHERE name=?", (SHEETS,), "vault.db")
    assert not destination(e, "SELECT 1 FROM sheets_access WHERE origin=?", (SHEETS,))
    with refused():
        call("dispatch", grants, "crm", "GET")
    with refused():
        call("dispatch", grants, "warehouse", "POST", [row])
    stale_bearer(current)
    with refused():
        e.broker.rotate_sheets()
    e.broker.connect_reference("crm", SHEETS)
    e.broker.connect_reference("warehouse", SHEETS)
    assert call("dispatch", grants, "crm", "GET")["expected"] == 5
    stale_bearer(current)

    def reject_read(reason=None):
        try:
            call("dispatch", grants, "crm", "GET")
        except ValueError as err:
            assert reason is None or reason in str(err)
            return
        raise AssertionError("Invalid Sheets read accepted")

    for cells in (["6", "d@example.test", "Member 6"], ["1", "", "Duplicate", "2026-01-01"],
                  ["6", "", "Member 6", "2026-01-06"] + [""] * 22 + ["extra"]):
        with connection(e.broker.fixture) as db:
            db.execute("UPDATE sheets_grids SET width=? WHERE sheet='Contacts'", (max(4, len(cells)),))
            seed(db, "Contacts", 6, cells)
        reject_read("Duplicate Sheets row" if cells[0] == "1" else "Invalid Sheets row")
        destination(e, "DELETE FROM sheets_cells WHERE sheet='Contacts' AND pos=6")
    for height, width in ((2049, 4), (2048, 27)):
        destination(e, "UPDATE sheets_grids SET height=?,width=? WHERE sheet='Contacts'", (height, width))
        reject_read("traversal exceeds limit")
    destination(e, "UPDATE sheets_grids SET height=11,width=4 WHERE sheet='Contacts'")

    def wrong_range(handler, value, code=200):
        if handler.path.startswith("/v4/spreadsheets/") and ":append" in handler.path \
                and isinstance(value, dict) and isinstance(value.get("updates"), dict):
            value = dict(value, updates=dict(value["updates"], updatedRange="Quota!A1:E1"))
        reply(handler, value, code)
    fresh = {"key": "range-1", "sheet": "Appends", "id": "12", "email": "j@example.test",
             "name": "Member 12", "updated_at": "2026-01-12"}
    with patch.object(handler, "reply", wrong_range):
        try:
            call("dispatch", grants, "warehouse", "POST", [fresh])
        except ValueError:
            pass
        else:
            raise AssertionError("Sheets append acknowledged against the wrong range")
    def zero_range(handler, value, code=200):
        if handler.path.startswith("/v4/spreadsheets/") and ":append" in handler.path \
                and isinstance(value, dict) and isinstance(value.get("updates"), dict):
            value = dict(value, tableRange="Appends!A1:E0",
                         updates=dict(value["updates"], updatedRange="Appends!A0:E0"))
        reply(handler, value, code)
    with patch.object(handler, "reply", zero_range):
        try:
            call("dispatch", grants, "warehouse", "POST", [dict(fresh, key="range-2")])
        except ValueError:
            pass
        else:
            raise AssertionError("Sheets append acknowledged against a row-zero range")
    for bad in ({"range": "Quota!A5:D6", "majorDimension": "ROWS"},
                {"range": "Contacts!A6:D7", "majorDimension": "ROWS"},
                {"range": "Contacts!A5:D6", "majorDimension": "COLUMNS"},
                {"range": "Contacts!A5:D6"}, {}, {"error": "failed"},
                dict(envelopes[2], error="failed"), dict(envelopes[2], values=None),
                dict(envelopes[2], values=[[], [], []]), dict(envelopes[2], values=["bad"]),
                dict(envelopes[2], values=[[""] * 5])):
        def bad_window(handler, value, code=200):
            if value.get("range") == "Contacts!A5:D6":
                value = bad
            reply(handler, value, code)
        with patch.object(handler, "reply", bad_window):
            reject_read()
    marker_replays(e, call, grants, SHEETS, "values", row)
    with connection(e.broker.fixture) as db:
        recording = "\n".join(db.iterdump())
    assert first_token not in recording and current not in recording and bearer() not in recording
    return "5 contacts at rows 1/4/9/10/11 over six bounded ranges, empty email and typed zero/false preserved, preview wrote zero, empty and existing table appends replayed with three rows and three wire POSTs in the sequential case, changed payload and cross-sheet key reuse refused, exhaustive dedupe scan refused a conflicting marker behind an identical match, conflicting batch refused whole, quota throttling retried then surfaced (preview consumes no quota), expired token refused, refresh preserved the narrowed grant (reads worked and append stayed blocked), refresh exchange refused on a tampered grant hash, rotation/revocation and drift, invalid ranges and incomplete scans refused"


def stripe_connector(e):
    grants = ["read stripe.test/charges", "read stripe.test/subscriptions", "read stripe.test/invoices"]
    charges = [dict(id=f"ch_{i}", object="charge", amount=1000 * i, currency="usd",
                    customer="cus_fixture_1", livemode=False, paid=True, created=1767225600 + i)
               for i in range(1, 6)]
    statuses = ["active", "trialing", "canceled", "past_due", "canceled"]
    subscriptions = [dict(id=f"sub_{i}", object="subscription", customer="cus_fixture_1",
                          status=status, livemode=False, created=1767225600 + i,
                          current_period_end=1769904000 + i)
                     for i, status in enumerate(statuses, 1)]
    invoices = [dict(id=f"in_{i}", object="invoice", customer="cus_fixture_1", amount_due=2750,
                     total=2750, currency="usd", status="open", livemode=False,
                     created=1767225600 + i) for i in range(1, 6)]
    seeded = {"charges": charges, "subscriptions": subscriptions, "invoices": invoices}
    e.broker.connect_reference("crm", STRIPE)
    e.broker.connect_reference("warehouse", STRIPE)
    with connection(e.broker.fixture) as db:
        for resource, objects in seeded.items():
            db.executemany("INSERT INTO source_rows VALUES (?,?,?,?)",
                           [(STRIPE, resource, i, json.dumps(obj)) for i, obj in enumerate(objects, 1)])

        # The old request reconciles successfully against a smaller snapshot.
        default_rows = [subscriptions[i] for i in (0, 1, 3)]
        version = hashlib.sha256(json.dumps(default_rows, sort_keys=True).encode()).hexdigest()
        for suffix, rows, more in [("", default_rows[:2], True),
                                   ("&starting_after=sub_2", default_rows[2:], False)]:
            url = urlsplit("/v1/subscriptions?limit=2" + suffix)
            page, code = recording_doubles.stripe_list(db, url, "subscriptions")
            assert code == 200 and page["data"] == rows and page["has_more"] is more
            assert page["collection_version"] == version

    def call(lane, grant_set, ref, method, rows=None, resource="charges"):
        with e.broker.session(lane, 1, "c04", grant_set) as (identity, refs):
            return e.broker.request(identity, refs[ref], STRIPE, method, rows, resource=resource)

    for resource, objects in seeded.items():
        batch = call("dispatch", grants, "crm", "GET", resource=resource)
        assert batch["expected"] == 5 and batch["rows"] == objects
        prefix = {"charges": "ch", "subscriptions": "sub", "invoices": "in"}[resource]
        path = f"/v1/{resource}?limit=2"
        if resource == "subscriptions":
            path += "&status=all"
        assert destination(e, """SELECT path FROM requests WHERE origin=? AND method='GET' AND preview=0
                                 AND path LIKE ? ORDER BY rowid""",
                           (STRIPE, f"/v1/{resource}%")) == [
            (path,),
            (f"{path}&starting_after={prefix}_2",),
            (f"{path}&starting_after={prefix}_4",)]
    # A build-lane (preview) read validates the same shape and lands no
    # durable effect anywhere.
    assert call("build", grants, "crm", "GET", resource="charges")["expected"] == 5
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=?", (STRIPE,)) == [(0,)]
    # Role and grant separation: the read grant cannot write, the write
    # role cannot read, and a partial grant set cannot read the rest.
    with refused():
        call("dispatch", grants, "warehouse", "GET", resource="charges")
    with refused():
        call("dispatch", ["read stripe.test/charges"], "crm", "GET", resource="invoices")
    # The acceptance line of this item: a write attempt under the read
    # grant fails closed at the broker, before egress — both a POST to a
    # read resource and the money-adjacent invoice-drafts staging, which
    # still requires its once grant and owner-approved card exactly as
    # B-06 left it.
    with refused():
        call("dispatch", grants, "warehouse", "POST", [charges[0]], resource="charges")
    with refused():
        call("dispatch", grants, "warehouse", "POST", [INVOICE], resource="invoice-drafts")
    assert destination(e, "SELECT count(*) FROM requests WHERE origin=? AND method='POST'",
                       (STRIPE,)) == [(0,)]

    # Rate limits are throttling: two armed 429s on charges are retried
    # and the read completes; an unbounded arm on invoices surfaces
    # Throttled after the bounded attempts, with no partial commit.
    destination(e, "INSERT INTO stripe_throttle VALUES ('charges', 2)")
    with recorded_retries(e, STRIPE, 7, [7, 7]):
        assert call("dispatch", grants, "crm", "GET", resource="charges")["rows"] == charges
    # The initial read, two throttled requests and one successful retry.
    assert destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='GET' AND preview=0
                             AND path='/v1/charges?limit=2'""", (STRIPE,)) == [(4,)]
    destination(e, "DELETE FROM stripe_throttle WHERE resource='charges'")
    destination(e, "INSERT INTO stripe_throttle VALUES ('invoices', 99)")
    with recorded_retries(e, STRIPE, 1, [1, 1]), throttled(1):
        call("dispatch", grants, "crm", "GET", resource="invoices")
    assert destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='GET' AND preview=0
                             AND path='/v1/invoices?limit=2'""", (STRIPE,)) == [(4,)]
    destination(e, "DELETE FROM stripe_throttle WHERE resource='invoices'")
    assert call("dispatch", grants, "crm", "GET", resource="invoices")["expected"] == 5
    # Throttling mid-traversal: the throttle is armed only after the
    # first charges page has been served, so the continuation request
    # is what gets refused. The adapter retries the SAME cursor, then
    # surfaces Throttled and returns nothing — the accumulated first
    # page is discarded with the read, never partially committed.
    original_list = recording_doubles.stripe_list
    armed = {"done": False}
    def arm_after_first_page(db, url, resource):
        result, status = original_list(db, url, resource)
        if resource == "charges" and status == 200 and not armed["done"]:
            armed["done"] = True
            db.execute("INSERT OR REPLACE INTO stripe_throttle VALUES ('charges', 99)")
        return result, status
    [(charge_pages_before,)] = destination(
        e, "SELECT count(*) FROM requests WHERE origin=? AND method='GET' AND preview=0 "
           "AND path LIKE '/v1/charges?%starting_after=ch_2'", (STRIPE,))
    with patch.object(recording_doubles, "stripe_list", arm_after_first_page):
        with recorded_retries(e, STRIPE, 1, [1, 1]), throttled(1):
            call("dispatch", grants, "crm", "GET", resource="charges")
    assert destination(e, "SELECT count(*) FROM requests WHERE origin=? AND method='GET' AND preview=0 "
                          "AND path LIKE '/v1/charges?%starting_after=ch_2'", (STRIPE,)) == \
        [(charge_pages_before + 3,)]
    destination(e, "DELETE FROM stripe_throttle WHERE resource='charges'")
    assert call("dispatch", grants, "crm", "GET", resource="charges")["expected"] == 5

    # Two requests per rolling ten seconds. A prior hit at 97 and page
    # one at 100 expire separately, so each continuation must retry once.
    destination(e, "INSERT INTO stripe_windows VALUES ('charges',2,10)")
    destination(e, "INSERT INTO stripe_hits VALUES ('charges',97)")
    [(before,)] = destination(e, "SELECT max(rowid) FROM requests")
    sleeps = []
    with patch("time.time", lambda: 100 + sum(sleeps)), patch("time.sleep", sleeps.append):
        assert call("dispatch", grants, "crm", "GET") == {"expected": 5, "rows": charges}
    assert sleeps == [7, 3]
    assert destination(e, "SELECT path FROM requests WHERE rowid>? ORDER BY rowid", (before,)) == [
        ("/v1/charges?limit=2" + suffix,) for suffix in
        ("", "&starting_after=ch_2", "&starting_after=ch_2", "&starting_after=ch_4", "&starting_after=ch_4")]
    assert destination(e, "SELECT served FROM stripe_hits ORDER BY served") == [(107,), (110,)]
    print("PASS Stripe rolling window | waits [7, 3], ch_2 and ch_4 retried unchanged, all 5 charges once", flush=True)

    # A window longer than the session stops on the first continuation.
    # No retry, next cursor or partial result escapes.
    destination(e, "UPDATE stripe_windows SET capacity=1,seconds=75 WHERE resource='charges'")
    [(before,)] = destination(e, "SELECT max(rowid) FROM requests")
    with patch("time.time", return_value=200), patch("time.sleep") as sleep, throttled(75):
        call("dispatch", grants, "crm", "GET")
    sleep.assert_not_called()
    assert destination(e, "SELECT path FROM requests WHERE rowid>? ORDER BY rowid", (before,)) == [
        ("/v1/charges?limit=2",), ("/v1/charges?limit=2&starting_after=ch_2",)]
    destination(e, "DELETE FROM stripe_windows")
    destination(e, "DELETE FROM stripe_hits")

    # A 429 on the money-adjacent WRITE path is not the read path's
    # throttling classification: the broker surfaces it as a plain
    # refusal, exactly as B-06 left it (the read retry wrapper never
    # sees a POST).
    original_effect = recording_doubles.record_effect
    def throttled_effect(db, host, body, media, key, preview):
        if host == STRIPE:
            return {"error": {"type": "rate_limit_error"}, "retry_after": 1}, 429
        return original_effect(db, host, body, media, key, preview)
    with patch.object(recording_doubles, "record_effect", throttled_effect):
        try:
            with e.broker.session("build", 1, "c04",
                                  grants + ["once stage stripe.test/invoice-drafts"]) as (identity, refs):
                e.broker.request(identity, refs["warehouse"], STRIPE, "POST", [INVOICE],
                                 resource="invoice-drafts")
        except Throttled:
            raise AssertionError("Stripe write 429 reclassified as throttling")
        except ValueError:
            pass
        else:
            raise AssertionError("Throttled Stripe write acknowledged")
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=?", (STRIPE,)) == [(0,)]

    def bearer():
        [(token,)] = sql(e.root, "SELECT token FROM keys WHERE name=?", (STRIPE,), "vault.db")
        assert token.startswith("Bearer fixture-test-")
        return token

    def stale_bearer(token):
        conn = http.client.HTTPConnection("127.0.0.1", e.broker.server.server_port, timeout=3)
        try:
            conn.request("GET", "/v1/charges?limit=2", headers={"Host": STRIPE, "Authorization": token})
            assert conn.getresponse().status == 403
        finally:
            conn.close()

    first_token = bearer()
    e.broker.rotate_stripe()
    assert bearer() != first_token and call("dispatch", grants, "crm", "GET", resource="charges")["expected"] == 5
    stale_bearer(first_token)
    current = bearer()
    e.broker.revoke_stripe()
    with refused():
        call("dispatch", grants, "crm", "GET", resource="charges")
    stale_bearer(current)
    with refused():
        e.broker.rotate_stripe()
    e.broker.connect_reference("crm", STRIPE)
    e.broker.connect_reference("warehouse", STRIPE)
    assert call("dispatch", grants, "crm", "GET", resource="charges")["expected"] == 5
    stale_bearer(current)

    # Drift: an object carrying an unexpected field refuses the read.
    with connection(e.broker.fixture) as db:
        db.execute("INSERT INTO source_rows VALUES (?,?,?,?)",
                   (STRIPE, "charges", 6, json.dumps(dict(charges[0], id="ch_6", unexpected=True))))
    try:
        call("dispatch", grants, "crm", "GET", resource="charges")
    except ValueError:
        pass
    else:
        raise AssertionError("Drifted Stripe charge accepted")
    with connection(e.broker.fixture) as db:
        db.execute("DELETE FROM source_rows WHERE origin=? AND resource='charges' AND seq=6", (STRIPE,))
    handler = e.broker.server.RequestHandlerClass
    reply = handler.reply
    def changed_mid_traversal(handler, value, code=200):
        if handler.path.startswith("/v1/charges") and "starting_after=ch_2" in handler.path \
                and isinstance(value, dict) and isinstance(value.get("data"), list) and value["data"]:
            value = dict(value, data=[dict(charges[1], amount=999), value["data"][0]])
        reply(handler, value, code)
    with patch.object(handler, "reply", changed_mid_traversal):
        try:
            call("dispatch", grants, "crm", "GET", resource="charges")
        except ValueError:
            pass
        else:
            raise AssertionError("Stripe object changed mid-traversal accepted")
    def looping(handler, value, code=200):
        if handler.path.startswith("/v1/charges") and "starting_after=ch_4" in handler.path \
                and isinstance(value, dict):
            value = dict(value, data=charges[:2], has_more=True)
        reply(handler, value, code)
    with patch.object(handler, "reply", looping):
        try:
            call("dispatch", grants, "crm", "GET", resource="charges")
        except ValueError:
            pass
        else:
            raise AssertionError("Looping Stripe continuation accepted")
    def wrong_list(handler, value, code=200):
        if handler.path.startswith("/v1/charges") and isinstance(value, dict) and "data" in value:
            value = dict(value, url="/v1/chargesX")
        reply(handler, value, code)
    with patch.object(handler, "reply", wrong_list):
        try:
            call("dispatch", grants, "crm", "GET", resource="charges")
        except ValueError:
            pass
        else:
            raise AssertionError("Stripe list for the wrong resource accepted")
    def empty_continuation(handler, value, code=200):
        if handler.path.startswith("/v1/charges") and "starting_after=ch_4" in handler.path \
                and isinstance(value, dict) and "data" in value:
            value = dict(value, data=[], has_more=False)
        reply(handler, value, code)
    with patch.object(handler, "reply", empty_continuation):
        try:
            call("dispatch", grants, "crm", "GET", resource="charges")
        except ValueError:
            pass
        else:
            raise AssertionError("Empty Stripe continuation accepted as complete")
    def oversized(handler, value, code=200):
        if handler.path.startswith("/v1/charges") and "starting_after" not in handler.path \
                and isinstance(value, dict) and isinstance(value.get("data"), list):
            value = dict(value, data=charges[:3])
        reply(handler, value, code)
    with patch.object(handler, "reply", oversized):
        try:
            call("dispatch", grants, "crm", "GET", resource="charges")
        except ValueError:
            pass
        else:
            raise AssertionError("Oversized Stripe page accepted")
    def same_page_duplicate(handler, value, code=200):
        if handler.path.startswith("/v1/charges") and "starting_after" not in handler.path \
                and isinstance(value, dict) and isinstance(value.get("data"), list):
            value = dict(value, data=[charges[0], charges[0]])
        reply(handler, value, code)
    with patch.object(handler, "reply", same_page_duplicate):
        try:
            call("dispatch", grants, "crm", "GET", resource="charges")
        except ValueError:
            pass
        else:
            raise AssertionError("Same-page duplicate Stripe object accepted")
    def live_mode(handler, value, code=200):
        if handler.path.startswith("/v1/charges") and "starting_after" not in handler.path \
                and isinstance(value, dict) and isinstance(value.get("data"), list) and value["data"]:
            value = dict(value, data=[dict(value["data"][0], livemode=True)] + value["data"][1:])
        reply(handler, value, code)
    with patch.object(handler, "reply", live_mode):
        try:
            call("dispatch", grants, "crm", "GET", resource="charges")
        except ValueError:
            pass
        else:
            raise AssertionError("Live-mode Stripe object accepted in a test-mode read")
    def bool_amount(handler, value, code=200):
        if handler.path.startswith("/v1/charges") and "starting_after" not in handler.path \
                and isinstance(value, dict) and isinstance(value.get("data"), list) and value["data"]:
            value = dict(value, data=[dict(value["data"][0], amount=True)] + value["data"][1:])
        reply(handler, value, code)
    with patch.object(handler, "reply", bool_amount):
        try:
            call("dispatch", grants, "crm", "GET", resource="charges")
        except ValueError:
            pass
        else:
            raise AssertionError("Boolean Stripe amount accepted")
    def premature_end(handler, value, code=200):
        if handler.path.startswith("/v1/charges") and "starting_after=ch_2" in handler.path \
                and isinstance(value, dict) and "data" in value:
            value = dict(value, has_more=False)
        reply(handler, value, code)
    with patch.object(handler, "reply", premature_end):
        try:
            call("dispatch", grants, "crm", "GET", resource="charges")
        except ValueError:
            pass
        else:
            raise AssertionError("Premature Stripe end-of-list accepted")
    def omitted_object(handler, value, code=200):
        if handler.path.startswith("/v1/charges") and "starting_after=ch_2" in handler.path \
                and isinstance(value, dict) and isinstance(value.get("data"), list):
            value = dict(value, data=charges[3:], has_more=False)
        reply(handler, value, code)
    with patch.object(handler, "reply", omitted_object):
        try:
            call("dispatch", grants, "crm", "GET", resource="charges")
        except ValueError:
            pass
        else:
            raise AssertionError("Stripe traversal with an omitted object accepted")
    def malformed_status(handler, value, code=200):
        if handler.path.startswith("/v1/subscriptions") and "starting_after" not in handler.path \
                and isinstance(value, dict) and isinstance(value.get("data"), list) and value["data"]:
            patched = [dict(subscriptions[0], status=["active"])] + subscriptions[1:]
            value = dict(value, data=patched[:2],
                         collection_version=hashlib.sha256(
                             json.dumps(patched, sort_keys=True).encode()).hexdigest())
        reply(handler, value, code)
    with patch.object(handler, "reply", malformed_status):
        try:
            call("dispatch", grants, "crm", "GET", resource="subscriptions")
        except ValueError:
            pass
        except TypeError:
            raise AssertionError("Malformed Stripe status escaped as TypeError")
        else:
            raise AssertionError("Malformed Stripe status accepted")
    for field, bad in (("id", "ch_ "), ("currency", "uśd"), ("customer", "?")):
        def malformed(handler, value, code=200, field=field, bad=bad):
            if handler.path.startswith("/v1/charges") and "starting_after" not in handler.path \
                    and isinstance(value, dict) and isinstance(value.get("data"), list) and value["data"]:
                # The patched collection carries its own matching
                # fingerprint, so validation — not the terminal
                # reconciliation — is the only possible refusal reason.
                patched = [dict(charges[0], **{field: bad})] + charges[1:]
                value = dict(value, data=patched[:2],
                             collection_version=hashlib.sha256(
                                 json.dumps(patched, sort_keys=True).encode()).hexdigest())
            reply(handler, value, code)
        with patch.object(handler, "reply", malformed):
            try:
                call("dispatch", grants, "crm", "GET", resource="charges")
            except ValueError:
                pass
            else:
                raise AssertionError(f"Malformed Stripe {field} accepted")
    # Collection drift between pages: ch_3 is deleted from the double
    # after the first page has been served. Without a completeness
    # check the traversal would silently return four charges; the
    # pinned collection version restates on the second page and the
    # read refuses.
    drifted = {"done": False}
    def drift_after_first_page(db, url, resource):
        result, status = original_list(db, url, resource)
        if resource == "charges" and status == 200 and not drifted["done"]:
            drifted["done"] = True
            db.execute("DELETE FROM source_rows WHERE origin=? AND resource='charges' AND seq=3", (STRIPE,))
        return result, status
    with patch.object(recording_doubles, "stripe_list", drift_after_first_page):
        try:
            call("dispatch", grants, "crm", "GET", resource="charges")
        except ValueError:
            pass
        else:
            raise AssertionError("Stripe collection drift between pages accepted")
    with connection(e.broker.fixture) as db:
        db.execute("INSERT INTO source_rows VALUES (?,?,?,?)",
                   (STRIPE, "charges", 3, json.dumps(charges[2])))
    assert call("dispatch", grants, "crm", "GET", resource="charges")["expected"] == 5

    # Keep charges unavailable until the explicit re-enrollment below.
    def check_restricted_reads():
        with refused():
            call("dispatch", grants, "crm", "GET", resource="charges")
        assert call("dispatch", grants, "crm", "GET", resource="subscriptions")["expected"] == 5

    restricted = "subscriptions:read invoices:read invoice_items:write"
    destination(e, "UPDATE stripe_access SET scopes=?", (restricted,))
    check_restricted_reads()
    e.broker.rotate_stripe()
    check_restricted_reads()
    assert destination(e, "SELECT scopes FROM stripe_access WHERE origin=?", (STRIPE,)) == [(restricted,)]

    # Revocation from an inconsistent state (the vault key already
    # gone) still establishes the full final state: verifier and scope
    # grant are removed too, not left behind by an early return.
    sql(e.root, "DELETE FROM keys WHERE name=?", (STRIPE,), "vault.db")
    e.broker.revoke_stripe()
    assert destination(e, "SELECT count(*) FROM verifiers WHERE name=?", (STRIPE,)) == [(0,)]
    assert destination(e, "SELECT count(*) FROM stripe_access WHERE origin=?", (STRIPE,)) == [(0,)]
    e.broker.connect_reference("crm", STRIPE)
    e.broker.connect_reference("warehouse", STRIPE)
    assert call("dispatch", grants, "crm", "GET", resource="charges")["expected"] == 5
    with connection(e.broker.fixture) as db:
        recording = "\n".join(db.iterdump())
    assert first_token not in recording and current not in recording and bearer() not in recording
    return "5 charges, 5 subscriptions and 5 invoices each over 3 starting_after pages reconciled (status=all included canceled sub_3 and sub_5 on pages 2 and 3, default list and fingerprint covered only 3 rows), preview read landed zero effects, write attempts under the read grant refused at the broker with zero wire POSTs, rotation preserved the narrowed grant (subscriptions readable, charges refused until re-enrollment), rate limiting retried then surfaced as throttling (including mid-traversal, same cursor retried, accumulated rows discarded), a write-path 429 kept its B-06 refusal shape, rotation/revocation verified (including revocation from an inconsistent state), drift + mid-traversal change + collection drift between pages + premature end-of-list + omitted object under an unchanged fingerprint + looping cursor + empty continuation + oversized page + same-page duplicate + live-mode object + boolean amount + malformed status/identifier/currency/customer + wrong-list rejection verified"


@patch.object(recording_doubles, "hubspot_write_stamp", return_value="2026-01-08T12:00:00.123Z")
def hubspot_connector(e, write_stamp):
    grants = ["read hubspot.test/contacts", "read hubspot.test/companies",
              "upsert hubspot.test/contacts"]
    members = [*ROWS, dict(id="5", email="c@example.test", updated_at="2026-01-05")]
    e.broker.connect_reference("crm", HUBSPOT)
    e.broker.connect_reference("warehouse", HUBSPOT)

    def contact(row):
        return {"id": row["id"],
                "properties": {"email": row["email"], "firstname": "Member", "lastname": row["id"],
                               "hs_lastmodifieddate": row["updated_at"]},
                "createdAt": row["updated_at"], "updatedAt": row["updated_at"], "archived": False}

    def company(i, day):
        stamp = f"2026-02-{day:02d}"
        return {"id": str(100 + i),
                "properties": {"name": f"Acme {i}", "domain": f"acme{i}.example.test",
                               "hs_lastmodifieddate": stamp},
                "createdAt": stamp, "updatedAt": stamp, "archived": False}

    with connection(e.broker.fixture) as db:
        db.executemany("INSERT INTO source_rows VALUES (?,?,?,?)",
                       [(HUBSPOT, "contacts", i, json.dumps(contact(row)))
                        for i, row in enumerate(members, 1)])
        db.executemany("INSERT INTO source_rows VALUES (?,?,?,?)",
                       [(HUBSPOT, "companies", i, json.dumps(company(i, i)))
                        for i in (1, 2, 3)])

    def call(lane, grant_set, ref, method, rows=None, resource="contacts"):
        with e.broker.session(lane, 1, "c05", grant_set) as (identity, refs):
            return e.broker.request(identity, refs[ref], HUBSPOT, method, rows, resource=resource)

    def upsert_posts():
        return destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='POST'
                                 AND preview=0 AND path LIKE '%batch/upsert%'""", (HUBSPOT,))[0][0]

    # Reads: contacts dedupe by email (id 2 supersedes id 1 for
    # a@example.test; the empty-email contact is kept for the job layer
    # to reject), companies traverse plainly.
    batch = call("dispatch", grants, "crm", "GET")
    assert batch["expected"] == 4 and [r["id"] for r in batch["rows"]] == ["2", "3", "4", "5"]
    assert batch["rows"][0] == {"id": "2", "email": "a@example.test", "name": "Member 2",
                                "updated_at": "2026-01-02"}
    props = "properties=email%2Cfirstname%2Clastname%2Chs_lastmodifieddate%2Cerrand_effect"
    assert destination(e, """SELECT path FROM requests WHERE origin=? AND method='GET' AND preview=0
                             AND path LIKE '/crm/v3/objects/contacts%' ORDER BY rowid""",
                       (HUBSPOT,)) == [
        (f"/crm/v3/objects/contacts?limit=2&{props}",),
        (f"/crm/v3/objects/contacts?limit=2&{props}&after=2",),
        (f"/crm/v3/objects/contacts?limit=2&{props}&after=4",)]
    companies = call("dispatch", grants, "crm", "GET", resource="companies")
    assert companies["expected"] == 3 and companies["rows"] == [
        {"id": str(100 + i), "name": f"Acme {i}", "domain": f"acme{i}.example.test",
         "updated_at": f"2026-02-{i:02d}"} for i in (1, 2, 3)]
    company_props = "properties=name%2Cdomain%2Chs_lastmodifieddate"
    assert destination(e, """SELECT path FROM requests WHERE origin=? AND method='GET' AND preview=0
                             AND path LIKE '/crm/v3/objects/companies%' ORDER BY rowid""",
                       (HUBSPOT,)) == [
        (f"/crm/v3/objects/companies?limit=2&{company_props}",),
        (f"/crm/v3/objects/companies?limit=2&{company_props}&after=102",)]

    # Grant and role separation at the broker, before any egress.
    row = {"key": "sync-2", "email": "a@example.test", "name": "Member 2", "updated_at": "2026-01-02"}
    with refused():
        call("dispatch", grants, "crm", "POST", [row])
    with refused():
        call("dispatch", grants, "warehouse", "GET")
    with refused():
        call("dispatch", ["read hubspot.test/contacts"], "warehouse", "POST", [row])
    with refused():
        call("dispatch", ["upsert hubspot.test/contacts"], "crm", "GET")
    assert destination(e, "SELECT count(*) FROM requests WHERE origin=? AND method='POST' AND preview=0",
                       (HUBSPOT,)) == [(0,)]

    # The reference sync workload's shape (B-04): read, dedupe, reject
    # the empty-email row at the job layer, upsert the rest keyed on
    # email. A preview lands zero effects.
    sync = [{"key": "sync-" + r["id"], "email": r["email"], "name": r["name"],
             "updated_at": r["updated_at"]} for r in batch["rows"] if r["email"]]
    assert [r["key"] for r in sync] == ["sync-2", "sync-3", "sync-5"]
    assert call("build", grants, "warehouse", "POST", sync)["committed"] == 3
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=?", (HUBSPOT,)) == [(0,)]
    first = call("dispatch", grants, "warehouse", "POST", sync)
    assert first == {"committed": 3, "receipts": ['["hubspot.test","contacts","sync-2"]',
                                                  '["hubspot.test","contacts","sync-3"]',
                                                  '["hubspot.test","contacts","sync-5"]']}
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='contacts'",
                       (HUBSPOT,)) == [(3,)]
    assert upsert_posts() == 1
    [(posted,)] = destination(e, """SELECT body FROM requests WHERE origin=? AND preview=0
                                   AND path='/crm/v3/objects/contacts/batch/upsert'""", (HUBSPOT,))
    assert all(set(item["properties"]) == {"email", "firstname", "lastname", "errand_effect"}
               for item in json.loads(posted)["inputs"])
    reread = call("dispatch", grants, "crm", "GET")["rows"]
    for source in sync:
        [saved] = [r for r in reread if r["email"] == source["email"]]
        assert saved["updated_at"] == write_stamp.return_value != source["updated_at"]
    # A replay finds its markers in the reconciled search and never
    # reaches the double as a second upsert.
    [(before_replay,)] = destination(e, "SELECT max(rowid) FROM requests")
    assert call("dispatch", grants, "warehouse", "POST", sync) == first
    assert upsert_posts() == 1
    searches = destination(e, """SELECT body FROM requests WHERE rowid>? AND origin=? AND method='POST'
                                 AND preview=0 AND path='/crm/v3/objects/contacts/search'""",
                           (before_replay, HUBSPOT))
    assert searches and all("errand_effect" in json.loads(body)["properties"] for body, in searches)
    # The double must not supply the marker to the old request shape.
    missing = json.loads(searches[0][0])
    missing["properties"].remove("errand_effect")
    with connection(e.broker.fixture) as db:
        assert recording_doubles.hubspot_search(db, json.dumps(missing), "application/json")[1] == 400
        for query in ("limit=2", "limit=2&properties=" + ",".join(missing["properties"])):
            assert recording_doubles.hubspot_list(db, urlsplit("?" + query), "contacts")[1] == 400
    try:
        call("dispatch", grants, "warehouse", "POST", [dict(row, name="Changed Member")])
    except ValueError as err:
        assert "Conflicting" in str(err)
    else:
        raise AssertionError("Changed HubSpot payload acknowledged")
    try:
        call("dispatch", grants, "warehouse", "POST", [dict(row, email="other@example.test")])
    except ValueError as err:
        assert "Conflicting" in str(err)
    else:
        raise AssertionError("HubSpot key replayed under another email")
    clash = [{"key": "batch-1", "email": "e@example.test", "name": "Member 7",
              "updated_at": "2026-01-07"},
             {"key": "batch-1", "email": "f@example.test", "name": "Member 8",
              "updated_at": "2026-01-08"}]
    for lane in ("build", "dispatch"):
        with batch_conflict():
            call(lane, grants, "warehouse", "POST", clash)
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='contacts'",
                       (HUBSPOT,)) == [(3,)]
    dup = {"key": "batch-2", "email": "e@example.test", "name": "Member 7", "updated_at": "2026-01-07"}
    assert call("dispatch", grants, "warehouse", "POST", [dup, dict(dup)]) == \
        {"committed": 1, "receipts": ['["hubspot.test","contacts","batch-2"]']}
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='contacts'",
                       (HUBSPOT,)) == [(4,)]
    # Supersession: a strictly newer occurrence for the same email
    # updates the contact; replaying the superseded key afterwards is
    # a conflict, never a silent re-application (the adapter judges
    # from the binding history's digests and the data in place); an
    # identical payload under a new key is a new occurrence and is
    # upserted so its key is durably bound.
    v1 = {"key": "ver-1", "email": "k@example.test", "name": "Member 20", "updated_at": "2026-01-20"}
    v2 = {"key": "ver-2", "email": "k@example.test", "name": "Member 20b", "updated_at": "2026-01-21"}
    write_stamp.return_value = "2026-01-20T12:00:00Z"
    assert call("dispatch", grants, "warehouse", "POST", [v1])["committed"] == 1
    posts_before = upsert_posts()
    # Later than the first source row, but still behind or exactly at
    # the vendor's stamp. Neither change may reach batch upsert.
    for stamp in ("2026-01-20T11:59:59Z", "2026-01-20T12:00:00.000Z"):
        try:
            call("dispatch", grants, "warehouse", "POST", [dict(v2, updated_at=stamp)])
        except ValueError as err:
            assert str(err) == "Conflicting sandbox effect"
        else:
            raise AssertionError("HubSpot update did not beat the vendor modification time")
        assert upsert_posts() == posts_before
    write_stamp.return_value = "2026-01-21T12:00:00Z"
    assert call("dispatch", grants, "warehouse", "POST", [v2])["committed"] == 1
    assert upsert_posts() == posts_before + 1
    try:
        call("dispatch", grants, "warehouse", "POST", [v1])
    except ValueError as err:
        assert "Conflicting" in str(err)
    else:
        raise AssertionError("Superseded HubSpot occurrence re-applied")
    assert upsert_posts() == posts_before + 1
    same = {"key": "ver-3", "email": "k@example.test", "name": "Member 20b", "updated_at": "2026-01-21"}
    write_stamp.return_value = "2026-01-22T12:00:00Z"
    assert call("dispatch", grants, "warehouse", "POST", [same]) == \
        {"committed": 1, "receipts": ['["hubspot.test","contacts","ver-3"]']}
    # An identical payload under a new key is a new occurrence: it is
    # upserted so the key is durably bound (an acknowledged key can
    # never be reused for a different payload), and its own replay is
    # then acknowledged from the marker with no further POST.
    assert upsert_posts() == posts_before + 2
    assert call("dispatch", grants, "warehouse", "POST", [same]) == \
        {"committed": 1, "receipts": ['["hubspot.test","contacts","ver-3"]']}
    # A historical binding identifies only the email and names. A
    # different source time cannot change its data or require a write.
    assert call("dispatch", grants, "warehouse", "POST", [dict(v2, updated_at="2026-01-22")]) == \
        {"committed": 1, "receipts": ['["hubspot.test","contacts","ver-2"]']}
    assert upsert_posts() == posts_before + 2
    try:
        call("dispatch", grants, "warehouse", "POST", [dict(same, email="elsewhere@example.test")])
    except ValueError as err:
        assert "Conflicting" in str(err)
    else:
        raise AssertionError("Bound HubSpot key reused under another email")
    # One batch, one email, differing payloads: refused whole before
    # any wire call — the destination can never land two writes the
    # adapter would then have to disown.
    posts_now = upsert_posts()
    [(effects_now,)] = destination(e, "SELECT count(*) FROM effects WHERE origin=?", (HUBSPOT,))
    with batch_conflict():
        call("dispatch", grants, "warehouse", "POST",
             [{"key": "twin-1", "email": "twin@example.test", "name": "Member 40",
               "updated_at": "2026-01-24"},
              {"key": "twin-2", "email": "twin@example.test", "name": "Member 40b",
               "updated_at": "2026-01-25"}])
    assert upsert_posts() == posts_now
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=?", (HUBSPOT,)) == [(effects_now,)]
    # The same refusal covers two keys with one identical payload:
    # a batch carries at most one occurrence per email, so every
    # acknowledged key stays the visible binding for its email.
    with batch_conflict():
        call("dispatch", grants, "warehouse", "POST",
             [{"key": "twin-1", "email": "twin@example.test", "name": "Member 40",
               "updated_at": "2026-01-24"},
              {"key": "twin-2", "email": "twin@example.test", "name": "Member 40",
               "updated_at": "2026-01-24"}])
    assert upsert_posts() == posts_now
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=?", (HUBSPOT,)) == [(effects_now,)]

    # The search gate: declared totals reconcile before any write. A
    # total changed between pages refuses the sync with zero upsert
    # wire calls; over the search ceiling the sync falls back to
    # per-email filtered reconciliation (segments below).
    handler = e.broker.server.RequestHandlerClass
    reply = handler.reply

    search_replies = []

    def restated_total(handler, value, code=200):
        if handler.path == "/crm/v3/objects/contacts/search" and isinstance(value, dict) \
                and type(value.get("total")) is int:
            search_replies.append(1)
            if len(search_replies) > 1:
                # Only later pages restate the total: the first page
                # pins it, so this is a change between pages, caught
                # by the pin, not by the terminal count.
                value = dict(value, total=value["total"] + 1)
        reply(handler, value, code)

    fresh = {"key": "gate-1", "email": "g@example.test", "name": "Member 9", "updated_at": "2026-01-09"}
    with patch.object(handler, "reply", restated_total):
        try:
            call("dispatch", grants, "warehouse", "POST", [fresh])
        except ValueError:
            pass
        else:
            raise AssertionError("HubSpot sync wrote against an unreconciled search total")
    assert upsert_posts() == 5
    # Over the search ceiling (the double's modeled ceiling is lowered
    # here; the published limit is 10,000) no full traversal can
    # reconcile, so the sync falls back to a filtered search per
    # target email — each reconciled against its own declared total
    # before any write. gate-1 lands through the fallback, and its
    # replay is recovered the same way with no second upsert POST.
    destination(e, "UPDATE hubspot_meta SET value='3' WHERE key='search_limit'")
    assert call("dispatch", grants, "warehouse", "POST", [fresh])["committed"] == 1
    assert upsert_posts() == 6
    assert call("dispatch", grants, "warehouse", "POST", [fresh]) == \
        {"committed": 1, "receipts": ['["hubspot.test","contacts","gate-1"]']}
    assert upsert_posts() == 6
    # A target whose own filtered result set exceeds the ceiling
    # still refuses: four seeded objects share the target email, so
    # even its filtered total cannot be reconciled.
    with connection(e.broker.fixture) as db:
        db.executemany("INSERT INTO source_rows VALUES (?,?,?,?)",
                       [(HUBSPOT, "contacts", 20 + i,
                         json.dumps(contact(dict(id=str(200 + i), email="crowd@example.test",
                                                 updated_at=f"2026-03-0{i}"))))
                        for i in (1, 2, 3, 4)])
    try:
        call("dispatch", grants, "warehouse", "POST",
             [{"key": "crowd-1", "email": "crowd@example.test", "name": "Member 60",
               "updated_at": "2026-03-09"}])
    except ValueError:
        pass
    else:
        raise AssertionError("HubSpot sync wrote for an email past the search ceiling")
    assert upsert_posts() == 6
    with connection(e.broker.fixture) as db:
        db.execute("DELETE FROM source_rows WHERE origin=? AND seq>=20", (HUBSPOT,))

    def foreign_member(handler, value, code=200):
        if handler.path == "/crm/v3/objects/contacts/search" and isinstance(value, dict) \
                and value.get("total") == 1 and isinstance(value.get("results"), list) \
                and value["results"]:
            obj = value["results"][0]
            value = dict(value, results=[dict(obj, properties=dict(
                obj["properties"], email="a@example.test"))])
        reply(handler, value, code)

    with patch.object(handler, "reply", foreign_member):
        try:
            call("dispatch", grants, "warehouse", "POST",
                 [{"key": "gate-9", "email": "g@example.test", "name": "Member 9",
                   "updated_at": "2026-01-09"}])
        except ValueError:
            pass
        else:
            raise AssertionError("HubSpot sync wrote on a filtered search returning a foreign object")
    assert upsert_posts() == 6

    def foreign_reply_id(handler, value, code=200):
        if handler.path == "/crm/v3/objects/contacts/batch/upsert" and isinstance(value, dict) \
                and isinstance(value.get("results"), list):
            results = []
            for result in value["results"]:
                if result["properties"]["email"] == "fb2@example.test":
                    result = dict(result, id="3")
                results.append(result)
            value = dict(value, results=results)
        reply(handler, value, code)

    with patch.object(handler, "reply", foreign_reply_id):
        try:
            call("dispatch", grants, "warehouse", "POST",
                 [{"key": "fb-2", "email": "fb2@example.test", "name": "Member 61",
                   "updated_at": "2026-03-03"}])
        except ValueError:
            pass
        else:
            raise AssertionError("HubSpot fallback accepted an upsert reply with a foreign contact id")
    # A pinned snapshot whose member records assign one object id to
    # two different contacts is contradictory: the fallback refuses
    # it before any upsert POST, never picking an owner by overwrite.
    with connection(e.broker.fixture) as db:
        db.executemany("INSERT INTO source_rows VALUES (?,?,?,?)",
                       [(HUBSPOT, "contacts", 30 + i,
                         json.dumps(contact(dict(id="300", email=f"dup{i}@example.test",
                                                 updated_at=f"2026-03-1{i}"))))
                        for i in (1, 2)])
    try:
        call("dispatch", grants, "warehouse", "POST",
             [{"key": "dup-1", "email": "dup2@example.test", "name": "Member 62",
               "updated_at": "2026-03-12"}])
    except ValueError:
        pass
    else:
        raise AssertionError("HubSpot fallback accepted a snapshot with a duplicated object id")
    assert upsert_posts() == 7
    with connection(e.broker.fixture) as db:
        db.execute("DELETE FROM source_rows WHERE origin=? AND seq>=30", (HUBSPOT,))
    destination(e, "UPDATE hubspot_meta SET value='10000' WHERE key='search_limit'")

    # Rate limits are throttling: armed refusals on the list are
    # retried to completion; an unbounded arm on search surfaces
    # Throttled with the write never attempted.
    [(list_gets,)] = destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='GET'
                                       AND preview=0 AND path LIKE '/crm/v3/objects/contacts%'""",
                                 (HUBSPOT,))
    destination(e, "INSERT OR REPLACE INTO hubspot_rate VALUES ('contacts', 2)")
    # 8, not 7: the foreign-ID case above landed its effect at the
    # double before the forged reply was refused (a retry finds the
    # marker bound and acknowledges with the true ID).
    with recorded_retries(e, HUBSPOT, 7, [7, 7]):
        assert call("dispatch", grants, "crm", "GET")["expected"] == 8
    [(after_gets,)] = destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='GET'
                                        AND preview=0 AND path LIKE '/crm/v3/objects/contacts%'""",
                                  (HUBSPOT,))
    assert after_gets - list_gets == 6
    destination(e, "INSERT OR REPLACE INTO hubspot_rate VALUES ('search', 99)")
    with recorded_retries(e, HUBSPOT, 1, [1, 1]), throttled(1):
        call("dispatch", grants, "warehouse", "POST", [fresh])
    assert upsert_posts() == 7
    destination(e, "DELETE FROM hubspot_rate WHERE resource='search'")
    assert call("dispatch", grants, "warehouse", "POST", [fresh])["committed"] == 1
    assert upsert_posts() == 7

    settled = call("dispatch", grants, "crm", "GET")["expected"]
    assert settled == 8

    # Refresh must retain both read scopes without bringing back upsert.
    def check_read_only():
        assert call("dispatch", grants, "crm", "GET")["expected"] == settled
        before = upsert_posts()
        with refused():
            call("dispatch", grants, "warehouse", "POST",
                 [{"key": "scope-1", "email": "i@example.test", "name": "Member 11",
                   "updated_at": "2026-01-11"}])
        assert upsert_posts() == before + 1

    read_only = "crm.objects.contacts.read crm.objects.companies.read"
    destination(e, "UPDATE hubspot_access SET scopes=?", (read_only,))
    check_read_only()
    destination(e, "UPDATE hubspot_access SET expires=0")
    with refused():
        call("dispatch", grants, "crm", "GET")
    e.broker.rotate_hubspot()
    check_read_only()
    assert destination(e, "SELECT scopes FROM hubspot_access WHERE origin=?", (HUBSPOT,)) == [(read_only,)]

    # Explicitly restore write access before testing the full grant and
    # the refusal of a tampered refresh hash.
    destination(e, "UPDATE hubspot_access SET scopes='crm.objects.companies.read "
                   "crm.objects.contacts.read crm.objects.contacts.write'")
    destination(e, "UPDATE hubspot_access SET expires=0")
    with refused():
        call("dispatch", grants, "crm", "GET")
    e.broker.rotate_hubspot()
    assert call("dispatch", grants, "crm", "GET")["expected"] == settled
    [(good_hash,)] = destination(e, "SELECT refresh_hash FROM hubspot_access WHERE origin=?", (HUBSPOT,))
    [(token_before,)] = sql(e.root, "SELECT token FROM keys WHERE name=?", (HUBSPOT,), "vault.db")
    destination(e, "UPDATE hubspot_access SET refresh_hash='bogus'")
    with refused():
        e.broker.rotate_hubspot()
    [(token_after,)] = sql(e.root, "SELECT token FROM keys WHERE name=?", (HUBSPOT,), "vault.db")
    assert token_after == token_before
    destination(e, "UPDATE hubspot_access SET refresh_hash=?", (good_hash,))
    e.broker.rotate_hubspot()
    assert call("dispatch", grants, "crm", "GET")["expected"] == settled

    def bearer():
        [(token,)] = sql(e.root, "SELECT token FROM keys WHERE name=?", (HUBSPOT,), "vault.db")
        assert token.startswith("Bearer fixture-test-")
        return token

    def stale_bearer(token):
        conn = http.client.HTTPConnection("127.0.0.1", e.broker.server.server_port, timeout=3)
        try:
            conn.request("GET", "/crm/v3/objects/contacts?limit=2&properties=email,firstname,lastname,"
                                "hs_lastmodifieddate,errand_effect",
                         headers={"Host": HUBSPOT, "Authorization": token})
            assert conn.getresponse().status == 403
        finally:
            conn.close()

    first_token = bearer()
    e.broker.rotate_hubspot()
    assert bearer() != first_token and call("dispatch", grants, "crm", "GET")["expected"] == settled
    stale_bearer(first_token)
    current = bearer()
    e.broker.revoke_hubspot()
    assert not sql(e.root, "SELECT 1 FROM refresh_tokens WHERE name=?", (HUBSPOT,), "vault.db")
    assert not destination(e, "SELECT 1 FROM hubspot_access WHERE origin=?", (HUBSPOT,))
    with refused():
        call("dispatch", grants, "crm", "GET")
    with refused():
        call("dispatch", grants, "warehouse", "POST", [row])
    stale_bearer(current)
    with refused():
        e.broker.rotate_hubspot()
    e.broker.connect_reference("crm", HUBSPOT)
    e.broker.connect_reference("warehouse", HUBSPOT)
    assert call("dispatch", grants, "crm", "GET")["expected"] == settled
    stale_bearer(current)

    # Drift rejection: an object with an unexpected property, a wire
    # page that restates an object's shape, a cursor that does not
    # name the last object served, an empty continuation page, and a
    # malformed search total all refuse.
    with connection(e.broker.fixture) as db:
        bad = contact(dict(id="6", email="d@example.test", updated_at="2026-01-06"))
        bad["properties"]["phone"] = "555-0100"
        db.execute("INSERT INTO source_rows VALUES (?,?,?,?)", (HUBSPOT, "contacts", 6, json.dumps(bad)))
    try:
        call("dispatch", grants, "crm", "GET")
    except ValueError:
        pass
    else:
        raise AssertionError("Drifted HubSpot object accepted")
    with connection(e.broker.fixture) as db:
        db.execute("DELETE FROM source_rows WHERE origin=? AND seq=6", (HUBSPOT,))
    with connection(e.broker.fixture) as db:
        bad_stamp = contact(dict(id="7", email="d@example.test", updated_at="2026-01-07"))
        bad_stamp["createdAt"] = "bad"
        db.execute("INSERT INTO source_rows VALUES (?,?,?,?)",
                   (HUBSPOT, "contacts", 7, json.dumps(bad_stamp)))
    try:
        call("dispatch", grants, "crm", "GET")
    except ValueError:
        pass
    else:
        raise AssertionError("HubSpot object with a non-canonical createdAt accepted")
    with connection(e.broker.fixture) as db:
        db.execute("DELETE FROM source_rows WHERE origin=? AND seq=7", (HUBSPOT,))

    def drifted_marker_object(handler, value, code=200):
        if handler.path.startswith("/crm/v3/objects/contacts?") and isinstance(value, dict) \
                and isinstance(value.get("results"), list):
            results = []
            for obj in value["results"]:
                if "errand_effect" in obj.get("properties", {}):
                    obj = dict(obj, properties=dict(obj["properties"], firstname="Other"))
                results.append(obj)
            value = dict(value, results=results)
        reply(handler, value, code)

    with patch.object(handler, "reply", drifted_marker_object):
        try:
            call("dispatch", grants, "crm", "GET")
        except ValueError:
            pass
        else:
            raise AssertionError("HubSpot object drifted under a genuine marker accepted")

    def superseded_as_current(handler, value, code=200):
        if handler.path == "/crm/v3/objects/contacts/search" and isinstance(value, dict) \
                and isinstance(value.get("results"), list):
            results = []
            for obj in value["results"]:
                history = obj.get("errand_effect_history", [])
                if obj["properties"]["email"] == "k@example.test" and len(history) >= 2:
                    # Present the FIRST binding as the current object
                    # with its COMPLETE original properties (Member
                    # 20, first vendor stamp — so the digest matches
                    # and only the winner invariant can refuse): the
                    # history itself contradicts the presentation,
                    # because a later binding won.
                    first = history[0]
                    props = {"email": "k@example.test", "firstname": "Member",
                             "lastname": "20", "hs_lastmodifieddate": first["stamp"],
                             "errand_effect": first["marker"]}
                    obj = dict(obj, properties=props, updatedAt=first["stamp"])
                results.append(obj)
            value = dict(value, results=results)
        reply(handler, value, code)

    with patch.object(handler, "reply", superseded_as_current):
        try:
            call("dispatch", grants, "warehouse", "POST",
                 [{"key": "gate-9", "email": "g@example.test", "name": "Member 9",
                   "updated_at": "2026-01-09"}])
        except ValueError:
            pass
        else:
            raise AssertionError("HubSpot search presenting a superseded binding as current accepted")

    def contradictory_twin(handler, value, code=200):
        if handler.path == "/crm/v3/objects/contacts/search" and isinstance(value, dict) \
                and isinstance(value.get("results"), list):
            results = list(value["results"])
            for index, obj in enumerate(results):
                if obj["properties"]["email"] == "k@example.test" \
                        and len(obj.get("errand_effect_history", [])) >= 2:
                    # Replace a NEIGHBOUR on the same page (page size
                    # and declared total stay valid) with an
                    # individually valid twin for k@ presenting ONLY
                    # its first binding — complete original properties
                    # (Member 20), one-entry history. The two objects
                    # disagree about the current binding, so the
                    # traversal must refuse rather than pick one.
                    first = obj["errand_effect_history"][0]
                    twin = dict(obj, id="998", properties={
                        "email": "k@example.test", "firstname": "Member", "lastname": "20",
                        "hs_lastmodifieddate": first["stamp"], "errand_effect": first["marker"]},
                        updatedAt=first["stamp"], errand_effect_history=[first])
                    results[index + 1 if index + 1 < len(results) else index - 1] = twin
                    value = dict(value, results=results)
                    break
        reply(handler, value, code)

    with patch.object(handler, "reply", contradictory_twin):
        try:
            call("dispatch", grants, "warehouse", "POST",
                 [{"key": "twin-fresh", "email": "twin@example.test", "name": "Member 90",
                   "updated_at": "2026-04-05"}])
        except ValueError as err:
            assert "disagree" in str(err)
        else:
            raise AssertionError("HubSpot contradictory effected objects for one email accepted")

    search_pages = []

    def search_version_drift(handler, value, code=200):
        if handler.path == "/crm/v3/objects/contacts/search" and isinstance(value, dict) \
                and "collection_version" in value:
            search_pages.append(1)
            if len(search_pages) > 1:
                members = value["collection_members"] + [
                    {"id": "9999", "email": "drift@example.test", "hash": "0" * 64}]
                value = dict(value, collection_members=members,
                             collection_version=hashlib.sha256(
                                 json.dumps(members).encode()).hexdigest())
        reply(handler, value, code)

    with patch.object(handler, "reply", search_version_drift):
        try:
            call("dispatch", grants, "warehouse", "POST",
                 [{"key": "ver-fresh", "email": "ver@example.test", "name": "Member 91",
                   "updated_at": "2026-04-06"}])
        except ValueError as err:
            assert "collection changed" in str(err)
        else:
            raise AssertionError("HubSpot search snapshot change between pages accepted")

    def dropped_history(handler, value, code=200):
        if handler.path.startswith("/crm/v3/objects/contacts?") and isinstance(value, dict) \
                and isinstance(value.get("results"), list) \
                and any("errand_effect_history" in obj for obj in value["results"]):
            value = dict(value, results=[{k: v for k, v in obj.items()
                                          if k != "errand_effect_history"}
                                         if "errand_effect_history" in obj else obj
                                         for obj in value["results"]])
        reply(handler, value, code)

    with patch.object(handler, "reply", dropped_history):
        try:
            call("dispatch", grants, "crm", "GET")
        except ValueError:
            pass
        else:
            raise AssertionError("Effected HubSpot object without its binding history accepted")

    def extra_field(handler, value, code=200):
        if handler.path.startswith("/crm/v3/objects/contacts?") and isinstance(value, dict) \
                and isinstance(value.get("results"), list) and value["results"]:
            value = dict(value, results=[dict(value["results"][0], unexpected=True),
                                         *value["results"][1:]])
        reply(handler, value, code)

    with patch.object(handler, "reply", extra_field):
        try:
            call("dispatch", grants, "crm", "GET")
        except ValueError:
            pass
        else:
            raise AssertionError("HubSpot page with an unexpected field accepted")

    def wrong_cursor(handler, value, code=200):
        if handler.path.startswith("/crm/v3/objects/contacts?") and isinstance(value, dict) \
                and isinstance(value.get("paging"), dict):
            value = dict(value, paging={"next": {"after": "1"}})
        reply(handler, value, code)

    with patch.object(handler, "reply", wrong_cursor):
        try:
            call("dispatch", grants, "crm", "GET")
        except ValueError:
            pass
        else:
            raise AssertionError("HubSpot cursor that skips an object accepted")

    def empty_page(handler, value, code=200):
        if handler.path.startswith("/crm/v3/objects/contacts?") and "after=3" in handler.path \
                and isinstance(value, dict) and isinstance(value.get("results"), list):
            value = dict(value, results=[], paging={"next": {"after": "5"}})
        reply(handler, value, code)

    with patch.object(handler, "reply", empty_page):
        try:
            call("dispatch", grants, "crm", "GET")
        except ValueError:
            pass
        else:
            raise AssertionError("Empty HubSpot continuation page accepted")

    def premature_end(handler, value, code=200):
        if handler.path.startswith("/crm/v3/objects/contacts?") and "after=" not in handler.path \
                and isinstance(value, dict) and isinstance(value.get("results"), list):
            value = {k: v for k, v in value.items() if k != "paging"}
        reply(handler, value, code)

    with patch.object(handler, "reply", premature_end):
        try:
            call("dispatch", grants, "crm", "GET")
        except ValueError:
            pass
        else:
            raise AssertionError("Prematurely terminated HubSpot list accepted")

    def bad_total(handler, value, code=200):
        if handler.path == "/crm/v3/objects/contacts/search" and isinstance(value, dict) \
                and "total" in value:
            value = dict(value, total="five")
        reply(handler, value, code)

    with patch.object(handler, "reply", bad_total):
        try:
            call("dispatch", grants, "warehouse", "POST",
                 [{"key": "gate-2", "email": "j@example.test", "name": "Member 12",
                   "updated_at": "2026-01-12"}])
        except ValueError:
            pass
        else:
            raise AssertionError("HubSpot sync wrote against a malformed search total")
    # Seven landed upserts (sync, batch-2, ver-1, ver-2, ver-3,
    # gate-1, fb-2 — the foreign-ID case landed before its forged
    # reply was refused) plus two upserts refused on scope, one
    # before the read-only refresh and one after it.
    assert upsert_posts() == 9

    def shared_id(handler, value, code=200):
        if handler.path == "/crm/v3/objects/contacts/batch/upsert" and isinstance(value, dict) \
                and isinstance(value.get("results"), list) and len(value["results"]) == 2:
            value = dict(value, results=[value["results"][0],
                                         dict(value["results"][1], id=value["results"][0]["id"])])
        reply(handler, value, code)

    pair = [{"key": "pair-1", "email": "p@example.test", "name": "Member 30",
             "updated_at": "2026-01-22"},
            {"key": "pair-2", "email": "q@example.test", "name": "Member 31",
             "updated_at": "2026-01-23"}]
    with patch.object(handler, "reply", shared_id):
        try:
            call("dispatch", grants, "warehouse", "POST", pair)
        except ValueError:
            pass
        else:
            raise AssertionError("HubSpot upsert reply sharing one object id accepted")

    # Damage only the acknowledgement after a real local write. Keep
    # both vendor fields in agreement even for the invalid timestamp.
    def tampered_upsert(handler, value, code=200):
        if handler.path == "/crm/v3/objects/contacts/batch/upsert" and code == 201:
            [result] = value["results"]
            if field == "updatedAt":
                result["updatedAt"] = result["properties"]["hs_lastmodifieddate"] = "2026-01-22T12:00:00"
            else:
                result["properties"][field] = "0" * 64 if field == "errand_effect" else "other@example.test"
        reply(handler, value, code)

    for field in ("email", "firstname", "lastname", "errand_effect", "updatedAt"):
        probe = dict(row, key="reply-" + field, email="reply-" + field + "@example.test")
        posts_now = upsert_posts()
        with patch.object(handler, "reply", tampered_upsert):
            try:
                call("dispatch", grants, "warehouse", "POST", [probe])
            except ValueError as err:
                assert str(err) == "Unverified HubSpot upsert"
            else:
                raise AssertionError(f"HubSpot upsert accepted a tampered {field}")
        assert call("dispatch", grants, "warehouse", "POST", [probe])["committed"] == 1
        assert upsert_posts() == posts_now + 1

    # Equal-stamp key binding is insertion-ordered, not hash-ordered:
    # two keys bind the same payload at the same stamp in this order,
    # and the second key's replay is acknowledged from the search
    # with no third upsert POST, whichever way the markers hash.
    ord_first = {"key": "ord-z", "email": "ord@example.test", "name": "Member 55",
                 "updated_at": "2026-02-01"}
    ord_second = {"key": "ord-a", "email": "ord@example.test", "name": "Member 55",
                  "updated_at": "2026-02-01"}
    assert call("dispatch", grants, "warehouse", "POST", [ord_first])["committed"] == 1
    assert call("dispatch", grants, "warehouse", "POST", [ord_second])["committed"] == 1
    posts_now = upsert_posts()
    assert call("dispatch", grants, "warehouse", "POST", [ord_second]) == \
        {"committed": 1, "receipts": ['["hubspot.test","contacts","ord-a"]']}
    assert upsert_posts() == posts_now
    # The historical binding replays the same way: ord-z is no longer
    # the visible marker, but the binding history the double exposes
    # proves its data is exactly what the contact holds, so repeated
    # replays are acknowledged with no further upsert POSTs.
    assert call("dispatch", grants, "warehouse", "POST", [ord_first]) == \
        {"committed": 1, "receipts": ['["hubspot.test","contacts","ord-z"]']}
    assert call("dispatch", grants, "warehouse", "POST", [ord_first]) == \
        {"committed": 1, "receipts": ['["hubspot.test","contacts","ord-z"]']}
    assert upsert_posts() == posts_now
    # A historical replay riding with a fresh row must validate its
    # original data without changing the timestamp of the current row.
    write_stamp.return_value = "2026-01-26T12:00:00Z"
    mixed = dict(row, key="mixed", email="mixed@example.test")
    assert call("dispatch", grants, "warehouse", "POST", [v2, mixed])["committed"] == 2
    held = {r["email"]: r["updated_at"] for r in call("dispatch", grants, "crm", "GET")["rows"]}
    assert held[v2["email"]] == "2026-01-22T12:00:00Z" and held[mixed["email"]] == write_stamp.return_value
    assert upsert_posts() == posts_now + 1
    # A non-canonical name (trailing space) is refused at the broker
    # before egress: it would project lossily onto firstname/lastname
    # and could share a projected payload with a different name.
    with refused():
        call("dispatch", grants, "warehouse", "POST",
             [{"key": "name-1", "email": "name@example.test", "name": "Member 70 ",
               "updated_at": "2026-02-02"}])
    # Batch atomicity: a superseded key reused with a newer stamp
    # and a changed payload is refused (the binding history exposes
    # it to the adapter; the double's own pre-validation is the
    # backstop exercised by the race case below), and the fresh
    # first input in the same batch does not commit either.
    old = {"key": "old-1", "email": "multi@example.test", "name": "Member 50",
           "updated_at": "2026-01-26"}
    newer = {"key": "new-1", "email": "multi@example.test", "name": "Member 50b",
             "updated_at": "2026-01-28"}
    assert call("dispatch", grants, "warehouse", "POST", [old])["committed"] == 1
    assert call("dispatch", grants, "warehouse", "POST", [newer])["committed"] == 1
    [(effects_now,)] = destination(e, "SELECT count(*) FROM effects WHERE origin=?", (HUBSPOT,))
    try:
        call("dispatch", grants, "warehouse", "POST",
             [{"key": "atomic-1", "email": "atomic@example.test", "name": "Member 52",
               "updated_at": "2026-01-29"},
              {"key": "old-1", "email": "multi@example.test", "name": "Member 50c",
               "updated_at": "2026-01-29"}])
    except ValueError as err:
        assert "Conflicting" in str(err)
    else:
        raise AssertionError("HubSpot batch with a ledger conflict acknowledged")
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=?", (HUBSPOT,)) == [(effects_now,)]
    # The race the double's revalidation closes: this call's search
    # is answered, then — before its upsert arrives — two other
    # dispatches land: the planned occurrence itself, and a strictly
    # newer one superseding it. The batch must refuse whole at the
    # double: the stale occurrence is not acknowledged, and the
    # fresh contact riding in the same batch does not commit.
    race = {"key": "race-1", "email": "race@example.test", "name": "Member 80",
            "updated_at": "2026-04-01"}
    race_marker = hashlib.sha256(b'["hubspot.test","contacts","race-1"]').hexdigest()
    race2_marker = hashlib.sha256(b'["hubspot.test","contacts","race-2"]').hexdigest()

    def race_props(marker, lastname, stamp):
        return {"email": race["email"], "firstname": "Member", "lastname": lastname,
                "hs_lastmodifieddate": stamp, "errand_effect": marker}

    injected = []
    real_upsert = recording_doubles.hubspot_upsert

    def racing_upsert(db, body, media, preview):
        if not injected:
            # Two other dispatches commit inside this call's own
            # transaction window, after the caller's search: the
            # planned occurrence, then a newer one superseding it.
            injected.append(1)
            db.execute("INSERT INTO effects VALUES (?,?,?,?)",
                       (HUBSPOT, "contacts", "marker:" + race_marker,
                        json.dumps({"email": race["email"], "id": "950",
                                    "properties": race_props(race_marker, "80", "2026-04-01")},
                                   sort_keys=True)))
            db.execute("INSERT INTO effects VALUES (?,?,?,?)",
                       (HUBSPOT, "contacts", "marker:" + race2_marker,
                        json.dumps({"email": race["email"], "id": "950",
                                    "properties": race_props(race2_marker, "80b", "2026-04-02")},
                                   sort_keys=True)))
        return real_upsert(db, body, media, preview)

    [(effects_now,)] = destination(e, "SELECT count(*) FROM effects WHERE origin=?", (HUBSPOT,))
    with patch.object(recording_doubles, "hubspot_upsert", racing_upsert):
        try:
            call("dispatch", grants, "warehouse", "POST",
                 [race, {"key": "race-fresh", "email": "racefresh@example.test",
                         "name": "Member 81", "updated_at": "2026-04-01"}])
        except ValueError as err:
            assert "Conflicting" in str(err)
        else:
            raise AssertionError("HubSpot batch acknowledged a superseded occurrence")
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=?", (HUBSPOT,)) == [(effects_now + 2,)]
    # A historical key resubmitted with the CURRENT contact's
    # payload is still key reuse: the binding history's digest for
    # that key names the payload it was actually bound to, and the
    # offered payload is not it.
    key_a = {"key": "hist-a", "email": "hist@example.test", "name": "Member 90",
             "updated_at": "2026-05-01"}
    key_b = {"key": "hist-b", "email": "hist@example.test", "name": "Member 91",
             "updated_at": "2026-05-02"}
    write_stamp.return_value = "2026-05-01T12:00:00Z"
    assert call("dispatch", grants, "warehouse", "POST", [key_a])["committed"] == 1
    write_stamp.return_value = "2026-05-02T12:00:00Z"
    assert call("dispatch", grants, "warehouse", "POST", [key_b])["committed"] == 1
    posts_now = upsert_posts()
    try:
        call("dispatch", grants, "warehouse", "POST", [dict(key_a, name="Member 91",
                                                            updated_at="2026-05-02")])
    except ValueError as err:
        assert "Conflicting" in str(err)
    else:
        raise AssertionError("Historical HubSpot key acknowledged with another binding's payload")
    assert upsert_posts() == posts_now
    # The mixed-batch race: an exact replay riding in a batch with a
    # fresh write is revalidated by the upsert transaction — when a
    # newer occurrence supersedes it after the search, the batch
    # refuses whole and the fresh contact does not commit.
    gate2_marker = hashlib.sha256(b'["hubspot.test","contacts","gate-2"]').hexdigest()
    injected2 = []

    def racing_upsert2(db, body, media, preview):
        if not injected2:
            injected2.append(1)
            db.execute("INSERT INTO effects VALUES (?,?,?,?)",
                       (HUBSPOT, "contacts", "marker:" + gate2_marker,
                        json.dumps({"email": "g@example.test", "id": "960",
                                    "properties": {"email": "g@example.test", "firstname": "Member",
                                                   "lastname": "9b",
                                                   "hs_lastmodifieddate": "2026-05-03T12:00:00Z",
                                                   "errand_effect": gate2_marker}}, sort_keys=True)))
        return real_upsert(db, body, media, preview)

    [(effects_now,)] = destination(e, "SELECT count(*) FROM effects WHERE origin=?", (HUBSPOT,))
    with patch.object(recording_doubles, "hubspot_upsert", racing_upsert2):
        try:
            call("dispatch", grants, "warehouse", "POST",
                 [{"key": "gate-1", "email": "g@example.test", "name": "Member 9",
                   "updated_at": "2026-01-09"},
                  {"key": "race2-fresh", "email": "race2fresh@example.test", "name": "Member 82",
                   "updated_at": "2026-04-03"}])
        except ValueError as err:
            assert "Conflicting" in str(err)
        else:
            raise AssertionError("Mixed HubSpot batch acknowledged a superseded replay")
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=?", (HUBSPOT,)) == [(effects_now + 1,)]
    # A ride-along binding that vanishes after the search is never
    # silently recreated: the flagged input makes the double refuse
    # the whole mixed batch, and the fresh row does not commit.
    deleted = []

    def vanishing_upsert(db, body, media, preview):
        if not deleted:
            deleted.append(1)
            db.execute("DELETE FROM effects WHERE origin=? AND business_key=?",
                       (HUBSPOT, "marker:" + gate2_marker))
        return real_upsert(db, body, media, preview)

    [(effects_now,)] = destination(e, "SELECT count(*) FROM effects WHERE origin=?", (HUBSPOT,))
    with patch.object(recording_doubles, "hubspot_upsert", vanishing_upsert):
        try:
            call("dispatch", grants, "warehouse", "POST",
                 [{"key": "gate-2", "email": "g@example.test", "name": "Member 9b",
                   "updated_at": "2026-01-10"},
                  {"key": "vanish-fresh", "email": "vanish@example.test", "name": "Member 83",
                   "updated_at": "2026-04-04"}])
        except ValueError as err:
            assert "Conflicting" in str(err)
        else:
            raise AssertionError("Vanished HubSpot binding silently recreated")
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=?", (HUBSPOT,)) == [(effects_now - 1,)]

    # Contacts created outside Errand have no bindings. For the duplicate
    # email, the latest stamp wins over both ends of the traversal, and
    # the tie goes to 1000 over 999 by numeric ID.
    single, shared = "native@example.test", "duplicate@example.test"
    seeded = [contact(dict(id="980", email=single, updated_at="2026-06-03")),
              contact(dict(id="998", email=shared, updated_at="2026-06-01")),
              contact(dict(id="999", email=shared, updated_at="2026-06-03")),
              contact(dict(id="1000", email=shared, updated_at="2026-06-03")),
              contact(dict(id="1001", email=shared, updated_at="2026-06-01"))]
    with connection(e.broker.fixture) as db:
        db.executemany("INSERT INTO source_rows VALUES (?,?,?,?)",
                       [(HUBSPOT, "contacts", i, json.dumps(obj)) for i, obj in enumerate(seeded, 40)])

    def contacts_at_double():
        with connection(e.broker.fixture) as db:
            return recording_doubles.hubspot_universe(db, "contacts")

    before = contacts_at_double()
    assert [obj for obj in before if obj["properties"]["email"] in (single, shared)] == seeded
    [winner] = [r for r in call("dispatch", grants, "crm", "GET")["rows"] if r["email"] == shared]
    assert winner == dict(id="1000", email=shared, name="Member 1000", updated_at="2026-06-03")

    # A valid first row must not escape planning if the next one is stale
    # or differs at the same instant. June 2 would beat the first duplicate.
    pending = dict(key="pending", email="pending@example.test", name="Member 1", updated_at="2026-06-04")
    stale = dict(key="stale", email=single, name="Earlier Name", updated_at="2026-06-02")
    posts_now = upsert_posts()
    for offered in (stale, dict(stale, updated_at="2026-06-03T00:00:00Z"), dict(stale, email=shared)):
        try:
            call("dispatch", grants, "warehouse", "POST", [pending, offered])
        except ValueError as err:
            assert str(err) == "Conflicting sandbox effect"
        else:
            raise AssertionError("Stale update overwrote an unmarked HubSpot contact")
        assert upsert_posts() == posts_now
        assert contacts_at_double() == before

    # A newer change and a first binding of identical data each land
    # once on the selected ID. Replays recover the exact receipt.
    changed = dict(key="native-change", email=single, name="New Name", updated_at="2026-06-04")
    identical = dict(key="native-bind", email=shared, name="Member 1000", updated_at="2026-06-03")
    write_stamp.return_value = "2026-06-05T12:00:00Z"
    for offered, ident in ((changed, "980"), (identical, "1000")):
        receipt = json.dumps([HUBSPOT, "contacts", offered["key"]], separators=(",", ":"))
        expected = {"committed": 1, "receipts": [receipt]}
        posts_now = upsert_posts()
        assert call("dispatch", grants, "warehouse", "POST", [offered]) == expected
        assert upsert_posts() == posts_now + 1
        [saved] = [obj for obj in contacts_at_double() if obj["properties"]["email"] == offered["email"]]
        assert saved["id"] == ident and saved["updatedAt"] == write_stamp.return_value
        first_name, last_name = offered["name"].split()
        data = dict(email=offered["email"], firstname=first_name, lastname=last_name)
        assert saved["properties"] == dict(data, hs_lastmodifieddate=write_stamp.return_value,
                                           errand_effect=wire_key(receipt))
        [binding] = saved["errand_effect_history"]
        assert binding["payload"] == hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        assert call("dispatch", grants, "warehouse", "POST", [offered]) == expected
        assert upsert_posts() == posts_now + 1

    # A new binding must never be hidden by a backwards vendor clock.
    before = contacts_at_double()
    write_stamp.return_value = "2026-06-05T11:59:59Z"
    try:
        call("dispatch", grants, "warehouse", "POST", [pending, dict(identical, key="backwards")])
    except ValueError as err:
        assert str(err) == "Conflicting sandbox effect"
    else:
        raise AssertionError("HubSpot bound a key behind a newer vendor stamp")
    assert contacts_at_double() == before
    write_stamp.return_value = "2026-06-05T12:00:00Z"

    # A new key has no ledger entry to recheck. A contact appearing
    # after search must still invalidate the entire plan at commit.
    concurrent = contact(dict(id="981", email="arrived@example.test", updated_at="2026-06-05"))

    def after_search(db, body, media, preview):
        db.execute("INSERT INTO source_rows VALUES (?,?,?,?)", (HUBSPOT, "contacts", 39, json.dumps(concurrent)))
        return real_upsert(db, body, media, preview)

    with patch.object(recording_doubles, "hubspot_upsert", after_search):
        try:
            call("dispatch", grants, "warehouse", "POST",
                 [pending, dict(changed, key="arrived", email="arrived@example.test")])
        except ValueError as err:
            assert str(err) == "Conflicting sandbox effect"
        else:
            raise AssertionError("HubSpot committed a batch against an obsolete search")
    assert contacts_at_double() == sorted([*before, concurrent], key=lambda obj: int(obj["id"]))

    # Search must reject a non-canonical modification time even when
    # updatedAt and hs_lastmodifieddate agree and createdAt is valid.
    invalid = contact(dict(id="1002", email="invalid@example.test", updated_at="2026-06-01"))
    invalid["updatedAt"] = invalid["properties"]["hs_lastmodifieddate"] = "2026-06-03T00:00:00"
    destination(e, "INSERT INTO source_rows VALUES (?,?,?,?)", (HUBSPOT, "contacts", 45, json.dumps(invalid)))
    posts_now = upsert_posts()
    try:
        call("dispatch", grants, "warehouse", "POST",
             [dict(changed, key="invalid", email="invalid@example.test")])
    except ValueError as err:
        assert str(err) == "Invalid HubSpot object"
    else:
        raise AssertionError("HubSpot update accepted an unparseable destination stamp")
    assert upsert_posts() == posts_now

    # Over the ceiling, the filtered search for a different email can
    # still reconcile. Its upsert must not rank the invalid contact.
    destination(e, "UPDATE hubspot_meta SET value='1' WHERE key='search_limit'")
    assert call("dispatch", grants, "warehouse", "POST", [pending]) == \
        {"committed": 1, "receipts": ['["hubspot.test","contacts","pending"]']}
    assert upsert_posts() == posts_now + 1
    destination(e, "UPDATE hubspot_meta SET value='10000' WHERE key='search_limit'")

    with connection(e.broker.fixture) as db:
        recording = "\n".join(db.iterdump())
    assert first_token not in recording and current not in recording and bearer() not in recording
    return "5 contacts over 3 cursor pages deduped to 4 by email (latest wins, empty email kept), 3 companies over 2 pages, the B-04 sync shape ran against the double (preview zero effects, one batch-upsert wire POST for 3 contacts, replay acknowledged from the reconciled search with no second upsert POST), changed payload and cross-email key reuse refused, conflicting batch refused whole, a newer occurrence superseded and its replay refused as stale, an identical payload under a new key upserted so the key is durably bound, two rows for one email in a batch refused whole, a ledger conflict on a later batch input landed no effects, search totals reconciled before any write (a total changed between pages refused with zero upsert calls; over the search ceiling a write and its replay succeeded through the per-email filtered fallback with one upsert POST, and a target email whose own filtered total exceeded the ceiling refused), rate limiting retried then surfaced as throttling, expired token refused, refresh preserved the narrowed grant (reads worked and upsert stayed blocked), tampered grant hash refused rotation, rotation/revocation verified, equal-stamp key binding insertion-ordered with historical replays acknowledged from the binding history, an occurrence superseded inside the upsert transaction refused with its batch, a filtered search returning a foreign object refused, a non-canonical name refused at the broker, drift + wrong cursor + empty continuation + premature end-of-list + shared-id upsert reply + malformed search total + non-canonical createdAt rejected"


def airtable_connector(e):
    grants = ["read airtable.test/records", "upsert airtable.test/records"]
    members = [*ROWS, dict(id="5", email="c@example.test", updated_at="2026-01-05")]
    # Revocation also works before the first enrollment initializes the double.
    e.broker.revoke_airtable()
    assert not destination(e, "SELECT 1 FROM airtable_access")
    e.broker.connect_reference("crm", AIRTABLE)
    e.broker.connect_reference("warehouse", AIRTABLE)

    def record(row):
        # Served the way the vendor serves: an empty cell is
        # omitted from the record's fields entirely (rec4 has no
        # Email), and creation timestamps carry fractional seconds
        # (rec5) — the adapter must take both shapes as served.
        fields = {"Name": "Member " + row["id"], "Updated": row["updated_at"]}
        if row["email"]:
            fields["Email"] = row["email"]
        created = row["updated_at"] + ("T00:00:00.000Z" if row["id"] == "5" else "T00:00:00Z")
        return {"id": "rec" + row["id"], "createdTime": created, "fields": fields}

    with connection(e.broker.fixture) as db:
        db.executemany("INSERT INTO source_rows VALUES (?,?,?,?)",
                       [(AIRTABLE, "records", i, json.dumps(record(row)))
                        for i, row in enumerate(members, 1)])

    def call(lane, grant_set, ref, method, rows=None, resource="records"):
        with e.broker.session(lane, 1, "c06", grant_set) as (identity, refs):
            return e.broker.request(identity, refs[ref], AIRTABLE, method, rows, resource=resource)

    def upsert_calls():
        return destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='PATCH'
                                 AND preview=0""", (AIRTABLE,))[0][0]

    def get_calls():
        return destination(e, """SELECT count(*) FROM requests WHERE origin=? AND method='GET'
                                 AND preview=0""", (AIRTABLE,))[0][0]

    # Reads: 5 seeded records over 3 offset pages, deduped by Email
    # (rec2 supersedes rec1 for a@example.test; the empty-email record
    # is kept for the job layer to reject).
    batch = call("dispatch", grants, "crm", "GET")
    assert batch["expected"] == 4 and [r["id"] for r in batch["rows"]] == ["rec2", "rec3", "rec4", "rec5"]
    assert batch["rows"][0] == {"id": "rec2", "email": "a@example.test", "name": "Member 2",
                                "updated_at": "2026-01-02"}
    base = "/v0/appErrandFixture/Contacts"
    assert destination(e, """SELECT path FROM requests WHERE origin=? AND method='GET' AND preview=0
                             ORDER BY rowid""", (AIRTABLE,)) == 2 * [
        (f"{base}?pageSize=2",), (f"{base}?pageSize=2&offset=0%3A2",), (f"{base}?pageSize=2&offset=0%3A4",)]

    # Grant and role separation at the broker, before any egress.
    row = {"key": "sync-2", "email": "a@example.test", "name": "Member 2", "updated_at": "2026-01-02"}
    with refused():
        call("dispatch", grants, "crm", "POST", [row])
    with refused():
        call("dispatch", grants, "warehouse", "GET")
    with refused():
        call("dispatch", ["read airtable.test/records"], "warehouse", "POST", [row])
    with refused():
        call("dispatch", ["upsert airtable.test/records"], "crm", "GET")
    assert destination(e, "SELECT count(*) FROM requests WHERE origin=? AND method='PATCH' AND preview=0",
                       (AIRTABLE,)) == [(0,)]

    # The reference sync workload's shape (B-04): read, dedupe, reject
    # the empty-email row at the job layer, upsert the rest keyed on
    # Email. A preview lands zero effects.
    sync = [{"key": "sync-" + r["id"][3:], "email": r["email"], "name": r["name"],
             "updated_at": r["updated_at"]} for r in batch["rows"] if r["email"]]
    assert [r["key"] for r in sync] == ["sync-2", "sync-3", "sync-5"]
    # The destination still holds two records for a@example.test
    # (rec1 behind rec2): the vendor's upsert refuses a key-field
    # value matching more than one record, so the sync is refused
    # whole — in preview and dispatch alike, with no wire PATCH —
    # until the duplicate is resolved. The fixture resolves it the
    # way an operator would (the stale duplicate goes), and the
    # sync below then runs against unique key-field values.
    for lane in ("build", "dispatch"):
        try:
            call(lane, grants, "warehouse", "POST", sync)
        except ValueError as err:
            assert "Conflicting" in str(err)
        else:
            raise AssertionError("Airtable upsert accepted a multiply-matched key field")
    assert upsert_calls() == 0
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=?", (AIRTABLE,)) == [(0,)]
    with connection(e.broker.fixture) as db:
        db.execute("DELETE FROM source_rows WHERE origin=? AND resource='records' AND seq=1",
                   (AIRTABLE,))
    assert call("build", grants, "warehouse", "POST", sync)["committed"] == 3
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=?", (AIRTABLE,)) == [(0,)]
    first = call("dispatch", grants, "warehouse", "POST", sync)
    assert first == {"committed": 3, "receipts": ['["airtable.test","records","sync-2"]',
                                                  '["airtable.test","records","sync-3"]',
                                                  '["airtable.test","records","sync-5"]']}
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='records'",
                       (AIRTABLE,)) == [(3,)]
    assert upsert_calls() == 1
    # A replay finds its markers in the reconciled list traversal and
    # never reaches the double as a second PATCH.
    assert call("dispatch", grants, "warehouse", "POST", sync) == first
    assert upsert_calls() == 1
    try:
        call("dispatch", grants, "warehouse", "POST", [dict(row, name="Changed Member")])
    except ValueError as err:
        assert "Conflicting" in str(err)
    else:
        raise AssertionError("Changed Airtable payload acknowledged")
    try:
        call("dispatch", grants, "warehouse", "POST", [dict(row, email="other@example.test")])
    except ValueError as err:
        assert "Conflicting" in str(err)
    else:
        raise AssertionError("Airtable key replayed under another email")
    clash = [{"key": "batch-1", "email": "e@example.test", "name": "Member 7",
              "updated_at": "2026-01-07"},
             {"key": "batch-1", "email": "f@example.test", "name": "Member 8",
              "updated_at": "2026-01-08"}]
    for lane in ("build", "dispatch"):
        with batch_conflict():
            call(lane, grants, "warehouse", "POST", clash)
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='records'",
                       (AIRTABLE,)) == [(3,)]
    dup = {"key": "batch-2", "email": "e@example.test", "name": "Member 7", "updated_at": "2026-01-07"}
    assert call("dispatch", grants, "warehouse", "POST", [dup, dict(dup)]) == \
        {"committed": 1, "receipts": ['["airtable.test","records","batch-2"]']}
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='records'",
                       (AIRTABLE,)) == [(4,)]
    # One batch, one upsert key (email), differing payloads: refused
    # whole before any wire call.
    calls_now = upsert_calls()
    with batch_conflict():
        call("dispatch", grants, "warehouse", "POST",
             [{"key": "twin-1", "email": "twin@example.test", "name": "Member 40",
               "updated_at": "2026-01-24"},
              {"key": "twin-2", "email": "twin@example.test", "name": "Member 40b",
               "updated_at": "2026-01-25"}])
    assert upsert_calls() == calls_now
    # Supersession: a strictly newer occurrence for the same email
    # updates the record; replaying the superseded key afterwards is
    # a conflict; an identical payload under a new key is a new
    # occurrence and is upserted so its key is durably bound.
    v1 = {"key": "ver-1", "email": "k@example.test", "name": "Member 20", "updated_at": "2026-01-20"}
    v2 = {"key": "ver-2", "email": "k@example.test", "name": "Member 20b", "updated_at": "2026-01-21"}
    assert call("dispatch", grants, "warehouse", "POST", [v1])["committed"] == 1
    assert call("dispatch", grants, "warehouse", "POST", [v2])["committed"] == 1
    calls_now = upsert_calls()
    try:
        call("dispatch", grants, "warehouse", "POST", [v1])
    except ValueError as err:
        assert "Conflicting" in str(err)
    else:
        raise AssertionError("Superseded Airtable occurrence re-applied")
    assert upsert_calls() == calls_now
    same = {"key": "ver-3", "email": "k@example.test", "name": "Member 20b", "updated_at": "2026-01-21"}
    assert call("dispatch", grants, "warehouse", "POST", [same]) == \
        {"committed": 1, "receipts": ['["airtable.test","records","ver-3"]']}
    assert upsert_calls() == calls_now + 1
    assert call("dispatch", grants, "warehouse", "POST", [same]) == \
        {"committed": 1, "receipts": ['["airtable.test","records","ver-3"]']}
    assert upsert_calls() == calls_now + 1
    try:
        call("dispatch", grants, "warehouse", "POST", [dict(same, email="elsewhere@example.test")])
    except ValueError as err:
        assert "Conflicting" in str(err)
    else:
        raise AssertionError("Bound Airtable key reused under another email")
    # A key whose binding was superseded by an identical payload
    # under a new key is acknowledged from the adapter's durable
    # history — its data is exactly what the record still
    # holds — with no further PATCH.
    assert call("dispatch", grants, "warehouse", "POST", [v2]) == \
        {"committed": 1, "receipts": ['["airtable.test","records","ver-2"]']}
    assert upsert_calls() == calls_now + 1

    # Expired offset mid-traversal: the traversal restarts from the
    # beginning (never resumes mid-way) and the read still ends with
    # each record once. The failed attempt costs a first page and the
    # refused second page; the restart and verification each cost a 3-page traversal
    # (6 records in the universe by now).
    gets_now = get_calls()
    with connection(e.broker.fixture) as db:
        db.execute("UPDATE airtable_meta SET value='1' WHERE key='expire_next'")
    batch = call("dispatch", grants, "crm", "GET")
    assert batch["expected"] == 6 and len({r["id"] for r in batch["rows"]}) == 6
    assert get_calls() == gets_now + 8
    # Offsets that keep expiring refuse after bounded restarts.
    with connection(e.broker.fixture) as db:
        db.execute("UPDATE airtable_meta SET value='99' WHERE key='expire_next'")
    try:
        call("dispatch", grants, "crm", "GET")
    except ValueError as err:
        assert "expired" in str(err)
    else:
        raise AssertionError("Endlessly expiring Airtable offsets accepted")
    with connection(e.broker.fixture) as db:
        db.execute("UPDATE airtable_meta SET value='0' WHERE key='expire_next'")
    assert call("dispatch", grants, "crm", "GET")["expected"] == 6

    # Rate limits (the published 5-requests-per-second base limit,
    # modeled as armed 429s): two refusals on the list are retried
    # and the read completes; an unbounded arm on the upsert surfaces
    # throttling with no effect landed.
    with connection(e.broker.fixture) as db:
        db.execute("INSERT OR REPLACE INTO airtable_rate VALUES ('list', 2)")
    assert call("dispatch", grants, "crm", "GET")["expected"] == 6
    # #60: five seconds left on the heartbeat must still allow a full
    # cooldown when the worker can publish progress. No session renewal.
    with connection(e.broker.fixture) as db:
        db.execute("INSERT OR REPLACE INTO airtable_meta VALUES ('retry_after', '30')")
        db.execute("INSERT OR REPLACE INTO airtable_rate VALUES ('list', 1)")
    sleeps, beats = [], []

    def progress():
        beats.append(sum(sleeps))
        return 10

    with patch.object(e.broker, "worker_deadline", 105), patch.object(e.broker, "wait_heartbeat", progress), \
            patch("time.sleep", sleeps.append), patch("time.monotonic", lambda: 100 + sum(sleeps)):
        assert call("dispatch", grants, "crm", "GET")["expected"] == 6
        assert sleeps == [10, 10, 10] and beats == [0, 10, 20, 30]

        # Two cooldowns would consume the entire identity. Refuse the
        # second immediately, before a third PATCH or another heartbeat.
        sleeps.clear()
        beats.clear()
        before = upsert_calls()
        destination(e, "INSERT OR REPLACE INTO airtable_rate VALUES ('upsert', 2)")
        with throttled(30):
            call("dispatch", grants, "warehouse", "POST",
                 [dict(row, key="twice", email="twice@example.test")])
        assert sleeps == [10, 10, 10] and beats == [0, 10, 20, 30]
        assert upsert_calls() == before + 2

        # A late wake can exhaust the budget mid-wait. No further sleep,
        # progress report or wire attempt under the expired identity.
        sleeps.clear()
        beats.clear()
        before = get_calls()
        destination(e, "INSERT OR REPLACE INTO airtable_rate VALUES ('list', 1)")
        with patch("time.sleep", lambda delay: sleeps.append(delay + 50)), throttled(30):
            call("dispatch", grants, "crm", "GET")
        assert sleeps == [60] and beats == [0] and get_calls() == before + 1
    # Without a progress callback a finite worker deadline is binding.
    destination(e, "INSERT OR REPLACE INTO airtable_rate VALUES ('list', 1)")
    with patch.object(e.broker, "worker_deadline", 105), patch("time.monotonic", return_value=100), \
            patch("time.sleep") as sleep, throttled(30):
        call("dispatch", grants, "crm", "GET")
    sleep.assert_not_called()
    print("PASS Airtable | full 30s with 5s to heartbeat, second 30s refused at session limit", flush=True)
    with connection(e.broker.fixture) as db:
        db.execute("DELETE FROM airtable_meta WHERE key='retry_after'")
        db.execute("INSERT OR REPLACE INTO airtable_rate VALUES ('upsert', 99)")
    before = upsert_calls()
    with throttled(1):
        call("dispatch", grants, "warehouse", "POST",
             [{"key": "flood-1", "email": "flood@example.test", "name": "Member 90",
               "updated_at": "2026-03-01"}])
    assert upsert_calls() == before + 3
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='records'",
                       (AIRTABLE,)) == [(7,)]
    with connection(e.broker.fixture) as db:
        db.execute("DELETE FROM airtable_rate")

    # A write batch travels as ONE PATCH, so its combined size is
    # capped at the vendor's 10-records-per-request limit: an
    # 11-row batch is refused whole, in both lanes, with no wire
    # PATCH and no effect; a 10-row batch lands in exactly one
    # PATCH, each record once, and its replay needs no further one.
    chunk = [{"key": f"chunk-{i}", "email": f"chunk{i}@example.test", "name": f"Member C{i}",
              "updated_at": f"2026-02-{i:02d}"} for i in range(1, 12)]
    calls_now = upsert_calls()
    preview_calls_now = destination(e, """SELECT count(*) FROM requests WHERE origin=?
                                            AND method='PATCH' AND preview=1""", (AIRTABLE,))[0][0]
    for lane in ("build", "dispatch"):
        try:
            call(lane, grants, "warehouse", "POST", chunk)
        except ValueError as err:
            assert "per-request limit" in str(err)
        else:
            raise AssertionError("Oversized Airtable batch acknowledged")
    assert upsert_calls() == calls_now
    assert destination(e, """SELECT count(*) FROM requests WHERE origin=?
                             AND method='PATCH' AND preview=1""", (AIRTABLE,))[0][0] == preview_calls_now
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='records'",
                       (AIRTABLE,)) == [(7,)]
    ten = chunk[:10]
    assert call("build", grants, "warehouse", "POST", ten)["committed"] == 10
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='records'",
                       (AIRTABLE,)) == [(7,)]
    assert call("dispatch", grants, "warehouse", "POST", ten)["committed"] == 10
    assert upsert_calls() == calls_now + 1
    # The cap is on the batch, not on the fresh rows alone: an
    # 11-row batch of already-bound rows (ten chunk rows plus the
    # sync-2 row) is likewise refused whole, before any wire call.
    try:
        call("dispatch", grants, "warehouse", "POST", ten + [sync[0]])
    except ValueError as err:
        assert "per-request limit" in str(err)
    else:
        raise AssertionError("Oversized all-replay Airtable batch acknowledged")
    assert upsert_calls() == calls_now + 1
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='records'",
                       (AIRTABLE,)) == [(17,)]
    assert call("dispatch", grants, "warehouse", "POST", ten)["committed"] == 10
    assert upsert_calls() == calls_now + 1
    # A row whose Updated stamp is a full UTC timestamp writes and
    # reads back cleanly with a separate vendor creation time.
    stamp_row = {"key": "stamp-1", "email": "stamp@example.test", "name": "Member 92",
                 "updated_at": "2026-03-05T10:30:00Z"}
    with patch.object(recording_doubles, "airtable_created", return_value="2026-04-01T10:11:12.345Z"):
        assert call("dispatch", grants, "warehouse", "POST", [stamp_row])["committed"] == 1
    stamped = [r for r in call("dispatch", grants, "crm", "GET")["rows"]
               if r["email"] == "stamp@example.test"]
    assert stamped == [{"id": stamped[0]["id"], "email": "stamp@example.test",
                        "name": "Member 92", "updated_at": "2026-03-05T10:30:00Z"}]
    stamp_marker = hashlib.sha256(b'["airtable.test","records","stamp-1"]').hexdigest()
    [(saved,)] = destination(e, "SELECT payload FROM effects WHERE origin=? AND json_extract(payload,'$.fields.ErrandEffect')=?",
                             (AIRTABLE, stamp_marker))
    assert json.loads(saved)["createdTime"] == "2026-04-01T10:11:12.345Z"

    # Auth at the vendor: a read-only PAT cannot upsert (403 surfaced
    # as a refusal) while reads still work.
    with connection(e.broker.fixture) as db:
        db.execute("UPDATE airtable_access SET scopes='data.records:read'")
    with refused():
        call("dispatch", grants, "warehouse", "POST",
             [{"key": "scope-1", "email": "scope@example.test", "name": "Member 91",
               "updated_at": "2026-03-02"}])
    assert call("dispatch", grants, "crm", "GET")["expected"] == 17
    # Rotation replaces the token, never the grant: rotating while
    # the PAT is read-only leaves it read-only (the write is still
    # refused, reads still work) until the grant is widened
    # explicitly, as it is below for the remaining checks.
    e.broker.rotate_airtable()
    with refused():
        call("dispatch", grants, "warehouse", "POST",
             [{"key": "scope-1", "email": "scope@example.test", "name": "Member 91",
               "updated_at": "2026-03-02"}])
    assert call("dispatch", grants, "crm", "GET")["expected"] == 17
    with connection(e.broker.fixture) as db:
        db.execute("UPDATE airtable_access SET scopes='data.records:read data.records:write'")

    def bearer():
        [(token,)] = sql(e.root, "SELECT token FROM keys WHERE name=?", (AIRTABLE,), "vault.db")
        assert token.startswith("Bearer fixture-test-")
        return token

    def stale_bearer(token):
        conn = http.client.HTTPConnection("127.0.0.1", e.broker.server.server_port, timeout=3)
        try:
            conn.request("GET", f"{base}?pageSize=2",
                         headers={"Host": AIRTABLE, "Authorization": token})
            assert conn.getresponse().status == 403
        finally:
            conn.close()

    settled = call("dispatch", grants, "crm", "GET")["expected"]
    first_token = bearer()
    e.broker.rotate_airtable()
    assert bearer() != first_token and call("dispatch", grants, "crm", "GET")["expected"] == settled
    stale_bearer(first_token)
    current = bearer()
    e.broker.revoke_airtable()
    with refused():
        call("dispatch", grants, "crm", "GET")
    with refused():
        call("dispatch", grants, "warehouse", "POST",
             [{"key": "revoked-1", "email": "revoked@example.test", "name": "Member 93",
               "updated_at": "2026-03-03"}])
    stale_bearer(current)
    with refused():
        e.broker.rotate_airtable()
    e.broker.connect_reference("crm", AIRTABLE)
    assert call("dispatch", grants, "crm", "GET")["expected"] == settled
    stale_bearer(current)

    # A marked duplicate still makes this email ambiguous. Other
    # unique emails remain writable.
    dup_fields = {"Name": "Member D2", "Email": "dup@example.test", "Updated": "2026-01-12",
                  "ErrandEffect": wire_key('["airtable.test","records","dup-seed"]')}
    with connection(e.broker.fixture) as db:
        db.execute("INSERT INTO source_rows VALUES (?,?,?,?)",
                   (AIRTABLE, "records", 200, json.dumps(
                       {"id": "rec20", "createdTime": "2026-01-11T00:00:00Z",
                        "fields": {"Name": "Member D1", "Email": "dup@example.test",
                                   "Updated": "2026-01-11"}})))
        db.execute("INSERT INTO source_rows VALUES (?,?,?,?)",
                   (AIRTABLE, "records", 201, json.dumps(
                       {"id": "rec21", "createdTime": "2026-01-12T00:00:00Z",
                        "fields": dup_fields})))
    try:
        call("dispatch", grants, "warehouse", "POST",
             [{"key": "dup-new", "email": "dup@example.test", "name": "Member D3",
               "updated_at": "2026-01-13"}])
    except ValueError as err:
        assert "Conflicting" in str(err)
    else:
        raise AssertionError("Write for an ambiguously bound Airtable email acknowledged")
    assert call("dispatch", grants, "warehouse", "POST",
                [{"key": "clear-1", "email": "clear@example.test", "name": "Member 94",
                  "updated_at": "2026-03-04"}])["committed"] == 1
    with connection(e.broker.fixture) as db:
        db.execute("DELETE FROM source_rows WHERE origin=? AND seq IN (200, 201)", (AIRTABLE,))

    # Drift rejection: a seeded record carrying an unexpected field,
    # a wire page carrying an unexpected top-level field, and a page
    # that ends one traversal early (dropping its offset) all refuse the read.
    drifted = record(dict(id="900", email="drift@example.test", updated_at="2026-01-09"))
    drifted["fields"]["Unexpected"] = "x"
    with connection(e.broker.fixture) as db:
        db.execute("INSERT INTO source_rows VALUES (?,?,?,?)",
                   (AIRTABLE, "records", 900, json.dumps(drifted)))
    try:
        call("dispatch", grants, "crm", "GET")
    except ValueError:
        pass
    else:
        raise AssertionError("Drifted Airtable record accepted")
    with connection(e.broker.fixture) as db:
        db.execute("DELETE FROM source_rows WHERE origin=? AND seq=900", (AIRTABLE,))
    handler = e.broker.server.RequestHandlerClass
    reply = handler.reply

    def extra_field(handler, value, code=200):
        if handler.path.startswith(base + "?") and isinstance(value, dict) and "records" in value:
            value = dict(value, unexpected=True)
        reply(handler, value, code)

    with patch.object(handler, "reply", extra_field):
        try:
            call("dispatch", grants, "crm", "GET")
        except ValueError:
            pass
        else:
            raise AssertionError("Airtable page with an unexpected field accepted")

    truncated = False

    def premature_end(handler, value, code=200):
        nonlocal truncated
        if not truncated and handler.path == base + "?pageSize=2" and isinstance(value, dict) and "offset" in value:
            truncated = True
            value = {k: v for k, v in value.items() if k != "offset"}
        reply(handler, value, code)

    with patch.object(handler, "reply", premature_end):
        try:
            call("dispatch", grants, "crm", "GET")
        except ValueError:
            pass
        else:
            raise AssertionError("Prematurely terminated Airtable list accepted")
    with connection(e.broker.fixture) as db:
        recording = "\n".join(db.iterdump())
    assert first_token not in recording and current not in recording and bearer() not in recording
    # The restart discipline inside a write's pre-write traversal:
    # an offset expiring mid-traversal restarts the traversal, and
    # the write still lands exactly once — one PATCH, one effect.
    with connection(e.broker.fixture) as db:
        db.execute("UPDATE airtable_meta SET value='1' WHERE key='expire_next'")
    [(effects_now,)] = destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='records'",
                                   (AIRTABLE,))
    calls_now = upsert_calls()
    assert call("dispatch", grants, "warehouse", "POST",
                [{"key": "expiry-1", "email": "expiry@example.test", "name": "Member 95",
                  "updated_at": "2026-03-06"}])["committed"] == 1
    assert destination(e, "SELECT count(*) FROM effects WHERE origin=? AND resource='records'",
                       (AIRTABLE,)) == [(effects_now + 1,)]
    assert upsert_calls() == calls_now + 1

    # Change the actual destination after the adapter has received
    # the last page. No PATCH handler participates in the refusal.
    def write(rows):
        return call("dispatch", grants, "warehouse", "POST", rows)

    def conflict(rows):
        try:
            write(rows)
        except ValueError as err:
            assert str(err) == "Conflicting sandbox effect"
        else:
            raise AssertionError("Stale Airtable batch acknowledged")

    def contents():
        return destination(e, """SELECT seq,payload FROM source_rows WHERE origin=? AND resource='records'
                                 ORDER BY seq""", (AIRTABLE,))

    def replace(seq, value):
        with connection(e.broker.fixture) as db:
            db.execute("DELETE FROM source_rows WHERE origin=? AND resource='records' AND seq=?", (AIRTABLE, seq))
            if value is not None:
                db.execute("INSERT INTO source_rows VALUES (?,?,?,?)", (AIRTABLE, "records", seq, value))

    [(seq, raw)] = [(i, data) for i, data in contents() if json.loads(data)["fields"].get("Email") == v2["email"]]
    held = json.loads(raw)
    edited = dict(held, fields=dict(held["fields"], Name="External edit"))
    fresh = dict(v2, key="mixed-new", email="mixed@example.test")
    update = dict(v2, key="newer", updated_at="2026-04-02")
    traverse = sandbox_connectors.airtable_records
    before = upsert_calls()
    for changed in (edited, None, dict(held, id="recReplacement"),
                    dict(held, createdTime="2026-01-01T00:00:00Z")):
        for rows in ([update], [fresh, v2]):
            snapshots = []

            def intervene(send):
                result = traverse(send)
                if not snapshots:
                    replace(seq, json.dumps(changed) if changed else None)
                    snapshots.append(contents())
                return result

            with patch.object(sandbox_connectors, "airtable_records", intervene):
                conflict(rows)
            assert snapshots == [contents()] and upsert_calls() == before
            # Replaying after a fresh traversal must still fail, even
            # when the marker was copied to the replacement record.
            conflict([v2, fresh])
            assert snapshots == [contents()] and upsert_calls() == before
            replace(seq, raw)

    # Historical keys cannot be rebound to newer payloads or other
    # emails. A duplicate arriving before planning also blocks fresh rows.
    for stale in (v1, dict(v2, updated_at="2026-04-03"), dict(v2, email="moved@example.test")):
        conflict([fresh, stale])
    duplicate = dict(held, id="recDuplicate", fields={k: v for k, v in held["fields"].items()
                                                    if k != "ErrandEffect"})
    replace(500, json.dumps(duplicate))
    snapshot = contents()
    conflict([fresh, v2])
    assert contents() == snapshot and upsert_calls() == before
    replace(500, None)

    # A 429 opens another race window. Change the historical row
    # during the wait and require refusal before a second PATCH.
    with connection(e.broker.fixture) as db:
        db.execute("INSERT INTO airtable_rate VALUES ('upsert', 1)")
    with patch("time.sleep", lambda delay: replace(seq, json.dumps(edited))):
        conflict([fresh, v2])
    assert upsert_calls() == before + 1
    assert not any(json.loads(data)["fields"].get("Email") == fresh["email"] for _, data in contents())
    replace(seq, raw)

    # A valid mixed batch writes just the new record. Both receipts
    # replay without another write, leaving the current marker intact.
    mixed = write([fresh, v2])
    assert mixed == {"committed": 2, "receipts": ['["airtable.test","records","mixed-new"]',
                                                  '["airtable.test","records","ver-2"]']}
    assert write([fresh, v2]) == mixed and upsert_calls() == before + 2
    wire = destination(e, """SELECT body,replay_key FROM requests JOIN wire_headers ON requests.rowid=request_id
                             WHERE origin=? AND method='PATCH' ORDER BY request_id""", (AIRTABLE,))
    for body, key in wire:
        data = json.loads(body)
        assert key is None and set(data) == {"performUpsert", "records"}
        assert data["performUpsert"] == {"fieldsToMergeOn": ["Email"]}
        assert all(set(item) == {"fields"} and set(item["fields"]) == {"Name", "Email", "Updated", "ErrandEffect"}
                   for item in data["records"])
    assert [item["fields"]["Email"] for item in json.loads(wire[-1][0])["records"]] == [fresh["email"]]
    saved = [json.loads(data) for _, data in contents()]
    assert [r for r in saved if r["fields"].get("Email") == v2["email"]] == [held]
    assert sum(r["fields"].get("Email") == fresh["email"] for r in saved) == 1

    return "Pre-PATCH edits, deletions, replacements, duplicate matches and stale mixed replays refused, valid mixed replay wrote only the new row, 5 records over 3 offset pages deduped to 4 by Email (latest wins, empty email kept), the B-04 sync shape ran against the double (a multiply-matched key field refused the sync whole until the duplicate was resolved, preview zero effects, one PATCH upsert for 3 records, replay acknowledged from the reconciled list with no second PATCH), changed payload and cross-email key reuse refused, conflicting batch refused whole, two rows for one email refused whole, a newer occurrence superseded and its replay refused as stale, an identical payload under a new key upserted so the key is durably bound and the superseded key's replay then acknowledged from the binding history with no PATCH, an 11-record batch refused whole at the vendor's 10-per-request limit in both lanes (no wire PATCH) and a 10-record batch landed in one PATCH (replay no further PATCH), a write for an email whose marked record sits behind an unmarked duplicate refused as ambiguous while another email's write landed, a full-timestamp row wrote and read back cleanly, an expired offset restarted the traversal cleanly (each record once), endlessly expiring offsets refused after bounded restarts and a write whose traversal restarted still landed exactly once, the base rate limit retried then surfaced as throttling with Retry-After honored in full, a read-only PAT could not upsert, rotation/revocation verified (rotation preserved a read-only grant, revocation refused writes too), drift + unexpected page field + premature end-of-list rejected"


CASES = (
    ("REST / scheduled contacts", 1, REST, REST, rest_schedule),
    ("REST / polling contacts", 3, REST, REST, rest_poll),
    ("REST / uncertain acknowledgement", 1, REST, REST, rest_uncertain),
    ("Slack / signed webhook directory sync", 2, SLACK, REST, slack_directory),
    ("Stripe / approved invoice item", 4, REST, STRIPE, stripe_approval),
)


def main():
    if not __debug__:
        sys.exit("Run with Python assertions enabled")
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder)
        cache = base / "objects"
        cache.mkdir()
        artifacts = {kind: build(cache, False, lambda _: None, kind) for kind in ("contacts", "invoices")}
        for label, number, source, sink, probe in CASES:
            with tempfile.TemporaryDirectory(dir=base) as case:
                root, authority = Path(case) / "tenant", Path(case) / "authority"
                init(root, 3600)
                activate(root, authority)
                with engine(root) as e:
                    m, pin = prepare(e, number, {"crm": source, "warehouse": sink},
                                     artifacts["invoices" if number == 4 else "contacts"], cache, encode_source=seed_source)
                    assert destination(e, "SELECT count(*) FROM requests WHERE method='POST' AND preview=1")[0][0] > 0
                    detail = probe(e, authority, m, pin)
                    assert sql(root, "SELECT DISTINCT pin,artifact,cost FROM runs") == [(pin, m["artifact"], 0)]
                    assert sql(root, "SELECT calls FROM model_meter") == [(0,)]
                    assert sql(root, "SELECT wakes FROM tenant") == [(0,)]
                    print(f"PASS {label} | {detail}", flush=True)
        pinned_library(cache, artifacts)
        # Retain the isolated broker probes for grant denials, malformed
        # replies and adversarial interleavings outside a scheduled job.
        with tempfile.TemporaryDirectory(dir=base) as case:
            root, authority = Path(case) / "tenant", Path(case) / "authority"
            init(root, 3600)
            activate(root, authority)
            with engine(root) as e:
                detail = github_connector(e)
                print(f"PASS GitHub / library connector C-01 | {detail}", flush=True)
        with tempfile.TemporaryDirectory(dir=base) as case:
            root, authority = Path(case) / "tenant", Path(case) / "authority"
            init(root, 3600)
            activate(root, authority)
            with engine(root) as e:
                detail = slack_connector(e)
                print(f"PASS Slack / library connector C-02 | {detail}", flush=True)
        with tempfile.TemporaryDirectory(dir=base) as case:
            root, authority = Path(case) / "tenant", Path(case) / "authority"
            init(root, 3600)
            activate(root, authority)
            with engine(root) as e:
                detail = sheets_connector(e)
                print(f"PASS Sheets / library connector C-03 | {detail}", flush=True)
        with tempfile.TemporaryDirectory(dir=base) as case:
            root, authority = Path(case) / "tenant", Path(case) / "authority"
            init(root, 3600)
            activate(root, authority)
            with engine(root) as e:
                detail = stripe_connector(e)
                print(f"PASS Stripe / library connector C-04 | {detail}", flush=True)
        with tempfile.TemporaryDirectory(dir=base) as case:
            root, authority = Path(case) / "tenant", Path(case) / "authority"
            init(root, 3600)
            activate(root, authority)
            with engine(root) as e:
                detail = hubspot_connector(e)
                print(f"PASS HubSpot / library connector C-05 | {detail}", flush=True)
        with tempfile.TemporaryDirectory(dir=base) as case:
            root, authority = Path(case) / "tenant", Path(case) / "authority"
            init(root, 3600)
            activate(root, authority)
            with engine(root) as e:
                detail = airtable_connector(e)
                print(f"PASS Airtable / library connector C-06 | {detail}", flush=True)
    print("3/3 local connector contracts, 6/6 pinned recoveries, the read-only Stripe pin "
          "and all six library broker probes passed")


if __name__ == "__main__":
    main()
