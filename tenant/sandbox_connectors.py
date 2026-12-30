"""Job-facing adapters for the three B-06 loopback sandboxes."""
from datetime import datetime, timezone
import hashlib
import json
import re
import time
from urllib.parse import quote, urlencode

from reference_connectors import PAGE_SIZE, receipt_id

REST = "rest.test"
SLACK = "slack.test"
STRIPE = "stripe.test"
GITHUB = "github.test"
SHEETS = "sheets.test"
HUBSPOT = "hubspot.test"
AIRTABLE = "airtable.test"
PAIRS = (
    {"crm": REST, "warehouse": REST},
    {"crm": SLACK, "warehouse": REST},
    {"crm": REST, "warehouse": STRIPE},
    {"crm": GITHUB, "warehouse": GITHUB},
    {"crm": REST, "warehouse": SLACK},
    {"crm": SLACK, "warehouse": SLACK},
    {"crm": SHEETS, "warehouse": SHEETS},
    {"crm": STRIPE, "warehouse": STRIPE},
    {"crm": HUBSPOT, "warehouse": HUBSPOT},
    {"crm": AIRTABLE, "warehouse": AIRTABLE},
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
    ("crm", HUBSPOT, "GET", "contacts"): "read",
    ("crm", HUBSPOT, "GET", "companies"): "read",
    ("warehouse", HUBSPOT, "POST", "contacts"): "upsert",
    ("crm", AIRTABLE, "GET", "records"): "read",
    ("warehouse", AIRTABLE, "POST", "records"): "upsert",
}
AIRTABLE_BASE = "appErrandFixture"
AIRTABLE_TABLE = "Contacts"
AIRTABLE_PATH = f"/v0/{AIRTABLE_BASE}/{AIRTABLE_TABLE}"
AIRTABLE_KEY_FIELD = "Email"
AIRTABLE_FIELDS = {"Name", "Email", "Updated"}
AIRTABLE_READ_SCOPES = {"data.records:read"}
AIRTABLE_WRITE_SCOPES = {"data.records:write"}
AIRTABLE_SCOPES = AIRTABLE_READ_SCOPES | AIRTABLE_WRITE_SCOPES
AIRTABLE_MAX_ATTEMPTS = 3
AIRTABLE_MAX_RESTARTS = 3
AIRTABLE_TRAVERSAL_LIMIT = 1024 * PAGE_SIZE
AIRTABLE_BATCH_LIMIT = 10
HUBSPOT_CONTACT_DATA = ("email", "firstname", "lastname")
HUBSPOT_CONTACT_PROPERTIES = HUBSPOT_CONTACT_DATA + ("hs_lastmodifieddate", "errand_effect")
HUBSPOT_COMPANY_PROPERTIES = ("name", "domain", "hs_lastmodifieddate")
HUBSPOT_READ_SCOPES = {"crm.objects.contacts.read", "crm.objects.companies.read"}
HUBSPOT_WRITE_SCOPES = {"crm.objects.contacts.write"}
HUBSPOT_SCOPES = HUBSPOT_READ_SCOPES | HUBSPOT_WRITE_SCOPES
# HubSpot's published ceiling: a search query can page through at most
# 10,000 results, however large the declared total. A sync whose source
# total exceeds it cannot be reconciled in full, so the write falls
# back to per-email filtered searches (each reconciled on its own);
# a target whose own filtered total exceeds the ceiling refuses.
HUBSPOT_SEARCH_LIMIT = 10000
HUBSPOT_MAX_ATTEMPTS = 3
HUBSPOT_TRAVERSAL_LIMIT = 1024 * PAGE_SIZE
HUBSPOT_MARKER = re.compile(r"[0-9a-f]{64}")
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
SHEETS_CELL_LIMIT = SHEETS_TRAVERSAL_LIMIT * 26
SHEETS_PATH = f"/v4/spreadsheets/{SHEETS_SPREADSHEET}"
GITHUB_REPO = "/repos/errand-fixture/demo"
GITHUB_STATES = {"open", "closed"}
GITHUB_MAX_ATTEMPTS = 3
ORIGINS = {host for _, host, _, _ in OPERATIONS}
SLACK_SCOPES = {"users:read", "users:read.email", "chat:write", "channels:history"}
SLACK_DIRECTORY_SCOPES = {"users:read", "users:read.email"}
SLACK_POST_SCOPES = {"chat:write"}
SLACK_HISTORY_SCOPES = {"channels:history"}
SLACK_CHANNELS = {"C-GENERAL", "C-OTHER", "C-RATE", "C-FLOOD"}
SLACK_JOINED_CHANNELS = {"C-GENERAL", "C-RATE", "C-FLOOD"}
SLACK_MAX_ATTEMPTS = 3


class Throttled(ValueError):
    """A rate limit, distinct from a credential or generic refusal."""

    def __init__(self, retry_after, *, deadline=float("inf")):
        super().__init__(f"Vendor throttling: retry after {retry_after}s")
        self.retry_after = retry_after
        self.deadline = deadline

    def wait(self):
        """Leave time for a retry under the original execution identity.
        Never shorten the delay or start a fresh budget for another page."""
        if self.retry_after >= self.deadline - time.monotonic():
            raise self
        time.sleep(self.retry_after)
        if time.monotonic() >= self.deadline:
            raise self


