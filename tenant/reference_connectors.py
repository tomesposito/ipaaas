"""Closed, loopback-only connector contracts for the D-02 synthetic vendors."""
import json
from urllib.parse import urlsplit, parse_qs

from database import connection


# Both pairs implement the same job-facing contract with different wire formats.
PAIRS = {
    "Cedar / Quartz": {"crm": "cedar.test", "warehouse": "quartz.test"},
    "Birch / Slate": {"crm": "birch.test", "warehouse": "slate.test"},
}
ORIGINS = {host: role for pair in PAIRS.values() for role, host in pair.items()}
ALTERNATE = set(PAIRS["Birch / Slate"].values())
FIELDS = {"id": "reference", "email": "mailbox", "name": "display_name", "updated_at": "modified",
          "invoice": "document", "payee": "beneficiary", "currency": "unit", "amount_minor": "minor_units"}
PAGE_SIZE = 2


def encode(host, row):
    return {FIELDS[k]: v for k, v in row.items()} if host in ALTERNATE else row


def decode(host, row):
    if host in ALTERNATE:
        lookup = {v: k for k, v in FIELDS.items()}
        return {lookup[k]: v for k, v in row.items()}
    return row


def operation(role, method, resource):
    return {("crm", "GET", "contacts"): "read", ("crm", "GET", "changes"): "read",
            ("crm", "GET", "invoices"): "read", ("warehouse", "POST", "contacts"): "upsert",
            ("warehouse", "POST", "invoice-drafts"): "stage"}.get((role, method, resource))


def valid_draft(row):
    return (isinstance(row, dict) and set(row) == {"invoice", "payee", "currency", "amount_minor"}
            and all(isinstance(row[k], str) and row[k] for k in ("invoice", "payee"))
            and row["currency"] == "USD" and type(row["amount_minor"]) is int and row["amount_minor"] > 0)


def receipt_id(host, resource, row):
    key = row["invoice"] if resource == "invoice-drafts" else [row["email"], row["updated_at"]]
    return json.dumps([host, resource, key], separators=(",", ":"))


SCHEMA = """
CREATE TABLE IF NOT EXISTS source_rows(origin, resource, seq INTEGER, payload, PRIMARY KEY(origin,resource,seq));
CREATE TABLE IF NOT EXISTS totals(origin, resource, expected INTEGER, PRIMARY KEY(origin,resource));
CREATE TABLE IF NOT EXISTS requests(origin, method, path, body, preview INTEGER);
CREATE TABLE IF NOT EXISTS effects(origin, resource, business_key, payload, PRIMARY KEY(origin,resource,business_key));
"""


def serve(handler, database, host, method):
    """Recording vendor. Persist the raw request and return only after commit."""
    url = urlsplit(handler.path)
    resource = url.path.lstrip("/")
    preview = int(handler.headers.get("X-Fixture-Preview") == "1")
    body = handler.rfile.read(int(handler.headers.get("Content-Length", 0))).decode()
    with connection(database) as db:
        db.execute("INSERT INTO requests VALUES (?,?,?,?,?)", (host, method, handler.path, body, preview))
        if not operation(ORIGINS[host], method, resource):
            result, status = {}, 403
        elif method == "GET":
            total, = db.execute("SELECT expected FROM totals WHERE origin=? AND resource=?",
                                (host, resource)).fetchone()
            cursor = int(parse_qs(url.query).get("after", ["0"])[0])
            limit = PAGE_SIZE if resource == "changes" else -1
            page = db.execute("""SELECT seq,payload FROM source_rows WHERE origin=? AND resource=?
                                 AND seq>? ORDER BY seq LIMIT ?""", (host,resource,cursor,limit)).fetchall()
            result = {"items" if host in ALTERNATE else "rows": [json.loads(raw) for _, raw in page],
                      "expected": total}
            if resource == "changes":
                result.update(positions=[seq for seq, _ in page])
            status = 200
        else:
            rows = json.loads(body)
            receipts = []
            for wire in rows:
                row = decode(host, wire)
                receipt = receipt_id(host, resource, row)
                if not preview:
                    saved = json.dumps(wire, sort_keys=True)
                    db.execute("INSERT OR IGNORE INTO effects VALUES (?,?,?,?)", (host,resource,receipt,saved))
                    prior, = db.execute("SELECT payload FROM effects WHERE origin=? AND resource=? AND business_key=?",
                                        (host,resource,receipt)).fetchone()
                    if prior != saved:
                        raise ValueError("Conflicting fixture business effect")
                receipts.append(receipt)
            result, status = {"committed": len(receipts), "receipts": receipts}, 200
    handler.reply(result, status)


def batch(host, resource, reply, after):
    rows = [decode(host, row) for row in reply["items" if host in ALTERNATE else "rows"]]
    expected = reply["expected"]
    result = dict(rows=rows, expected=expected)
    if resource == "changes":
        count = min(PAGE_SIZE, expected - after)
        result.update(expected=count, cursor=after + len(rows),
                      contiguous=reply["positions"] == list(range(after + 1, after + count + 1)))
    return result
