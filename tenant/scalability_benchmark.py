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
