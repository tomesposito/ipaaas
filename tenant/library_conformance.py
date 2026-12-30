"""Pinned Phase 4 workloads against the loopback recording doubles."""
from datetime import datetime, timezone
from functools import partial
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from database import connection
from drills import due, engine, sql
from engine import init
from reference_suite import destination, preview_and_pin, runs
import runtime
from sandbox_connectors import AIRTABLE, GITHUB, HUBSPOT, SHEETS, SLACK, STRIPE
from watchdog import activate


TEMPLATES = (
    ("github-issues", GITHUB),
    ("slack-messages", SLACK),
    ("sheets-append", SHEETS),
    ("stripe-read", STRIPE),
    ("hubspot-sync", HUBSPOT),
    ("airtable-records", AIRTABLE),
)
EPOCH = 1767225600  # 2026-01-01 UTC


def stamp(n):
    return datetime.fromtimestamp(EPOCH + n, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def seed(e, m, n):
    """Add one source event. Leave all prior effects visible to the next read."""
    host = m["connections"]["crm"]
    email, name = f"member{n}@example.test", f"Member {n}"
    if host == SHEETS:
        cells = [str(n), email, name, stamp(n)]
        with connection(e.broker.fixture) as db:
            db.executemany("INSERT INTO sheets_cells VALUES ('Contacts',?,?,?)",
                           [(n, col, json.dumps(cell)) for col, cell in enumerate(cells, 1)])
        return
    if host == GITHUB:
        # The double assigns the next number to the newly created open issue.
        row = dict(number=10*n, title=name, body="Closed", state="closed", updated_at=stamp(n))
    elif host == SLACK:
        row = dict(id=str(n), real_name=name, profile=dict(email=email), updated=EPOCH + n)
    elif host == STRIPE:
        row = dict(id=f"ch_{n}", object="charge", amount=1000*n, currency="usd",
                   customer="cus_fixture_1", livemode=False, paid=True, created=EPOCH + n)
    elif host == HUBSPOT:
        row = dict(id=str(n), createdAt=stamp(n), updatedAt=stamp(n), archived=False,
                   properties=dict(email=email, firstname="Member", lastname=str(n),
                                   hs_lastmodifieddate=stamp(n)))
    else:
        assert host == AIRTABLE
        row = dict(id=f"rec{n}", createdTime=stamp(n),
                   fields=dict(Name=name, Email=email, Updated=stamp(n)))
    destination(e, "INSERT INTO source_rows VALUES (?,?,?,?)", (host, m["input"], n, json.dumps(row)))


class LibraryHost(runtime.Host):
    """Fixture mappings around the same compiled contact and invoice jobs as B-06.

    The templates describe connector operations, not executable transforms.
    Keep the dispatcher, artifact verification, grants and broker intact. For
    writes without an updated_at field carry the source time as a batch cursor.
    """

    def __init__(self, output):
        super().__init__()
        self.output = output

    def run(self, root, artifact, batch, refs, workload):
        source = batch["rows"]
        if workload == "charges":
            # Under the read-only pin no charge is an invoice draft. Only
            # the separately approved staging workload maps charges to drafts.
            if self.output == "invoice-drafts":
                drafts = [dict(invoice=r["id"], payee=r["customer"], amount_minor=r["amount"],
                               currency=r["currency"].upper()) for r in source]
                batch["cursor"] = max(r["created"] for r in source)
                batch = dict(batch, rows=drafts)
            return super().run(root, artifact, batch, refs, "invoices")

        contacts = source
        if workload == "issues":
            # Only closed sources generate follow-ups. The contact job rejects
            # blank emails, so it also accounts for open issues on reread.
            contacts = [dict(id=str(r["number"]), name=r["title"], updated_at=r["updated_at"],
                             email=f'{r["number"]}@example.test' if r["state"] == "closed" else "")
                        for r in source]
        rows, counts = super().run(root, artifact, dict(batch, rows=contacts), refs, "contacts")
        if self.output in ("issues", "messages"):
            batch["cursor"] = max(int(datetime.fromisoformat(r["updated_at"].replace("Z", "+00:00")).timestamp())
                                  for r in rows)
        return [self.project(row) for row in rows], counts

    def project(self, row):
        key = "sync-" + row["id"]
        if self.output == "issues":
            return dict(key=key, title="Follow up " + row["name"], body="Source " + row["id"])
        if self.output == "messages":
            return dict(key=key, channel="C-GENERAL", text="Welcome " + row["name"])
        if self.output == "values":
            return dict(row, key=key, sheet="Appends")
        assert self.output in ("contacts", "records")
        return dict(key=key, email=row["email"], name=row["name"], updated_at=row["updated_at"])


def approve_drafts(e, m, pin, n):
    [(card, raw)] = sql(e.root, """SELECT id,checkpoint FROM cards
                                    WHERE parent_pin=? AND step='effect' AND state='waiting'""", (pin,))
    checkpoint = json.loads(raw)
    assert checkpoint["operation"] == m["write_operation"]
    assert checkpoint["rows"] == [dict(invoice=f"ch_{i}", payee="cus_fixture_1",
                                       currency="USD", amount_minor=1000*i) for i in range(1, n+1)]
    e.resolve(card, "approve")


def receipt(m, n):
    host = m["connections"]["warehouse"]
    key = {GITHUB: f"sync-{10*n}", AIRTABLE: f"sync-rec{n}", STRIPE: f"ch_{n}"}.get(host, f"sync-{n}")
    return json.dumps([host, m["output"], key], separators=(",", ":"))


def check_pin(e, m, pin):
    assert runtime.digest(m) == pin
    assert sql(e.root, "SELECT DISTINCT pin,artifact,cost FROM runs") == [(pin, m["artifact"], 0)]
    assert sql(e.root, "SELECT calls FROM model_meter") == [(0,)]
    assert sql(e.root, "SELECT wakes FROM tenant") == [(0,)]


def exercise(root, m, cache):
    with engine(root) as e:
        host = m["connections"]["crm"]
        e.broker.connect_reference("crm", host)
        seed(e, m, 1)
        read_only = m["output"] == "charges"
        m, pin = preview_and_pin(e, m, cache, read_only=read_only)
        due(root, 1)
        e.dispatch()
        if read_only:
            assert runs(e) == [("complete", dict(fetched=1, accepted=0, rejected=1, duplicates=0, committed=0))]
            assert destination(e, "SELECT method,path,preview FROM requests ORDER BY rowid") == [
                ("GET", "/v1/charges?limit=2", preview) for preview in (1, 0)]
            assert not destination(e, "SELECT * FROM effects")
            assert sql(root, "SELECT receipts,cursor FROM run_receipts") == [("[]", None)]
            assert sql(root, "SELECT watermark FROM jobs") == [(None,)]
            check_pin(e, m, pin)
            print("PASS Stripe read-only pin | one charge, no drafts or wire writes", flush=True)
            return
        if host == STRIPE:
            approve_drafts(e, m, pin, 1)
            e.dispatch()
        assert runs(e) == [("complete", dict(fetched=1, accepted=1, rejected=0, duplicates=0, committed=1))]
        assert destination(e, "SELECT count(*) FROM effects") == [(1,)]
        cursor = EPOCH + 1 if host in (GITHUB, SLACK, STRIPE) else None
        assert sql(root, "SELECT receipts,cursor FROM run_receipts") == [(json.dumps([receipt(m, 1)]), cursor)]
        assert sql(root, "SELECT watermark FROM jobs") == [(cursor or stamp(1),)]
        check_pin(e, m, pin)
        print(f"PASS {host} pinned dispatch | one effect, matching receipt and watermark", flush=True)


def pinned_library(cache, artifacts):
    for name, host in TEMPLATES:
        path = Path(__file__).with_name("workloads") / f"{name}-manifest.json"
        template = json.loads(path.read_text())
        assert template["connections"] == dict(crm=host, warehouse=host)
        cases = [template]
        if host == STRIPE:
            assert template["grants"] == [f"read stripe.test/{r}" for r in ("charges", "subscriptions", "invoices")]
            cases.append(dict(template, name="Approved Stripe staging", output="invoice-drafts",
                              grants=[*template["grants"], "once " + template["write_operation"]]))
        for case in cases:
            job = artifacts["invoices" if host == STRIPE else "contacts"]
            m = dict(case, **job, runtime=runtime.environment(), schedule="every 3600s",
                     schedule_seconds=3600, estimated_cost=0, language="Go / WASI")
            with tempfile.TemporaryDirectory(dir=cache.parent) as folder:
                root, authority = Path(folder) / "tenant", Path(folder) / "authority"
                init(root, 3600)
                activate(root, authority)
                with patch.object(runtime, "Host", partial(LibraryHost, m["output"])):
                    exercise(root, m, cache)
