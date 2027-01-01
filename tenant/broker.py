"""Closed synthetic connector network. The broker alone opens the vault."""
from contextlib import contextmanager
import time
import hashlib
import hmac
import http.client
import json
import secrets
import socket
from database import connection
import reference_connectors as reference
import recording_doubles
import sandbox_connectors as sandbox
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOSTS = {"crm": "crm.test", "warehouse": "warehouse.test"}
ROWS = [
    {"id": "1", "email": "a@example.test", "updated_at": "2026-01-01"},
    {"id": "2", "email": "a@example.test", "updated_at": "2026-01-02"},
    {"id": "3", "email": "b@example.test", "updated_at": "2026-01-03"},
    {"id": "4", "email": "", "updated_at": "2026-01-04"},
]


class Failure:
    """Failure evidence for one logical request, including all rows and retries."""
    NOT_ATTEMPTED = "not attempted"
    SAFE = "failed safely"
    UNKNOWN = "effect unknown"

    def __init__(self):
        self.status = self.NOT_ATTEMPTED


class Broker:
    def __init__(self, root):
        self.root = root
        self.sessions = {}
        # A supervised worker also has a 30s heartbeat deadline. This
        # limits voluntary waits only, never the 60s identity itself.
        self.worker_deadline = float("inf")
        self.vault = root / "vault.db"
        self.fixture = root / "fixtures.db"
        with connection(self.vault) as db:
            db.execute("CREATE TABLE IF NOT EXISTS keys(name PRIMARY KEY,token, address)")
            db.execute("CREATE TABLE IF NOT EXISTS refresh_tokens(name PRIMARY KEY, token)")
        with connection(self.fixture) as db:
            db.execute("CREATE TABLE IF NOT EXISTS verifiers(name PRIMARY KEY, verifier)")
            db.execute("CREATE TABLE IF NOT EXISTS leads(email PRIMARY KEY, row)")
            db.execute("CREATE TABLE IF NOT EXISTS scenario(mode)")
            if not db.execute("SELECT 1 FROM scenario").fetchone():
                db.execute("INSERT INTO scenario VALUES ('normal')")
            # Existing recording doubles can reopen without re-enrollment.
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='wire_headers'").fetchone():
                recording_doubles.initialize_rate_limits(db)
        broker = self

        class Fixture(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, value, code=200):
                raw = json.dumps(value).encode()
                self.send_response(code)
                self.end_headers()
                self.wfile.write(raw)

            def handle_effect(self, name):
                host = self.headers.get("Host")
                if host in sandbox.ORIGINS:
                    return recording_doubles.serve(self, broker.fixture, host)
                key_name = host if host in reference.ORIGINS else name
                with connection(broker.fixture) as fixture:
                    if not self.authenticated(fixture, key_name):
                        return self.reply({}, 403)
                if host in reference.ORIGINS:
                    return reference.serve(self, broker.fixture, host, self.command)
                # The legacy fixture's surface is the methods it
                # always had — reads on the crm side, posts on the
                # warehouse side. A new method handler (PATCH, added
                # for Airtable) must not widen it: a PATCH to /leads
                # is refused, never processed as a lead write.
                if (name == "crm" and self.command != "GET") \
                        or (name == "warehouse" and self.command != "POST"):
                    return self.reply({}, 403)
                if host != HOSTS[name] or self.path != "/leads":
                    return self.reply({}, 403)
                with connection(broker.fixture) as db:
                    if name == "crm":
                        mode, = db.execute("SELECT mode FROM scenario").fetchone()
                        rows = [dict(r) for r in ROWS]
                        if mode == "discrepancy":
                            rows[0]["updated_at"] = "2027-01-01"
                        if mode == "drift":
                            for row in rows:
                                row["email_address"] = row.pop("email")
                        return self.reply({"rows": rows, "expected": len(rows) + int(mode == "discrepancy")})
                    rows = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    db.executemany("INSERT OR REPLACE INTO leads VALUES (?,?)",
                                   [(r["email"], json.dumps(r)) for r in rows])
                    if self.headers.get("X-Fixture-Preview") == "1":
                        db.rollback()
                    else:
                        db.commit()
                    self.reply({"committed": len(rows)})

            def authenticated(self, db, key_name):
                key = db.execute("SELECT verifier FROM verifiers WHERE name=?", (key_name,)).fetchone()
                token = self.headers.get("Authorization", "")
                return key is not None and hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), key[0])

            def do_GET(self):
                self.handle_effect("crm")

            def do_POST(self):
                self.handle_effect("warehouse")

            def do_PATCH(self):
                self.handle_effect("warehouse")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def connect(self, name, confirmed):
        if name not in HOSTS or HOSTS[name] != confirmed:
            raise ValueError("Confirm the fixture host")
        self._enroll(name)

    def connect_reference(self, role, host):
        if host in sandbox.ORIGINS and any(pair.get(role) == host for pair in sandbox.PAIRS):
            recording_doubles.initialize(self.fixture)
        elif reference.ORIGINS.get(host) != role or role not in HOSTS:
            raise ValueError("Unknown reference fixture")
        self._enroll(host)

    def rotate(self, name):
        if name not in HOSTS:
            raise ValueError("Unknown fixture connection")
        self._enroll(name, rotate=True)

    def revoke(self, name):
        if name not in HOSTS:
            raise ValueError("Unknown fixture connection")
        with connection(self.vault) as db:
            db.execute("ATTACH DATABASE ? AS fixture", (str(self.fixture),))
            db.execute("DELETE FROM keys WHERE name=?", (name,))
            db.execute("DELETE FROM fixture.verifiers WHERE name=?", (name,))

    def rotate_airtable(self):
        self._enroll(sandbox.AIRTABLE, rotate=True)

    def revoke_airtable(self):
        # Revocation establishes the same final state regardless of
        # which records already exist, as with Stripe: the vault key,
        # the verifier, and the modeled scope grant all go. The
        # grant table is the double's schema, created on first use;
        # revoking before any enrollment must still succeed, so the
        # table is ensured here first.
        with connection(self.vault) as db:
            db.execute("ATTACH DATABASE ? AS fixture", (str(self.fixture),))
            db.execute("CREATE TABLE IF NOT EXISTS fixture.airtable_access(origin PRIMARY KEY, scopes)")
            db.execute("DELETE FROM keys WHERE name=?", (sandbox.AIRTABLE,))
            db.execute("DELETE FROM fixture.verifiers WHERE name=?", (sandbox.AIRTABLE,))
            db.execute("DELETE FROM fixture.airtable_access WHERE origin=?", (sandbox.AIRTABLE,))

    def rotate_github(self):
        self._enroll(sandbox.GITHUB, rotate=True)

    def revoke_github(self):
        with connection(self.vault) as db:
            db.execute("ATTACH DATABASE ? AS fixture", (str(self.fixture),))
            if not db.execute("DELETE FROM keys WHERE name=?", (sandbox.GITHUB,)).rowcount:
                return
            db.execute("DELETE FROM fixture.verifiers WHERE name=?", (sandbox.GITHUB,))

    def rotate_sheets(self):
        # Models the OAuth refresh exchange: the broker presents the
        # refresh token it holds and receives a new short-lived access
        # token; the double stores only the refresh token's hash.
        self._enroll(sandbox.SHEETS, rotate=True)

    def revoke_sheets(self):
        with connection(self.vault) as db:
            db.execute("ATTACH DATABASE ? AS fixture", (str(self.fixture),))
            if not db.execute("DELETE FROM keys WHERE name=?", (sandbox.SHEETS,)).rowcount:
                return
            db.execute("DELETE FROM fixture.verifiers WHERE name=?", (sandbox.SHEETS,))
            db.execute("DELETE FROM fixture.sheets_access WHERE origin=?", (sandbox.SHEETS,))
            db.execute("DELETE FROM refresh_tokens WHERE name=?", (sandbox.SHEETS,))

    def rotate_hubspot(self):
        # Models the OAuth refresh exchange, as with Sheets: the broker
        # presents the refresh token it holds and receives a new
        # short-lived access token; the double stores only its hash.
        self._enroll(sandbox.HUBSPOT, rotate=True)

    def revoke_hubspot(self):
        with connection(self.vault) as db:
            db.execute("ATTACH DATABASE ? AS fixture", (str(self.fixture),))
            if not db.execute("DELETE FROM keys WHERE name=?", (sandbox.HUBSPOT,)).rowcount:
                return
            db.execute("DELETE FROM fixture.verifiers WHERE name=?", (sandbox.HUBSPOT,))
            db.execute("DELETE FROM fixture.hubspot_access WHERE origin=?", (sandbox.HUBSPOT,))
            db.execute("DELETE FROM refresh_tokens WHERE name=?", (sandbox.HUBSPOT,))

    def rotate_stripe(self):
        self._enroll(sandbox.STRIPE, rotate=True)

    def revoke_stripe(self):
        # Revocation establishes the same final state regardless of
        # which records already exist: the vault key, the verifier, and
        # the modeled scope grant all go, unconditionally.
        with connection(self.vault) as db:
            db.execute("ATTACH DATABASE ? AS fixture", (str(self.fixture),))
            db.execute("DELETE FROM keys WHERE name=?", (sandbox.STRIPE,))
            db.execute("DELETE FROM fixture.verifiers WHERE name=?", (sandbox.STRIPE,))
            db.execute("DELETE FROM fixture.stripe_access WHERE origin=?", (sandbox.STRIPE,))

    def rotate_slack(self):
        self._enroll(sandbox.SLACK, rotate=True)

    def revoke_slack(self):
        with connection(self.vault) as db:
            db.execute("ATTACH DATABASE ? AS fixture", (str(self.fixture),))
            if not db.execute("DELETE FROM keys WHERE name=?", (sandbox.SLACK,)).rowcount:
                return
            db.execute("DELETE FROM fixture.verifiers WHERE name=?", (sandbox.SLACK,))
            db.execute("DELETE FROM fixture.slack_access WHERE origin=?", (sandbox.SLACK,))

    def _enroll(self, name, *, rotate=False):
        # The private .test zone routes to localhost. Resolve the
        # target once at enrollment and connect only to that numeric pin.
        answers = socket.getaddrinfo("localhost", None, socket.AF_INET, socket.SOCK_STREAM)
        addresses = {a[4][0] for a in answers}
        if addresses != {"127.0.0.1"}:
            raise PermissionError("Fixture DNS outside reserved loopback")
        prefix = "Bearer fixture-test-" if name in {sandbox.SLACK, sandbox.STRIPE, sandbox.GITHUB, sandbox.SHEETS, sandbox.HUBSPOT, sandbox.AIRTABLE} else "Fixture "
        secret = prefix + secrets.token_urlsafe(32)
        with connection(self.vault) as db:
            db.execute("ATTACH DATABASE ? AS fixture", (str(self.fixture),))
            refresh_hash = None
            if name in {sandbox.SHEETS, sandbox.HUBSPOT}:
                # The broker retains the refresh token in its own vault
                # table; the double stores only its hash. Rotation is the
                # exchange: the retained token's hash must match the
                # grant on record before a new access token is issued.
                access_table = "sheets_access" if name == sandbox.SHEETS else "hubspot_access"
                stored = db.execute("SELECT token FROM refresh_tokens WHERE name=?", (name,)).fetchone()
                if rotate:
                    grant = db.execute(f"SELECT refresh_hash FROM fixture.{access_table} WHERE origin=?",
                                       (name,)).fetchone()
                    if not stored or not grant \
                            or hashlib.sha256(stored[0].encode()).hexdigest() != grant[0]:
                        raise PermissionError("Sheets refresh exchange refused" if name == sandbox.SHEETS
                                              else "HubSpot refresh exchange refused")
                elif not stored:
                    fresh = "fixture-refresh-" + secrets.token_urlsafe(32)
                    db.execute("INSERT OR REPLACE INTO refresh_tokens VALUES (?,?)", (name, fresh))
                    stored = (fresh,)
                refresh_hash = hashlib.sha256(stored[0].encode()).hexdigest()
            if rotate:
                if not db.execute("UPDATE keys SET token=? WHERE name=?", (secret, name)).rowcount:
                    raise PermissionError("Missing fixture connection")
            elif not db.execute("INSERT OR IGNORE INTO keys VALUES (?,?,?)", (name, secret, addresses.pop())).rowcount:
                return
            db.execute("INSERT OR REPLACE INTO fixture.verifiers VALUES (?,?)",
                       (name, hashlib.sha256(secret.encode()).hexdigest()))
            # Like Airtable, rotate credentials without creating or
            # widening a grant. Stripe has no expiry to renew.
            if rotate and name in {sandbox.SLACK, sandbox.STRIPE, sandbox.SHEETS, sandbox.HUBSPOT}:
                if name == sandbox.SLACK:
                    db.execute("UPDATE fixture.slack_access SET expires=? WHERE origin=?",
                               (time.time() + 3600, name))
                elif name in {sandbox.SHEETS, sandbox.HUBSPOT}:
                    db.execute(f"UPDATE fixture.{access_table} SET expires=?, refresh_hash=? WHERE origin=?",
                               (time.time() + 3600, refresh_hash, name))
                return
            if name == sandbox.SLACK:
                db.execute("INSERT OR REPLACE INTO fixture.slack_access VALUES (?,?,?)",
                           (name, " ".join(sorted(sandbox.SLACK_SCOPES)), time.time() + 3600))
            if name == sandbox.STRIPE:
                db.execute("INSERT OR REPLACE INTO fixture.stripe_access VALUES (?,?)",
                           (name, " ".join(sorted(sandbox.STRIPE_SCOPES))))
            if name == sandbox.SHEETS:
                db.execute("INSERT OR REPLACE INTO fixture.sheets_access VALUES (?,?,?,?)",
                           (name, " ".join(sorted(sandbox.SHEETS_SCOPES)), time.time() + 3600,
                            refresh_hash))
            if name == sandbox.HUBSPOT:
                db.execute("INSERT OR REPLACE INTO fixture.hubspot_access VALUES (?,?,?,?)",
                           (name, " ".join(sorted(sandbox.HUBSPOT_SCOPES)), time.time() + 3600,
                            refresh_hash))
            if name == sandbox.AIRTABLE:
                # Rotation replaces the token, never the grant: the
                # existing per-base grant is preserved verbatim —
                # read-only stays read-only, and an empty, missing,
                # or malformed grant is never widened back to full
                # scopes as a side effect of rotating. Widening is
                # an explicit act. (No grant row at all: rotation
                # mints none, and the double refuses cleanly.)
                if rotate:
                    existing = db.execute("SELECT scopes FROM fixture.airtable_access WHERE origin=?",
                                          (name,)).fetchone()
                    if existing is not None:
                        db.execute("INSERT OR REPLACE INTO fixture.airtable_access VALUES (?,?)",
                                   (name, existing[0]))
                else:
                    db.execute("INSERT OR REPLACE INTO fixture.airtable_access VALUES (?,?)",
                               (name, " ".join(sorted(sandbox.AIRTABLE_SCOPES))))

    def connected(self):
        with connection(self.vault) as db:
            return [r[0] for r in db.execute("SELECT name FROM keys")]

    @contextmanager
    def session(self, lane, job, pin, grants, once=None):
        # Only the trusted host issues sessions; neither WASM nor the browser
        # can invoke this method. References are local to this occurrence.
        if lane not in {"build", "dispatch"}:
            raise PermissionError("Invalid execution identity")
        identity = secrets.token_urlsafe()
        refs = {name: "ref:" + secrets.token_urlsafe() for name in HOSTS}
        self.sessions[identity] = (lane, job, pin, set(grants), refs.copy(), time.monotonic()+60, once)
        try:
            yield identity, refs
        finally:
            self.sessions.pop(identity, None)

    def request(self, identity, ref, host, method, rows=None, *, resource="leads", after=None):
        failure = Failure()
        try:
            return self._request(identity, ref, host, method, rows, resource, after, failure)
        except Exception as exc:
            # Preserve the connector exception type for existing callers.
            exc.failure_status = failure.status
            raise

    def _request(self, identity, ref, host, method, rows, resource, after, failure):
        session = self.sessions.get(identity)
        if not session or session[5] < time.monotonic():
            raise PermissionError("Execution identity expired")
        lane, job, pin, grants, refs, expiry, once = session
        retry_deadline = min(expiry, self.worker_deadline)
        name = next((name for name in refs if refs[name] == ref), None)
        operations = {("crm", "GET"): "read crm.test/leads",
                      ("warehouse", "POST"): "upsert warehouse.test/leads"}
        fixture = host in reference.ORIGINS
        adapter = host in sandbox.ORIGINS
        key_name = host if fixture or adapter else name
        if adapter:
            verb = sandbox.OPERATIONS.get((name, host, method, resource))
            operation = f"{verb} {host}/{resource}" if verb else None
        elif fixture:
            verb = reference.operation(name, method, resource)
            operation = f"{verb} {host}/{resource}" if verb and reference.ORIGINS[host] == name else None
        else:
            operation = operations.get((name,method)) if HOSTS.get(name) == host and resource == "leads" else None
        once_allowed = operation and "once "+operation in grants and (lane=="build" or once is not None)
        standing_allowed = operation in grants and resource != "invoice-drafts"
        if not operation or not (standing_allowed or once_allowed):
            raise PermissionError("Effect denied")
        if after is not None and (resource != "changes" or type(after) is not int or after < 0):
            raise PermissionError("Invalid source cursor")
        if adapter and method == "GET" and rows is not None:
            raise PermissionError("Unclassified read parameters")
        with connection(self.vault) as db:
            token = db.execute("SELECT token,address FROM keys WHERE name=?", (key_name,)).fetchone()
        if not token:
            raise PermissionError("Missing fixture connection")
        if token[1] != "127.0.0.1":
            raise PermissionError("Invalid address pin")
        if method == "POST":
            if resource == "invoice-drafts":
                if not isinstance(rows, list) or not rows or not all(reference.valid_draft(row) for row in rows):
                    raise PermissionError("Unclassified invoice draft")
            elif adapter and host == sandbox.GITHUB:
                if not isinstance(rows, list) or not rows or not all(
                        sandbox.valid_github_write(resource, row) for row in rows):
                    raise PermissionError("Unclassified GitHub fields")
            elif adapter and host == sandbox.SLACK:
                if not isinstance(rows, list) or not rows or not all(
                        sandbox.valid_slack_message(row) for row in rows):
                    raise PermissionError("Unclassified Slack fields")
            elif adapter and host == sandbox.SHEETS:
                if not isinstance(rows, list) or not rows or not all(
                        sandbox.valid_sheets_write(row) for row in rows):
                    raise PermissionError("Unclassified Sheets fields")
            elif adapter and host == sandbox.HUBSPOT:
                if not isinstance(rows, list) or not rows or not all(
                        sandbox.valid_hubspot_write(row) for row in rows):
                    raise PermissionError("Unclassified HubSpot fields")
            elif adapter and host == sandbox.AIRTABLE:
                if not isinstance(rows, list) or not rows or not all(
                        sandbox.valid_airtable_write(row) for row in rows):
                    raise PermissionError("Unclassified Airtable fields")
            elif adapter:
                if not isinstance(rows, list) or not all(sandbox.valid_contact(row) for row in rows):
                    raise PermissionError("Unclassified webhook fields")
            elif not isinstance(rows,list) or any(not isinstance(row,dict) or
                    not set(row) <= {"id","email","name","updated_at"} or
                    not isinstance(row.get("email"),str) or
                    (fixture and not isinstance(row.get("updated_at"), str)) or
                    any(not isinstance(value,str) for value in row.values()) for row in rows):
                raise PermissionError("Unclassified warehouse fields")
            if once is not None:
                with connection(self.root / "registry.db") as db:
                    db.execute("BEGIN IMMEDIATE")
                    card = db.execute("""SELECT c.checkpoint,c.expiry FROM cards c JOIN jobs j
                        ON j.id=c.job AND j.state='live' AND j.pin=c.parent_pin
                        WHERE c.id=? AND c.job=? AND c.parent_pin=? AND c.state='approve' AND c.step='effect'
                        AND c.principal='owner' AND c.policy_revision=1""",
                        (once,job,pin)).fetchone()
                    if not card or card[1] <= time.time():
                        raise PermissionError("Once grant expired or consumed")
                    checkpoint = json.loads(card[0])
                    if checkpoint["rows"] != rows or checkpoint["operation"] != operation:
                        raise PermissionError("Once grant parameters differ")
                    db.execute("UPDATE cards SET state='spent' WHERE id=?",(once,))
        def send(method, path, body=None, content_type=None, replay_key=None):
            # The execution identity is re-checked on every wire
            # attempt, not only at request entry: a long Retry-After
            # wait (the vendor's documented cooldown is 30s, and two
            # can span the identity's 60s) must not let a retry go
            # out under an identity that has already expired.
            if time.monotonic() > expiry:
                raise PermissionError("Execution identity expired")
            headers = {"Host": host, "Authorization": token[0], "X-Fixture-Preview": str(int(lane=="build"))}
            if content_type:
                headers["Content-Type"] = content_type
            if replay_key:
                headers["Idempotency-Key"] = replay_key
            conn = http.client.HTTPConnection(token[1], self.server.server_port, timeout=3)
            try:
                # A later refusal cannot rule out an earlier write in this batch.
                # HubSpot uses POST for its read-only preflight search.
                write = method != "GET" and not (
                    host == sandbox.HUBSPOT and path == "/crm/v3/objects/contacts/search")
                prior_write = failure.status == Failure.UNKNOWN
                if not prior_write:
                    failure.status = Failure.SAFE
                conn.connect()
                if write:
                    failure.status = Failure.UNKNOWN
                conn.request(method, path, body, headers)
                response = conn.getresponse()
                if not prior_write and 400 <= response.status < 500 and response.status != 408:
                    failure.status = Failure.SAFE
                if host == sandbox.GITHUB and response.status in {403, 429}:
                    delay = sandbox.github_retry_after(response.status, response.getheader("Retry-After"),
                                                       response.read())
                    if delay is not None:
                        raise sandbox.Throttled(delay, deadline=retry_deadline)
                if adapter and response.status in {401, 403}:
                    raise PermissionError("Test credential refused")
                if adapter and host == sandbox.AIRTABLE and response.status == 422 and method == "GET" \
                        and "offset=" in path:
                    # Not every Airtable 422 is an expired offset:
                    # only a continuation refusal typed
                    # LIST_RECORDS_ITERATOR_NOT_AVAILABLE (the
                    # vendor's documented error for an iterator that
                    # is no longer usable) is, and only on a call
                    # that actually carried an offset. Any other 422
                    # is a plain refusal — restarting the traversal
                    # over it would loop pointlessly, and a PATCH
                    # 422 is never StaleOffset at all.
                    try:
                        etype = json.loads(response.read()).get("error", {}).get("type")
                    except ValueError:
                        etype = None
                    if etype == "LIST_RECORDS_ITERATOR_NOT_AVAILABLE":
                        raise sandbox.StaleOffset("Airtable offset expired")
                    raise ValueError("Test connector refused request (422)")
                if adapter and response.status == 429 and (host in {sandbox.SLACK, sandbox.SHEETS, sandbox.HUBSPOT, sandbox.AIRTABLE}
                                                            or (host == sandbox.STRIPE and method == "GET")):
                    retry_after = response.getheader("Retry-After")
                    response.read()
                    delay = int(retry_after) if retry_after and retry_after.isdecimal() else 1
                    raise sandbox.Throttled(delay, deadline=retry_deadline)
                if adapter and response.status == 409:
                    raise ValueError("Conflicting sandbox effect")
                if response.status != 200 and not (adapter and host in {sandbox.GITHUB, sandbox.HUBSPOT}
                                                    and method == "POST" and response.status == 201):
                    raise ValueError(f"Test connector refused request ({response.status})")
                reply = json.load(response)
                if not isinstance(reply, dict):
                    raise ValueError("Invalid connector reply")
                return reply
            finally:
                conn.close()

        if host == sandbox.AIRTABLE and method == "POST":
            # Serialize local writers per tenant. Only scoped receipt
            # operations cross the adapter boundary, never vault access.
            with connection(self.vault) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS airtable_receipts(
                              destination, marker, record_id, created, digest,
                              PRIMARY KEY(destination, marker))""")

                def lookup(marker):
                    return db.execute("""SELECT record_id, created, digest FROM airtable_receipts
                                         WHERE destination=? AND marker=?""",
                                      (sandbox.AIRTABLE_PATH, marker)).fetchone()

                def remember(marker, binding):
                    db.execute("INSERT OR IGNORE INTO airtable_receipts VALUES (?,?,?,?,?)",
                               (sandbox.AIRTABLE_PATH, marker, *binding))

                result = sandbox.request(host, method, resource, rows, after, send,
                                         airtable_state=(lookup, remember))
                if lane == "build":
                    db.rollback()
                return result
        if adapter:
            return sandbox.request(host, method, resource, rows, after, send, preview=lane == "build")
        path = "/" + resource + (f"?after={after}" if after is not None else "")
        body = [reference.encode(host, row) for row in rows] if fixture and rows is not None else rows
        reply = send(method, path, json.dumps(body) if body is not None else None)
        if fixture and method == "GET":
            return reference.batch(host, resource, reply, after or 0)
        if fixture and method == "POST":
            expected = [reference.receipt_id(host, resource, row) for row in rows]
            if reply.get("committed") != len(rows) or reply.get("receipts") != expected:
                raise ValueError("Unverified fixture receipt")
        return reply
