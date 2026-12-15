"""Job-facing adapters for the three B-06 loopback sandboxes."""
from datetime import datetime, timezone
import hashlib
import json
import re
import time
from urllib.parse import urlencode

from reference_connectors import PAGE_SIZE, receipt_id

REST = "rest.test"
SLACK = "slack.test"
STRIPE = "stripe.test"
GITHUB = "github.test"
SHEETS = "sheets.test"
PAIRS = (
    {"crm": REST, "warehouse": REST},
    {"crm": SLACK, "warehouse": REST},
    {"crm": REST, "warehouse": STRIPE},
    {"crm": GITHUB, "warehouse": GITHUB},
    {"crm": REST, "warehouse": SLACK},
    {"crm": SLACK, "warehouse": SLACK},
    {"crm": SHEETS, "warehouse": SHEETS},
    {"crm": STRIPE, "warehouse": STRIPE},
)
OPERATIONS = {
    ("crm", REST, "GET", "contacts"): "read",
    ("crm", REST, "GET", "changes"): "read",
    ("crm", REST, "GET", "invoices"): "read",
    ("warehouse", REST, "POST", "contacts"): "upsert",
    ("crm", SLACK, "GET", "contacts"): "read",
    ("warehouse", SLACK, "POST", "messages"): "post",
    ("warehouse", STRIPE, "POST", "invoice-drafts"): "stage",
    ("crm", GITHUB, "GET", "issues"): "read",
    ("warehouse", GITHUB, "POST", "issues"): "create",
    ("warehouse", GITHUB, "POST", "comments"): "comment",
    ("crm", SHEETS, "GET", "values"): "read",
    ("warehouse", SHEETS, "POST", "values"): "append",
    ("crm", STRIPE, "GET", "charges"): "read",
    ("crm", STRIPE, "GET", "subscriptions"): "read",
    ("crm", STRIPE, "GET", "invoices"): "read",
}
STRIPE_READ_RESOURCES = {"charges", "subscriptions", "invoices"}
STRIPE_READ_SCOPES = {"charges:read", "subscriptions:read", "invoices:read"}
STRIPE_SCOPES = STRIPE_READ_SCOPES | {"invoice_items:write"}
STRIPE_MAX_ATTEMPTS = 3
STRIPE_TRAVERSAL_LIMIT = 1024 * PAGE_SIZE
STRIPE_SUBSCRIPTION_STATUSES = {"active", "past_due", "canceled", "trialing", "incomplete"}
STRIPE_INVOICE_STATUSES = {"draft", "open", "paid", "void", "uncollectible"}
SHEETS_SPREADSHEET = "errand-fixture-sheet"
SHEETS_READ_SHEET = "Contacts"
SHEETS_TARGETS = {"Appends", "Quota", "Flood"}
SHEETS_READ_SCOPES = {"spreadsheets.readonly", "spreadsheets"}
SHEETS_WRITE_SCOPES = {"spreadsheets"}
SHEETS_SCOPES = {"spreadsheets.readonly", "spreadsheets"}
SHEETS_MAX_ATTEMPTS = 3
SHEETS_TRAVERSAL_LIMIT = 1024 * PAGE_SIZE
GITHUB_REPO = "/repos/errand-fixture/demo"
GITHUB_STATES = {"open", "closed"}
ORIGINS = {host for _, host, _, _ in OPERATIONS}
SLACK_SCOPES = {"users:read", "users:read.email", "chat:write", "channels:history"}
SLACK_DIRECTORY_SCOPES = {"users:read", "users:read.email"}
SLACK_POST_SCOPES = {"chat:write"}
SLACK_HISTORY_SCOPES = {"channels:history"}
SLACK_CHANNELS = {"C-GENERAL", "C-OTHER", "C-RATE", "C-FLOOD"}
SLACK_JOINED_CHANNELS = {"C-GENERAL", "C-RATE", "C-FLOOD"}
SLACK_MAX_ATTEMPTS = 3


