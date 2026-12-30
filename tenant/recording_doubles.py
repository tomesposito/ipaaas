"""Local HTTP peers for B-06. Only the broker has the vault and the numeric socket pin."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import math
import re
import sqlite3
import time
from urllib.parse import parse_qs, unquote, urlsplit

from database import connection
import reference_connectors as reference
from sandbox_connectors import (AIRTABLE, AIRTABLE_FIELDS, AIRTABLE_KEY_FIELD, AIRTABLE_PATH,
                                GITHUB, GITHUB_REPO, HUBSPOT, HUBSPOT_COMPANY_PROPERTIES, HUBSPOT_CONTACT_DATA,
                                HUBSPOT_CONTACT_PROPERTIES, hubspot_contacts_by_email, hubspot_payload,
                                hubspot_payload_digest, hubspot_stamp_key,
                                REST, SHEETS, SHEETS_READ_SCOPES,
                                SHEETS_SPREADSHEET, SHEETS_TARGETS, SHEETS_WRITE_SCOPES,
                                SLACK, STRIPE, STRIPE_READ_RESOURCES, SLACK_CHANNELS,
                                SLACK_DIRECTORY_SCOPES, SLACK_HISTORY_SCOPES, SLACK_JOINED_CHANNELS,
                                SLACK_POST_SCOPES, valid_contact, wire_key)

MARKER = re.compile(r"\n<!-- errand-effect:([0-9a-f]{64}) -->$")
SHEETS_MARKER = re.compile(r"^errand-effect:([0-9a-f]{64})$")


class FixtureConnection(sqlite3.Connection):
    """Share derived read data only within this loopback server."""
    snapshots: dict


def snapshot(db, name, inputs, build):
    # BEGIN IMMEDIATE serializes dispatch. Compare exact ordered inputs,
    # including edits made outside the double. Keep only the latest value
    # per operation. Direct callers on ordinary connections bypass the cache.
    cache = getattr(db, "snapshots", None)
    if cache is None:
        return build()
    prior = cache.get(name)
    if prior is not None and prior[0] == inputs:
        return prior[1]
    value = build()
    cache[name] = (inputs, value)
    return value


def initialize_rate_limits(db):
    db.execute("""CREATE TABLE IF NOT EXISTS retry_delays(
                  origin PRIMARY KEY, seconds INTEGER NOT NULL CHECK(seconds>0))""")
    db.execute("""CREATE TABLE IF NOT EXISTS github_refusals(
                  method PRIMARY KEY, remaining INTEGER, status INTEGER, message TEXT, retry_after INTEGER)""")
    db.execute("""CREATE TABLE IF NOT EXISTS stripe_windows(
                  resource PRIMARY KEY, capacity INTEGER NOT NULL CHECK(capacity>0),
                  seconds INTEGER NOT NULL CHECK(seconds>0))""")
    db.execute("CREATE TABLE IF NOT EXISTS stripe_hits(resource, served REAL)")


def initialize(path):
    with connection(path) as db:
        db.executescript(reference.SCHEMA)
        initialize_rate_limits(db)
        db.execute("CREATE TABLE IF NOT EXISTS slack_access(origin PRIMARY KEY, scopes, expires REAL)")
        db.execute("CREATE TABLE IF NOT EXISTS slack_rate(channel PRIMARY KEY, attempts INTEGER)")
        db.execute("CREATE TABLE IF NOT EXISTS sheets_access(origin PRIMARY KEY, scopes, expires REAL, refresh_hash)")
        db.execute("CREATE TABLE IF NOT EXISTS sheets_grids(sheet TEXT PRIMARY KEY, height INTEGER, width INTEGER)")
        db.execute("""CREATE TABLE IF NOT EXISTS sheets_cells(
                      sheet TEXT, pos INTEGER, col INTEGER, payload TEXT, PRIMARY KEY(sheet,pos,col))""")
        db.executemany("INSERT OR IGNORE INTO sheets_grids VALUES (?,?,?)",
                       [("Contacts", 2, 4)] + [(sheet, 2, 5) for sheet in SHEETS_TARGETS])
        db.execute("CREATE TABLE IF NOT EXISTS sheets_rate(sheet PRIMARY KEY, attempts INTEGER)")
        db.execute("CREATE TABLE IF NOT EXISTS stripe_access(origin PRIMARY KEY, scopes)")
        db.execute("CREATE TABLE IF NOT EXISTS stripe_throttle(resource PRIMARY KEY, remaining INTEGER)")
        db.execute("CREATE TABLE IF NOT EXISTS hubspot_access(origin PRIMARY KEY, scopes, expires REAL, refresh_hash)")
        db.execute("CREATE TABLE IF NOT EXISTS hubspot_rate(resource PRIMARY KEY, remaining INTEGER)")
        db.execute("CREATE TABLE IF NOT EXISTS hubspot_meta(key PRIMARY KEY, value)")
        # The modeled search ceiling defaults to HubSpot's published
        # 10,000-result limit; a test may lower it to exercise the
        # refusal without seeding ten thousand contacts.
        db.execute("INSERT OR IGNORE INTO hubspot_meta VALUES ('search_limit', '10000')")
        db.execute("CREATE TABLE IF NOT EXISTS airtable_access(origin PRIMARY KEY, scopes)")
        db.execute("CREATE TABLE IF NOT EXISTS airtable_rate(resource PRIMARY KEY, remaining INTEGER)")
        db.execute("CREATE TABLE IF NOT EXISTS airtable_meta(key PRIMARY KEY, value)")
        db.execute("CREATE TABLE IF NOT EXISTS airtable_seen_ids(id PRIMARY KEY)")
        # Offsets carry the epoch they were issued under; bumping the
        # epoch expires every outstanding offset. expire_next arms the
        # expiry of that many freshly issued offsets (a test uses it
        # to model an offset expiring mid-traversal).
        db.execute("INSERT OR IGNORE INTO airtable_meta VALUES ('offset_epoch', '0')")
        db.execute("INSERT OR IGNORE INTO airtable_meta VALUES ('expire_next', '0')")
        db.execute("INSERT OR IGNORE INTO airtable_meta VALUES ('next_suffix', '1')")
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
        if not SLACK_DIRECTORY_SCOPES <= set(scopes.split()):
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


def retry_delay(db, origin):
    row = db.execute("SELECT seconds FROM retry_delays WHERE origin=?", (origin,)).fetchone()
    return row[0] if row else 1


def github_refusal(db, method):
    """Arm a real HTTP status, message and optional header, before any write."""
    row = db.execute("""SELECT status,message,retry_after FROM github_refusals
                        WHERE method=? AND remaining>0""", (method,)).fetchone()
    if row:
        db.execute("UPDATE github_refusals SET remaining=remaining-1 WHERE method=?", (method,))
    return row


def github_issues(db):
    rows = tuple(db.execute(
        "SELECT payload FROM source_rows WHERE origin=? AND resource='issues' ORDER BY seq", (GITHUB,)))
    rows += tuple(db.execute(
        "SELECT payload FROM effects WHERE origin=? AND resource='issues'", (GITHUB,)))
    return snapshot(db, "issues", rows,
                    lambda: sorted((json.loads(raw) for raw, in rows), key=lambda row: row["number"]))


def github_list(db, url, items):
    query = parse_qs(url.query, keep_blank_values=True)
    if url.path == GITHUB_REPO + "/issues":
        states = query.pop("state", ["open"])
        if len(states) != 1 or states[0] not in ("open", "closed", "all"):
            return {}, 400
        if states[0] != "all":
            items = [row for row in items if row["state"] == states[0]]
    if set(query) != {"per_page", "page"} or any(len(v) != 1 for v in query.values()):
        return {}, 400
    per_page, page = query["per_page"][0], query["page"][0]
    if per_page != str(reference.PAGE_SIZE) or not page.isascii() or not page.isdecimal() or int(page) < 1:
        return {}, 400
    start = (int(page) - 1) * reference.PAGE_SIZE
    visible = deepcopy(items[start:start + reference.PAGE_SIZE])
    nxt = f"page:{int(page) + 1}" if start + len(visible) < len(items) else ""
    return {"items": visible, "total_count": len(items), "link_next": nxt}, 200


def record_write(db, origin, resource, payload):
    # These endpoints store markers as ordinary content. Give every POST
    # its own log entry, even when two searches saw the same absence.
    db.execute("""INSERT INTO effects SELECT ?, ?, 'write:' || (coalesce(max(rowid),0)+1), ?
                  FROM effects""", (origin, resource, json.dumps(payload, sort_keys=True)))


def github_effect(db, url, body, media, preview):
    if media != "application/json":
        return {}, 400
    data = json.loads(body)
    if url.path == GITHUB_REPO + "/issues":
        if not isinstance(data, dict) or set(data) != {"title", "body"}:
            return {}, 400
        title, text = data["title"], data["body"]
        if not isinstance(title, str) or not title or not isinstance(text, str):
            return {}, 400
        match = MARKER.search(text)
        if not match:
            return {}, 400
        number = max([row["number"] for row in github_issues(db)], default=0) + 1
        created = {"number": number, "title": title, "body": text, "state": "open",
                   "updated_at": "2026-01-06T00:00:00Z"}
        if not preview:
            record_write(db, GITHUB, "issues", created)
        return created, 201
    match = re.fullmatch(re.escape(GITHUB_REPO) + r"/issues/(\d+)/comments", url.path)
    if not match:
        return {}, 403
    number = int(match.group(1))
    if not isinstance(data, dict) or set(data) != {"body"} or not isinstance(data.get("body"), str):
        return {}, 400
    marker = MARKER.search(data["body"])
    if not marker:
        return {}, 400
    if number not in {row["number"] for row in github_issues(db)}:
        return {}, 404
    count = db.execute("SELECT count(*) FROM effects WHERE origin=? AND resource='comments'",
                       (GITHUB,)).fetchone()[0]
    created = {"id": 5000 + count + 1, "issue_number": number, "body": data["body"]}
    if not preview:
        record_write(db, GITHUB, "comments", created)
    return created, 201


def github_comments(db, number):
    rows = tuple(db.execute(
        "SELECT payload FROM effects WHERE origin=? AND resource='comments'", (GITHUB,)))
    comments = snapshot(db, "comments", rows, lambda: [json.loads(raw) for raw, in rows])
    return [comment for comment in comments if comment["issue_number"] == number]


def slack_access_error(db, needed):
    row = db.execute("SELECT scopes,expires FROM slack_access WHERE origin=?", (SLACK,)).fetchone()
    if row is None:
        return "invalid_auth"
    scopes, expires = row
    if expires <= time.time():
        return "token_expired"
    if not needed <= set(scopes.split()):
        return "missing_scope"
    return None


def slack_channel_error(channel):
    if channel not in SLACK_CHANNELS:
        return "channel_not_found"
    if channel not in SLACK_JOINED_CHANNELS:
        return "not_in_channel"
    return None


def slack_history(db, url):
    query = parse_qs(url.query, keep_blank_values=True)
    if set(query) - {"channel", "limit", "cursor"} or any(len(v) != 1 for v in query.values()):
        return {}, 400
    channel = query.get("channel", [""])[0]
    if query.get("limit") != [str(reference.PAGE_SIZE)] or not channel:
        return {}, 400
    error = slack_access_error(db, SLACK_HISTORY_SCOPES) or slack_channel_error(channel)
    if error:
        return {"ok": False, "error": error}, 200
    before = None
    if "cursor" in query:
        prefix, sep, raw = query["cursor"][0].partition(":")
        if prefix != "page" or not sep or not raw.isascii() or not raw.isdecimal():
            return {}, 400
        before = int(raw)
    # Posts receive increasing timestamps in insertion order. Continue
    # strictly before the oldest visible row, even if another post arrives.
    records = db.execute("""SELECT rowid,payload FROM effects WHERE origin=? AND resource='messages'
                            AND json_extract(payload,'$.channel')=? AND (? IS NULL OR rowid<?)
                            ORDER BY rowid DESC LIMIT ?""",
                         (SLACK, channel, before, before, reference.PAGE_SIZE + 1)).fetchall()
    visible = records[:reference.PAGE_SIZE]
    cursor = f"page:{visible[-1][0]}" if len(records) > len(visible) else ""
    messages = [{"type": "message", "user": "U-ERRAND", **json.loads(raw)} for _, raw in visible]
    return {"ok": True, "messages": messages,
            "response_metadata": {"next_cursor": cursor}}, 200


def slack_post(db, body, media, preview):
    """chat.postMessage against the double. Tiered rate limits: C-RATE is
    throttled (429 + Retry-After) for its first two attempts, C-FLOOD for
    every attempt; other channels follow Slack's ok:false error shape."""
    if media != "application/json":
        return {}, 400
    data = json.loads(body)
    if not isinstance(data, dict) or set(data) != {"channel", "text"}:
        return {}, 400
    channel, text = data["channel"], data["text"]
    if not isinstance(channel, str) or not isinstance(text, str) or not text:
        return {}, 400
    error = slack_access_error(db, SLACK_POST_SCOPES)
    if error:
        return {"ok": False, "error": error}, 200
    if channel in {"C-RATE", "C-FLOOD"} and not preview:
        # Previews validate shape and grants only: they neither consume the
        # modeled rate tier nor advance its counter, so a preview can never
        # change what a later dispatch observes.
        attempts = db.execute("SELECT attempts FROM slack_rate WHERE channel=?", (channel,)).fetchone()
        attempts = (attempts[0] if attempts else 0) + 1
        db.execute("INSERT OR REPLACE INTO slack_rate VALUES (?,?)", (channel, attempts))
        if channel == "C-FLOOD" or attempts <= 2:
            return {"ok": False, "error": "ratelimited", "retry_after": retry_delay(db, SLACK)}, 429
    error = slack_channel_error(channel)
    if error:
        return {"ok": False, "error": error}, 200
    match = MARKER.search(text)
    if not match:
        return {}, 400
    count = db.execute("SELECT count(*) FROM effects WHERE origin=? AND resource='messages'",
                       (SLACK,)).fetchone()[0]
    created = {"ts": f"1767225600.{count + 1:06d}", "channel": channel, "text": text}
    if not preview:
        record_write(db, SLACK, "messages", created)
    return {"ok": True, "channel": channel, "ts": created["ts"], "message": {"text": text}}, 200