class StaleOffset(ValueError):
    """The vendor refused a list offset as expired (HTTP 422
    LIST_RECORDS_ITERATOR_NOT_AVAILABLE). Airtable offsets are opaque and expire; the
    traversal restarts from the beginning rather than resuming
    mid-way, so a stale offset is a retryable traversal event, not
    data — bounded restarts, then a refusal."""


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
    members = {}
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
        metadata = page.get("response_metadata")
        if not isinstance(page.get("members"), list) or not isinstance(metadata, dict):
            raise ValueError("Invalid Slack directory page")
        for member in page["members"]:
            if not (isinstance(member, dict) and isinstance(member.get("id"), str) and member["id"].strip()
                    and isinstance(member.get("real_name"), str) and type(member.get("updated")) is int):
                raise ValueError("Invalid Slack member")
            profile = member.get("profile", {})
            if not isinstance(profile, dict):
                raise ValueError("Invalid Slack member profile")
            email = profile.get("email", "")
            if not isinstance(email, str):
                raise ValueError("Invalid Slack member email")
            # Even members without email must agree across overlapping pages.
            member_id = member["id"]
            if member_id in members:
                if members[member_id] != member:
                    raise ValueError("Conflicting Slack member for the same id")
                continue
            members[member_id] = member
            if not email.strip():
                continue
            try:
                timestamp = datetime.fromtimestamp(member["updated"], timezone.utc).isoformat(timespec="seconds")
            except (ValueError, OverflowError, OSError) as err:
                raise ValueError("Invalid Slack member timestamp") from err
            rows.append(dict(id=member_id, email=email,
                             name=member["real_name"], updated_at=timestamp))
        cursor = metadata.get("next_cursor")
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
    in full, up to SLACK_MAX_ATTEMPTS total tries."""
    attempt = 0
    while True:
        attempt += 1
        try:
            return send(method, path, *args)
        except Throttled as err:
            if attempt >= SLACK_MAX_ATTEMPTS:
                raise
            err.wait()


def find_slack_marker(send, channel, marker):
    """Check the bounded history for a unique match, including later pages."""
    found = None
    cursor, seen, count = "", set(), 0
    while True:
        query = {"channel": channel, "limit": PAGE_SIZE}
        if cursor:
            query["cursor"] = cursor
        page = slack_send(send, "GET", "/api/conversations.history?" + urlencode(query))
        if page.get("ok") is not True:
            error = page.get("error")
            if error in ("invalid_auth", "token_expired", "missing_scope"):
                raise PermissionError("Slack fixture authorization refused")
            if page.get("ok") is False and error in ("channel_not_found", "not_in_channel"):
                # Skip inaccessible history without discarding a marker
                # already seen if membership changed between pages.
                return found, count >= SLACK_HISTORY_LIMIT
            raise ValueError("Slack history request refused")
        messages = page.get("messages")
        metadata = page.get("response_metadata")
        if not isinstance(messages, list) or not isinstance(metadata, dict) \
                or not isinstance(metadata.get("next_cursor"), str):
            raise ValueError("Invalid Slack history page")
        for message in messages:
            if not (isinstance(message, dict) and message.get("channel") == channel
                    and isinstance(message.get("ts"), str) and message["ts"]
                    and isinstance(message.get("text"), str)):
                raise ValueError("Invalid Slack history page")
            count += 1
            if count > SLACK_HISTORY_LIMIT:
                return found, True
            if message["text"].endswith(marker):
                if found is not None:
                    raise ValueError("Conflicting sandbox effect")
                found = message
        cursor = metadata["next_cursor"]
        if cursor == "":
            return found, count >= SLACK_HISTORY_LIMIT
        if cursor in seen or len(seen) >= 1024:
            raise ValueError("Invalid Slack continuation")
        seen.add(cursor)


def scan_slack(row, send, marker, text):
    matched = None
    capped = False
    for channel in sorted(SLACK_CHANNELS):
        found, at_cap = find_slack_marker(send, channel, marker)
        capped = capped or at_cap
        if found is not None:
            if matched is not None or channel != row["channel"] or found["text"] != text:
                raise ValueError("Conflicting sandbox effect")
            matched = found["ts"]
    if matched is None and capped:
        raise ValueError("Slack history at traversal capacity")
    return matched


def write_slack(row, send, *, preview=False):
    receipt = json.dumps([SLACK, "messages", row["key"]], separators=(",", ":"))
    key = wire_key(receipt)
    marker = github_marker(key)
    text = row["text"] + "\n" + marker
    if scan_slack(row, send, marker, text) is not None:
        return receipt
    body = json.dumps({"channel": row["channel"], "text": text})
    reply = slack_send(send, "POST", "/api/chat.postMessage", body, "application/json")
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
    if not preview and scan_slack(row, send, marker, text) != reply["ts"]:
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


def github_retry_after(status, header, body):
    """Classify GitHub 403/429 responses using only wire signals.
    Without a delay, the one-minute fallback cannot fit a broker session."""
    if header and header.isdecimal():
        return int(header)
    if status == 429:
        return 60
    try:
        error = json.loads(body)
    except ValueError:
        return None
    message = error.get("message") if isinstance(error, dict) else None
    if isinstance(message, str) and message.lower().startswith((
            "api rate limit exceeded", "you have exceeded a primary rate limit",
            "you have exceeded a secondary rate limit")):
        return 60
    return None


def github_send(send, method, path, *args):
    """Retry only the refused page or POST, including during marker scans."""
    for attempt in range(1, GITHUB_MAX_ATTEMPTS + 1):
        try:
            return send(method, path, *args)
        except Throttled as err:
            if attempt == GITHUB_MAX_ATTEMPTS:
                raise
            err.wait()


def github_page(send, path):
    """Traverse a GitHub list. The vendor's Link header arrives modeled as the
    link_next field because the broker reply envelope is a JSON object. The
    first page's declared total is pinned: a later page that restates it is
    drift, and the accumulated rows must reconcile with it exactly."""
    query = "state=all&" if path == GITHUB_REPO + "/issues" else ""
    rows, seen, page_number, total = [], set(), 1, None
    while True:
        page = github_send(send, "GET", f"{path}?{query}per_page={PAGE_SIZE}&page={page_number}")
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


def github_issue_inventory(send):
    # Pull requests share issue numbers and consume page slots. Reconcile
    # the complete list before exposing only issues to reads and scans.
    issues, numbers = [], set()
    for item in github_page(send, GITHUB_REPO + "/issues"):
        if not isinstance(item, dict):
            raise ValueError("Invalid GitHub issue")
        row = item.copy()
        if "pull_request" in row and not isinstance(row.pop("pull_request"), dict):
            raise ValueError("Invalid GitHub pull request")
        if not valid_issue(row):
            raise ValueError("Invalid GitHub issue")
        if row["number"] in numbers:
            raise ValueError("Duplicate GitHub issue")
        numbers.add(row["number"])
        if "pull_request" not in item:
            issues.append(row)
    return issues, numbers


def read_github(send):
    rows, _ = github_issue_inventory(send)
    return dict(rows=rows, expected=len(rows))


def github_marker(key):
    return f"<!-- errand-effect:{key} -->"


def scan_github_issue(row, send, marker):
    issues, existing = github_issue_inventory(send)
    matched = None
    for item in issues:
        if item["body"].endswith(marker):
            if (matched is not None or item["title"] != row["title"]
                    or item["body"] != row["body"] + "\n" + marker):
                raise ValueError("Conflicting sandbox effect")
            matched = item["number"]
    if matched is None and len(existing) >= GITHUB_TRAVERSAL_LIMIT:
        raise ValueError("GitHub collection at traversal capacity")
    return matched, existing


def scan_github_comment(row, send, marker):
    number = row["issue_number"]
    comments = github_page(send, f"{GITHUB_REPO}/issues/{number}/comments")
    if any(not (isinstance(comment, dict) and set(comment) == {"id", "issue_number", "body"}
                and type(comment["id"]) is int and comment["id"] > 0
                and type(comment["issue_number"]) is int and comment["issue_number"] == number
                and isinstance(comment["body"], str)) for comment in comments):
        raise ValueError("Invalid GitHub comment")
    if len({comment["id"] for comment in comments}) != len(comments):
        raise ValueError("Duplicate GitHub comment")
    matched = None
    for comment in comments:
        if comment["body"].endswith(marker):
            if matched is not None or comment["body"] != row["body"] + "\n" + marker:
                raise ValueError("Conflicting sandbox effect")
            matched = comment["id"]
    # Even an exact match cannot rule out reuse on another issue.
    issues = read_github(send)["rows"]
    if not any(issue["number"] == number for issue in issues):
        raise ValueError("Unknown GitHub issue")
    for other in issues:
        if other["number"] == number:
            continue
        for comment in github_page(send, f"{GITHUB_REPO}/issues/{other['number']}/comments"):
            if isinstance(comment, dict) and isinstance(comment.get("body"), str) \
                    and comment["body"].endswith(marker):
                raise ValueError("Conflicting sandbox effect")
    if matched is None and len(comments) >= GITHUB_TRAVERSAL_LIMIT:
        raise ValueError("GitHub collection at traversal capacity")
    return matched


def write_github(resource, row, send, *, preview=False):
    receipt = json.dumps([GITHUB, resource, row["key"]], separators=(",", ":"))
    key = wire_key(receipt)
    marker = github_marker(key)
    if resource == "issues":
        matched, existing = scan_github_issue(row, send, marker)
        if matched is not None:
            return receipt
        reply = github_send(send, "POST", GITHUB_REPO + "/issues",
                            json.dumps({"title": row["title"], "body": row["body"] + "\n" + marker}),
                            "application/json")
        if (not valid_issue(reply) or reply["title"] != row["title"]
                or reply["body"] != row["body"] + "\n" + marker or reply["state"] != "open"
                or reply["number"] in existing):
            raise ValueError("Unverified GitHub issue")
        if not preview and scan_github_issue(row, send, marker)[0] != reply["number"]:
            raise ValueError("Unverified GitHub issue")
        return receipt
    number = row["issue_number"]
    if scan_github_comment(row, send, marker) is not None:
        return receipt
    reply = github_send(send, "POST", f"{GITHUB_REPO}/issues/{number}/comments",
                        json.dumps({"body": row["body"] + "\n" + marker}), "application/json")
    if (not isinstance(reply, dict) or set(reply) != {"id", "issue_number", "body"}
            or type(reply["id"]) is not int or reply["id"] <= 0
            or type(reply["issue_number"]) is not int or reply["issue_number"] != number
            or reply["body"] != row["body"] + "\n" + marker):
        raise ValueError("Unverified GitHub comment")
    if not preview and scan_github_comment(row, send, marker) != reply["id"]:
        raise ValueError("Unverified GitHub comment")
    return receipt


def sheets_send(send, method, path, *args):
    """One Sheets wire call with the quota discipline: HTTP 429 (quota
    exceeded) is classified as throttling, retried after the vendor's
    full Retry-After up to SHEETS_MAX_ATTEMPTS
    total tries, then surfaced as Throttled."""
    attempt = 0
    while True:
        attempt += 1
        try:
            return send(method, path, *args)
        except Throttled as err:
            if attempt >= SHEETS_MAX_ATTEMPTS:
                raise
            err.wait()


def sheets_grids(send):
    fields = "sheets(properties(title,gridProperties(rowCount,columnCount)))"
    metadata = sheets_send(send, "GET", SHEETS_PATH + "?" + urlencode({"fields": fields}))
    if set(metadata) != {"sheets"} or not isinstance(metadata["sheets"], list):
        raise ValueError("Invalid Sheets metadata")
    grids = {}
    for item in metadata["sheets"]:
        props = item.get("properties") if isinstance(item, dict) else None
        grid = props.get("gridProperties") if isinstance(props, dict) else None
        if not isinstance(grid, dict):
            raise ValueError("Invalid Sheets grid")
        title = props.get("title")
        height, width = grid.get("rowCount"), grid.get("columnCount")
        if not isinstance(title, str) or not title or title in grids \
                or type(height) is not int or height <= 0 or type(width) is not int or width <= 0:
            raise ValueError("Invalid Sheets dimensions")
        grids[title] = height, width
    return grids


def sheets_values(send, sheet, grids):
    """Collect physical row numbers and unformatted cells only after a complete scan."""
    if sheet not in grids:
        raise ValueError("Missing Sheets grid")
    height, width = grids[sheet]
    if height > SHEETS_TRAVERSAL_LIMIT or height * width > SHEETS_CELL_LIMIT:
        raise ValueError("Sheets traversal exceeds limit")
    column, n = "", width
    while n:
        n, digit = divmod(n - 1, 26)
        column = chr(65 + digit) + column
    query = urlencode({"majorDimension": "ROWS", "valueRenderOption": "UNFORMATTED_VALUE"})
    rows = []
    for start in range(1, height + 1, PAGE_SIZE):
        end = min(height, start + PAGE_SIZE - 1)
        bounds = f"A{start}:{column}{end}"
        # All allowed sheet titles are simple letters. Google can return
        # the same coordinates with or without quotes around the title.
        target = f"'{sheet}'!{bounds}"
        page = sheets_send(send, "GET", f"{SHEETS_PATH}/values/{quote(target, safe='')}?{query}")
        values = page.get("values", [])
        if set(page) - {"range", "majorDimension", "values"} \
                or page.get("range") not in (target, f"{sheet}!{bounds}") \
                or page.get("majorDimension") != "ROWS" or not isinstance(values, list) \
                or len(values) > end - start + 1:
            raise ValueError("Invalid Sheets range")
        for position, cells in enumerate(values, start):
            if not isinstance(cells, list) or len(cells) > width \
                    or any(type(cell) not in (str, int, float, bool) for cell in cells):
                raise ValueError("Invalid Sheets cells")
            if any(cell != "" for cell in cells):
                rows.append((position, cells))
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
    for _, values in sheets_values(send, SHEETS_READ_SHEET, sheets_grids(send)):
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


def scan_sheets(row, send, marker, values):
    # Scan every target sheet fully before deciding: an identical match
    # in the target sheet does not excuse a conflicting marker elsewhere,
    # and the cap refusal is deferred until all sheets were searched so
    # an existing effect stays replayable.
    capped = False
    matched = None
    grids = sheets_grids(send)
    for sheet in sorted(SHEETS_TARGETS):
        found = sheets_values(send, sheet, grids)
        last = found[-1][0] if found else 0
        width = grids[sheet][1]
        if width < 5:
            raise ValueError("Narrow Sheets append target")
        if last >= SHEETS_TRAVERSAL_LIMIT or (last + 1) * width > SHEETS_CELL_LIMIT:
            capped = True
        for position, existing in found:
            if not (isinstance(existing, list) and len(existing) == 5
                    and all(isinstance(cell, str) for cell in existing)):
                # An append-target row that is not exactly the appended
                # shape is ambiguous: it could conceal this key's marker
                # in an extra cell, so dedupe cannot be proven. Refuse.
                raise ValueError("Invalid Sheets row in append target")
            if existing[4] == marker:
                if matched is not None or sheet != row["sheet"] or existing != values:
                    raise ValueError("Conflicting sandbox effect")
                matched = position
    if matched is None and capped:
        raise ValueError("Sheets collection at traversal capacity")
    return matched


def write_sheets(row, send, *, preview=False):
    receipt = json.dumps([SHEETS, "values", row["key"]], separators=(",", ":"))
    key = wire_key(receipt)
    marker = sheets_marker(key)
    values = [row["id"], row["email"], row["name"], row["updated_at"], marker]
    if scan_sheets(row, send, marker, values) is not None:
        return receipt
    body = json.dumps({"range": row["sheet"], "majorDimension": "ROWS", "values": [values]})
    reply = sheets_send(send, "POST",
                        f"/v4/spreadsheets/{SHEETS_SPREADSHEET}/values/{row['sheet']}:append?"
                        + urlencode({"valueInputOption": "RAW"}),
                        body, "application/json")
    # tableRange describes the table BEFORE the append and may be empty
    # or absent for the first row. Only updates describes the write.
    updates = reply.get("updates")
    if reply.get("spreadsheetId") != SHEETS_SPREADSHEET or not isinstance(updates, dict):
        raise ValueError("Unverified Sheets append")
    updated = updates.get("updatedRange")
    counts = {"updatedRows": 1, "updatedColumns": 5, "updatedCells": 5}
    if (not isinstance(updated, str)
            or not re.fullmatch(re.escape(row["sheet"]) + r"!A([1-9][0-9]*):E\1", updated)
            or any(type(updates.get(k)) is not int or updates[k] != n for k, n in counts.items())):
        raise ValueError("Unverified Sheets append")
    if not preview:
        position = scan_sheets(row, send, marker, values)
        if position is None or updated != f"{row['sheet']}!A{position}:E{position}":
            raise ValueError("Unverified Sheets append")
    return receipt


def stripe_send(send, method, path, *args):
    """One Stripe wire call with the rate-limit discipline: HTTP 429
    (rate_limit_error) is classified as throttling, retried after the
    vendor's full Retry-After up to
    STRIPE_MAX_ATTEMPTS total tries, then surfaced as Throttled."""
    attempt = 0
    while True:
        attempt += 1
        try:
            return send(method, path, *args)
        except Throttled as err:
            if attempt >= STRIPE_MAX_ATTEMPTS:
                raise
            err.wait()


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
        if resource == "subscriptions":
            query["status"] = "all"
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


def hubspot_send(send, method, path, *args):
    """One HubSpot wire call with the rate-limit discipline: HTTP 429
    with a Retry-After header is classified as throttling, retried up to
    HUBSPOT_MAX_ATTEMPTS total tries, then surfaced as Throttled."""
    attempt = 0
    while True:
        attempt += 1
        try:
            return send(method, path, *args)
        except Throttled as err:
            if attempt >= HUBSPOT_MAX_ATTEMPTS:
                raise
            err.wait()


HUBSPOT_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z)?")


class SearchCeiling(ValueError):
    """The search traversal cannot prove completeness: the declared
    total exceeds the vendor's search ceiling, so paging stops short
    of the total. A ValueError, so generic refusal paths hold; the
    sync catches it specifically to fall back to per-email filtered
    searches, each reconciled on its own declared total."""


def hubspot_stamp_key(value):
    """Ordering key for a canonical timestamp: a plain date
    (midnight UTC) or a full UTC timestamp ending in Z, with or
    without fractional seconds (the vendor's own creation
    timestamps carry milliseconds). Anything else — a numeric
    offset, a naive time, a malformed string — is not a canonical
    stamp and returns None, so string comparison can never
    silently stand in for instant comparison. The key is the
    (instant, fraction) pair: the fraction is the exact digit
    string (trailing zeros stripped, empty for a whole second),
    whose lexicographic order is the decimal order — no float,
    no microsecond truncation, and no integer conversion, so
    stamps differing only beyond microsecond precision, or with
    absurdly many fractional digits, still order correctly."""
    if not isinstance(value, str) or not HUBSPOT_STAMP.fullmatch(value):
        return None
    try:
        if "T" in value:
            whole, dot, frac = value.partition(".")
            if dot:
                instant = datetime.strptime(whole, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
                return instant, frac[:-1].rstrip("0")
            return datetime.fromisoformat(value.replace("Z", "+00:00")), ""
        return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc), ""
    except ValueError:
        return None


def valid_hubspot_object(resource, obj):
    """One object from a HubSpot list or search page. The shape is
    exact: any extra or missing field, an archived object, a
    non-canonical timestamp, or a last-modified property that
    disagrees with the object's updatedAt is drift and refuses the
    whole traversal. A contact may carry the connector's own
    errand_effect custom property (written by the batch upsert);
    nothing else may be added."""
    if not isinstance(obj, dict) or not {"id", "properties", "createdAt", "updatedAt", "archived"} \
            <= set(obj) <= {"id", "properties", "createdAt", "updatedAt", "archived",
                            "errand_effect_history"}:
        return False
    if "errand_effect_history" in obj:
        # Modeled aid (the double's modeling, like its list
        # collection_version): every binding ever made for this
        # contact's email, in binding order — the marker and the
        # digest of the payload it was bound to. Markers must be
        # distinct, and a contact carrying history must be an
        # effected contact whose current marker it contains.
        history = obj["errand_effect_history"]
        if resource != "contacts" or not isinstance(history, list) or not history \
                or not all(isinstance(entry, dict) and set(entry) == {"marker", "payload", "stamp"}
                           and isinstance(entry["marker"], str)
                           and HUBSPOT_MARKER.fullmatch(entry["marker"])
                           and isinstance(entry["payload"], str)
                           and HUBSPOT_MARKER.fullmatch(entry["payload"])
                           and hubspot_stamp_key(entry["stamp"]) is not None for entry in history) \
                or len({entry["marker"] for entry in history}) != len(history) \
                or not isinstance(obj.get("properties"), dict) \
                or obj["properties"].get("errand_effect") not in \
                {entry["marker"] for entry in history}:
            return False
        # The visible occurrence must be the binding the merge
        # rules expose: the winner by (stamp, binding order) over
        # the history. A response presenting an older binding as
        # current — its own original properties, its genuine marker,
        # the complete history — contradicts the history it carries.
        winner = max(range(len(history)),
                     key=lambda i: (hubspot_stamp_key(history[i]["stamp"]), i))
        if history[winner]["marker"] != obj["properties"].get("errand_effect") \
                or history[winner]["stamp"] != obj["updatedAt"]:
            return False
    elif isinstance(obj.get("properties"), dict) and "errand_effect" in obj["properties"]:
        # An effected contact without its binding history is
        # incomplete evidence: its current marker alone cannot prove
        # what any key was bound to.
        return False
    if not (isinstance(obj["id"], str) and obj["id"].isascii() and obj["id"].isdecimal()
            and int(obj["id"]) > 0):
        return False
    if obj["archived"] is not False or hubspot_stamp_key(obj["createdAt"]) is None \
            or hubspot_stamp_key(obj["updatedAt"]) is None:
        return False
    props = obj["properties"]
    if not isinstance(props, dict):
        return False
    keys = set(HUBSPOT_CONTACT_PROPERTIES if resource == "contacts" else HUBSPOT_COMPANY_PROPERTIES)
    if resource == "contacts":
        # Always requested, but unset on contacts Errand hasn't written.
        if "errand_effect" not in props:
            keys.remove("errand_effect")
        elif not (isinstance(props["errand_effect"], str)
                  and HUBSPOT_MARKER.fullmatch(props["errand_effect"])):
            return False
    if not (set(props) == keys and all(isinstance(props[k], str) for k in keys)
            and props["hs_lastmodifieddate"] == obj["updatedAt"]):
        return False
    if resource == "contacts" and "errand_effect" in props:
        # The current marker's recorded binding digest must match
        # the object's own properties: an object whose data drifted
        # while keeping a genuine marker and history (a changed
        # firstname under the original marker) is not evidence for
        # the payload it now carries.
        recorded = {entry["marker"]: entry["payload"]
                    for entry in obj.get("errand_effect_history", [])}
        if recorded.get(props["errand_effect"]) != hubspot_payload_digest(props):
            return False
    return True


def check_marker_ownership(owners, obj):
    """Across one traversal, a business marker — current or
    historical — belongs to exactly one email. A response that
    claims the same marker under two emails is contradictory
    evidence and refuses the traversal."""
    email = obj["properties"]["email"]
    markers = [entry["marker"] for entry in obj.get("errand_effect_history", [])]
    if "errand_effect" in obj["properties"]:
        markers.append(obj["properties"]["errand_effect"])
    for marker in markers:
        if owners.setdefault(marker, email) != email:
            raise ValueError("HubSpot marker claimed under two emails")


def check_effect_consistency(effected, obj):
    """Within one traversal, every effected object for an email
    must tell the same story: the same current marker and the same
    binding history. Two individually valid objects that disagree
    (one presenting history [A], another [A, B] for the same
    email) are contradictory evidence — either could be used to
    acknowledge a superseded replay — so the traversal refuses.
    Markerless source duplicates are unaffected."""
    props = obj["properties"]
    if "errand_effect" not in props:
        return
    story = (props["errand_effect"],
             tuple((entry["marker"], entry["payload"], entry["stamp"])
                   for entry in obj["errand_effect_history"]))
    if effected.setdefault(props["email"], story) != story:
        raise ValueError("HubSpot effected objects disagree within a traversal")


def hubspot_payload(props):
    """Only contact data belongs to a binding. HubSpot owns the modification time."""
    return {key: props[key] for key in HUBSPOT_CONTACT_DATA}


def hubspot_payload_digest(props):
    return hashlib.sha256(json.dumps(hubspot_payload(props), sort_keys=True).encode()).hexdigest()


def hubspot_row(resource, obj):
    props = obj["properties"]
    if resource == "contacts":
        return dict(id=obj["id"], email=props["email"],
                    name=(props["firstname"] + " " + props["lastname"]).strip(),
                    updated_at=props["hs_lastmodifieddate"])
    return dict(id=obj["id"], name=props["name"], domain=props["domain"],
                updated_at=props["hs_lastmodifieddate"])


def hubspot_objects(send, resource):
    """Traverse one HubSpot list endpoint with after-cursor pagination.
    The list endpoints declare no total, so completeness is proven by
    the traversal itself: a non-final page must be exactly full, no
    continuation page may be empty, the next cursor must name the last
    object served (the double models paging.next.after that way), and
    no object id may repeat — a repeat with different fields is
    mid-traversal drift, an identical repeat means the cursor looped."""
    properties = HUBSPOT_CONTACT_PROPERTIES if resource == "contacts" else HUBSPOT_COMPANY_PROPERTIES
    objects, seen, after, version = [], {}, None, None
    marker_owners, effected = {}, {}
    while True:
        query = {"limit": PAGE_SIZE, "properties": ",".join(properties)}
        if after is not None:
            query["after"] = after
        page = hubspot_send(send, "GET", f"/crm/v3/objects/{resource}?" + urlencode(query))
        results, paging = page.get("results"), page.get("paging")
        if not isinstance(results, list) or not set(page) <= {"results", "paging", "collection_version"} \
                or not isinstance(page.get("collection_version"), str) or not page["collection_version"] \
                or ("paging" in page and not (isinstance(paging, dict) and set(paging) == {"next"}
                                               and isinstance(paging["next"], dict)
                                               and set(paging["next"]) == {"after"}
                                               and isinstance(paging["next"]["after"], str))):
            raise ValueError("Invalid HubSpot page")
        if version is None:
            version = page["collection_version"]
        elif page["collection_version"] != version:
            # The double models a collection version on every list
            # page (a snapshot fingerprint of the full ordered
            # collection, the same modeling pattern as Stripe's in
            # C-04; HubSpot's real list responses carry no such
            # field): the first page pins it, and a page that restates
            # it means the collection changed mid-traversal.
            raise ValueError("HubSpot collection changed during traversal")
        if not results:
            if after is None and "paging" not in page:
                if hashlib.sha256(json.dumps([], sort_keys=True).encode()).hexdigest() != version:
                    raise ValueError("HubSpot collection changed during traversal")
                return objects
            raise ValueError("Empty HubSpot page during traversal")
        if len(results) > PAGE_SIZE or ("paging" in page and len(results) != PAGE_SIZE):
            raise ValueError("Invalid HubSpot page size during traversal")
        for obj in results:
            if not valid_hubspot_object(resource, obj):
                raise ValueError("Invalid HubSpot object")
            if resource == "contacts":
                check_marker_ownership(marker_owners, obj)
                check_effect_consistency(effected, obj)
            prior = seen.get(obj["id"])
            if prior is not None:
                if prior != obj:
                    raise ValueError("HubSpot object changed during traversal")
                raise ValueError("Duplicate HubSpot object")
            seen[obj["id"]] = obj
            objects.append(obj)
            if len(objects) > HUBSPOT_TRAVERSAL_LIMIT:
                raise ValueError("HubSpot traversal exceeds limit")
        if "paging" not in page:
            # Terminal reconciliation: the accumulated ordered objects
            # must reproduce the pinned collection fingerprint exactly.
            # A page that ends the traversal early (premature absence
            # of paging) or omits an object while restating the correct
            # version is caught here, not silently committed.
            if hashlib.sha256(json.dumps(objects, sort_keys=True).encode()).hexdigest() != version:
                raise ValueError("HubSpot traversal does not reconcile with the collection version")
            return objects
        cursor = paging["next"]["after"]
        if cursor != results[-1]["id"] or cursor == after:
            raise ValueError("Invalid HubSpot continuation")
        after = cursor


def read_hubspot(resource, send):
    if resource not in {"contacts", "companies"}:
        raise ValueError("Unknown HubSpot read resource")
    rows = [hubspot_row(resource, obj) for obj in hubspot_objects(send, resource)]
    if resource == "contacts":
        # Read with dedupe: one row per email, the latest
        # hs_lastmodifieddate wins (ties go to the larger id, the
        # vendor's later record). A contact with no email has no dedupe
        # key and is kept as served; the job layer rejects it.
        kept, slot = [], {}
        for row in rows:
            if not row["email"]:
                kept.append(row)
            elif row["email"] in slot:
                prior = kept[slot[row["email"]]]
                if (hubspot_stamp_key(row["updated_at"]), int(row["id"])) \
                        > (hubspot_stamp_key(prior["updated_at"]), int(prior["id"])):
                    kept[slot[row["email"]]] = row
            else:
                slot[row["email"]] = len(kept)
                kept.append(row)
        rows = kept
    return dict(rows=rows, expected=len(rows))


def hubspot_search(send, email=None, marker_owners=None, version_pin=None):
    """Traverse the contacts search API, optionally filtered to one
    email (an EQ filter group, as the vendor's search supports).
    Search declares a total on every page: the first page pins it, a
    restated total is drift, and the accumulated objects must
    reconcile with it exactly. Every page also carries the modeled
    snapshot binding: a collection_version that is the hash of the
    page's collection_members (per-object id/email/hash records for
    the whole collection — a different construction from the list's
    whole-collection fingerprint). The first page pins it — or the
    caller's shared pin does, across the initial search and the
    fallback's separate filtered searches — and any change is
    drift, so the evidence behind one write comes from one snapshot.
    A total beyond the vendor's published search ceiling can never
    reconcile — paging stops short of it — so the traversal raises
    SearchCeiling instead of returning unproven data."""
    filter_groups = [] if email is None else [
        {"filters": [{"propertyName": "email", "operator": "EQ", "value": email}]}]
    objects, seen, after, total = [], {}, None, None
    if marker_owners is None:
        marker_owners = {}
    if version_pin is None:
        version_pin = {}
    result_version = None
    effected = {}
    while True:
        body = {"filterGroups": filter_groups, "properties": list(HUBSPOT_CONTACT_PROPERTIES),
                "limit": PAGE_SIZE}
        if after is not None:
            body["after"] = after
        page = hubspot_send(send, "POST", "/crm/v3/objects/contacts/search",
                            json.dumps(body), "application/json")
        results, paging = page.get("results"), page.get("paging")
        if type(page.get("total")) is not int or page["total"] < 0 or not isinstance(results, list) \
                or not set(page) <= {"total", "results", "paging", "search_capped",
                                      "collection_version", "result_version", "collection_members"} \
                or not (isinstance(page.get("collection_version"), str)
                        and HUBSPOT_MARKER.fullmatch(page["collection_version"])) \
                or not (isinstance(page.get("result_version"), str)
                        and HUBSPOT_MARKER.fullmatch(page["result_version"])) \
                or not (isinstance(page.get("collection_members"), list)
                        and all(isinstance(member, dict) and set(member) == {"id", "email", "hash"}
                                and isinstance(member["id"], str) and isinstance(member["email"], str)
                                and isinstance(member["hash"], str)
                                and HUBSPOT_MARKER.fullmatch(member["hash"])
                                for member in page["collection_members"])) \
                or ("search_capped" in page and page["search_capped"] is not True) \
                or ("paging" in page and not (isinstance(paging, dict) and set(paging) == {"next"}
                                               and isinstance(paging["next"], dict)
                                               and set(paging["next"]) == {"after"}
                                               and isinstance(paging["next"]["after"], str))):
            raise ValueError("Invalid HubSpot search page")
        if hashlib.sha256(json.dumps(page["collection_members"]).encode()).hexdigest() \
                != page["collection_version"]:
            raise ValueError("HubSpot collection members do not match the collection version")
        if len({member["id"] for member in page["collection_members"]}) \
                != len(page["collection_members"]):
            # One object id names one contact: a member sequence that
            # assigns the same id to two records is contradictory, and
            # any ownership map built from it would silently pick a
            # winner — refuse the snapshot before it can back a write.
            raise ValueError("HubSpot collection members share an object id")
        if version_pin.setdefault("version", page["collection_version"]) != page["collection_version"] \
                or version_pin.setdefault("members", page["collection_members"]) \
                != page["collection_members"]:
            raise ValueError("HubSpot collection changed during traversal")
        if result_version is None:
            result_version = page["result_version"]
        elif page["result_version"] != result_version:
            raise ValueError("HubSpot search results changed during traversal")
        if total is None:
            total = page["total"]
            if total > HUBSPOT_SEARCH_LIMIT:
                raise SearchCeiling("HubSpot search total exceeds the documented completeness limit")
        elif page["total"] != total:
            # The pinned total is checked before the ceiling
            # indication: a collection that changed mid-traversal is
            # drift, and drift refuses — it never falls back.
            raise ValueError("HubSpot search total changed during traversal")
        if page.get("search_capped") is True:
            # Modeled aid, labeled like the list's collection_version:
            # the double marks a response whose paging stopped at the
            # search ceiling (HubSpot's real responses carry no such
            # field; the cap itself is the published behavior).
            raise SearchCeiling("HubSpot search total exceeds the documented completeness limit")
        if not results:
            if total == 0 and after is None and "paging" not in page:
                if hashlib.sha256(json.dumps(objects, sort_keys=True).encode()).hexdigest() \
                        != result_version:
                    raise ValueError("HubSpot search does not reconcile with the result version")
                check_search_membership(version_pin["members"], objects, email)
                return objects
            raise ValueError("Empty HubSpot search page during traversal")
        if len(results) > PAGE_SIZE or ("paging" in page and len(results) != PAGE_SIZE):
            raise ValueError("Invalid HubSpot search page size during traversal")
        for obj in results:
            if not valid_hubspot_object("contacts", obj):
                raise ValueError("Invalid HubSpot object")
            if email is not None and obj["properties"]["email"] != email:
                # A filtered traversal proves something only about
                # its filter: a result outside the filter means the
                # declared total described a different set.
                raise ValueError("HubSpot filtered search returned a foreign object")
            check_marker_ownership(marker_owners, obj)
            check_effect_consistency(effected, obj)
            prior = seen.get(obj["id"])
            if prior is not None:
                if prior != obj:
                    raise ValueError("HubSpot object changed during traversal")
                raise ValueError("Duplicate HubSpot object")
            seen[obj["id"]] = obj
            objects.append(obj)
            if len(objects) > total:
                # The running count is bounded by the pinned total as
                # the traversal goes: an over-producing source refuses
                # on the page that crosses it, not at some later end.
                raise ValueError("HubSpot search exceeds the declared total")
        if "paging" not in page:
            if len(objects) != total:
                raise ValueError("HubSpot search does not reconcile with the declared total")
            # Terminal reconciliation, mirroring the list: the
            # accumulated objects must reproduce the pinned result
            # fingerprint exactly. A response serving a stale object
            # under the genuine collection version and total is
            # caught here, not acknowledged.
            if hashlib.sha256(json.dumps(objects, sort_keys=True).encode()).hexdigest() \
                    != result_version:
                raise ValueError("HubSpot search does not reconcile with the result version")
            check_search_membership(version_pin["members"], objects, email)
            return objects
        if len(objects) == total:
            raise ValueError("HubSpot search continues past the declared total")
        cursor = paging["next"]["after"]
        if cursor != results[-1]["id"] or cursor == after:
            raise ValueError("Invalid HubSpot continuation")
        after = cursor


def check_search_membership(members, objects, email):
    """Bind the accumulated objects to the pinned snapshot. The
    member records commit to each object's id, email, and hash, so
    the expected result set is derivable from the snapshot itself:
    the whole member sequence for an unfiltered search, exactly the
    members carrying the filter email for a filtered one. The
    accumulated hashes must equal that expectation exactly — a
    stale object is not a member, and an omitted object (a filtered
    response claiming an empty result for an email the snapshot
    holds) breaks the equality."""
    hashes = [hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()
              for obj in objects]
    expected = [member["hash"] for member in members
                if email is None or member["email"] == email]
    if hashes != expected:
        raise ValueError("HubSpot search results are not the pinned collection")


def valid_hubspot_write(row):
    # The name must be in canonical form (single spaces, no leading
    # or trailing space): the vendor projection splits it into
    # firstname/lastname, and a non-canonical name would project
    # lossily, so two different accepted names could share one
    # projected payload and defeat conflict detection.
    return (isinstance(row, dict) and set(row) == {"key", "email", "name", "updated_at"}
            and all(isinstance(row[k], str) and row[k] for k in ("key", "email", "name", "updated_at"))
            and row["name"] == " ".join(row["name"].split())
            and "@" in row["email"] and hubspot_stamp_key(row["updated_at"]) is not None)


def hubspot_properties(row, marker):
    first, _, last = row["name"].partition(" ")
    return {"email": row["email"], "firstname": first, "lastname": last,
            "errand_effect": marker}


def hubspot_contacts_by_email(objects):
    """Match read_hubspot: latest modification, then largest numeric id."""
    def rank(obj):
        stamp = hubspot_stamp_key(obj["properties"]["hs_lastmodifieddate"])
        if stamp is None:
            raise ValueError("Conflicting sandbox effect")
        return stamp, int(obj["id"])

    selected = {}
    for obj in objects:
        email = obj["properties"]["email"]
        candidate = rank(obj)
        if email not in selected or candidate > rank(selected[email]):
            selected[email] = obj
    return selected


def write_hubspot(rows, send):
    """Sync (upsert) contacts, batch-upsert keyed on email. The search
    API's declared total is reconciled before any write: the sync
    searches first, and only a search whose traversal reconciles
    exactly — and whose total is inside the search ceiling — lets the
    batch proceed. HubSpot's batch upsert carries no idempotency key,
    so the adapter owns the business-receipt guarantee: the receipt's
    SHA-256 travels as the errand_effect custom property, a replay
    finds its own marker in the search results and, on its own, never
    re-upserts (in a mixed batch, bound rows ride along as flagged
    inputs for transaction revalidation), and the same key under a
    changed payload or another email is a conflict."""
    # One snapshot pin for the whole write: created before the
    # initial search and kept through the ceiling fallback, so the
    # fallback's filtered searches must agree with the snapshot the
    # initial search already pinned — never a fresh, older one.
    snapshot_pin = {}
    try:
        existing = hubspot_search(send, version_pin=snapshot_pin)
    except SearchCeiling:
        # The collection outgrew the search ceiling, so no full
        # traversal can ever reconcile — including a replay of a
        # write that already landed. The sync falls back to a
        # filtered search per target email: each is reconciled
        # against its own declared total before any write, and a
        # target whose own result set exceeds the ceiling still
        # refuses, through the same SearchCeiling.
        existing = []
        shared_owners = {}
        for target in sorted({row["email"] for row in rows}):
            existing.extend(hubspot_search(send, target, shared_owners, snapshot_pin))
    by_email = hubspot_contacts_by_email(existing)
    by_marker, by_id = {}, {}
    for obj in existing:
        marker = obj["properties"].get("errand_effect")
        if marker is not None:
            by_marker[marker] = obj
        by_id[obj["id"]] = obj
    # ID ownership for the upsert-reply check comes from the pinned
    # snapshot's member records — the COMPLETE collection — not just
    # the searched objects: under the ceiling fallback the filtered
    # results cover only the target emails, and a reply assigning an
    # unsearched contact's ID must still refuse.
    member_owner = {}
    for member in snapshot_pin.get("members", []):
        if member["id"] in member_owner:
            raise ValueError("HubSpot collection members share an object id")
        member_owner[member["id"]] = member["email"]
    receipts, plan, acked = [], [], []
    for row in rows:
        receipt = json.dumps([HUBSPOT, "contacts", row["key"]], separators=(",", ":"))
        marker = wire_key(receipt)
        props = hubspot_properties(row, marker)
        offered = hubspot_payload(props)
        found = by_marker.get(marker)
        if found is not None:
            if hubspot_payload(found["properties"]) != offered:
                raise ValueError("Conflicting sandbox effect")
            receipts.append(receipt)
            acked.append((row, props, receipt))
            continue
        current = by_email.get(row["email"])
        held = hubspot_payload(current["properties"]) if current else None
        history = {entry["marker"]: entry["payload"]
                   for entry in current.get("errand_effect_history", [])} if current else {}
        if marker in history:
            # This key was bound for this email before and is no
            # longer the visible marker. Acknowledgment from history
            # needs both proofs: the offered payload is the one this
            # key was bound to (its digest in the binding history —
            # anything else is the key reused with a different
            # payload), and that payload is still exactly what the
            # contact holds (anything else means the occurrence was
            # superseded). Either failure is a conflict, never a
            # silent re-application or a fresh binding.
            if history[marker] != hubspot_payload_digest(props) or held != offered:
                raise ValueError("Conflicting sandbox effect")
            receipts.append(receipt)
            acked.append((row, props, receipt))
            continue
        if current is not None:
            # Protect the latest contact even if Errand never wrote it.
            # Identical data still needs an upsert to bind the new key.
            if held != offered and hubspot_stamp_key(row["updated_at"]) \
                    <= hubspot_stamp_key(current["properties"]["hs_lastmodifieddate"]):
                raise ValueError("Conflicting sandbox effect")
        plan.append((row, props, receipt))
        receipts.append(receipt)
    if plan:
        # Already-bound rows ride along as inputs whenever the batch
        # also writes: on their own they need no wire call, but in a
        # mixed batch the upsert transaction is the only place their
        # continued currency can be revalidated — an occurrence
        # superseded after the search must refuse the whole batch,
        # not be acknowledged from stale search results while the
        # fresh rows commit around it.
        combined = plan + acked
        inputs = [{"idProperty": "email", "id": row["email"], "properties": props}
                  for row, props, _ in plan]
        # Ridden rows are flagged with a modeled field (the vendor's
        # batch upsert has no such flag): the double must find the
        # exact binding already in its ledger and never recreate a
        # binding that vanished after the search.
        inputs += [{"idProperty": "email", "id": row["email"], "properties": props,
                    "errand_require_existing": True} for row, props, _ in acked]
        # The source time stays here. Pin
        # the snapshot used for the freshness check through the write.
        body = {"inputs": inputs, "errand_collection_version": snapshot_pin["version"]}
        reply = hubspot_send(send, "POST", "/crm/v3/objects/contacts/batch/upsert",
                             json.dumps(body), "application/json",
                             wire_key(json.dumps([r for _, _, r in combined], separators=(",", ":"))))
        results = reply.get("results")
        if reply.get("status") != "COMPLETE" or not isinstance(results, list) \
                or len(results) != len(combined) or not set(reply) <= {"status", "results"}:
            raise ValueError("Unverified HubSpot upsert")
        assigned = {}
        for (row, props, _), result in zip(combined, results):
            if not isinstance(result, dict) or set(result) != {"id", "properties", "updatedAt"} \
                    or hubspot_stamp_key(result["updatedAt"]) is None \
                    or result["properties"] not in (props, dict(props, hs_lastmodifieddate=result["updatedAt"])) \
                    or not (isinstance(result["id"], str) and result["id"].isascii()
                            and result["id"].isdecimal() and int(result["id"]) > 0):
                raise ValueError("Unverified HubSpot upsert")
            prior = by_email.get(row["email"])
            if prior is not None and result["id"] != prior["id"]:
                raise ValueError("Unverified HubSpot upsert")
            holder = by_id.get(result["id"])
            if holder is not None and holder["properties"]["email"] != row["email"]:
                raise ValueError("Unverified HubSpot upsert")
            if member_owner.get(result["id"], row["email"]) != row["email"]:
                raise ValueError("Unverified HubSpot upsert")
            # One object id names one contact: two results in this
            # batch may share an id only when they target the same
            # email (the same contact, bound under two keys).
            if assigned.setdefault(result["id"], row["email"]) != row["email"]:
                raise ValueError("Unverified HubSpot upsert")
    return {"committed": len(receipts), "receipts": receipts}


def airtable_send(send, method, path, *args, before_attempt=None):
    """One Airtable wire call with the rate-limit discipline: the base
    limit (5 requests per second per base, published) arrives as HTTP
    429 with Retry-After, classified as throttling, retried up to
    AIRTABLE_MAX_ATTEMPTS total tries, then surfaced as Throttled.
    The delay is honored in full — the vendor documents a 30-second
    cooldown, and retrying inside it only spends the bounded
    attempts against a window that has not reopened."""
    attempt = 0
    while True:
        attempt += 1
        if before_attempt:
            before_attempt()
        try:
            return send(method, path, *args)
        except Throttled as err:
            if attempt >= AIRTABLE_MAX_ATTEMPTS:
                raise
            time.sleep(err.retry_after)


def valid_airtable_record(record):
    """One record from an Airtable list or upsert reply. The shape is
    exact: {id, createdTime, fields} with the table's fields (Name,
    Email, Updated) plus the connector's own ErrandEffect field on
    records it upserted; any other extra or missing field is drift."""
    if not isinstance(record, dict) or set(record) != {"id", "createdTime", "fields"}:
        return False
    fields = record["fields"]
    if not isinstance(record["id"], str) or not record["id"].startswith("rec") \
            or not record["id"][3:].isalnum() or not record["id"][3:]:
        return False
    if hubspot_stamp_key(record["createdTime"]) is None \
            or "T" not in str(record["createdTime"]):
        return False
    if not isinstance(fields, dict) or not {"Updated"} <= set(fields) \
            or not set(fields) <= AIRTABLE_FIELDS | {"ErrandEffect"}:
        return False
    if not all(isinstance(v, str) for v in fields.values()):
        return False
    # The vendor omits empty cells from list responses: a record
    # whose Email (or Name) is empty arrives without the field at
    # all, and is normalized to the empty string at projection —
    # only Updated, which dedupe and supersession order by, must
    # always be present and canonical.
    if not isinstance(fields.get("Name", ""), str) or not isinstance(fields.get("Email", ""), str) \
            or hubspot_stamp_key(fields["Updated"]) is None:
        return False
    marker = fields.get("ErrandEffect")
    if marker is not None and HUBSPOT_MARKER.fullmatch(marker) is None:
        return False
    return True


def airtable_binding(record):
    fields = record["fields"]
    payload = {k: v for k, v in fields.items() if k != "ErrandEffect"}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return record["id"], record["createdTime"], digest


def airtable_traversal(send):
    """Validate the observed pages. There is no total or snapshot token."""
    rows, seen, offset, pages = [], {}, None, 0
    while True:
        query = {"pageSize": PAGE_SIZE}
        if offset is not None:
            query["offset"] = offset
        page = airtable_send(send, "GET", AIRTABLE_PATH + "?" + urlencode(query))
        records, nxt = page.get("records"), page.get("offset")
        if not set(page) <= {"records", "offset"} or not isinstance(records, list) \
                or ("offset" in page and (not isinstance(nxt, str) or not nxt)):
            raise ValueError("Invalid Airtable page")
        if not records:
            if offset is None and nxt is None:
                return []
            raise ValueError("Empty Airtable page during traversal")
        if len(records) > PAGE_SIZE or (nxt is not None and len(records) != PAGE_SIZE):
            raise ValueError("Invalid Airtable page size during traversal")
        for record in records:
            if not valid_airtable_record(record):
                raise ValueError("Invalid Airtable record")
            prior = seen.get(record["id"])
            if prior is not None:
                if prior != record:
                    raise ValueError("Airtable record changed during traversal")
                raise ValueError("Duplicate Airtable record")
            seen[record["id"]] = record
            rows.append(record)
            if len(rows) > AIRTABLE_TRAVERSAL_LIMIT:
                raise ValueError("Airtable traversal exceeds limit")
        if nxt is None:
            return rows
        if nxt == offset:
            raise ValueError("Invalid Airtable continuation")
        offset = nxt
        pages += 1
        if pages > 1024:
            raise ValueError("Invalid Airtable continuation")


def airtable_records(send):
    """List records with the expired-offset discipline: offsets are
    opaque and expire, and a stale offset restarts the traversal from
    the beginning — it never resumes mid-way, so the records returned
    always come from one complete traversal and each appears once.
    Restarts are bounded. Repeated expiry is a refusal."""
    restarts = 0
    while True:
        try:
            return airtable_traversal(send)
        except StaleOffset:
            restarts += 1
            if restarts > AIRTABLE_MAX_RESTARTS:
                raise ValueError("Airtable offset expired repeatedly during traversal")


def read_airtable(send):
    records = airtable_records(send)
    if airtable_records(send) != records:
        raise ValueError("Airtable collection changed during read")
    # Dedupe by the declared key field (Email) on read, as with the
    # HubSpot contacts read: the latest Updated wins, ties go to the
    # record served later in the traversal. A record with no email
    # has no dedupe key and is kept as served, for the job layer to
    # reject.
    winners = {}
    for index, record in enumerate(records):
        fields = record["fields"]
        row = {"id": record["id"], "email": fields.get("Email", ""), "name": fields.get("Name", ""),
               "updated_at": fields["Updated"]}
        if not row["email"]:
            winners[("row", index)] = (index, row)
            continue
        prior = winners.get(("email", row["email"]))
        if prior is None or (hubspot_stamp_key(row["updated_at"]), index) \
                >= (hubspot_stamp_key(prior[1]["updated_at"]), prior[0]):
            winners[("email", row["email"])] = (index, row)
    rows = [row for _, row in sorted(winners.values(), key=lambda entry: entry[0])]
    return dict(rows=rows, expected=len(rows))


def valid_airtable_write(row):
    # Same canonical-name rule as HubSpot: the name is stored as one
    # field here, but a non-canonical name would still make two
    # different accepted rows project to look-alike payloads.
    return (isinstance(row, dict) and set(row) == {"key", "email", "name", "updated_at"}
            and all(isinstance(row[k], str) and row[k] for k in ("key", "email", "name", "updated_at"))
            and row["name"] == " ".join(row["name"].split())
            and "@" in row["email"] and hubspot_stamp_key(row["updated_at"]) is not None)


def airtable_fields(row, marker):
    return {"Name": row["name"], "Email": row["email"], "Updated": row["updated_at"],
            "ErrandEffect": marker}


def write_airtable(rows, send, lookup, remember):
    """Resolve current and historical receipts before sending fresh rows."""
    if len(rows) > AIRTABLE_BATCH_LIMIT:
        raise ValueError("Airtable batch exceeds the per-request limit")
    existing = airtable_records(send)
    by_email, by_id, markers = {}, {}, {}
    for record in existing:
        by_id[record["id"]] = record
        by_email.setdefault(record["fields"].get("Email"), []).append(record)
        marker = record["fields"].get("ErrandEffect")
        if marker:
            if marker in markers:
                raise ValueError("Conflicting sandbox effect")
            markers[marker] = record

    receipts, plan = [], []
    for row in rows:
        receipt = json.dumps([AIRTABLE, "records", row["key"]], separators=(",", ":"))
        receipts.append(receipt)
        marker = wire_key(receipt)
        fields = airtable_fields(row, marker)
        matches = by_email.get(row["email"], [])
        if len(matches) > 1:
            raise ValueError("Conflicting sandbox effect")
        current = matches[0] if matches else None
        current_marker = current["fields"].get("ErrandEffect") if current else None
        if current_marker:
            # Preserve even a marker recovered after a lost response
            # before a subsequent occurrence can overwrite it.
            binding = airtable_binding(current)
            if lookup(current_marker) not in (None, binding):
                raise ValueError("Conflicting sandbox effect")
            remember(current_marker, binding)
        prior = lookup(marker)
        if marker in markers and markers[marker] != current:
            raise ValueError("Conflicting sandbox effect")
        if prior:
            if not current_marker \
                    or prior != airtable_binding(current) \
                    or dict(current["fields"], ErrandEffect=marker) != fields:
                raise ValueError("Conflicting sandbox effect")
            continue
        if current and dict(current["fields"], ErrandEffect=marker) != fields \
                and hubspot_stamp_key(row["updated_at"]) <= hubspot_stamp_key(current["fields"]["Updated"]):
            raise ValueError("Conflicting sandbox effect")
        plan.append((fields, current))

    def revalidate():
        # Repeat after every Retry-After too. Compare all records to
        # catch moved markers, newly ambiguous keys and missing rows.
        if airtable_records(send) != existing:
            raise ValueError("Conflicting sandbox effect")

    if not plan:
        revalidate()
    else:
        if len(existing) + sum(bound is None for _, bound in plan) > AIRTABLE_TRAVERSAL_LIMIT:
            raise ValueError("Airtable collection would exceed the traversal limit")
        body = {"performUpsert": {"fieldsToMergeOn": [AIRTABLE_KEY_FIELD]},
                "records": [{"fields": fields} for fields, _ in plan]}
        reply = airtable_send(send, "PATCH", AIRTABLE_PATH, json.dumps(body), "application/json",
                              before_attempt=revalidate)
        records = reply.get("records")
        created, updated = reply.get("createdRecords"), reply.get("updatedRecords")
        if set(reply) != {"records", "createdRecords", "updatedRecords"} \
                or not isinstance(records, list) or len(records) != len(plan) \
                or not all(valid_airtable_record(r) for r in records) \
                or not isinstance(created, list) or not isinstance(updated, list) \
                or not all(isinstance(i, str) for i in created + updated) \
                or len(created + updated) != len(plan) \
                or len(set(created + updated)) != len(plan) \
                or set(created + updated) != {r["id"] for r in records}:
            raise ValueError("Unverified Airtable upsert")
        for (fields, bound), record in zip(plan, records):
            if record["fields"] != fields:
                raise ValueError("Unverified Airtable upsert")
            if bound is None:
                if record["id"] not in created or record["id"] in by_id:
                    raise ValueError("Unverified Airtable upsert")
            elif record["id"] not in updated or record["id"] != bound["id"] \
                    or record["createdTime"] != bound["createdTime"]:
                raise ValueError("Unverified Airtable upsert")
            remember(fields["ErrandEffect"], airtable_binding(record))
    return {"committed": len(receipts), "receipts": receipts}


def request(host, method, resource, rows, after, send, *, airtable_state=None, preview=False):
    if method == "GET":
        if host == AIRTABLE:
            return read_airtable(send)
        if host == GITHUB:
            return read_github(send)
        if host == SHEETS:
            return read_sheets(send)
        if host == HUBSPOT:
            return read_hubspot(resource, send)
        if host == STRIPE:
            return read_stripe(resource, send)
        return read_slack(send) if host == SLACK else read_rest(resource, after or 0, send)
    if host == HUBSPOT:
        # Validate the whole batch before any wire call, as with Slack:
        # one key with two payloads is refused whole; identical
        # duplicates collapse to one upserted row. A batch carries at
        # most one occurrence per email (the vendor keeps one contact
        # per email, and the search can expose only that contact's
        # current marker): two rows for one email are refused whole,
        # whatever their payloads, so the destination can never land
        # two writes the adapter then has to disown, and every
        # acknowledged key stays the visible binding for its email.
        unique = []
        for row in rows:
            if any(u["key"] == row["key"] and u != row for u in unique):
                raise ValueError("Conflicting sandbox effect")
            if all(u != row for u in unique):
                unique.append(row)
        if len({row["email"] for row in unique}) != len(unique):
            raise ValueError("Conflicting sandbox effect")
        return write_hubspot(unique, send)
    if host == AIRTABLE:
        # Validate the whole batch before any wire call, as with
        # HubSpot: one key with two payloads is refused whole;
        # identical duplicates collapse to one upserted row; a batch
        # carries at most one occurrence per email (the upsert key),
        # so the destination can never land two writes for one key
        # field value that the adapter then has to disown.
        unique = []
        for row in rows:
            if any(u["key"] == row["key"] and u != row for u in unique):
                raise ValueError("Conflicting sandbox effect")
            if all(u != row for u in unique):
                unique.append(row)
        if len({row["email"] for row in unique}) != len(unique):
            raise ValueError("Conflicting sandbox effect")
        return write_airtable(unique, send, *airtable_state)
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
        receipts = [write_sheets(row, send, preview=preview) for row in unique]
        return {"committed": len(receipts), "receipts": receipts}
    if host == GITHUB:
        receipts = [write_github(resource, row, send, preview=preview) for row in rows]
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
        receipts = [write_slack(row, send, preview=preview) for row in unique]
        return {"committed": len(receipts), "receipts": receipts}
    receipts = [write_row(host, resource, row, send) for row in rows]
    return {"committed": len(receipts), "receipts": receipts}