class Throttled(ValueError):
    """The vendor throttled the request (HTTP 429 with Retry-After). The
    contract classifies throttling separately from a generic refusal: the
    adapter retries a bounded number of times, then surfaces this error."""

    def __init__(self, retry_after):
        super().__init__(f"Vendor throttling: retry after {retry_after}s")
        self.retry_after = retry_after


def wire_key(receipt):
    return hashlib.sha256(receipt.encode()).hexdigest()


def valid_contact(row):
    return (isinstance(row, dict) and set(row) <= {"id", "name", "email", "updated_at"}
            and all(isinstance(v, str) for v in row.values()) and bool(row.get("email"))
            and bool(row.get("updated_at")))


def read_rest(resource, after, send):
    path = "/" + resource
    if resource == "changes":
        path += "?" + urlencode({"after": after})
    page = send("GET", path)
    total = page.get("total")
    rows = page.get("items")
    if type(total) is not int or total < 0 or not isinstance(rows, list):
        raise ValueError("Invalid REST page")
    batch = dict(rows=rows, expected=total)
    if resource == "changes":
        count = min(PAGE_SIZE, total - after)
        positions = page.get("positions")
        batch.update(expected=count, cursor=after + len(rows),
                     contiguous=count >= 0 and positions == list(range(after + 1, after + count + 1)))
    return batch


def read_slack(send):
    rows = []
    cursor = ""
    seen = set()
    while True:
        query = {"limit": PAGE_SIZE}
        if cursor:
            query["cursor"] = cursor
        page = slack_send(send, "GET", "/api/users.list?" + urlencode(query))
        if page.get("ok") is not True:
            if page.get("error") in {"invalid_auth", "token_expired", "missing_scope"}:
                raise PermissionError("Slack fixture authorization refused")
            raise ValueError("Slack directory request refused")
        if not isinstance(page.get("members"), list):
            raise ValueError("Invalid Slack directory page")
        for member in page["members"]:
            updated = member["updated"]
            if type(updated) is not int or not all(isinstance(value, str) for value in
                    (member["id"], member["real_name"], member["profile"]["email"])):
                raise ValueError("Invalid Slack member")
            timestamp = datetime.fromtimestamp(updated, timezone.utc).isoformat(timespec="seconds")
            rows.append(dict(id=member["id"], email=member["profile"]["email"],
                             name=member["real_name"], updated_at=timestamp))
        cursor = page["response_metadata"]["next_cursor"]
        if cursor == "":
            return dict(rows=rows, expected=len(rows))
        if not isinstance(cursor, str) or cursor in seen or len(seen) >= 1024:
            raise ValueError("Invalid Slack continuation")
        seen.add(cursor)


def valid_slack_message(row):
    return (isinstance(row, dict) and set(row) == {"key", "channel", "text"}
            and all(isinstance(row[k], str) and row[k] for k in ("key", "channel", "text"))
            and row["channel"].startswith("C"))


SLACK_HISTORY_LIMIT = 1024 * PAGE_SIZE


def slack_send(send, method, path, *args):
    """One Slack wire call with the throttling discipline: HTTP 429 is
    classified as throttling, retried after the vendor's Retry-After
    (capped for the local double) up to SLACK_MAX_ATTEMPTS total tries."""
    attempt = 0
    while True:
        attempt += 1
        try:
            return send(method, path, *args)
        except Throttled as err:
            if attempt >= SLACK_MAX_ATTEMPTS:
                raise
            time.sleep(min(err.retry_after, 2))