def sheets_access_error(db, write):
    row = db.execute("SELECT scopes,expires FROM sheets_access WHERE origin=?", (SHEETS,)).fetchone()
    if row is None:
        return {"error": {"status": "UNAUTHENTICATED"}}, 401
    scopes, expires = row
    if expires <= time.time():
        return {"error": {"status": "UNAUTHENTICATED"}}, 401
    needed = SHEETS_WRITE_SCOPES if write else SHEETS_READ_SCOPES
    if not needed & set(scopes.split()):
        return {"error": {"status": "PERMISSION_DENIED"}}, 403
    return None


def sheets_metadata(db, url):
    query = parse_qs(url.query, keep_blank_values=True)
    if query != {"fields": ["sheets(properties(title,gridProperties(rowCount,columnCount)))"]}:
        return {}, 400
    error = sheets_access_error(db, write=False)
    if error:
        return error
    return {"sheets": [{"properties": {"title": sheet, "gridProperties": {
        "rowCount": height, "columnCount": width}}}
        for sheet, height, width in db.execute("SELECT sheet,height,width FROM sheets_grids")]}, 200


def sheets_get(db, url, encoded):
    query = parse_qs(url.query, keep_blank_values=True)
    if query != {"majorDimension": ["ROWS"], "valueRenderOption": ["UNFORMATTED_VALUE"]}:
        return {}, 400
    error = sheets_access_error(db, write=False)
    if error:
        return error
    match = re.fullmatch(r"'([A-Za-z]+)'!A([1-9][0-9]{0,8}):([A-Z]{1,4})([1-9][0-9]{0,8})",
                         unquote(encoded))
    if not match:
        return {}, 400
    sheet, first, column, final = match.groups()
    grid = db.execute("SELECT height,width FROM sheets_grids WHERE sheet=?", (sheet,)).fetchone()
    if not grid:
        return {"error": {"status": "NOT_FOUND"}}, 404
    start, end = int(first), int(final)
    width = 0
    for letter in column:
        width = width * 26 + ord(letter) - 64
    if not start <= end <= grid[0] or end - start >= reference.PAGE_SIZE or width != grid[1]:
        return {}, 400
    # Allocate through the last populated coordinate only. JSON preserves
    # the distinction between false and numeric zero in SQLite.
    rows = []
    for pos, col, raw in db.execute("""SELECT pos,col,payload FROM sheets_cells
            WHERE sheet=? AND pos BETWEEN ? AND ? ORDER BY pos,col""", (sheet, start, end)):
        cell = json.loads(raw)
        if not 1 <= col <= width:
            return {}, 400
        if cell == "":
            continue
        while len(rows) <= pos - start:
            rows.append([])
        rows[-1].extend([""] * (col - len(rows[-1]) - 1))
        rows[-1].append(cell)
    result = {"range": f"{sheet}!A{start}:{column}{end}", "majorDimension": "ROWS"}
    # Alternate the two valid empty envelopes across adjacent windows.
    if rows or (start - 1) // reference.PAGE_SIZE % 2:
        result["values"] = rows
    return result, 200


