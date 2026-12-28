"""Local HTTP peers for B-06. Only the broker has the vault and the numeric socket pin."""
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
import time
from urllib.parse import parse_qs, unquote, urlsplit

from database import connection
import reference_connectors as reference
from sandbox_connectors import (AIRTABLE, AIRTABLE_BASE, AIRTABLE_FIELDS, AIRTABLE_KEY_FIELD,
                                AIRTABLE_PATH, AIRTABLE_TABLE, AIRTABLE_TRAVERSAL_LIMIT,
                                airtable_payload_digest,
                                GITHUB, GITHUB_REPO, HUBSPOT, HUBSPOT_COMPANY_PROPERTIES,
                                HUBSPOT_CONTACT_PROPERTIES, hubspot_contacts_by_email, hubspot_stamp_key,
                                REST, SHEETS, SHEETS_READ_SCOPES,
                                SHEETS_SPREADSHEET, SHEETS_TARGETS, SHEETS_WRITE_SCOPES,
                                SLACK, STRIPE, STRIPE_READ_RESOURCES, SLACK_CHANNELS,
                                SLACK_DIRECTORY_SCOPES, SLACK_HISTORY_SCOPES, SLACK_JOINED_CHANNELS,
                                SLACK_POST_SCOPES, valid_contact, wire_key)

MARKER = re.compile(r"\n<!-- errand-effect:([0-9a-f]{64}) -->$")
SHEETS_MARKER = re.compile(r"^errand-effect:([0-9a-f]{64})$")


def initialize(path):
    with connection(path) as db:
        db.executescript(reference.SCHEMA)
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
        db.execute("CREATE TABLE IF NOT EXISTS airtable_bindings(marker PRIMARY KEY, email, digest)")
        db.execute("CREATE TABLE IF NOT EXISTS airtable_replaced(business_key PRIMARY KEY, digest)")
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


def github_issues(db):
    rows = [json.loads(raw) for (raw,) in db.execute(
        "SELECT payload FROM source_rows WHERE origin=? AND resource='issues' ORDER BY seq", (GITHUB,))]
    rows += [json.loads(raw) for (raw,) in db.execute(
        "SELECT payload FROM effects WHERE origin=? AND resource='issues'", (GITHUB,))]
    return sorted(rows, key=lambda row: row["number"])


def github_list(db, url, items):
    query = parse_qs(url.query, keep_blank_values=True)
    if set(query) != {"per_page", "page"} or any(len(v) != 1 for v in query.values()):
        return {}, 400
    per_page, page = query["per_page"][0], query["page"][0]
    if per_page != str(reference.PAGE_SIZE) or not page.isascii() or not page.isdecimal() or int(page) < 1:
        return {}, 400
    start = (int(page) - 1) * reference.PAGE_SIZE
    visible = items[start:start + reference.PAGE_SIZE]
    nxt = f"page:{int(page) + 1}" if start + len(visible) < len(items) else ""
    return {"items": visible, "total_count": len(items), "link_next": nxt}, 200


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
        key = "marker:" + match.group(1)
        prior = db.execute("SELECT payload FROM effects WHERE origin=? AND resource='issues' AND business_key=?",
                           (GITHUB, key)).fetchone()
        if prior:
            saved = json.loads(prior[0])
            if saved["title"] != title or saved["body"] != text:
                return {"error": "idempotency_conflict"}, 409
            return saved, 200
        number = max([row["number"] for row in github_issues(db)], default=0) + 1
        created = {"number": number, "title": title, "body": text, "state": "open",
                   "updated_at": "2026-01-06T00:00:00Z"}
        if not preview:
            db.execute("INSERT INTO effects VALUES (?,?,?,?)",
                       (GITHUB, "issues", key, json.dumps(created, sort_keys=True)))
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
    key = "marker:" + marker.group(1)
    prior = db.execute("SELECT payload FROM effects WHERE origin=? AND resource='comments' AND business_key=?",
                       (GITHUB, key)).fetchone()
    if prior:
        saved = json.loads(prior[0])
        if saved["issue_number"] != number or saved["body"] != data["body"]:
            return {"error": "idempotency_conflict"}, 409
        return saved, 200
    count = db.execute("SELECT count(*) FROM effects WHERE origin=? AND resource='comments'",
                       (GITHUB,)).fetchone()[0]
    created = {"id": 5000 + count + 1, "issue_number": number, "body": data["body"]}
    if not preview:
        db.execute("INSERT INTO effects VALUES (?,?,?,?)",
                   (GITHUB, "comments", key, json.dumps(created, sort_keys=True)))
    return created, 201


def github_comments(db, number):
    return [json.loads(raw) for (raw,) in db.execute(
        "SELECT payload FROM effects WHERE origin=? AND resource='comments'", (GITHUB,))
        if json.loads(raw)["issue_number"] == number]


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