def find_slack_marker(send, channel, marker):
    """Stream the channel's history page by page (conversations.history,
    cursor pagination) looking for the marker. Returns (message, capped):
    the message carrying the marker, or None when the channel was fully
    searched; capped says the history reached the traversal limit, in
    which case absence was not proven. Pages are examined as they arrive,
    so a replay resolves on the page that holds its marker however long
    the history grows."""
    cursor, seen, count = "", set(), 0
    while True:
        query = {"channel": channel, "limit": PAGE_SIZE}
        if cursor:
            query["cursor"] = cursor
        page = slack_send(send, "GET", "/api/conversations.history?" + urlencode(query))
        if page.get("ok") is not True:
            error = page.get("error")
            if error in {"invalid_auth", "token_expired", "missing_scope"}:
                raise PermissionError("Slack fixture authorization refused")
            if error in {"channel_not_found", "not_in_channel"}:
                raise ValueError(f"Slack history refused: {error}")
            raise ValueError("Slack history request refused")
        messages = page.get("messages")
        metadata = page.get("response_metadata")
        if not isinstance(messages, list) or not isinstance(metadata, dict) \
                or not isinstance(metadata.get("next_cursor"), str):
            raise ValueError("Invalid Slack history page")
        for message in messages:
            if not (isinstance(message, dict) and set(message) == {"ts", "channel", "text"}
                    and message["channel"] == channel
                    and isinstance(message["ts"], str) and message["ts"]
                    and isinstance(message["text"], str)):
                raise ValueError("Invalid Slack history page")
            count += 1
            if count > SLACK_HISTORY_LIMIT:
                return None, True
            if message["text"].endswith(marker):
                return message, False
        cursor = metadata["next_cursor"]
        if cursor == "":
            return None, count >= SLACK_HISTORY_LIMIT
        if cursor in seen or len(seen) >= 1024:
            raise ValueError("Invalid Slack continuation")
        seen.add(cursor)


def write_slack(row, send):
    receipt = json.dumps([SLACK, "messages", row["key"]], separators=(",", ":"))
    key = wire_key(receipt)
    marker = github_marker(key)
    text = row["text"] + "\n" + marker
    # chat.postMessage accepts no idempotency key, so the adapter owns the
    # business-key guarantee, and the key is global, not per-channel:
    # search every known channel's history for the marker before posting.
    # A replay finds its own message and never re-posts; the key found in
    # any other channel, or with a changed text, is a conflict.
    capped = False
    for channel in sorted(SLACK_CHANNELS):
        found, at_cap = find_slack_marker(send, channel, marker)
        capped = capped or at_cap
        if found is not None:
            if channel != row["channel"] or found["text"] != text:
                raise ValueError("Conflicting sandbox effect")
            return receipt
    if capped:
        # Some channel's history is at the traversal cap, so the key's
        # absence was not proven everywhere. A new write fails closed
        # instead of committing an effect whose replay might exceed the
        # cap — but only after every channel was searched, so an existing
        # effect in any channel stays replayable.
        raise ValueError("Slack history at traversal capacity")
    body = json.dumps({"channel": row["channel"], "text": text})
    reply = slack_send(send, "POST", "/api/chat.postMessage", body, "application/json", key)
    if reply.get("ok") is not True:
        error = reply.get("error")
        if error in {"invalid_auth", "token_expired", "missing_scope"}:
            raise PermissionError("Slack fixture authorization refused")
        if error in {"channel_not_found", "not_in_channel"}:
            raise ValueError(f"Slack post refused: {error}")
        raise ValueError("Slack post refused")
    message = reply.get("message")
    if (reply.get("channel") != row["channel"] or not isinstance(reply.get("ts"), str)
            or not reply["ts"] or not isinstance(message, dict) or message.get("text") != text):
        raise ValueError("Unverified Slack message")
    return receipt


def write_row(host, resource, row, send):
    receipt = receipt_id(host, resource, row)
    key = wire_key(receipt)
    if host == REST:
        event = {"id": receipt, "type": "contact.updated", "data": row}
        reply = send("POST", "/hooks/contacts", json.dumps(event), "application/json", key)
        if reply.get("accepted") is not True or reply.get("receipt") != receipt:
            raise ValueError("Unverified webhook receipt")
    else:
        form = {"customer": row["payee"], "amount": row["amount_minor"],
                "currency": row["currency"].lower(), "metadata[invoice]": row["invoice"],
                "metadata[errand_effect]": key}
        reply = send("POST", "/v1/invoiceitems", urlencode(form), "application/x-www-form-urlencoded", key)
        if (reply.get("object") != "invoiceitem" or reply.get("livemode") is not False
                or not isinstance(reply.get("id"), str) or not reply["id"].startswith("ii_")
                or type(reply.get("amount")) is not int or reply["amount"] != row["amount_minor"]
                or reply.get("currency") != form["currency"] or reply.get("customer") != row["payee"]
                or reply.get("metadata") != {"invoice": row["invoice"], "errand_effect": key}):
            raise ValueError("Unverified test invoice item")
    return receipt