def sheets_append(db, url, sheet, body, media, preview):
    """values.append against the double. Quota sheets model Google's
    per-minute quotas: Quota returns 429 + Retry-After for its first two
    non-preview attempts, Flood for every one. Appends carry no
    idempotency key. Every accepted dispatch appends a new row."""
    if media != "application/json":
        return {}, 400
    query = parse_qs(url.query, keep_blank_values=True)
    if query != {"valueInputOption": ["RAW"]}:
        return {}, 400
    data = json.loads(body)
    if not isinstance(data, dict) or set(data) != {"range", "majorDimension", "values"} \
            or data["range"] != sheet or data["majorDimension"] != "ROWS" \
            or not isinstance(data["values"], list) or len(data["values"]) != 1:
        return {}, 400
    values = data["values"][0]
    if not isinstance(values, list) or len(values) != 5 \
            or not all(isinstance(cell, str) and cell for cell in values):
        return {}, 400
    match = SHEETS_MARKER.match(values[4])
    if not match:
        return {}, 400
    error = sheets_access_error(db, write=True)
    if error:
        return error
    if sheet in {"Quota", "Flood"} and not preview:
        attempts = db.execute("SELECT attempts FROM sheets_rate WHERE sheet=?", (sheet,)).fetchone()
        attempts = (attempts[0] if attempts else 0) + 1
        db.execute("INSERT OR REPLACE INTO sheets_rate VALUES (?,?)", (sheet, attempts))
        if sheet == "Flood" or attempts <= 2:
            return {"error": {"status": "RESOURCE_EXHAUSTED"}, "retry_after": retry_delay(db, SHEETS)}, 429
    count, = db.execute("SELECT COALESCE(MAX(pos),0) FROM sheets_cells WHERE sheet=?", (sheet,)).fetchone()
    table_range = f"{sheet}!A1:E{count}" if count else ""
    if not preview:
        record_write(db, SHEETS, "appends", {"sheet": sheet, "values": values})
        db.executemany("INSERT INTO sheets_cells VALUES (?,?,?,?)",
                       [(sheet, count + 1, col, json.dumps(cell)) for col, cell in enumerate(values, 1)])
        db.execute("UPDATE sheets_grids SET height=max(height,?) WHERE sheet=?", (count + 1, sheet))
    count += 1
    return {"spreadsheetId": SHEETS_SPREADSHEET, "tableRange": table_range,
            "updates": {"updatedRange": f"{sheet}!A{count}:E{count}", "updatedRows": 1,
                        "updatedColumns": 5, "updatedCells": 5}}, 200


def stripe_window_delay(db, resource):
    """Count admitted requests in (now - seconds, now]. Rejections don't
    extend the window. The dispatch transaction serializes check and insert."""
    window = db.execute("SELECT capacity,seconds FROM stripe_windows WHERE resource=?", (resource,)).fetchone()
    if not window:
        return None
    capacity, seconds = window
    now = time.time()
    db.execute("DELETE FROM stripe_hits WHERE resource=? AND served<=?", (resource, now - seconds))
    count, oldest = db.execute("SELECT count(*),min(served) FROM stripe_hits WHERE resource=?",
                               (resource,)).fetchone()
    if count >= capacity:
        return math.ceil(oldest + seconds - now)
    db.execute("INSERT INTO stripe_hits VALUES (?,?)", (resource, now))
    return None


