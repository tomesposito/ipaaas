"""Browser, private Function URL and queue entry points for the personal AWS deployment."""
import base64
from functools import lru_cache
from io import BytesIO
import os
import time

import boto3

import browser
from app import tenant_handler
from state import Conflict, Store, WorkspaceFull, trim_history


@lru_cache(maxsize=1)
def storage():
    param = boto3.client("ssm").get_parameter(Name=os.environ["KEY_PARAMETER"], WithDecryption=True)
    key = base64.b64decode(param["Parameter"]["Value"], validate=True)
    return Store(boto3.client("dynamodb"), os.environ["STATE_TABLE"], key)


def error(status, message):
    return {"statusCode": status, "headers": {"Content-Type": "text/plain; charset=utf-8",
            "Cache-Control": "no-store"}, "body": message}


def render(workspace, store, method, path, body, csrf):
    """Adapt an authenticated request to the shared tenant UI."""
    handler = tenant_handler(workspace, csrf or store.csrf, scheduled=store.active(),
                             sign_out=csrf is not None)

    class Request(handler):
        def __init__(self):
            self.path = path
            self.headers = {"Content-Length": str(len(body))}
            self.rfile = BytesIO(body)
            self.wfile = BytesIO()
            self.response = {"headers": {}}

        def allowed(self):
            return True  # transport and owner checks already ran in web()

        def owner(self):
            return True

        def send_response(self, status):
            self.response["statusCode"] = status

        def send_header(self, name, value):
            self.response["headers"][name] = value

        def end_headers(self):
            pass

        def send_error(self, status):
            self.response = error(status, "Request refused.")

    request = Request()
    if method == "GET":
        request.do_GET()
    else:
        request.do_POST()
    request.response.setdefault("body", request.wfile.getvalue().decode())
    return request.response


def web(event, context):
    request = event.get("requestContext", {})
    api = os.environ.get("BROWSER_API")
    via_browser = api and request.get("apiId") == api
    identity = (request.get("authorizer") or {}).get("iam") or {}
    if not via_browser and identity.get("userArn") != os.environ["OWNER_ARN"]:
        return error(403, "Owner access required.")
    method = request.get("http", {}).get("method")
    path = event.get("rawPath")
    body = (event.get("body") or "").encode()
    if len(body) > 6000:
        return error(413, "Form too large.")
    if event.get("isBase64Encoded"):
        try:
            body = base64.b64decode(body, validate=True)
        except ValueError:
            return error(400, "Invalid form.")
    if via_browser:
        return browser.handle(event, method, path, body, serve)
    return serve(method, path, body)


def serve(method, path, body, csrf=None):
    routes = {"GET": ("/", "/jobs", "/keys"),
              "POST": ("/connect", "/rotate", "/revoke", "/ask", "/resolve", "/manual", "/remove", "/webhook")}
    if path not in routes.get(method, ()):
        return error(404, "Unknown route.")
    store = storage()
    try:
        with store.load() as (workspace, revision):
            response = render(workspace, store, method, path, body, csrf)
            if method == "GET" or response["statusCode"] not in (202, 303):
                return response
            store.save(workspace.root, revision)
    except Conflict:
        return error(409, "Workspace changed. Reload the page before retrying.")
    except WorkspaceFull:
        return error(409, "Workspace full. Remove an old job in Jobs before retrying.")
    if path in ("/resolve", "/manual", "/webhook"):
        try:
            boto3.client("sqs").send_message(QueueUrl=os.environ["QUEUE_URL"], MessageBody="wake")
        except Exception:
            # The durable inbox is authoritative. The periodic tick recovers a lost wake.
            print("Wake unavailable. Work will resume at the next scheduled tick.")
    return response


def runnable(workspace):
    with workspace.tx() as db:
        return db.execute("""SELECT 1 FROM dispatchable_jobs j WHERE j.next<=?
            OR EXISTS (SELECT 1 FROM inbox WHERE job=j.id AND pin=j.pin AND claimed IS NULL)
            OR EXISTS (SELECT 1 FROM pending WHERE job=j.id AND pin=j.pin) LIMIT 1""", (time.time(),)).fetchone()


def paused(workspace):
    with workspace.tx() as db:
        return set(db.execute("SELECT id,incident FROM jobs WHERE state='paused'"))


def advance(workspace):
    """Bound each invocation. Queue messages only wake the engine, never select a job."""
    now = time.time()
    with workspace.tx() as db:
        expired = db.execute("""UPDATE runs SET status='expired' WHERE status='awaiting approval'
            AND EXISTS (SELECT 1 FROM cards c WHERE c.job=runs.job AND c.step='effect'
              AND c.state='waiting' AND c.expiry<=? AND json_extract(c.checkpoint,'$.occurrence')=runs.occurrence)""",
                             (now,)).rowcount
        db.execute("UPDATE cards SET state='expired' WHERE step='effect' AND state='waiting' AND expiry<=?", (now,))
        author = db.execute("""SELECT 1 FROM jobs WHERE state='build queued' OR (incident='schema drift'
            AND EXISTS (SELECT 1 FROM incidents WHERE job=jobs.id AND pin=jobs.pin AND investigations=0)
            AND (SELECT budget FROM model_meter)>0) LIMIT 1""").fetchone()
    if not (expired or author or runnable(workspace)):
        return False
    workspace.validate()
    previous = paused(workspace)
    try:
        if author:
            workspace.wake()
        # SQS can deliver a batch of wakeups together. Drain several due jobs
        # before the next tick, leaving excess work in the durable inbox.
        for _ in range(10):
            if not runnable(workspace):
                break
            workspace.dispatch()
            previous = paused(workspace)
    except Exception:
        # wake() and resume_effect() can raise after persisting a pause (e.g.
        # a connection revoked after approval). Preserve that transition only.
        if not paused(workspace) - previous:
            raise
    trim_history(workspace)
    return True


def worker(event, context):
    records = event["Records"]
    if not records or any(r.get("eventSource") != "aws:sqs"
                          or r.get("eventSourceARN") != os.environ["QUEUE_ARN"]
                          or r.get("body") not in ("tick", "wake") for r in records):
        raise ValueError("Unexpected work source")
    store = storage()
    with store.load() as (workspace, revision):
        if advance(workspace):
            # Conflict or failure => SQS retries against the latest durable state.
            store.save(workspace.root, revision)
    if any(r["body"] == "tick" for r in records):
        store.heartbeat()