def valid_issue(row):
    return (isinstance(row, dict) and set(row) == {"number", "title", "body", "state", "updated_at"}
            and type(row["number"]) is int and row["number"] > 0
            and all(isinstance(row[k], str) and row[k] for k in ("title", "state", "updated_at"))
            and isinstance(row["body"], str) and row["state"] in GITHUB_STATES)


def valid_github_write(resource, row):
    if resource == "issues":
        return (isinstance(row, dict) and set(row) == {"key", "title", "body"}
                and all(isinstance(row[k], str) and row[k] for k in ("key", "title", "body")))
    if resource == "comments":
        return (isinstance(row, dict) and set(row) == {"key", "issue_number", "body"}
                and isinstance(row["key"], str) and bool(row["key"])
                and type(row["issue_number"]) is int and row["issue_number"] > 0
                and isinstance(row["body"], str) and bool(row["body"]))
    return False


GITHUB_TRAVERSAL_LIMIT = 1024 * PAGE_SIZE


def github_page(send, path):
    """One GitHub list page. The vendor's Link header arrives modeled as the
    link_next field because the broker reply envelope is a JSON object. The
    first page's declared total is pinned: a later page that restates it is
    drift, and the accumulated rows must reconcile with it exactly."""
    rows, seen, page_number, total = [], set(), 1, None
    while True:
        page = send("GET", f"{path}?per_page={PAGE_SIZE}&page={page_number}")
        declared, items, nxt = page.get("total_count"), page.get("items"), page.get("link_next")
        if type(declared) is not int or declared < 0 or not isinstance(items, list) or not isinstance(nxt, str):
            raise ValueError("Invalid GitHub page")
        if total is None:
            total = declared
        elif declared != total:
            raise ValueError("GitHub total changed during traversal")
        rows.extend(items)
        if nxt == "":
            break
        expected = f"page:{page_number + 1}"
        if nxt != expected or nxt in seen or len(seen) >= 1024:
            raise ValueError("Invalid GitHub continuation")
        seen.add(nxt)
        page_number += 1
    if len(rows) != total:
        raise ValueError("Incomplete GitHub traversal")
    return rows


def read_github(send):
    rows = github_page(send, GITHUB_REPO + "/issues")
    if not all(valid_issue(row) for row in rows):
        raise ValueError("Invalid GitHub issue")
    if len({row["number"] for row in rows}) != len(rows):
        raise ValueError("Duplicate GitHub issue")
    return dict(rows=rows, expected=len(rows))


def github_marker(key):
    return f"<!-- errand-effect:{key} -->"