def stripe_list(db, url, resource):
    """One Stripe list page against the double: list-object shape,
    starting_after cursor over the seeded test-mode objects, and the
    restricted key's per-resource read scope enforced before any object
    is served. A test can arm a fixed number of failures or enable
    a rolling request limit on a resource."""
    query = parse_qs(url.query, keep_blank_values=True)
    status = query.pop("status", None)
    if status is not None and (resource != "subscriptions" or status != ["all"]):
        return {}, 400
    if set(query) - {"limit", "starting_after"} or any(len(v) != 1 for v in query.values()) \
            or query.get("limit") != [str(reference.PAGE_SIZE)]:
        return {}, 400
    row = db.execute("SELECT scopes FROM stripe_access WHERE origin=?", (STRIPE,)).fetchone()
    if row is None or f"{resource}:read" not in row[0].split():
        return {"error": {"type": "invalid_request_error", "code": "resource_read_scope_missing",
                          "message": f"The restricted key lacks read permission for {resource}"}}, 403
    throttle = db.execute("SELECT remaining FROM stripe_throttle WHERE resource=?", (resource,)).fetchone()
    if throttle and throttle[0] > 0:
        db.execute("UPDATE stripe_throttle SET remaining=? WHERE resource=?", (throttle[0] - 1, resource))
        delay = retry_delay(db, STRIPE)
    else:
        delay = stripe_window_delay(db, resource)
    if delay is not None:
        return {"error": {"type": "rate_limit_error", "code": "rate_limit",
                          "message": "Too many requests"}, "retry_after": delay}, 429
    rows = tuple(db.execute(
        "SELECT payload FROM source_rows WHERE origin=? AND resource=? ORDER BY seq", (STRIPE, resource)))
    omit_canceled = resource == "subscriptions" and status is None

    def build():
        objects = [json.loads(raw) for raw, in rows]
        if omit_canceled:
            objects = [obj for obj in objects if obj.get("status") != "canceled"]
        return objects, hashlib.sha256(json.dumps(objects, sort_keys=True).encode()).hexdigest()

    objects, version = snapshot(db, "stripe", (resource, omit_canceled, rows), build)
    start = 0
    if "starting_after" in query:
        cursor = query["starting_after"][0]
        ids = [obj["id"] for obj in objects]
        if cursor not in ids:
            return {"error": {"type": "invalid_request_error", "code": "resource_missing",
                              "message": f"No such object for starting_after: {cursor}"}}, 400
        start = ids.index(cursor) + 1
    visible = deepcopy(objects[start:start + reference.PAGE_SIZE])
    # The collection version models a snapshot fingerprint of the full
    # ordered collection (Stripe's real list responses carry no such
    # field; this is the double's modeling aid, in the same pattern as
    # GitHub's modeled link_next field). Any change to the collection
    # between pages changes the version, and the adapter refuses a
    # traversal whose version moves.
    return {"object": "list", "data": visible, "has_more": start + len(visible) < len(objects),
            "url": f"/v1/{resource}", "collection_version": version}, 200


def hubspot_access_error(db, scope):
    row = db.execute("SELECT scopes,expires FROM hubspot_access WHERE origin=?", (HUBSPOT,)).fetchone()
    if row is None:
        return {"status": "error", "message": "Authentication credentials not found",
                "correlationId": "fixture"}, 401
    scopes, expires = row
    if expires <= time.time():
        return {"status": "error", "message": "The access token expired",
                "correlationId": "fixture"}, 401
    if scope not in scopes.split():
        return {"status": "error", "message": f"Missing scope {scope}",
                "correlationId": "fixture"}, 403
    return None


def hubspot_throttled(db, resource):
    row = db.execute("SELECT remaining FROM hubspot_rate WHERE resource=?", (resource,)).fetchone()
    if row and row[0] > 0:
        db.execute("UPDATE hubspot_rate SET remaining=? WHERE resource=?", (row[0] - 1, resource))
        return True
    return False


def hubspot_universe(db, resource):
    """The double's contact/company objects: the seeded source rows
    merged with the batch-upsert effects. An upsert is keyed on email,
    so one object per email survives — the effect's object replaces
    every seeded object carrying that email — ordered by numeric id."""
    objects = [json.loads(raw) for (raw,) in db.execute(
        "SELECT payload FROM source_rows WHERE origin=? AND resource=? ORDER BY seq", (HUBSPOT, resource))]
    if resource != "contacts":
        return sorted(objects, key=lambda obj: int(obj["id"]))
    effects, history = {}, {}
    epoch = (datetime.min.replace(tzinfo=timezone.utc), "")
    for rowid, raw in db.execute("SELECT rowid, payload FROM effects WHERE origin=? "
                                 "AND resource='contacts' ORDER BY rowid", (HUBSPOT,)):
        saved = json.loads(raw)
        # The binding history: every marker ever bound for the email,
        # in binding order, each with the digest of the payload it
        # was bound to (email and names, independent of the vendor clock).
        # Modeled aid (HubSpot objects carry no such field): without
        # it the search could expose only the current marker, and a
        # historical binding's replay could never be distinguished
        # from a new occurrence — or from the same key carrying a
        # different payload than the one it was bound to.
        history.setdefault(saved["email"], []).append(
            {"marker": saved["properties"]["errand_effect"],
             "payload": hubspot_payload_digest(saved["properties"]),
             "stamp": saved["properties"]["hs_lastmodifieddate"]})
        # Several effects can share an email (one per business key);
        # the merged universe exposes the latest occurrence, chosen
        # deterministically by parsed instant, then by ledger
        # insertion order (rowid) — the most recently bound key at
        # the winning instant is the visible one, so its replay is
        # acknowledged from search. Never raw string comparison or
        # marker-hash order.
        stamp = hubspot_stamp_key(saved["properties"]["hs_lastmodifieddate"]) or epoch
        prior = effects.get(saved["email"])
        if prior is not None and (prior[0], prior[1]) >= (stamp, rowid):
            continue
        effects[saved["email"]] = (stamp, rowid,
                                   {"id": saved["id"], "properties": saved["properties"],
                                    "createdAt": saved["properties"]["hs_lastmodifieddate"],
                                    "updatedAt": saved["properties"]["hs_lastmodifieddate"],
                                    "archived": False})
    merged = [obj for obj in objects if obj["properties"]["email"] not in effects]
    for entry in effects.values():
        obj = entry[2]
        obj["errand_effect_history"] = history[obj["properties"]["email"]]
        merged.append(obj)
    return sorted(merged, key=lambda obj: int(obj["id"]))


def hubspot_page(db, objects, after):
    start = 0
    if after is not None:
        ids = [obj["id"] for obj in objects]
        if after not in ids:
            return None
        start = ids.index(after) + 1
    visible = deepcopy(objects[start:start + reference.PAGE_SIZE])
    result = {"results": visible}
    if start + len(visible) < len(objects):
        result["paging"] = {"next": {"after": visible[-1]["id"]}}
    return result


def hubspot_list(db, url, resource):
    query = parse_qs(url.query, keep_blank_values=True)
    if set(query) - {"limit", "after", "properties"} or any(len(v) != 1 for v in query.values()) \
            or query.get("limit") != [str(reference.PAGE_SIZE)]:
        return {}, 400
    properties = HUBSPOT_CONTACT_PROPERTIES if resource == "contacts" else HUBSPOT_COMPANY_PROPERTIES
    if (resource == "contacts" or "properties" in query) and query.get("properties") != [",".join(properties)]:
        return {}, 400
    error = hubspot_access_error(db, f"crm.objects.{resource}.read")
    if error:
        return error
    if hubspot_throttled(db, resource):
        return {"status": "error", "message": "Rate limit exceeded", "retry_after": retry_delay(db, HUBSPOT)}, 429
    universe = hubspot_universe(db, resource)
    result = hubspot_page(db, universe, query.get("after", [None])[0])
    if result is None:
        return {"status": "error", "message": "Invalid after cursor", "correlationId": "fixture"}, 400
    # The collection version models a snapshot fingerprint of the full
    # ordered collection (HubSpot's real list responses carry no such
    # field; this is the double's modeling aid, in the same pattern as
    # Stripe's collection_version in C-04). Any change to the
    # collection between pages changes the version.
    result["collection_version"] = hashlib.sha256(
        json.dumps(universe, sort_keys=True).encode()).hexdigest()
    return result, 200


