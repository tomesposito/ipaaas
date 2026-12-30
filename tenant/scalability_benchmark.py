"""On-demand #45 benchmark. Synthetic data and the broker's loopback peers only."""
import http.client
import json
from pathlib import Path
import resource
import subprocess
import sys
import tempfile
import time

from broker import Broker
from database import connection
import sandbox_connectors as adapter


READS = {
    "github-issues": adapter.GITHUB,
    "slack-directory": adapter.SLACK,
    "slack-history": adapter.SLACK,
    "sheets-values": adapter.SHEETS,
    "stripe-charges": adapter.STRIPE,
    "hubspot-search": adapter.HUBSPOT,
    "airtable-records": adapter.AIRTABLE,
    "rest-contacts": adapter.REST,
}
WRITES = {
    "github-comment": adapter.GITHUB,
    "slack-post": adapter.SLACK,
    "sheets-append": adapter.SHEETS,
}
STAMP = "2026-01-01T00:00:00Z"
CHANNEL = "C-GENERAL"


def seed(db, case, host, size):
    if host == adapter.REST:
        db.execute("INSERT INTO totals VALUES (?, 'contacts', ?)", (host, size))
    if host == adapter.SHEETS:
        sheet = "Appends" if case in WRITES else "Contacts"
        db.execute("UPDATE sheets_grids SET height=? WHERE sheet=?", (size, sheet))
    for i in range(1, size + 1):
        email = f"user{i}@example.test"
        name = f"Member {i}"
        key = f"{i:064x}"
        resource_name = "contacts"
        if host == adapter.GITHUB:
            resource_name = "issues"
            row = dict(number=i, title=name, body="Example", state="open", updated_at=STAMP)
            if case in WRITES:
                comment = dict(issue_number=i, id=5000+i, body="Note\n" + adapter.github_marker(key))
                db.execute("INSERT INTO effects VALUES (?, 'comments', ?, ?)", (host, key, json.dumps(comment)))
        elif case == "slack-directory":
            row = dict(id=str(i), real_name=name, profile=dict(email=email), updated=1767225600)
        elif host == adapter.SLACK:
            message = dict(channel=CHANNEL, ts=f"1767225600.{i:06d}", text="Note\n" + adapter.github_marker(key))
            db.execute("INSERT INTO effects VALUES (?, 'messages', ?, ?)", (host, key, json.dumps(message)))
            continue
        elif host == adapter.SHEETS:
            cells = [str(i), email, name, STAMP]
            if case in WRITES:
                cells.append(adapter.sheets_marker(key))
            db.executemany("INSERT INTO sheets_cells VALUES (?,?,?,?)",
                           [(sheet, i, col, json.dumps(cell)) for col, cell in enumerate(cells, 1)])
            continue
        elif host == adapter.STRIPE:
            resource_name = "charges"
            row = dict(id=f"ch_{i}", object="charge", customer=f"cus_{i}", created=1767225600-i,
                       amount=100, currency="usd", livemode=False, paid=True)
        elif host == adapter.HUBSPOT:
            props = dict(email=email, firstname=name, lastname="Test", hs_lastmodifieddate=STAMP)
            row = dict(id=str(i), createdAt=STAMP, updatedAt=STAMP, archived=False, properties=props)
        elif host == adapter.AIRTABLE:
            resource_name = "records"
            row = dict(id=f"rec{i}", createdTime=STAMP, fields=dict(Name=name, Email=email, Updated=STAMP))
        else:
            row = dict(id=str(i), email=email, name=name, updated_at=STAMP)
        db.execute("INSERT INTO source_rows VALUES (?,?,?,?)", (host, resource_name, i, json.dumps(row)))