def write_github(resource, row, send):
    receipt = json.dumps([GITHUB, resource, row["key"]], separators=(",", ":"))
    key = wire_key(receipt)
    marker = github_marker(key)
    if resource == "issues":
        existing = {item["number"]: item for item in read_github(send)["rows"]}
        for item in existing.values():
            if item["body"].endswith(marker):
                if item["title"] != row["title"] or item["body"] != row["body"] + "\n" + marker:
                    raise ValueError("Conflicting sandbox effect")
                return receipt
        if len(existing) >= GITHUB_TRAVERSAL_LIMIT:
            raise ValueError("GitHub collection at traversal capacity")
        reply = send("POST", GITHUB_REPO + "/issues",
                     json.dumps({"title": row["title"], "body": row["body"] + "\n" + marker}),
                     "application/json", key)
        if (not valid_issue(reply) or reply["title"] != row["title"]
                or reply["body"] != row["body"] + "\n" + marker or reply["state"] != "open"
                or reply["number"] in existing):
            raise ValueError("Unverified GitHub issue")
        return receipt
    number = row["issue_number"]
    comments = github_page(send, f"{GITHUB_REPO}/issues/{number}/comments")
    if any(not (isinstance(comment, dict) and set(comment) == {"id", "issue_number", "body"}
                and type(comment["id"]) is int and comment["id"] > 0
                and type(comment["issue_number"]) is int and comment["issue_number"] == number
                and isinstance(comment["body"], str)) for comment in comments):
        raise ValueError("Invalid GitHub comment")
    if len({comment["id"] for comment in comments}) != len(comments):
        raise ValueError("Duplicate GitHub comment")
    for comment in comments:
        if comment["body"].endswith(marker):
            if comment["body"] != row["body"] + "\n" + marker:
                raise ValueError("Conflicting sandbox effect")
            return receipt
    # A business key is global across issues, and the adapter — not the
    # destination — owns that guarantee: scan every other issue's comments
    # for the marker before creating. A key found anywhere else is a
    # conflict, never a second durable effect under the same receipt.
    for other in read_github(send)["rows"]:
        if other["number"] == number:
            continue
        for comment in github_page(send, f"{GITHUB_REPO}/issues/{other['number']}/comments"):
            if isinstance(comment, dict) and isinstance(comment.get("body"), str) \
                    and comment["body"].endswith(marker):
                raise ValueError("Conflicting sandbox effect")
    if len(comments) >= GITHUB_TRAVERSAL_LIMIT:
        raise ValueError("GitHub collection at traversal capacity")
    reply = send("POST", f"{GITHUB_REPO}/issues/{number}/comments",
                 json.dumps({"body": row["body"] + "\n" + marker}), "application/json", key)
    if (not isinstance(reply, dict) or set(reply) != {"id", "issue_number", "body"}
            or type(reply["id"]) is not int or reply["id"] <= 0
            or type(reply["issue_number"]) is not int or reply["issue_number"] != number
            or reply["body"] != row["body"] + "\n" + marker):
        raise ValueError("Unverified GitHub comment")
    return receipt


def sheets_send(send, method, path, *args):
    """One Sheets wire call with the quota discipline: HTTP 429 (quota
    exceeded) is classified as throttling, retried after the vendor's
    Retry-After (capped for the local double) up to SHEETS_MAX_ATTEMPTS
    total tries, then surfaced as Throttled."""
    attempt = 0
    while True:
        attempt += 1
        try:
            return send(method, path, *args)
        except Throttled as err:
            if attempt >= SHEETS_MAX_ATTEMPTS:
                raise
            time.sleep(min(err.retry_after, 2))


def sheets_values(send, sheet):
    """Read one sheet's values in PAGE_SIZE row chunks. The double models
    the spreadsheet's declared total (its grid row count from the Sheets
    metadata) as total_rows on every chunk: the first chunk pins it, a
    later chunk that restates it is drift, and the accumulated rows must
    reconcile with it exactly before anything commits."""
    rows, total = [], None
    while True:
        page = sheets_send(send, "GET",
                           f"/v4/spreadsheets/{SHEETS_SPREADSHEET}/values/{sheet}?"
                           + urlencode({"offset": len(rows), "limit": PAGE_SIZE}))
        declared, values = page.get("total_rows"), page.get("values")
        if page.get("range") != sheet or page.get("majorDimension") != "ROWS" \
                or type(declared) is not int or declared < 0 or not isinstance(values, list):
            raise ValueError("Invalid Sheets page")
        if total is None:
            total = declared
        elif declared != total:
            raise ValueError("Sheets total changed during traversal")
        if not values and len(rows) < total:
            raise ValueError("Incomplete Sheets traversal")
        if len(values) < PAGE_SIZE and len(rows) + len(values) < total:
            # A non-final chunk must be full: a short intermediate page
            # means rows were skipped or the range moved mid-traversal.
            raise ValueError("Short Sheets page during traversal")
        rows.extend(values)
        if len(rows) > total or len(rows) > SHEETS_TRAVERSAL_LIMIT:
            raise ValueError("Sheets traversal exceeds declared total")
        if len(rows) == total:
            return rows