def hubspot_snapshot(objects):
    """Bind both filtered and full searches to the same ordered collection."""
    members = [{"id": obj["id"], "email": obj["properties"]["email"],
                "hash": hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()}
               for obj in objects]
    return members, hashlib.sha256(json.dumps(members).encode()).hexdigest()


def hubspot_search(db, body, media):
    """POST /crm/v3/objects/contacts/search against the double. The
    declared total counts the whole merged universe, but paging stops
    at the modeled search ceiling (HubSpot's published 10,000-result
    limit): beyond it the remaining objects are simply unreachable,
    which is why the adapter cannot reconcile an over-limit total in
    full and falls back to per-email filtered searches for a write."""
    if media != "application/json":
        return {}, 400
    data = json.loads(body)
    groups = data.get("filterGroups") if isinstance(data, dict) else None
    email = None
    if groups == []:
        pass
    elif isinstance(groups, list) and len(groups) == 1 and isinstance(groups[0], dict) \
            and set(groups[0]) == {"filters"} and isinstance(groups[0]["filters"], list) \
            and len(groups[0]["filters"]) == 1 and isinstance(groups[0]["filters"][0], dict) \
            and set(groups[0]["filters"][0]) == {"propertyName", "operator", "value"} \
            and groups[0]["filters"][0]["propertyName"] == "email" \
            and groups[0]["filters"][0]["operator"] == "EQ" \
            and isinstance(groups[0]["filters"][0]["value"], str):
        email = groups[0]["filters"][0]["value"]
    else:
        return {}, 400
    if not isinstance(data, dict) or not set(data) <= {"filterGroups", "properties", "limit", "after"} \
            or data.get("limit") != reference.PAGE_SIZE \
            or data.get("properties") != list(HUBSPOT_CONTACT_PROPERTIES) \
            or ("after" in data and not isinstance(data["after"], str)):
        return {}, 400
    error = hubspot_access_error(db, "crm.objects.contacts.read")
    if error:
        return error
    if hubspot_throttled(db, "search"):
        return {"status": "error", "message": "Rate limit exceeded", "retry_after": retry_delay(db, HUBSPOT)}, 429
    rows = tuple(db.execute(
        "SELECT payload FROM source_rows WHERE origin=? AND resource='contacts' ORDER BY seq", (HUBSPOT,)))
    effects = tuple(db.execute(
        "SELECT rowid,payload FROM effects WHERE origin=? AND resource='contacts' ORDER BY rowid", (HUBSPOT,)))

    def build():
        objects = hubspot_universe(db, "contacts")
        members, version = hubspot_snapshot(objects)
        matched = objects if email is None else [obj for obj in objects if obj["properties"]["email"] == email]
        digest = hashlib.sha256(json.dumps(matched, sort_keys=True).encode()).hexdigest()
        return matched, members, version, digest

    # Modeled snapshot binding for search: the response carries the
    # per-object hashes of the FULL universe (before filtering), and
    # the collection version is the hash of that member list. A
    # filtered and an unfiltered search over the same state share
    # one version, and the adapter can verify that every object it
    # accumulated is a member of the pinned snapshot — a stale
    # object under a genuine version is not.
    universe, collection_members, collection_version, digest = snapshot(
        db, "search", (rows, effects, email), build)
    limit, = db.execute("SELECT value FROM hubspot_meta WHERE key='search_limit'").fetchone()
    reachable = universe[:int(limit)]
    result = hubspot_page(db, reachable, data.get("after"))
    if result is None:
        return {"status": "error", "message": "Invalid after cursor", "correlationId": "fixture"}, 400
    result["total"] = len(universe)
    result["collection_version"] = collection_version
    result["collection_members"] = [member.copy() for member in collection_members]
    # A second modeled fingerprint, over the MATCHED result set
    # (after filtering, before the ceiling truncation): the adapter
    # recomputes it over the objects it accumulated, so a response
    # serving stale objects under the genuine collection version is
    # still caught — for filtered searches too, whose accumulated
    # set is not the whole collection.
    result["result_version"] = digest
    if len(universe) > int(limit):
        # Modeled aid (HubSpot's real responses carry no such field):
        # marks that paging stopped at the search ceiling, so the
        # adapter can tell an unreconcilable traversal from data.
        result["search_capped"] = True
    return result, 200