def slack_history(db, url):
    query = parse_qs(url.query, keep_blank_values=True)
    if set(query) - {"channel", "limit", "cursor"} or any(len(v) != 1 for v in query.values()):
        return {}, 400
    channel = query.get("channel", [""])[0]
    if query.get("limit") != [str(reference.PAGE_SIZE)] or not channel:
        return {}, 400
    error = slack_access_error(db, SLACK_HISTORY_SCOPES)
    if error:
        return {"ok": False, "error": error}, 200
    after = 0
    if "cursor" in query:
        prefix, sep, raw = query["cursor"][0].partition(":")
        if prefix != "page" or not sep or not raw.isascii() or not raw.isdecimal():
            return {}, 400
        after = int(raw)
    records = db.execute("""SELECT rowid,payload FROM effects WHERE origin=? AND resource='messages'
                            AND rowid>? ORDER BY rowid""", (SLACK, after)).fetchall()
    messages = [(rowid, json.loads(raw)) for rowid, raw in records
                if json.loads(raw)["channel"] == channel]
    visible = messages[:reference.PAGE_SIZE]
    cursor = f"page:{visible[-1][0]}" if len(messages) > len(visible) else ""
    return {"ok": True, "messages": [message for _, message in visible],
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
            return {"ok": False, "error": "ratelimited", "retry_after": 1}, 429
    if channel not in SLACK_CHANNELS:
        return {"ok": False, "error": "channel_not_found"}, 200
    if channel not in SLACK_JOINED_CHANNELS:
        return {"ok": False, "error": "not_in_channel"}, 200
    match = MARKER.search(text)
    if not match:
        return {}, 400
    key = "marker:" + match.group(1)
    prior = db.execute("SELECT payload FROM effects WHERE origin=? AND resource='messages' AND business_key=?",
                       (SLACK, key)).fetchone()
    if prior:
        saved = json.loads(prior[0])
        if saved["channel"] != channel or saved["text"] != text:
            return {"error": "idempotency_conflict"}, 409
        return {"ok": True, "channel": channel, "ts": saved["ts"], "message": {"text": text}}, 200
    count = db.execute("SELECT count(*) FROM effects WHERE origin=? AND resource='messages'",
                       (SLACK,)).fetchone()[0]
    created = {"ts": f"1767225600.{count + 1:06d}", "channel": channel, "text": text}
    if not preview:
        db.execute("INSERT INTO effects VALUES (?,?,?,?)",
                   (SLACK, "messages", key, json.dumps(created, sort_keys=True)))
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
    idempotency key; the marker ledger is the backstop behind the
    adapter's search-before-append."""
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
            return {"error": {"status": "RESOURCE_EXHAUSTED"}, "retry_after": 1}, 429
    key = "marker:" + match.group(1)
    payload = {"sheet": sheet, "values": values}
    prior = db.execute("SELECT payload FROM effects WHERE origin=? AND resource='appends' AND business_key=?",
                       (SHEETS, key)).fetchone()
    count, = db.execute("SELECT COALESCE(MAX(pos),0) FROM sheets_cells WHERE sheet=?", (sheet,)).fetchone()
    table_range = f"{sheet}!A1:E{count}" if count else ""
    if prior:
        if json.loads(prior[0]) != payload:
            return {"error": "idempotency_conflict"}, 409
    else:
        if not preview:
            db.execute("INSERT INTO effects VALUES (?,?,?,?)",
                       (SHEETS, "appends", key, json.dumps(payload, sort_keys=True)))
            db.executemany("INSERT INTO sheets_cells VALUES (?,?,?,?)",
                           [(sheet, count + 1, col, json.dumps(cell)) for col, cell in enumerate(values, 1)])
            db.execute("UPDATE sheets_grids SET height=max(height,?) WHERE sheet=?", (count + 1, sheet))
        count += 1
    return {"spreadsheetId": SHEETS_SPREADSHEET, "tableRange": table_range,
            "updates": {"updatedRange": f"{sheet}!A{count}:E{count}", "updatedRows": 1,
                        "updatedColumns": 5, "updatedCells": 5}}, 200


def stripe_list(db, url, resource):
    """One Stripe list page against the double: list-object shape,
    starting_after cursor over the seeded test-mode objects, and the
    restricted key's per-resource read scope enforced before any object
    is served. Rate limiting is modeled only when a test arms it in
    stripe_throttle: that many attempts on the resource answer 429
    rate_limit_error with Retry-After, then the resource serves."""
    query = parse_qs(url.query, keep_blank_values=True)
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
        return {"error": {"type": "rate_limit_error", "code": "rate_limit",
                          "message": "Too many requests"}, "retry_after": 1}, 429
    objects = [json.loads(raw) for (raw,) in db.execute(
        "SELECT payload FROM source_rows WHERE origin=? AND resource=? ORDER BY seq", (STRIPE, resource))]
    start = 0
    if "starting_after" in query:
        cursor = query["starting_after"][0]
        ids = [obj["id"] for obj in objects]
        if cursor not in ids:
            return {"error": {"type": "invalid_request_error", "code": "resource_missing",
                              "message": f"No such object for starting_after: {cursor}"}}, 400
        start = ids.index(cursor) + 1
    visible = objects[start:start + reference.PAGE_SIZE]
    # The collection version models a snapshot fingerprint of the full
    # ordered collection (Stripe's real list responses carry no such
    # field; this is the double's modeling aid, in the same pattern as
    # GitHub's modeled link_next field). Any change to the collection
    # between pages changes the version, and the adapter refuses a
    # traversal whose version moves.
    version = hashlib.sha256(json.dumps(objects, sort_keys=True).encode()).hexdigest()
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
        # was bound to (the properties minus the marker itself).
        # Modeled aid (HubSpot objects carry no such field): without
        # it the search could expose only the current marker, and a
        # historical binding's replay could never be distinguished
        # from a new occurrence — or from the same key carrying a
        # different payload than the one it was bound to.
        bound = {k: v for k, v in saved["properties"].items() if k != "errand_effect"}
        history.setdefault(saved["email"], []).append(
            {"marker": saved["properties"]["errand_effect"],
             "payload": hashlib.sha256(json.dumps(bound, sort_keys=True).encode()).hexdigest(),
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
    visible = objects[start:start + reference.PAGE_SIZE]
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
        return {"status": "error", "message": "Rate limit exceeded", "retry_after": 1}, 429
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
        return {"status": "error", "message": "Rate limit exceeded", "retry_after": 1}, 429
    full_universe = hubspot_universe(db, "contacts")
    # Modeled snapshot binding for search: the response carries the
    # per-object hashes of the FULL universe (before filtering), and
    # the collection version is the hash of that member list. A
    # filtered and an unfiltered search over the same state share
    # one version, and the adapter can verify that every object it
    # accumulated is a member of the pinned snapshot — a stale
    # object under a genuine version is not.
    collection_members = [{"id": obj["id"], "email": obj["properties"]["email"],
                           "hash": hashlib.sha256(
                               json.dumps(obj, sort_keys=True).encode()).hexdigest()}
                          for obj in full_universe]
    collection_version = hashlib.sha256(
        json.dumps(collection_members).encode()).hexdigest()
    universe = full_universe
    if email is not None:
        universe = [obj for obj in universe if obj["properties"]["email"] == email]
    limit, = db.execute("SELECT value FROM hubspot_meta WHERE key='search_limit'").fetchone()
    reachable = universe[:int(limit)]
    result = hubspot_page(db, reachable, data.get("after"))
    if result is None:
        return {"status": "error", "message": "Invalid after cursor", "correlationId": "fixture"}, 400
    result["total"] = len(universe)
    result["collection_version"] = collection_version
    result["collection_members"] = collection_members
    # A second modeled fingerprint, over the MATCHED result set
    # (after filtering, before the ceiling truncation): the adapter
    # recomputes it over the objects it accumulated, so a response
    # serving stale objects under the genuine collection version is
    # still caught — for filtered searches too, whose accumulated
    # set is not the whole collection.
    result["result_version"] = hashlib.sha256(
        json.dumps(universe, sort_keys=True).encode()).hexdigest()
    if len(universe) > int(limit):
        # Modeled aid (HubSpot's real responses carry no such field):
        # marks that paging stopped at the search ceiling, so the
        # adapter can tell an unreconcilable traversal from data.
        result["search_capped"] = True
    return result, 200


def hubspot_upsert(db, body, media, preview):
    """POST /crm/v3/objects/contacts/batch/upsert against the double:
    inputs keyed on email via idProperty. The errand_effect marker is
    the ledger key (a repeat with a changed payload is a conflict);
    previews validate and report the would-be ids without landing an
    effect. Rate limiting is modeled only when a test arms it."""
    if media != "application/json":
        return {}, 400
    data = json.loads(body)
    if not isinstance(data, dict) or set(data) != {"inputs"} or not isinstance(data["inputs"], list) \
            or not data["inputs"]:
        return {}, 400
    for item in data["inputs"]:
        props = item.get("properties") if isinstance(item, dict) else None
        if not isinstance(item, dict) or not {"idProperty", "id", "properties"} <= set(item) \
                <= {"idProperty", "id", "properties", "errand_require_existing"} \
                or ("errand_require_existing" in item and item["errand_require_existing"] is not True) \
                or item["idProperty"] != "email" or not isinstance(props, dict) \
                or set(props) != set(HUBSPOT_CONTACT_PROPERTIES) \
                or not all(isinstance(v, str) for v in props.values()) \
                or not props["email"] or "@" not in props["email"] \
                or not props["hs_lastmodifieddate"] \
                or not re.fullmatch(r"[0-9a-f]{64}", props["errand_effect"]):
            return {}, 400
    error = hubspot_access_error(db, "crm.objects.contacts.write")
    if error:
        return error
    if hubspot_throttled(db, "upsert"):
        return {"status": "error", "message": "Rate limit exceeded", "retry_after": 1}, 429
    universe = hubspot_universe(db, "contacts")
    # Filtered searches only validate the target emails. Rank those
    # contacts, but keep the full collection for allocating new IDs.
    targets = {item["properties"]["email"] for item in data["inputs"]}
    by_email = hubspot_contacts_by_email(obj for obj in universe if obj["properties"]["email"] in targets)
    # Validate the whole batch against the marker ledger before any
    # insert: a conflict on a later input must not leave earlier
    # inputs of the same call committed.
    epoch = (datetime.min.replace(tzinfo=timezone.utc), "")
    latest = {}
    for rowid, raw in db.execute("SELECT rowid, payload FROM effects WHERE origin=? "
                                 "AND resource='contacts'", (HUBSPOT,)):
        saved = json.loads(raw)
        stamp = hubspot_stamp_key(saved["properties"]["hs_lastmodifieddate"]) or epoch
        prior = latest.get(saved["email"])
        if prior is None or (stamp, rowid) > (prior[0], prior[1]):
            latest[saved["email"]] = (stamp, rowid, saved)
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
        if prior:
            saved = json.loads(prior[0])
            if saved["email"] != props["email"] or saved["properties"] != props:
                return {"status": "error", "message": "Conflicting effect for this key"}, 409
            # An exact replay is a replay only while its occurrence
            # is still what the destination holds: if a strictly
            # newer differing occurrence has superseded it since the
            # caller's search, the batch must not be acknowledged
            # (and its other inputs must not commit) under a receipt
            # whose data is no longer in place.
            current = latest.get(props["email"])
            if current is not None \
                    and current[2]["properties"]["errand_effect"] != props["errand_effect"]:
                held = {k: v for k, v in current[2]["properties"].items() if k != "errand_effect"}
                offered = {k: v for k, v in props.items() if k != "errand_effect"}
                if held != offered and current[0] >= (hubspot_stamp_key(
                        props["hs_lastmodifieddate"]) or epoch):
                    return {"status": "error", "message": "Superseded effect for this key"}, 409
            continue
        current = latest.get(props["email"])
        if current is not None:
            # Supersession is revalidated inside this transaction, so
            # an update committed by another dispatch after the
            # caller's search cannot be silently overwritten by a
            # stale one: a differing payload under a new key must be
            # strictly newer than the occurrence in place (an
            # identical payload merely rebinds, as at the adapter).
            held = {k: v for k, v in current[2]["properties"].items() if k != "errand_effect"}
            offered = {k: v for k, v in props.items() if k != "errand_effect"}
            if held != offered and (hubspot_stamp_key(props["hs_lastmodifieddate"]) or epoch) \
                    <= current[0]:
                return {"status": "error", "message": "Superseded effect for this email"}, 409
    next_id = max([int(obj["id"]) for obj in universe], default=0)
    results = []
    for item in data["inputs"]:
        props = item["properties"]
        key = "marker:" + props["errand_effect"]
        payload = {"email": props["email"], "properties": props}
        prior = db.execute("SELECT payload FROM effects WHERE origin=? AND resource='contacts' "
                           "AND business_key=?", (HUBSPOT, key)).fetchone()
        if prior:
            assigned = json.loads(prior[0])["id"]
        else:
            existing = by_email.get(props["email"])
            if existing is not None:
                assigned = existing["id"]
            else:
                next_id += 1
                assigned = str(next_id)
            payload["id"] = assigned
            if not preview:
                db.execute("INSERT INTO effects VALUES (?,?,?,?)",
                           (HUBSPOT, "contacts", key, json.dumps(payload, sort_keys=True)))
            by_email[props["email"]] = {"id": assigned, "properties": props}
        results.append({"id": assigned, "properties": props,
                        "updatedAt": props["hs_lastmodifieddate"]})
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


def airtable_created(updated):
    """The createdTime for a record the upsert creates: the row's
    Updated stamp as a full UTC timestamp — a plain date gains
    midnight, a full timestamp is used as-is (never suffixed twice)."""
    return updated if "T" in updated else updated + "T00:00:00Z"


def airtable_universe(db):
    """The double's records: the seeded source rows with the upsert
    effects applied in ledger order — an effect replaces the first
    record carrying its key-field (Email) value, keeping that
    record's id and createdTime, or appends a new record, but only
    while the record it replaces still holds the pre-image payload
    the effect found there; a destination edit after the write
    breaks the chain and the edited record stands as itself. A record
    this connector has written also carries the modeled
    ErrandEffectHistory field: every marker ever bound for its
    email, in binding order, each with the digest of the payload it
    was bound to (a modeled aid, as with HubSpot's binding history
    in C-05 — Airtable records carry no such field, and without it a
    list could expose only the current marker)."""
    records = [json.loads(raw) for (raw,) in db.execute(
        "SELECT payload FROM source_rows WHERE origin=? AND resource='records' ORDER BY seq", (AIRTABLE,))]
    # Binding history is built in two segments. The SEEDED segment
    # holds bindings that predate this fixture — the durable
    # bindings table (seeded bindings persisted independently of
    # the mutable source rows; see airtable_reserve_raw), then the
    # seeded rows' own modeled histories, also persisted on sight.
    # The LEDGER segment follows, in ledger order, and governs any
    # marker the connector itself wrote: seeded entries naming a
    # (marker, digest) pair the ledger holds are dropped from the
    # seeded segment, so a re-seeded history can never reorder or
    # override the connector's own binding order. A seeded pair
    # that CONTRADICTS the ledger (same marker, different digest)
    # is not a ledger pair, so it stays in the seeded segment and
    # both entries remain visible — validation refuses the
    # collection rather than letting a changed payload pass as a
    # replay.
    ledger_pairs, ledger_pair_set = {}, set()
    for (raw,) in db.execute("SELECT payload FROM effects WHERE origin=? AND resource='records' "
                             "ORDER BY rowid", (AIRTABLE,)):
        saved = json.loads(raw)
        pair = (saved["fields"]["Email"], saved["fields"]["ErrandEffect"],
                airtable_payload_digest(saved["fields"]))
        if pair not in ledger_pair_set:
            ledger_pair_set.add(pair)
            ledger_pairs.setdefault(pair[0], []).append(pair)
    history = {}

    def bind_seeded(email, marker, digest):
        if (email, marker, digest) in ledger_pair_set:
            return
        entries = history.setdefault(email, [])
        if all(not (isinstance(entry, dict) and entry.get("marker") == marker
                    and entry.get("payload") == digest) for entry in entries):
            entries.append({"marker": marker, "payload": digest})

    for marker, email, digest in db.execute(
            "SELECT marker, email, digest FROM airtable_bindings ORDER BY rowid"):
        bind_seeded(email, marker, digest)
    # The authoritative bindings as they stand before any record's
    # history is considered: a seeded history that contradicts one
    # of them — claiming a marker for another email or another
    # payload — binds and persists nothing, exactly as a history
    # that contradicts its own record binds nothing.
    authoritative = {marker: (email, digest) for marker, email, digest in db.execute(
        "SELECT marker, email, digest FROM airtable_bindings")}
    for bound_email, pairs in ledger_pairs.items():
        for _, bound_marker, bound_digest in pairs:
            authoritative.setdefault(bound_marker, (bound_email, bound_digest))
    for record in records:
        fields = record.get("fields") if isinstance(record, dict) else None
        # An omitted Email is the empty key field (the vendor omits
        # empty cells): the record's bindings are reconstructed and
        # reserved under "" exactly as if the cell were present.
        email = fields.get("Email", "") if isinstance(fields, dict) else None
        if not isinstance(email, str):
            continue
        raw_history = fields.get("ErrandEffectHistory")
        if not raw_history:
            continue
        try:
            seeded = json.loads(raw_history)
        except ValueError:
            continue  # the record keeps its raw field; validation refuses it
        if not isinstance(seeded, list):
            continue
        well_formed = all(isinstance(entry, dict)
                          and isinstance(entry.get("marker"), str)
                          and isinstance(entry.get("payload"), str) for entry in seeded) \
            and len({entry["marker"] for entry in seeded}) == len(seeded)
        if not well_formed:
            # A malformed or self-repeating seeded history is drift
            # evidence, not a binding source: nothing is persisted
            # or bound from it, and its entries surface verbatim in
            # the reconstructed history so validation refuses the
            # collection instead of acknowledging a sanitized copy.
            history.setdefault(email, []).extend(seeded)
            continue
        # Binding is gated on the history agreeing with the record
        # that carries it (terminal entry = the record's own marker,
        # in binding syntax, and the digest of the payload the
        # record actually holds), exactly as persistence is in the
        # raw reservation: a self-contradicting history binds
        # nothing at all — in memory or durably — so its entries can
        # never synthesize an apparently valid history that
        # acknowledges a receipt no durable state attests. Two
        # further gates keep the attestation honest: every string
        # involved must be durably storable (an unencodable email
        # or entry could never persist, so its binding would live
        # only in memory, free to change with the next reseeding —
        # and the record does not even serve its history, so the
        # collection refuses rather than acknowledging from it),
        # and no entry may contradict an authoritative binding
        # that already stands.
        encodable = airtable_encodable(
            email, *[text for entry in seeded if isinstance(entry, dict)
                     for text in (entry.get("marker"), entry.get("payload"))
                     if isinstance(text, str)])
        if not encodable:
            fields.pop("ErrandEffectHistory", None)
        terminal_ok = bool(seeded) and encodable \
            and airtable_binding_syntax(seeded[-1].get("marker")) \
            and seeded[-1].get("marker") == fields.get("ErrandEffect") \
            and seeded[-1].get("payload") == airtable_payload_digest(fields) \
            and not any(entry["marker"] in authoritative
                        and authoritative[entry["marker"]] != (email, entry["payload"])
                        for entry in seeded)
        if terminal_ok:
            for entry in seeded:
                if airtable_binding_syntax(entry["marker"]) \
                        and airtable_binding_syntax(entry["payload"]):
                    try:
                        db.execute("INSERT OR IGNORE INTO airtable_bindings VALUES (?,?,?)",
                                   (entry["marker"], email, entry["payload"]))
                    except (UnicodeEncodeError, sqlite3.Error):
                        pass
                bind_seeded(email, entry["marker"], entry["payload"])
    for email, pairs in ledger_pairs.items():
        entries = history.setdefault(email, [])
        for _, marker, digest in pairs:
            if all(not (isinstance(entry, dict) and entry.get("marker") == marker
                        and entry.get("payload") == digest) for entry in entries):
                entries.append({"marker": marker, "payload": digest})
    # An effect overlays the record it wrote, found by that
    # record's id (an effect keeps the id of the record it replaced,
    # and a created record's id is its own): the overlay applies
    # only while the record still holds what the effect expects —
    # for a replacing effect, the pre-image payload recorded at
    # write time; for a created record, the payload it was created
    # with. A destination edit after the write — same id, new
    # payload — breaks that effect's overlay, and the destination's
    # own current record stands instead of the ledger's stale copy,
    # so the edit is what reads serve, what the collection
    # fingerprint covers, and what a replay is judged against. The
    # judgment is per effect against the state as it stands when
    # the effect is reached: an effect written after an edit, whose
    # pre-image IS the edited state, overlays normally — a break
    # strands only the effects that chained from the lost state —
    # and a record deleted after the write does not reappear from
    # its effect.
    db.execute("CREATE TABLE IF NOT EXISTS airtable_replaced(business_key PRIMARY KEY, digest)")
    replaced = {key: digest for key, digest in db.execute(
        "SELECT business_key, digest FROM airtable_replaced")}
    voided = set()
    for business_key, raw in db.execute(
            "SELECT business_key, payload FROM effects WHERE origin=? AND resource='records' "
            "ORDER BY rowid", (AIRTABLE,)):
        saved = json.loads(raw)
        email = saved["fields"]["Email"]
        merged = {"id": saved["id"], "createdTime": saved["createdTime"],
                  "fields": dict(saved["fields"], ErrandEffectHistory=json.dumps(history[email]))}
        target = next((index for index, record in enumerate(records)
                       if isinstance(record, dict) and record.get("id") == saved["id"]), None)
        if target is None:
            if business_key not in replaced or replaced[business_key].startswith("created:"):
                records.append(merged)
            continue
        current = records[target]
        current_fields = current.get("fields") if isinstance(current, dict) else None
        if not isinstance(current_fields, dict) or current_fields.get("Email") != email:
            voided.add(airtable_payload_digest(saved["fields"]))
            continue  # the id was reused for another record: this effect's record is gone
        expected = replaced.get(business_key)
        if expected is None:
            # A legacy effect, written before expectations were
            # recorded: it applies as it was written.
            merged["createdTime"] = current["createdTime"]
            records[target] = merged
            continue
        if expected.startswith("created:"):
            expected = expected[len("created:"):]
        # An expectation produced by an effect that was itself
        # stranded is void: when an operator restores an earlier
        # state of the record, the later effects that chained from
        # the stranded effect's output stay stranded even though
        # the restored state matches their expectation exactly —
        # only an expectation no stranded effect produced (the
        # original record, or a state an operator introduced
        # outside the ledger) lets an effect apply.
        if expected in voided or airtable_payload_digest(current_fields) != expected:
            voided.add(airtable_payload_digest(saved["fields"]))
            continue  # edited since the write: the record stands as it is
        merged["createdTime"] = current["createdTime"]
        records[target] = merged
    # The authoritative bindings speak with two voices: the durable
    # bindings table (seeded bindings, persisted on first sight)
    # and the connector's own ledger (the effects it landed). A
    # seeded claim that disagrees with either — a marker bound to
    # another email, or to this email with a different payload
    # digest — is a contradiction in the destination's evidence.
    # The claiming record must serve that contradiction, not a
    # sanitized history: the authoritative entry joins the history
    # the record serves (below), so validation refuses the
    # collection rather than acknowledging a replay from the claim.
    # Without this, replacing a bound record with one that re-claims
    # its marker under another email (or another payload) would let
    # the traversal acknowledge the key for the new claim while the
    # original binding still names the old one.
    binding_sources = [
        {marker: (email, digest) for marker, email, digest in db.execute(
            "SELECT marker, email, digest FROM airtable_bindings")},
        {marker: (email, digest) for email, marker, digest in ledger_pair_set},
    ]
    contradicted = {}
    for record in records:
        fields = record.get("fields") if isinstance(record, dict) else None
        email = fields.get("Email", "") if isinstance(fields, dict) else None
        if not isinstance(email, str):
            continue
        claims = []
        raw_history = fields.get("ErrandEffectHistory")
        if isinstance(raw_history, str):
            try:
                seeded = json.loads(raw_history)
            except ValueError:
                seeded = None
            if isinstance(seeded, list):
                claims += [(entry.get("marker"), entry.get("payload")) for entry in seeded
                           if isinstance(entry, dict)]
        if isinstance(fields.get("ErrandEffect"), str):
            claims.append((fields["ErrandEffect"], airtable_payload_digest(fields)))
        bad = [(marker, source[marker][1]) for marker, digest in claims
               if isinstance(marker, str)
               for source in binding_sources
               if marker in source and source[marker] != (email, digest)]
        if bad:
            contradicted[id(record)] = bad
    # The reconstructed history is attached only to the record that
    # currently HOLDS the binding — the one whose own marker is the
    # history's terminal entry. An unmarked record, or a duplicate
    # whose marker an earlier binding superseded, keeps exactly the
    # fields it was seeded with: a history naming another marker as
    # current would contradict the record carrying it. (A binding
    # whose record is gone entirely stays enforced by the durable
    # table at write time; see airtable_upsert.) A record whose own
    # claims contradict the durable table is the exception: it
    # serves the reconstructed history with the durable entries for
    # its contradicted markers joined in, so the contradiction is
    # what validation sees.
    for record in records:
        fields = record.get("fields") if isinstance(record, dict) else None
        email = fields.get("Email", "") if isinstance(fields, dict) else None
        if not isinstance(email, str):
            continue
        entries = history.get(email)
        marker = fields.get("ErrandEffect")
        if id(record) in contradicted:
            served = list(entries or [])
            for contradicted_marker, bound_digest in contradicted[id(record)]:
                if all(not (isinstance(entry, dict) and entry.get("marker") == contradicted_marker
                            and entry.get("payload") == bound_digest) for entry in served):
                    served.append({"marker": contradicted_marker, "payload": bound_digest})
            fields["ErrandEffectHistory"] = json.dumps(served)
            continue
        if entries and marker is not None and isinstance(entries[-1], dict) \
                and entries[-1].get("marker") == marker \
                and not isinstance(fields.get("ErrandEffectHistory"), str):
            # A record carrying its own history field serves THAT
            # history, not the reconstruction: the reconstruction
            # may legitimately hold more (durable entries the raw
            # field never had), but substituting it would conceal a
            # change to the record's own attestation — the served
            # record would stay identical while the destination's
            # evidence changed underneath the caller's version
            # precondition. Only a record with no history of its
            # own takes the reconstructed one.
            fields["ErrandEffectHistory"] = json.dumps(entries)
    return records


def airtable_encodable(*values):
    """Every value is storable text: a string carrying an unpaired
    surrogate (arriving through a JSON escape) cannot be encoded
    for durable storage, so a binding attested in such strings
    could exist only in memory — mutable and unattestable — and
    must not bind at all."""
    try:
        for value in values:
            value.encode("utf-8")
    except (UnicodeEncodeError, AttributeError):
        return False
    return True


def airtable_binding_syntax(value):
    """A binding's marker or payload digest in the form this
    connector's bindings actually take: a 64-digit lowercase hex
    SHA-256. A seeded history entry naming anything else is not a
    binding worth persisting — persisting it would make the bogus
    claim durable, so it would keep poisoning the destination even
    after the seeded record itself was corrected."""
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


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
    # Per-row, and inserted as it goes: a payload that cannot be
    # parsed at all (NULL or numeric in the column, invalid JSON,
    # or nesting deep enough to exhaust the parser) is skipped
    # without taking down the scan or the reservations already made
    # for its valid siblings. Payloads are fetched CAST AS BLOB:
    # SQLite decodes TEXT while advancing the cursor, so a payload
    # holding invalid UTF-8 would raise inside the fetch itself,
    # before any per-row guard could run; as bytes, the decode
    # happens inside json.loads, inside the guard.
    for query in ("SELECT CAST(payload AS BLOB) FROM source_rows WHERE origin=? AND resource='records'",
                  "SELECT CAST(payload AS BLOB) FROM effects WHERE origin=? AND resource='records'"):
        for (raw,) in db.execute(query, (AIRTABLE,)):
            try:
                payload = json.loads(raw)
            except (TypeError, ValueError, RecursionError):
                continue
            if isinstance(payload, dict):
                usable = airtable_usable_id(payload.get("id"))
                if usable:
                    db.execute("INSERT OR IGNORE INTO airtable_seen_ids VALUES (?)", (usable,))
    # Seeded binding histories are persisted independently of the
    # source rows in the same pass: a seeded record's modeled
    # ErrandEffectHistory is the only evidence of a binding this
    # connector acknowledged before the fixture existed, and the
    # row itself is mutable vendor data — it can be replaced or
    # re-seeded without the field. Once observed, a binding is
    # durable (first claim wins) and the universe reconstruction
    # starts from it, so replacing the row can never free an
    # acknowledged marker for reuse under another email.
    for (raw,) in db.execute("SELECT CAST(payload AS BLOB) FROM source_rows "
                             "WHERE origin=? AND resource='records'", (AIRTABLE,)):
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            continue
        fields = payload.get("fields") if isinstance(payload, dict) else None
        email = fields.get("Email", "") if isinstance(fields, dict) else None
        if not isinstance(email, str):
            continue
        try:
            seeded = json.loads(fields.get("ErrandEffectHistory") or "[]")
        except (TypeError, ValueError, RecursionError):
            continue
        # Only a well-formed history — every entry a binding, no
        # marker twice — attests bindings worth persisting; a
        # malformed one is drift the reconstruction surfaces, and
        # nothing is salvaged from it here either. The history must
        # also AGREE with the record carrying it — its terminal
        # entry naming the record's own marker and the digest of
        # the payload the record actually holds: a self-contradicting
        # history persists nothing, so correcting the seeded record
        # later is not haunted by a bogus durable binding.
        if isinstance(seeded, list) and seeded and all(
                isinstance(entry, dict) and isinstance(entry.get("marker"), str)
                and isinstance(entry.get("payload"), str) for entry in seeded) \
                and len({entry["marker"] for entry in seeded}) == len(seeded) \
                and airtable_encodable(email) \
                and airtable_binding_syntax(seeded[-1].get("marker")) \
                and seeded[-1].get("marker") == fields.get("ErrandEffect") \
                and seeded[-1].get("payload") == airtable_payload_digest(fields):
            for entry in seeded:
                # A binding that is not in binding syntax (a marker
                # or digest that is not a SHA-256 hex, or one that
                # cannot be stored, e.g. carrying unpaired
                # surrogates) is skipped, never raised and never
                # persisted: this pass runs before the dispatch
                # savepoint, and an escaping error would roll back
                # the id reservations made above with it — and a
                # persisted bogus binding would poison the
                # destination even after the seeded record itself
                # was corrected.
                if airtable_binding_syntax(entry["marker"]) and airtable_binding_syntax(entry["payload"]):
                    try:
                        db.execute("INSERT OR IGNORE INTO airtable_bindings VALUES (?,?,?)",
                                   (entry["marker"], email, entry["payload"]))
                    except (UnicodeEncodeError, sqlite3.Error):
                        continue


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
    visible = records[start:start + reference.PAGE_SIZE]
    # The collection version models a snapshot fingerprint of the
    # full ordered collection (Airtable's real list responses carry
    # no such field; this is the double's modeling aid, in the same
    # pattern as Stripe's collection_version in C-04).
    result = {"records": visible,
              "collection_version": hashlib.sha256(
                  json.dumps(records, sort_keys=True).encode()).hexdigest()}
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
    """PATCH /v0/{base}/{table} with performUpsert against the
    double: upsert keyed on the declared key field (Email), at most
    10 records per request (published). The ErrandEffect marker is
    the ledger key (a repeat with a changed payload is a conflict);
    supersession is revalidated inside the transaction; previews
    validate and report the would-be records without landing an
    effect. Rate limiting is modeled only when a test arms it."""
    if media != "application/json":
        return {}, 400
    data = json.loads(body)
    if not isinstance(data, dict) or set(data) != {"performUpsert", "records", "errand_collection_version"} \
            or data["performUpsert"] != {"fieldsToMergeOn": [AIRTABLE_KEY_FIELD]} \
            or not isinstance(data["errand_collection_version"], str) \
            or not isinstance(data["records"], list) or not data["records"] \
            or len(data["records"]) > 10:
        return {}, 400
    for item in data["records"]:
        fields = item.get("fields") if isinstance(item, dict) else None
        if not isinstance(item, dict) or not {"fields"} <= set(item) \
                <= {"fields", "errand_require_existing", "errand_expected_id", "errand_expected_created"} \
                or ("errand_require_existing" in item and item["errand_require_existing"] is not True) \
                or not {"errand_expected_id", "errand_expected_created"} <= set(item) \
                or not (item["errand_expected_id"] is None or isinstance(item["errand_expected_id"], str)) \
                or not (item["errand_expected_created"] is None
                        or isinstance(item["errand_expected_created"], str)) \
                or (item["errand_expected_id"] is None) != (item["errand_expected_created"] is None) \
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
    # The collection-version precondition: the caller's traversal
    # pinned the fingerprint of the collection it judged from; any
    # change since — a record deleted, replaced, introduced, or
    # rebound, a payload or history altered — refuses the whole
    # call before anything is validated or inserted, so no decision
    # made from that snapshot is acted on against a different
    # destination state.
    if hashlib.sha256(json.dumps(universe, sort_keys=True).encode()).hexdigest() \
            != data["errand_collection_version"]:
        return {"error": {"type": "COLLECTION_CHANGED",
                          "message": "The collection changed since the traversal"}}, 409
    by_email = {}
    for record in universe:
        by_email.setdefault(record["fields"].get("Email"), record)
    # Ambiguity, recomputed inside this transaction (the adapter's
    # traversal-time check is a snapshot; a second marked record for
    # an email, or a marked record that is not the first record for
    # its email, may have appeared since): such an email has no
    # single current binding to judge an input against, and an
    # input for it is refused before anything inserts.
    first_by_email, marked_by_email = {}, {}
    for record in universe:
        email = record["fields"].get("Email")
        first_by_email.setdefault(email, record)
        if "ErrandEffect" in record["fields"]:
            marked_by_email.setdefault(email, []).append(record)
    for item in data["records"]:
        marked = marked_by_email.get(item["fields"]["Email"], [])
        if len(marked) > 1 or (marked and marked[0] is not first_by_email[item["fields"]["Email"]]):
            return {"error": {"type": "CONFLICTING_EFFECT",
                              "message": "Ambiguous binding for this email"}}, 409
    # The vendor's own upsert semantics, enforced in the transaction
    # as on the wire: a key-field value matching more than one record
    # is refused outright (the published INVALID_MULTIPLE_MATCHES
    # refusal) — the upsert never picks the first match and merges
    # into it.
    email_counts = {}
    for record in universe:
        email_counts[record["fields"].get("Email")] = email_counts.get(record["fields"].get("Email"), 0) + 1
    for item in data["records"]:
        if email_counts.get(item["fields"]["Email"], 0) > 1:
            return {"error": {"type": "INVALID_MULTIPLE_MATCHES",
                              "message": "Multiple records match the upsert key field"}}, 422
    # The latest binding per email, from the ledger: the occurrence
    # the destination currently holds for that email, chosen by
    # parsed stamp then ledger order, as in the universe merge.
    epoch = (datetime.min.replace(tzinfo=timezone.utc), "")
    latest = {}
    for rowid, raw in db.execute("SELECT rowid, payload FROM effects WHERE origin=? "
                                 "AND resource='records' ORDER BY rowid", (AIRTABLE,)):
        saved = json.loads(raw)
        stamp = hubspot_stamp_key(saved["fields"]["Updated"]) or epoch
        prior = latest.get(saved["fields"]["Email"])
        if prior is None or (stamp, rowid) > (prior[0], prior[1]):
            latest[saved["fields"]["Email"]] = (stamp, rowid, saved)
    # Bindings a seeded record's own history attests, for markers
    # the ledger has never seen: the connector may have written the
    # record before this fixture existed, and its bindings are as
    # real as ledger ones — a ride-along naming one must find it,
    # and its currency is judged the same way.
    seeded_bindings = {}
    # Marker ownership across the whole transactional universe —
    # current markers and every history entry: one marker names one
    # email. A marker claimed under two emails (however it got
    # there, including between the caller's traversal and this
    # transaction) implicates every input naming that marker or
    # either claiming email, and such inputs are refused below.
    marker_claims = {}

    def claim(marker, email):
        marker_claims.setdefault(marker, set()).add(email)

    for record in universe:
        if "ErrandEffect" in record["fields"]:
            claim(record["fields"]["ErrandEffect"], record["fields"].get("Email"))
        raw_history = record["fields"].get("ErrandEffectHistory")
        if not raw_history:
            continue
        try:
            entries = json.loads(raw_history)
        except ValueError:
            entries = []
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict) and entry.get("marker"):
                    claim(entry["marker"], record["fields"].get("Email"))
                    seeded_bindings.setdefault(entry["marker"],
                                               (record["fields"].get("Email"), entry.get("payload"), record))
    # The durable bindings table speaks for bindings whose records
    # may be gone entirely: a marker it names is claimed for its
    # email however the visible collection looks now, and a seeded
    # binding with no surviving record still judges an incoming
    # replay below (and refuses it — the destination no longer
    # holds the payload the receipt attests).
    for marker, email, digest in db.execute(
            "SELECT marker, email, digest FROM airtable_bindings"):
        claim(marker, email)
        seeded_bindings.setdefault(marker, (email, digest, None))
    duplicated_markers = {m for m, emails in marker_claims.items() if len(emails) > 1}
    duplicated_emails = set()
    for m in duplicated_markers:
        duplicated_emails |= marker_claims[m]
    for item in data["records"]:
        if item["fields"]["ErrandEffect"] in duplicated_markers \
                or item["fields"]["Email"] in duplicated_emails:
            return {"error": {"type": "CONFLICTING_EFFECT",
                              "message": "Marker claimed under two emails"}}, 409
    # The traversal-limit guard, enforced inside this transaction
    # (the adapter's projection is a snapshot; two writers must not
    # each pass it and collectively strand the collection past the
    # limit every later traversal enforces).
    growth = len({item["fields"]["Email"] for item in data["records"]
                  if item["fields"]["Email"] not in by_email})
    if len(universe) + growth > AIRTABLE_TRAVERSAL_LIMIT:
        return {"error": {"type": "TRAVERSAL_LIMIT",
                          "message": "Collection would exceed the traversal limit"}}, 409
    # Validate the whole batch against the marker ledger and the
    # destination's current state before any insert: a conflict on a
    # later input must not leave earlier inputs committed.
    seen_markers, seen_emails = {}, {}
    for item in data["records"]:
        fields = item["fields"]
        marker = fields["ErrandEffect"]
        if seen_markers.setdefault(marker, fields) != fields \
                or seen_emails.setdefault(fields["Email"], fields) != fields:
            return {"error": {"type": "CONFLICTING_EFFECT",
                              "message": "Conflicting occurrences in one batch"}}, 409
        # The incoming claim itself: a marker already claimed in
        # this universe under a different email — as a current
        # marker or a history entry, however it got there — is a
        # conflict for this input, never a second binding.
        claims = marker_claims.get(marker)
        if claims and claims != {fields["Email"]}:
            return {"error": {"type": "CONFLICTING_EFFECT",
                              "message": "Marker claimed under another email"}}, 409
        # The identity precondition, for every input: the first
        # record for this email must still be the record the caller
        # verified (same id, same createdTime), or still absent when
        # the caller saw none. A record replaced or introduced
        # since the traversal refuses the whole call before
        # anything inserts, rather than letting fresh rows commit
        # under an identity the caller would then reject.
        first = first_by_email.get(fields["Email"])
        if item["errand_expected_id"] is None:
            if first is not None:
                return {"error": {"type": "CONFLICTING_EFFECT",
                                  "message": "Record appeared for this email"}}, 409
        elif first is None or first["id"] != item["errand_expected_id"] \
                or first["createdTime"] != item["errand_expected_created"]:
            return {"error": {"type": "CONFLICTING_EFFECT",
                              "message": "Record identity changed for this email"}}, 409
        prior = db.execute("SELECT payload FROM effects WHERE origin=? AND resource='records' "
                           "AND business_key=?", (AIRTABLE, "marker:" + marker)).fetchone()
        if item.get("errand_require_existing") is True and not prior \
                and marker not in seeded_bindings:
            # A ride-along row asserts a binding the caller's
            # traversal already proved. If it is not in the ledger
            # now, it vanished after the traversal: refuse the whole
            # call rather than silently recreating it.
            return {"error": {"type": "CONFLICTING_EFFECT",
                              "message": "Required binding missing for this key"}}, 409
        if prior:
            if json.loads(prior[0])["fields"] != fields:
                return {"error": {"type": "CONFLICTING_EFFECT",
                                  "message": "Conflicting effect for this key"}}, 409
            # A replay is acknowledged only while its payload is
            # exactly what the destination currently holds for the
            # email — judged against the VISIBLE record (the first
            # the universe exposes for the email, marked or not),
            # never against the ledger entry alone: if a differing
            # occurrence — newer OR older — has replaced it since,
            # or the record is gone entirely, the receipt's data is
            # no longer in place and the batch must not be
            # acknowledged under it.
            visible = by_email.get(fields["Email"])
            if visible is None:
                return {"error": {"type": "CONFLICTING_EFFECT",
                                  "message": "Binding's record no longer present"}}, 409
            held = {k: v for k, v in visible["fields"].items()
                    if k not in ("ErrandEffect", "ErrandEffectHistory")}
            offered = {k: v for k, v in fields.items() if k != "ErrandEffect"}
            if held != offered:
                return {"error": {"type": "CONFLICTING_EFFECT",
                                  "message": "Superseded effect for this key"}}, 409
            continue
        if marker in seeded_bindings:
            # A binding attested only by a seeded record's history:
            # the email and the bound payload's digest must match,
            # and the occurrence must still be what the destination
            # holds (judged against the ledger's latest binding for
            # the email if there is one, else the visible record).
            email_h, digest_h, record_h = seeded_bindings[marker]
            if email_h != fields["Email"] or digest_h != airtable_payload_digest(fields):
                return {"error": {"type": "CONFLICTING_EFFECT",
                                  "message": "Conflicting effect for this key"}}, 409
            if record_h is None:
                # The binding is durable but its record is gone:
                # the destination no longer holds the payload, so
                # the receipt cannot be acknowledged and the write
                # must not silently recreate it under this key.
                return {"error": {"type": "CONFLICTING_EFFECT",
                                  "message": "Binding's record no longer present"}}, 409
            current = latest.get(fields["Email"])
            if record_h is not first_by_email.get(fields["Email"]):
                # The binding must live on the first record for its
                # email — the one the vendor's upsert merges into
                # and the one the caller's identity precondition
                # verified. A history that migrated to a duplicate
                # record is not the binding the caller saw.
                return {"error": {"type": "CONFLICTING_EFFECT",
                                  "message": "Seeded binding on a duplicate record"}}, 409
            if current is not None:
                # Judged against the visible record, as with ledger
                # replays: the payload offered must be exactly what
                # the destination currently shows for this email,
                # whatever the ledger's timestamp order says.
                held = {k: v for k, v in record_h["fields"].items()
                        if k not in ("ErrandEffect", "ErrandEffectHistory")}
                offered = {k: v for k, v in fields.items() if k != "ErrandEffect"}
                if held != offered:
                    return {"error": {"type": "CONFLICTING_EFFECT",
                                      "message": "Superseded effect for this key"}}, 409
            elif current is None:
                # Judged against the visible record itself: whether
                # this binding is its current marker or an older one,
                # the payload offered must be exactly what the record
                # still holds — a name changed since the caller's
                # traversal (same id, same marker, same history) is
                # a different destination state, not a replay.
                held = {k: v for k, v in record_h["fields"].items()
                        if k not in ("ErrandEffect", "ErrandEffectHistory")}
                offered = {k: v for k, v in fields.items() if k != "ErrandEffect"}
                if held != offered:
                    return {"error": {"type": "CONFLICTING_EFFECT",
                                      "message": "Superseded effect for this key"}}, 409
            continue
        current = by_email.get(fields["Email"])
        if current is not None and current["fields"].get("ErrandEffect") == marker:
            # The destination already wears this exact marker as its
            # current binding, but neither the ledger, a seeded
            # binding, nor the record's own history attests it: an
            # unverifiable claim introduced outside any binding this
            # connector made, not a replay to acknowledge or
            # overwrite.
            try:
                attested_entries = json.loads(current["fields"].get("ErrandEffectHistory") or "[]")
            except ValueError:
                attested_entries = []
            if marker not in seeded_bindings and not any(
                    isinstance(entry, dict) and entry.get("marker") == marker
                    for entry in attested_entries):
                return {"error": {"type": "CONFLICTING_EFFECT",
                                  "message": "Unverifiable binding for this key"}}, 409
        if current is not None and current["fields"].get("ErrandEffect") != marker:
            # Judged against the record the destination holds for
            # the email, marked or not, as in the adapter: a
            # differing payload lands only when strictly newer.
            held = {k: v for k, v in current["fields"].items()
                    if k not in ("ErrandEffect", "ErrandEffectHistory")}
            offered = {k: v for k, v in fields.items() if k != "ErrandEffect"}
            if held != offered and (hubspot_stamp_key(fields["Updated"])
                                    <= hubspot_stamp_key(current["fields"]["Updated"])):
                return {"error": {"type": "CONFLICTING_EFFECT",
                                  "message": "Superseded effect for this email"}}, 409
    # The id allocator is durable and non-reusing: the next suffix
    # comes from the stored counter, which airtable_observe_ids has
    # already advanced past every suffix the universe and the ledger
    # have ever carried (and which serving a list also advances, so
    # even a never-written seeded id is never reassigned). Suffixes
    # longer than 18 digits are not allocator ids and are never
    # parsed — an unbounded suffix must not crash allocation after
    # an insert has already landed — and the assignment loop below
    # additionally skips any candidate id the collection already
    # holds, at any length, so the counter can never land on an
    # existing record's id.
    stored_next, = db.execute("SELECT value FROM airtable_meta WHERE key='next_suffix'").fetchone()
    ledger_suffixes = []
    for (raw,) in db.execute("SELECT CAST(payload AS BLOB) FROM effects WHERE origin=? "
                             "AND resource='records'", (AIRTABLE,)):
        try:
            saved = json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            continue
        saved_id = saved.get("id") if isinstance(saved, dict) else None
        if isinstance(saved_id, str) and saved_id.startswith("rec"):
            suffix = saved_id[3:]
            if suffix.isdecimal() and len(suffix) <= 18:
                ledger_suffixes.append(int(suffix))
    next_suffix = max([int(stored_next) - 1] + ledger_suffixes)
    results, created_ids, updated_ids = [], [], []
    for item in data["records"]:
        fields = item["fields"]
        marker = fields["ErrandEffect"]
        key = "marker:" + marker
        prior = db.execute("SELECT payload FROM effects WHERE origin=? AND resource='records' "
                           "AND business_key=?", (AIRTABLE, key)).fetchone()
        if prior:
            # The reply carries the identity the destination
            # currently exposes for this binding (the universe's
            # marked record for the email), not the identity the
            # ledger payload was first stored with: the two can
            # differ when a seeded record adopted the binding, and
            # the caller verifies against what it can see.
            marked = marked_by_email.get(fields["Email"], [])
            saved = json.loads(prior[0])
            if len(marked) == 1:
                saved = {"id": marked[0]["id"], "createdTime": marked[0]["createdTime"],
                         "fields": saved["fields"]}
            else:
                # No marked record stands for the email (it was
                # replaced by an unmarked record holding the same
                # payload): the reply carries the identity the
                # destination currently exposes for that payload,
                # which is what the caller verified and what it
                # checks the reply against.
                visible = by_email.get(fields["Email"])
                if visible is not None and {k: v for k, v in visible["fields"].items()
                                             if k not in ("ErrandEffect", "ErrandEffectHistory")} \
                        == {k: v for k, v in saved["fields"].items() if k != "ErrandEffect"}:
                    saved = {"id": visible["id"], "createdTime": visible["createdTime"],
                             "fields": saved["fields"]}
            results.append(saved)
            updated_ids.append(saved["id"])
            continue
        if marker in seeded_bindings:
            _, _, record_h = seeded_bindings[marker]
            results.append({"id": record_h["id"], "createdTime": record_h["createdTime"],
                            "fields": fields})
            updated_ids.append(record_h["id"])
            continue
        existing = by_email.get(fields["Email"])
        if existing is not None:
            record = {"id": existing["id"], "createdTime": existing["createdTime"],
                      "fields": fields}
        elif preview:
            # A preview must not consume the durable id sequence, and
            # separate preview chunks cannot see each other's
            # would-be records: derive the would-be id from the
            # email, so every chunk of one preview agrees and no two
            # new emails collide, suffixing past any id the collection
            # already holds. Dispatch assigns the numeric id.
            would_be = "recp" + hashlib.sha256(fields["Email"].encode()).hexdigest()[:10]
            taken = {record["id"] for record in universe} | {r["id"] for r in results}
            while would_be in taken:
                would_be += "x"
            record = {"id": would_be,
                      "createdTime": airtable_created(fields["Updated"]), "fields": fields}
        else:
            taken = {r["id"] for r in universe} | {r["id"] for r in results} \
                | {row[0] for row in db.execute("SELECT id FROM airtable_seen_ids")}
            next_suffix += 1
            while f"rec{next_suffix}" in taken:
                next_suffix += 1
            record = {"id": f"rec{next_suffix}",
                      "createdTime": airtable_created(fields["Updated"]), "fields": fields}
        if not preview:
            db.execute("INSERT INTO effects VALUES (?,?,?,?)",
                       (AIRTABLE, "records", key, json.dumps(record, sort_keys=True)))
            # The expectation this effect leaves for its record:
            # reconstruction overlays the effect only while the
            # destination still holds exactly this payload — the
            # pre-image a replacing effect found, or the payload a
            # creating effect wrote (prefixed, so reconstruction
            # can tell a created record, whose existence IS the
            # effect, from a replaced one, whose record can be
            # deleted) — so a later edit to the record is served as
            # itself rather than hidden under the ledger's copy. An
            # effect with NO expectation row is a legacy effect,
            # written before expectations were recorded;
            # reconstruction applies it as it was written.
            db.execute("INSERT OR REPLACE INTO airtable_replaced VALUES (?,?)",
                       (key, airtable_payload_digest(existing["fields"]) if existing is not None
                        else "created:" + airtable_payload_digest(fields)))
        by_email[fields["Email"]] = record
        results.append(record)
        (updated_ids if existing is not None else created_ids).append(record["id"])
    if not preview:
        db.execute("UPDATE airtable_meta SET value=? WHERE key='next_suffix'",
                   (str(next_suffix + 1),))
    # The vendor's upsert reply also names the created and updated
    # record ids in their own arrays; the adapter verifies them
    # against the records and its own traversal.
    return {"records": results, "createdRecords": created_ids,
            "updatedRecords": updated_ids}, 200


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
            if host == AIRTABLE and method == "GET" and url.path == AIRTABLE_PATH:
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
    if status == 429:
        # Slack models throttling as 429 with a Retry-After header, which the
        # handler's JSON-only reply helper cannot express; write it raw.
        raw = json.dumps(result).encode()
        handler.send_response(429)
        handler.send_header("Retry-After", str(result.get("retry_after", 1)))
        handler.end_headers()
        handler.wfile.write(raw)
        return
    handler.reply(result, status)