def exercise(case, send, size):
    if case == "github-comment":
        return adapter.write_github("comments", dict(key="new", issue_number=1, body="New"), send)
    if case == "slack-post":
        return adapter.write_slack(dict(key="new", channel=CHANNEL, text="New"), send)
    if case == "sheets-append":
        return adapter.write_sheets(dict(key="new", sheet="Appends", id="new", name="New",
                                         email="new@example.test", updated_at=STAMP), send)
    if case == "slack-history":
        found, capped = adapter.find_slack_marker(send, CHANNEL, adapter.github_marker(f"{1:064x}"))
        if not found or capped != (size >= adapter.SLACK_HISTORY_LIMIT):
            raise AssertionError("History did not reach the oldest marker at the expected capacity")
        return
    reads = {
        "github-issues": adapter.read_github,
        "slack-directory": adapter.read_slack,
        "sheets-values": adapter.read_sheets,
        "stripe-charges": lambda send: adapter.read_stripe("charges", send),
        "airtable-records": adapter.read_airtable,
        "rest-contacts": lambda send: adapter.read_rest("contacts", None, send),
    }
    rows = adapter.hubspot_search(send) if case == "hubspot-search" else reads[case](send)["rows"]
    if len(rows) != size:
        raise AssertionError((case, size, len(rows)))


def measure(case, size, root):
    host = (READS | WRITES)[case]
    root = root / "fixture"
    root.mkdir()
    broker = Broker(root)
    broker.connect_reference("warehouse" if case in WRITES else "crm", host)
    with connection(broker.fixture) as db:
        seed(db, case, host, size)
    with connection(broker.vault) as db:
        token, = db.execute("SELECT token FROM keys WHERE name=?", (host,)).fetchone()
    requests = response_bytes = 0

    def send(method, path, body=None, content_type=None, replay_key=None):
        nonlocal requests, response_bytes
        headers = {"Host": host, "Authorization": token, "X-Fixture-Preview": "0"}
        if content_type:
            headers["Content-Type"] = content_type
        if replay_key:
            headers["Idempotency-Key"] = replay_key
        client = http.client.HTTPConnection("127.0.0.1", broker.server.server_port, timeout=10)
        try:
            client.request(method, path, body, headers)
            response = client.getresponse()
            raw = response.read()
            if response.status not in (200, 201):
                raise RuntimeError((path, response.status))
            requests += 1
            response_bytes += len(raw)
            return json.loads(raw)
        finally:
            client.close()

    start = time.perf_counter()
    exercise(case, send, size)
    elapsed = time.perf_counter() - start
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    with connection(broker.fixture) as db:
        recorded, = db.execute("SELECT count(*) FROM requests").fetchone()
        effects, payload_bytes = db.execute(
            "SELECT count(*), coalesce(sum(length(CAST(payload AS BLOB))),0) FROM effects").fetchone()
        reserved, = db.execute("SELECT count(*) FROM airtable_seen_ids").fetchone()
    seeded = size if case in ("github-comment", "slack-history", "slack-post") else 0
    if recorded != requests or effects != seeded + int(case in WRITES):
        raise AssertionError((case, recorded, requests, effects))
    return dict(case=case, records=size, requests=requests, response_bytes=response_bytes,
                seconds=round(elapsed, 4), peak_kib=peak // 1024 if sys.platform == "darwin" else peak,
                effects=effects, effect_payload_bytes=payload_bytes, reserved_ids=reserved)


def main():
    # Fresh process per measurement so RSS peaks never carry over between cases.
    results = []
    print(f"{'case':18} {'rows':>5} {'requests':>8} {'body bytes':>12} {'seconds':>9} {'peak KiB':>9}",
          file=sys.stderr)
    cases = [(case, size) for size in (100, 1000, 2048) for case in READS]
    for case, size in cases + [(case, 1000) for case in WRITES]:
        with tempfile.TemporaryDirectory() as root:
            try:
                result = json.loads(subprocess.check_output(
                    [sys.executable, __file__, case, str(size), root], timeout=180))
            except subprocess.TimeoutExpired:
                results.append(dict(case=case, records=size, timeout_seconds=180))
                print(f"{case} {size}: exceeded 180 seconds", file=sys.stderr)
                continue
        results.append(result)
        print(f"{case:18} {size:5} {result['requests']:8} {result['response_bytes']:12} "
              f"{result['seconds']:9.4f} {result['peak_kib']:9}", file=sys.stderr)
    print(json.dumps(dict(page_size=adapter.PAGE_SIZE, results=results), indent=2))


if __name__ == "__main__":
    if len(sys.argv) == 1:
        main()
    else:
        print(json.dumps(measure(sys.argv[1], int(sys.argv[2]), Path(sys.argv[3]))))