def hubspot_write_stamp():
    """The double's UTC clock, independent of the sync's source rows."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def hubspot_upsert(db, body, media, preview):
    """POST /crm/v3/objects/contacts/batch/upsert against the double:
    inputs keyed on email via idProperty. The errand_effect marker is
    the ledger key (a repeat with a changed payload is a conflict);
    previews validate and report the would-be ids without landing an
    effect. Rate limiting is modeled only when a test arms it."""
    if media != "application/json":
        return {}, 400
    data = json.loads(body)
    if not isinstance(data, dict) or set(data) != {"inputs", "errand_collection_version"} \
            or not isinstance(data["inputs"], list) or not data["inputs"]:
        return {}, 400
    for item in data["inputs"]:
        props = item.get("properties") if isinstance(item, dict) else None
        if not isinstance(item, dict) or not {"idProperty", "id", "properties"} <= set(item) \
                <= {"idProperty", "id", "properties", "errand_require_existing"} \
                or ("errand_require_existing" in item and item["errand_require_existing"] is not True) \
                or item["idProperty"] != "email" or not isinstance(props, dict) \
                or set(props) != set(HUBSPOT_CONTACT_DATA) | {"errand_effect"} \
                or not all(isinstance(v, str) for v in props.values()) \
                or not props["email"] or "@" not in props["email"] \
                or not re.fullmatch(r"[0-9a-f]{64}", props["errand_effect"]):
            return {}, 400
    error = hubspot_access_error(db, "crm.objects.contacts.write")
    if error:
        return error
    if hubspot_throttled(db, "upsert"):
        return {"status": "error", "message": "Rate limit exceeded", "retry_after": retry_delay(db, HUBSPOT)}, 429
    universe = hubspot_universe(db, "contacts")
    # Filtered searches only validate the target emails. Rank those
    # contacts, but keep the full collection for allocating new IDs.
    targets = {item["properties"]["email"] for item in data["inputs"]}
    by_email = hubspot_contacts_by_email(obj for obj in universe if obj["properties"]["email"] in targets)
    # Validate the whole batch against the marker ledger before any
    # insert: a conflict on a later input must not leave earlier
    # inputs of the same call committed.
    write_stamp = hubspot_write_stamp()
    seen_inputs, seen_emails = {}, {}
    for item in data["inputs"]:
        props = item["properties"]
        # Inputs are also validated against each other: one marker
        # carrying two different occurrences inside a single call is
        # a conflict, caught here — before any insert — not by the
        # insertion pass re-reading its own writes. The same holds
        # for one email carrying two different occurrences: the
        # batch upsert commits one occurrence per email, so two is
        # a conflict however the markers differ.
        previous = seen_inputs.setdefault(props["errand_effect"], (props["email"], props))
        if previous != (props["email"], props):
            return {"status": "error", "message": "Conflicting effect for this key"}, 409
        previous_email = seen_emails.setdefault(props["email"], (props["errand_effect"], props))
        if previous_email != (props["errand_effect"], props):
            return {"status": "error", "message": "Conflicting occurrences for this email"}, 409
        prior = db.execute("SELECT payload FROM effects WHERE origin=? AND resource='contacts' "
                           "AND business_key=?", (HUBSPOT, "marker:" + props["errand_effect"])).fetchone()
        if item.get("errand_require_existing") is True and not prior:
            # A ride-along row asserts a binding the caller's search
            # already proved. If it is not in the ledger now, it
            # vanished after the search: refuse the whole call
            # rather than silently recreating it as a new effect.
            return {"status": "error", "message": "Required binding missing for this key"}, 409
        current = by_email.get(props["email"])
        if prior:
            offered = hubspot_payload(props)
            saved = json.loads(prior[0])
            if saved["email"] != props["email"] \
                    or saved["properties"]["errand_effect"] != props["errand_effect"] \
                    or hubspot_payload(saved["properties"]) != offered:
                return {"status": "error", "message": "Conflicting effect for this key"}, 409
            # An exact replay is a replay only while its occurrence
            # is still what the destination holds: if a strictly
            # newer differing occurrence has superseded it since the
            # caller's search, the batch must not be acknowledged
            # (and its other inputs must not commit) under a receipt
            # whose data is no longer in place.
            if current is None or hubspot_payload(current["properties"]) != offered:
                return {"status": "error", "message": "Superseded effect for this key"}, 409
        elif current and hubspot_stamp_key(write_stamp) < hubspot_stamp_key(current["updatedAt"]):
            # A backwards clock could leave this binding hidden behind
            # an earlier write in the double's time-ordered history.
            return {"status": "error", "message": "Contact clock moved backwards"}, 409
    # Modeled precondition, as in the Airtable double. The adapter
    # compared source time with the contact it saw. Refuse any change
    # since that comparison before committing even the first input.
    _, version = hubspot_snapshot(universe)
    if data["errand_collection_version"] != version:
        return {"status": "error", "message": "Contact collection changed"}, 409
    next_id = max([int(obj["id"]) for obj in universe], default=0)
    results = []
    for item in data["inputs"]:
        props = item["properties"]
        key = "marker:" + props["errand_effect"]
        prior = db.execute("SELECT payload FROM effects WHERE origin=? AND resource='contacts' "
                           "AND business_key=?", (HUBSPOT, key)).fetchone()
        if prior:
            assigned = json.loads(prior[0])["id"]
            # Revalidation of a binding never advances the contact's clock.
            stamp = by_email[props["email"]]["properties"]["hs_lastmodifieddate"]
        else:
            stamp = write_stamp
            existing = by_email.get(props["email"])
            if existing is not None:
                assigned = existing["id"]
            else:
                next_id += 1
                assigned = str(next_id)
            payload = {"id": assigned, "email": props["email"],
                       "properties": dict(props, hs_lastmodifieddate=stamp)}
            if not preview:
                db.execute("INSERT INTO effects VALUES (?,?,?,?)",
                           (HUBSPOT, "contacts", key, json.dumps(payload, sort_keys=True)))
            by_email[props["email"]] = payload
        results.append({"id": assigned, "properties": dict(props, hs_lastmodifieddate=stamp),
                        "updatedAt": stamp})
    return {"status": "COMPLETE", "results": results}, 201


def airtable_access_error(db, scope):
    row = db.execute("SELECT scopes FROM airtable_access WHERE origin=?", (AIRTABLE,)).fetchone()
    if row is None or not isinstance(row[0], str):
        # A missing row, or a malformed grant whose scopes are not
        # text at all (NULL, a number), is an authentication failure
        # — refused cleanly, never a crash that would roll back the
        # id reservations made before this check.
        return {"error": {"type": "AUTHENTICATION_REQUIRED",
                          "message": "An authentication token is required"}}, 401
    if scope not in row[0].split():
        return {"error": {"type": "INVALID_PERMISSIONS",
                          "message": f"The token lacks the {scope} scope"}}, 403
    return None


def airtable_throttled(db, resource):
    row = db.execute("SELECT remaining FROM airtable_rate WHERE resource=?", (resource,)).fetchone()
    if row and row[0] > 0:
        db.execute("UPDATE airtable_rate SET remaining=? WHERE resource=?", (row[0] - 1, resource))
        return True
    return False


def airtable_retry_after(db):
    """The Retry-After the armed rate limit answers with, in
    seconds: 1 by default, modeled up to the vendor's documented
    30-second cooldown by a test that arms the meta row."""
    row = db.execute("SELECT value FROM airtable_meta WHERE key='retry_after'").fetchone()
    try:
        return max(1, int(row[0])) if row else 1
    except (TypeError, ValueError):
        return 1


def airtable_created():
    """Assign creation time independently of the caller's business data."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def airtable_universe(db):
    # Mutable table contents are authoritative. The effects log is
    # audit data only and cannot restore an edited or deleted record.
    rows = tuple(db.execute(
        "SELECT payload FROM source_rows WHERE origin=? AND resource='records' ORDER BY seq",
        (AIRTABLE,)))
    return snapshot(db, "airtable", rows, lambda: [json.loads(raw) for raw, in rows])


def airtable_usable_id(value):
    """An id the reservation table can actually store: a non-empty
    string that encodes as UTF-8 (an id carrying unpaired surrogates
    cannot be persisted, and must be skipped rather than taking the
    whole reservation batch down with it)."""
    if not isinstance(value, str) or not value:
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return value


def airtable_reserve_raw(db):
    """Reserve every id recoverable from the raw stored payloads —
    the seeded source rows and the ledger effects — before the
    universe is reconstructed. Reconstruction itself can fail on a
    malformed record (one missing its fields); the ids of its valid
    siblings must already be reserved by then, so a later cleanup
    of the malformed collection can never free them for reuse."""
    # Decode BLOBs individually so even invalid UTF-8 cannot prevent
    # reservation of valid siblings. Cache only parsing, never the fact
    # of reservation: repeat the inserts even after a rollback or edit.
    rows = tuple(db.execute(
        "SELECT CAST(payload AS BLOB) FROM source_rows WHERE origin=? AND resource='records'", (AIRTABLE,)))
    rows += tuple(db.execute(
        "SELECT CAST(payload AS BLOB) FROM effects WHERE origin=? AND resource='records'", (AIRTABLE,)))

    def recover():
        ids = []
        for raw, in rows:
            try:
                payload = json.loads(raw)
            except (TypeError, ValueError, RecursionError):
                continue
            if isinstance(payload, dict):
                usable = airtable_usable_id(payload.get("id"))
                if usable:
                    ids.append((usable,))
        return ids

    db.executemany("INSERT OR IGNORE INTO airtable_seen_ids VALUES (?)",
                   snapshot(db, "raw_ids", rows, recover))