def valid_sheet_row(values):
    # Cells are strings; a cell may be empty (the fixture's fourth contact
    # carries an empty email, which the job layer — not the connector —
    # rejects). Identity and timestamp cells must be present.
    return (isinstance(values, list) and len(values) == 4
            and all(isinstance(cell, str) for cell in values)
            and bool(values[0]) and bool(values[3]))


def read_sheets(send):
    rows = []
    for values in sheets_values(send, SHEETS_READ_SHEET):
        if not valid_sheet_row(values):
            raise ValueError("Invalid Sheets row")
        rows.append(dict(id=values[0], email=values[1], name=values[2], updated_at=values[3]))
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Duplicate Sheets row")
    return dict(rows=rows, expected=len(rows))


def valid_sheets_write(row):
    return (isinstance(row, dict)
            and set(row) == {"key", "sheet", "id", "email", "name", "updated_at"}
            and all(isinstance(row[k], str) and row[k]
                    for k in ("key", "sheet", "id", "email", "name", "updated_at"))
            and row["sheet"] in SHEETS_TARGETS)


def sheets_marker(key):
    return f"errand-effect:{key}"


def write_sheets(row, send):
    receipt = json.dumps([SHEETS, "values", row["key"]], separators=(",", ":"))
    key = wire_key(receipt)
    marker = sheets_marker(key)
    values = [row["id"], row["email"], row["name"], row["updated_at"], marker]
    # values.append accepts no idempotency key, so the adapter owns the
    # business-key guarantee, and the key is global across target sheets:
    # search every target sheet for the marker before appending. A replay
    # finds its own row and never re-appends; the key found in another
    # sheet, or with changed cells, is a conflict.
    # Scan every target sheet fully before deciding: an identical match
    # in the target sheet does not excuse a conflicting marker elsewhere,
    # and the cap refusal is deferred until all sheets were searched so
    # an existing effect stays replayable.
    capped = False
    matched = False
    for sheet in sorted(SHEETS_TARGETS):
        found = sheets_values(send, sheet)
        capped = capped or len(found) >= SHEETS_TRAVERSAL_LIMIT
        for existing in found:
            if not (isinstance(existing, list) and len(existing) == 5
                    and all(isinstance(cell, str) for cell in existing)):
                # An append-target row that is not exactly the appended
                # shape is ambiguous: it could conceal this key's marker
                # in an extra cell, so dedupe cannot be proven. Refuse.
                raise ValueError("Invalid Sheets row in append target")
            if existing[4] == marker:
                if sheet != row["sheet"] or existing != values:
                    raise ValueError("Conflicting sandbox effect")
                matched = True
    if matched:
        return receipt
    if capped:
        raise ValueError("Sheets collection at traversal capacity")
    body = json.dumps({"range": row["sheet"], "majorDimension": "ROWS", "values": [values]})
    reply = sheets_send(send, "POST",
                        f"/v4/spreadsheets/{SHEETS_SPREADSHEET}/values/{row['sheet']}:append?"
                        + urlencode({"valueInputOption": "RAW"}),
                        body, "application/json", key)
    updates = reply.get("updates")
    table = re.fullmatch(re.escape(row["sheet"]) + r"!A1:E([1-9][0-9]*)", reply.get("tableRange") or "")
    updated = re.fullmatch(re.escape(row["sheet"]) + r"!A([1-9][0-9]*):E([1-9][0-9]*)",
                           (updates or {}).get("updatedRange") or "") \
        if isinstance(updates, dict) else None
    if (reply.get("spreadsheetId") != SHEETS_SPREADSHEET
            or table is None or updated is None
            or updated.group(1) != updated.group(2)
            or table.group(1) != updated.group(1)
            or not isinstance(updates, dict)
            or updates.get("updatedRows") != 1
            or updates.get("updatedColumns") != 5 or updates.get("updatedCells") != 5):
        raise ValueError("Unverified Sheets append")
    return receipt


