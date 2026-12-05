"""Job-facing adapters for the three B-06 loopback sandboxes."""
from datetime import datetime, timezone
import hashlib
import json
from urllib.parse import urlencode

from reference_connectors import PAGE_SIZE, receipt_id

REST = "rest.test"
SLACK = "slack.test"
STRIPE = "stripe.test"
PAIRS = (
    {"crm": REST, "warehouse": REST},
    {"crm": SLACK, "warehouse": REST},
    {"crm": REST, "warehouse": STRIPE},
)
OPERATIONS = {
    ("crm", REST, "GET", "contacts"): "read",
    ("crm", REST, "GET", "changes"): "read",
    ("crm", REST, "GET", "invoices"): "read",
    ("warehouse", REST, "POST", "contacts"): "upsert",
    ("crm", SLACK, "GET", "contacts"): "read",
    ("warehouse", STRIPE, "POST", "invoice-drafts"): "stage",
}
ORIGINS = {host for _, host, _, _ in OPERATIONS}
SLACK_SCOPES = {"users:read", "users:read.email"}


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
        page = send("GET", "/api/users.list?" + urlencode(query))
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


def request(host, method, resource, rows, after, send):
    if method == "GET":
        return read_slack(send) if host == SLACK else read_rest(resource, after or 0, send)
    receipts = [write_row(host, resource, row, send) for row in rows]
    return {"committed": len(receipts), "receipts": receipts}