def airtable_observe_ids(db, records):
    """Reserve every id in the given records, durably: each is
    written to airtable_seen_ids (string comparison only, so ids of
    any length are reserved exactly), and the numeric high-water
    mark advances past every bounded suffix. Called whenever the
    double serves or judges a collection — before any check in the
    call can refuse it — so an id that has ever been visible can
    never be reassigned, even if its record is deleted before the
    next write."""
    # Reservation is per record and defensive: a malformed sibling
    # (a record with no usable id at all) must not stop the valid
    # records' ids from being reserved — the malformed record is
    # rejected by validation elsewhere, but the ids that ARE
    # recoverable are reserved first.
    ids = [usable for record in records if isinstance(record, dict)
           for usable in [airtable_usable_id(record.get("id"))] if usable]
    db.executemany("INSERT OR IGNORE INTO airtable_seen_ids VALUES (?)",
                   [(record_id,) for record_id in ids])
    stored, = db.execute("SELECT value FROM airtable_meta WHERE key='next_suffix'").fetchone()
    suffixes = [int(record_id[3:]) for record_id in ids
                if record_id.startswith("rec") and record_id[3:].isdecimal()
                and len(record_id[3:]) <= 18]
    high = max([int(stored) - 1] + suffixes)
    if high + 1 != int(stored):
        db.execute("UPDATE airtable_meta SET value=? WHERE key='next_suffix'", (str(high + 1),))
    return high


def airtable_list(db, url):
    """GET /v0/{base}/{table} against the double: offset pagination
    (pageSize + opaque offset), the PAT's per-base scopes enforced
    before any record is served, and the base rate limit (5 requests
    per second per base, published) modeled only when a test arms it.
    An offset issued under an older epoch is expired: HTTP 422
    LIST_RECORDS_ITERATOR_NOT_AVAILABLE, and the caller restarts the traversal."""
    query = parse_qs(url.query, keep_blank_values=True)
    if set(query) - {"pageSize", "offset"} or any(len(v) != 1 for v in query.values()) \
            or query.get("pageSize") != [str(reference.PAGE_SIZE)]:
        return {}, 400
    # Reserve the collection's ids before the access and throttling
    # checks, exactly as in the upsert: a refused call (401, 403, or
    # 429) must still record every id that has entered the
    # destination, so a since-deleted record's id is never
    # reassigned on a later retry. The raw reservation runs first,
    # so even a collection whose reconstruction would fail on a
    # malformed record has its recoverable ids reserved.
    airtable_reserve_raw(db)
    records = airtable_universe(db)
    airtable_observe_ids(db, records)
    error = airtable_access_error(db, "data.records:read")
    if error:
        return error
    if airtable_throttled(db, "list"):
        return {"error": {"type": "RATE_LIMIT_REACHED", "message": "Rate limit reached"},
                "retry_after": airtable_retry_after(db)}, 429
    epoch, = db.execute("SELECT value FROM airtable_meta WHERE key='offset_epoch'").fetchone()
    start = 0
    if "offset" in query:
        parts = query["offset"][0].split(":")
        if len(parts) != 2 or not parts[0].isascii() or not parts[0].isdecimal() \
                or not parts[1].isascii() or not parts[1].isdecimal():
            return {}, 400
        if int(parts[0]) != int(epoch):
            return {"error": {"type": "LIST_RECORDS_ITERATOR_NOT_AVAILABLE",
                              "message": "The offset has expired"}}, 422
        start = int(parts[1])
        if start <= 0 or start > len(records) or start % reference.PAGE_SIZE:
            return {}, 400
    visible = deepcopy(records[start:start + reference.PAGE_SIZE])
    result = {"records": visible}
    if start + len(visible) < len(records):
        result["offset"] = f"{epoch}:{start + len(visible)}"
        expire, = db.execute("SELECT value FROM airtable_meta WHERE key='expire_next'").fetchone()
        if int(expire) > 0:
            # The offset just issued expires before it can be used:
            # every outstanding offset (this one included) is stale.
            db.execute("UPDATE airtable_meta SET value=? WHERE key='expire_next'",
                       (str(int(expire) - 1),))
            db.execute("UPDATE airtable_meta SET value=? WHERE key='offset_epoch'",
                       (str(int(epoch) + 1),))
    return result, 200


def airtable_upsert(db, body, media, preview):
    """Merge on Email. The marker is ordinary text to the destination."""
    if media != "application/json":
        return {}, 400
    data = json.loads(body)
    if not isinstance(data, dict) or set(data) != {"performUpsert", "records"} \
            or data["performUpsert"] != {"fieldsToMergeOn": [AIRTABLE_KEY_FIELD]} \
            or not isinstance(data["records"], list) or not data["records"] \
            or len(data["records"]) > 10:
        return {}, 400
    for item in data["records"]:
        fields = item.get("fields") if isinstance(item, dict) else None
        if not isinstance(item, dict) or set(item) != {"fields"} \
                or not isinstance(fields, dict) \
                or set(fields) != AIRTABLE_FIELDS | {"ErrandEffect"} \
                or not all(isinstance(v, str) and v for v in fields.values()) \
                or "@" not in fields["Email"] or hubspot_stamp_key(fields["Updated"]) is None \
                or not re.fullmatch(r"[0-9a-f]{64}", fields["ErrandEffect"]):
            return {}, 400
    # Reserve the collection's ids before anything else in this
    # call can refuse it — access, throttling, or any validation:
    # the allocator must record every id that has ever entered the
    # destination, even on a refused call, so a since-deleted
    # record's id is never available for reassignment on a retry.
    # The raw reservation runs first, so even a collection whose
    # reconstruction would fail on a malformed record has its
    # recoverable ids reserved.
    airtable_reserve_raw(db)
    universe = airtable_universe(db)
    airtable_observe_ids(db, universe)
    error = airtable_access_error(db, "data.records:write")
    if error:
        return error
    if airtable_throttled(db, "upsert"):
        return {"error": {"type": "RATE_LIMIT_REACHED", "message": "Rate limit reached"},
                "retry_after": airtable_retry_after(db)}, 429
    by_email = {}
    for record in universe:
        by_email.setdefault(record["fields"].get("Email"), []).append(record)
    emails = [item["fields"]["Email"] for item in data["records"]]
    if len(set(emails)) != len(emails) or any(len(by_email.get(email, [])) > 1 for email in emails):
        return {"error": {"type": "INVALID_MULTIPLE_MATCHES",
                          "message": "Multiple records match the upsert key field"}}, 422

    next_suffix = int(db.execute("SELECT value FROM airtable_meta WHERE key='next_suffix'").fetchone()[0])
    taken = {row[0] for row in db.execute("SELECT id FROM airtable_seen_ids")}
    seq, = db.execute("SELECT coalesce(max(seq),0) FROM source_rows WHERE origin=? AND resource='records'",
                      (AIRTABLE,)).fetchone()
    results, created_ids, updated_ids = [], [], []
    for item in data["records"]:
        fields = item["fields"]
        matches = by_email.get(fields["Email"])
        if matches:
            record = dict(matches[0], fields=fields)
            updated_ids.append(record["id"])
        else:
            while f"rec{next_suffix}" in taken:
                next_suffix += 1
            record = {"id": f"rec{next_suffix}", "createdTime": airtable_created(), "fields": fields}
            next_suffix += 1
            created_ids.append(record["id"])
        results.append(record)
        if preview:
            continue
        payload = json.dumps(record, sort_keys=True)
        if matches:
            db.execute("""UPDATE source_rows SET payload=? WHERE origin=? AND resource='records'
                          AND json_extract(payload,'$.id')=?""", (payload, AIRTABLE, record["id"]))
        else:
            seq += 1
            db.execute("INSERT INTO source_rows VALUES (?,?,?,?)", (AIRTABLE, "records", seq, payload))
        # Log every write, including a repeated marker, so the double
        # cannot conceal a redundant PATCH behind a uniqueness check.
        db.execute("""INSERT INTO effects SELECT ?, 'records', 'write:' || (coalesce(max(rowid),0)+1), ?
                      FROM effects""", (AIRTABLE, payload))
    if not preview:
        db.execute("UPDATE airtable_meta SET value=? WHERE key='next_suffix'", (str(next_suffix),))
    # The vendor's upsert reply also names the created and updated
    # record ids in their own arrays; the adapter verifies them
    # against the records and its own traversal.
    return {"records": results, "createdRecords": created_ids,
            "updatedRecords": updated_ids}, 200