def stripe_send(send, method, path, *args):
    """One Stripe wire call with the rate-limit discipline: HTTP 429
    (rate_limit_error) is classified as throttling, retried after the
    vendor's Retry-After (capped for the local double) up to
    STRIPE_MAX_ATTEMPTS total tries, then surfaced as Throttled."""
    attempt = 0
    while True:
        attempt += 1
        try:
            return send(method, path, *args)
        except Throttled as err:
            if attempt >= STRIPE_MAX_ATTEMPTS:
                raise
            time.sleep(min(err.retry_after, 2))


STRIPE_ID_SUFFIX = re.compile(r"[A-Za-z0-9_-]+")


def stripe_id(value, prefix):
    return (isinstance(value, str) and value.startswith(prefix)
            and STRIPE_ID_SUFFIX.fullmatch(value[len(prefix):]) is not None)


def stripe_currency(value):
    return (isinstance(value, str) and len(value) == 3 and value.isascii()
            and value.islower() and value.isalpha())


def valid_stripe_object(resource, obj):
    """One test-mode object from a Stripe list. The shape is exact: any
    extra or missing field, a live-mode object, or a mistyped amount is
    drift and refuses the whole traversal."""
    if not isinstance(obj, dict) or obj.get("livemode") is not False \
            or type(obj.get("created")) is not int:
        return False
    if resource == "charges":
        return (set(obj) == {"id", "object", "amount", "currency", "customer", "livemode", "paid", "created"}
                and stripe_id(obj["id"], "ch_")
                and obj["object"] == "charge" and type(obj["amount"]) is int and obj["amount"] >= 0
                and stripe_currency(obj["currency"])
                and stripe_id(obj["customer"], "cus_")
                and type(obj["paid"]) is bool)
    if resource == "subscriptions":
        return (set(obj) == {"id", "object", "customer", "status", "livemode", "created", "current_period_end"}
                and stripe_id(obj["id"], "sub_")
                and obj["object"] == "subscription"
                and stripe_id(obj["customer"], "cus_")
                and isinstance(obj["status"], str) and obj["status"] in STRIPE_SUBSCRIPTION_STATUSES
                and type(obj["current_period_end"]) is int)
    return (set(obj) == {"id", "object", "customer", "amount_due", "total", "currency", "status",
                         "livemode", "created"}
            and stripe_id(obj["id"], "in_")
            and obj["object"] == "invoice"
            and stripe_id(obj["customer"], "cus_")
            and type(obj["amount_due"]) is int and obj["amount_due"] >= 0
            and type(obj["total"]) is int and obj["total"] >= 0
            and stripe_currency(obj["currency"])
            and isinstance(obj["status"], str) and obj["status"] in STRIPE_INVOICE_STATUSES)


