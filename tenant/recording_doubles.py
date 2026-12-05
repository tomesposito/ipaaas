"""Local HTTP peers for B-06. Only the broker has the vault and the numeric socket pin."""
import json
import time
from urllib.parse import parse_qs, urlsplit

from database import connection
import reference_connectors as reference
from sandbox_connectors import REST, SLACK, STRIPE, SLACK_SCOPES, valid_contact, wire_key


def initialize(path):
    with connection(path) as db:
        db.executescript(reference.SCHEMA)
        db.execute("CREATE TABLE IF NOT EXISTS slack_access(origin PRIMARY KEY, scopes, expires REAL)")
        db.execute("CREATE TABLE IF NOT EXISTS wire_headers(request_id INTEGER PRIMARY KEY, content_type, replay_key)")


def page(db, host, path, query):
    slack = host == SLACK
    resource = "contacts" if slack else path[1:]
    paged = slack or resource == "changes"
    expected_query = {"limit", "cursor"} if slack else {"after"} if paged else set()
    if set(query) - expected_query or any(len(values) != 1 for values in query.values()):
        return {}, 400
    after = query.get("after", ["0"])[0]
    if slack:
        scopes, expires = db.execute("SELECT scopes,expires FROM slack_access WHERE origin=?", (host,)).fetchone()
        if expires <= time.time():
            return {"ok": False, "error": "token_expired"}, 200
        if not SLACK_SCOPES <= set(scopes.split()):
            return {"ok": False, "error": "missing_scope"}, 200
        if query.get("limit") != [str(reference.PAGE_SIZE)]:
            return {}, 400
        if "cursor" in query:
            prefix, sep, after = query["cursor"][0].partition(":")
            if prefix != "page" or not sep:
                return {}, 400
    if not after.isascii() or not after.isdecimal():
        return {}, 400
    records = db.execute("""SELECT seq,payload FROM source_rows WHERE origin=? AND resource=? AND seq>?
                            ORDER BY seq LIMIT ?""",
                         (host, resource, int(after), reference.PAGE_SIZE + 1 if paged else -1)).fetchall()
    visible = records[:reference.PAGE_SIZE] if paged else records
    rows = [json.loads(raw) for _, raw in visible]
    if slack:
        cursor = f"page:{visible[-1][0]}" if len(records) > len(visible) else ""
        return {"ok": True, "members": rows, "response_metadata": {"next_cursor": cursor}}, 200
    total = db.execute("SELECT expected FROM totals WHERE origin=? AND resource=?", (host, resource)).fetchone()
    if total is None:
        return {}, 404
    result = {"items": rows, "total": total[0]}
    if paged:
        result["positions"] = [seq for seq, _ in visible]
    return result, 200


def record_effect(db, host, body, media, key, preview):
    if host == REST:
        event = json.loads(body)
        resource = "contacts"
        row = event["data"]
        if not valid_contact(row):
            return {}, 400
        receipt = reference.receipt_id(host, resource, row)
        if (media != "application/json" or event != {"id": receipt, "type": "contact.updated", "data": row}
                or wire_key(receipt) != key):
            return {}, 400
        payload = event
        result = {"accepted": True, "receipt": receipt}
    else:
        resource = "invoice-drafts"
        fields = parse_qs(body, strict_parsing=True, keep_blank_values=True)
        if (media != "application/x-www-form-urlencoded" or
                set(fields) != {"amount", "customer", "currency", "metadata[invoice]", "metadata[errand_effect]"}
                or any(len(values) != 1 for values in fields.values())):
            return {}, 400
        payload = {field: values[0] for field, values in fields.items()}
        invoice = payload["metadata[invoice]"]
        receipt = reference.receipt_id(host, resource, {"invoice": invoice})
        amount = int(payload["amount"])
        if (not invoice or not payload["customer"] or amount <= 0 or payload["currency"] != "usd"
                or wire_key(receipt) != key or payload["metadata[errand_effect]"] != key):
            return {}, 400
        result = dict(id="ii_fixture_" + key, object="invoiceitem", livemode=False, amount=amount,
                      customer=payload["customer"], currency="usd", metadata=dict(invoice=invoice, errand_effect=key))
    saved = json.dumps(payload, sort_keys=True)
    prior = db.execute("SELECT payload FROM effects WHERE origin=? AND resource=? AND business_key=?",
                       (host, resource, receipt)).fetchone()
    if prior and prior[0] != saved:
        return {"error": "idempotency_conflict"}, 409
    if not prior and not preview:
        db.execute("INSERT INTO effects VALUES (?,?,?,?)", (host, resource, receipt, saved))
    return result, 200


def serve(handler, path, host):
    url = urlsplit(handler.path)
    method = handler.command
    preview = int(handler.headers.get("X-Fixture-Preview") == "1")
    media = handler.headers.get("Content-Type")
    key = handler.headers.get("Idempotency-Key")
    body = handler.rfile.read(int(handler.headers.get("Content-Length", 0))).decode()
    with connection(path) as db:
        db.execute("BEGIN IMMEDIATE")
        if not handler.authenticated(db, host):
            return handler.reply({}, 403)
        request = db.execute("INSERT INTO requests VALUES (?,?,?,?,?)", (host, method, handler.path, body, preview))
        db.execute("INSERT INTO wire_headers VALUES (?,?,?)", (request.lastrowid, media, key))
        try:
            if method == "GET" and ((host == REST and url.path in {"/contacts", "/changes", "/invoices"})
                                    or (host == SLACK and url.path == "/api/users.list")):
                result, status = page(db, host, url.path, parse_qs(url.query, keep_blank_values=True))
            elif method == "POST" and (host, handler.path) in {(REST, "/hooks/contacts"), (STRIPE, "/v1/invoiceitems")}:
                result, status = record_effect(db, host, body, media, key, preview)
            else:
                result, status = {}, 403
        except (KeyError, TypeError, ValueError, OverflowError):
            result, status = {}, 400
    handler.reply(result, status)