def serve(handler, path, host):
    url = urlsplit(handler.path)
    method = handler.command
    retry_after = None
    preview = int(handler.headers.get("X-Fixture-Preview") == "1")
    media = handler.headers.get("Content-Type")
    key = handler.headers.get("Idempotency-Key")
    body = handler.rfile.read(int(handler.headers.get("Content-Length", 0))).decode()
    with connection(path, factory=FixtureConnection) as db:
        db.execute("BEGIN IMMEDIATE")
        db.snapshots = vars(handler.server).setdefault("_fixture_snapshots", {})
        if not handler.authenticated(db, host):
            return handler.reply({}, 403)
        request = db.execute("INSERT INTO requests VALUES (?,?,?,?,?)", (host, method, handler.path, body, preview))
        db.execute("INSERT INTO wire_headers VALUES (?,?,?)", (request.lastrowid, media, key))
        if host == AIRTABLE:
            # Reserve the collection's ids BEFORE the savepoint, so
            # they survive a dispatch failure.
            airtable_reserve_raw(db)
        # Every dispatch runs under a savepoint the exception
        # boundary below can roll back to: a failure mid-dispatch
        # (including an operational error mid-insert, for any host)
        # must not commit a partial batch, while work done before
        # the savepoint (the request record, and Airtable's id
        # reservations) stays durable.
        db.execute("SAVEPOINT dispatch")
        try:
            comment = re.fullmatch(re.escape(GITHUB_REPO) + r"/issues/(\d+)/comments", url.path)
            sheets_get_match = re.fullmatch(r"/v4/spreadsheets/" + re.escape(SHEETS_SPREADSHEET)
                                            + r"/values/([^/]+)", url.path)
            sheets_append_match = re.fullmatch(r"/v4/spreadsheets/" + re.escape(SHEETS_SPREADSHEET)
                                               + r"/values/([A-Za-z]+):append", url.path)
            if host == GITHUB and (refusal := github_refusal(db, method)):
                status, message, retry_after = refusal
                result = {"message": message}
            elif host == AIRTABLE and method == "GET" and url.path == AIRTABLE_PATH:
                result, status = airtable_list(db, url)
            elif host == AIRTABLE and method == "PATCH" and url.path == AIRTABLE_PATH:
                result, status = airtable_upsert(db, body, media, preview)
            elif host == GITHUB and method == "GET" and url.path == GITHUB_REPO + "/issues":
                result, status = github_list(db, url, github_issues(db))
            elif host == GITHUB and method == "GET" and comment:
                result, status = github_list(db, url, github_comments(db, int(comment.group(1))))
            elif host == GITHUB and method == "POST" and (url.path == GITHUB_REPO + "/issues" or comment):
                result, status = github_effect(db, url, body, media, preview)
            elif host == SLACK and method == "GET" and url.path == "/api/conversations.history":
                result, status = slack_history(db, url)
            elif host == SLACK and method == "POST" and url.path == "/api/chat.postMessage":
                result, status = slack_post(db, body, media, preview)
            elif host == STRIPE and method == "GET" and url.path[4:] in STRIPE_READ_RESOURCES \
                    and url.path.startswith("/v1/"):
                result, status = stripe_list(db, url, url.path[4:])
            elif host == HUBSPOT and method == "GET" and url.path in {"/crm/v3/objects/contacts",
                                                                      "/crm/v3/objects/companies"}:
                result, status = hubspot_list(db, url, url.path.rsplit("/", 1)[1])
            elif host == HUBSPOT and method == "POST" and url.path == "/crm/v3/objects/contacts/search":
                result, status = hubspot_search(db, body, media)
            elif host == HUBSPOT and method == "POST" \
                    and url.path == "/crm/v3/objects/contacts/batch/upsert":
                result, status = hubspot_upsert(db, body, media, preview)
            elif host == SHEETS and method == "GET" and url.path == f"/v4/spreadsheets/{SHEETS_SPREADSHEET}":
                result, status = sheets_metadata(db, url)
            elif host == SHEETS and method == "GET" and sheets_get_match:
                result, status = sheets_get(db, url, sheets_get_match.group(1))
            elif host == SHEETS and method == "POST" and sheets_append_match:
                result, status = sheets_append(db, url, sheets_append_match.group(1), body, media, preview)
            elif method == "GET" and ((host == REST and url.path in {"/contacts", "/changes", "/invoices"})
                                    or (host == SLACK and url.path == "/api/users.list")):
                result, status = page(db, host, url.path, parse_qs(url.query, keep_blank_values=True))
            elif method == "POST" and (host, handler.path) in {(REST, "/hooks/contacts"), (STRIPE, "/v1/invoiceitems")}:
                result, status = record_effect(db, host, body, media, key, preview)
            else:
                result, status = {}, 403
        except (KeyError, TypeError, ValueError, OverflowError, RecursionError, sqlite3.OperationalError):
            # RecursionError: a pathologically nested stored payload
            # exhausts the parser during reconstruction.
            # OperationalError: a stored TEXT payload holding invalid
            # UTF-8 fails SQLite's own decoding during reconstruction.
            # Either way the request refuses with 400 and the
            # transaction still commits, so the id reservations made
            # before reconstruction (the raw reservation runs first)
            # stay durable. The dispatch first rolls back to its
            # savepoint: an operational error raised mid-insert must
            # not commit the earlier inserts of the same call — only
            # the pre-savepoint work (the request record, and
            # Airtable's reservations) survives.
            db.execute("ROLLBACK TO SAVEPOINT dispatch")
            result, status = {}, 400
        db.execute("RELEASE SAVEPOINT dispatch")
    if status == 429 and host != GITHUB:
        retry_after = result.get("retry_after", 1)
    if retry_after is not None:
        # GitHub can supply the header on either 403 or 429. Its JSON
        # error body carries only the vendor message.
        raw = json.dumps(result).encode()
        handler.send_response(status)
        handler.send_header("Retry-After", str(retry_after))
        handler.end_headers()
        handler.wfile.write(raw)
        return
    handler.reply(result, status)