def read_stripe(resource, send):
    """Traverse one Stripe list with starting_after cursor pagination.
    Stripe lists carry no declared total, so completeness is proven by
    the traversal itself: every page must be a well-formed list object
    for this resource, a non-final page must be exactly full, the
    cursor must advance to the last object's id, no continuation page
    may be empty, and no object id may repeat — a repeat with different
    fields is mid-traversal drift, an identical repeat means the cursor
    looped. The double also models a collection version on every page
    (see below), pinned on the first page. Anything else refuses the
    read before any row commits."""
    if resource not in STRIPE_READ_RESOURCES:
        raise ValueError("Unknown Stripe read resource")
    rows, seen, starting_after, pages, version = [], {}, None, 0, None
    while True:
        query = {"limit": PAGE_SIZE}
        if starting_after is not None:
            query["starting_after"] = starting_after
        page = stripe_send(send, "GET", f"/v1/{resource}?" + urlencode(query))
        data = page.get("data")
        if page.get("object") != "list" or page.get("url") != f"/v1/{resource}" \
                or not isinstance(data, list) or type(page.get("has_more")) is not bool \
                or not isinstance(page.get("collection_version"), str) \
                or not page["collection_version"]:
            raise ValueError("Invalid Stripe list page")
        if version is None:
            version = page["collection_version"]
        elif page["collection_version"] != version:
            # The double models a collection version on every list page
            # (a snapshot fingerprint of the full ordered collection,
            # the same modeling pattern as GitHub's link_next field):
            # the first page pins it, and a page that restates it means
            # the collection changed mid-traversal — an object moved,
            # vanished, or was rewritten — so nothing commits.
            raise ValueError("Stripe collection changed during traversal")
        if not data:
            if starting_after is None and not page["has_more"]:
                if hashlib.sha256(json.dumps([], sort_keys=True).encode()).hexdigest() != version:
                    raise ValueError("Stripe collection changed during traversal")
                return dict(rows=[], expected=0)
            # An empty continuation after a page that promised more is
            # silent truncation, never a legitimate end of the list.
            raise ValueError("Empty Stripe page during traversal")
        if len(data) > PAGE_SIZE or (page["has_more"] and len(data) != PAGE_SIZE):
            # A page never exceeds the requested limit, and a non-final
            # page is exactly full by construction of the cursor: a
            # short one means objects were skipped or the collection
            # moved mid-traversal.
            raise ValueError("Invalid Stripe page size during traversal")
        for obj in data:
            if not valid_stripe_object(resource, obj):
                raise ValueError("Invalid Stripe object")
            prior = seen.get(obj["id"])
            if prior is not None:
                if prior != obj:
                    raise ValueError("Stripe object changed during traversal")
                raise ValueError("Duplicate Stripe object")
            seen[obj["id"]] = obj
            rows.append(obj)
            if len(rows) > STRIPE_TRAVERSAL_LIMIT:
                raise ValueError("Stripe traversal exceeds limit")
        if not page["has_more"]:
            # Terminal reconciliation: the accumulated ordered rows
            # must reproduce the pinned collection fingerprint exactly.
            # A page that ends the traversal early (premature
            # has_more=false) or omits an object while restating the
            # correct version is caught here, not silently committed.
            if hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest() != version:
                raise ValueError("Stripe traversal does not reconcile with the collection version")
            return dict(rows=rows, expected=len(rows))
        cursor = data[-1]["id"]
        if cursor == starting_after:
            raise ValueError("Invalid Stripe continuation")
        starting_after = cursor
        pages += 1
        if pages > 1024:
            raise ValueError("Invalid Stripe continuation")


def request(host, method, resource, rows, after, send):
    if method == "GET":
        if host == GITHUB:
            return read_github(send)
        if host == SHEETS:
            return read_sheets(send)
        if host == STRIPE:
            return read_stripe(resource, send)
        return read_slack(send) if host == SLACK else read_rest(resource, after or 0, send)
    if host == SHEETS:
        # Validate the whole batch before any wire call, as with Slack:
        # one key with two payloads is refused whole; identical duplicates
        # collapse to one append.
        unique = []
        for row in rows:
            if any(u["key"] == row["key"] and u != row for u in unique):
                raise ValueError("Conflicting sandbox effect")
            if all(u != row for u in unique):
                unique.append(row)
        receipts = [write_sheets(row, send) for row in unique]
        return {"committed": len(receipts), "receipts": receipts}
    if host == GITHUB:
        receipts = [write_github(resource, row, send) for row in rows]
        return {"committed": len(receipts), "receipts": receipts}
    if host == SLACK:
        # Validate the whole batch before any wire call: two rows under one
        # business key with different payloads are a conflict, refused
        # before the first row can commit (in preview and dispatch alike);
        # identical duplicates collapse to one write.
        unique = []
        for row in rows:
            if any(u["key"] == row["key"] and u != row for u in unique):
                raise ValueError("Conflicting sandbox effect")
            if all(u != row for u in unique):
                unique.append(row)
        receipts = [write_slack(row, send) for row in unique]
        return {"committed": len(receipts), "receipts": receipts}
    receipts = [write_row(host, resource, row, send) for row in rows]
    return {"committed": len(receipts), "receipts": receipts}
