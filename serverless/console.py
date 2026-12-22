"""Open the IAM-only Errand UI through a short-lived loopback signing client."""
import hashlib
import http.client
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
import secrets
import time
from urllib.parse import urlsplit
import webbrowser

import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

REGION = "us-east-1"
WEB = "errand-serverless-web"


class Owner:
    def __init__(self):
        self.session = boto3.Session(region_name=REGION)
        config = self.session.client("lambda").get_function_url_config(FunctionName=WEB)
        self.host = urlsplit(config["FunctionUrl"]).hostname
        if config["AuthType"] != "AWS_IAM" or not self.host.endswith(f".lambda-url.{REGION}.on.aws"):
            raise ValueError("Expected the IAM-protected Errand URL")

    def request(self, path, body=None):
        method = "GET" if body is None else "POST"
        headers = {"X-Amz-Content-SHA256": hashlib.sha256(body or b"").hexdigest()}
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = AWSRequest(method=method, url="https://" + self.host + path, data=body, headers=headers)
        creds = self.session.get_credentials().get_frozen_credentials()
        SigV4Auth(creds, "lambda", REGION).add_auth(req)
        conn = http.client.HTTPSConnection(self.host, timeout=35)
        try:
            conn.request(method, path, body, dict(req.headers))
            result = conn.getresponse()
            return result.status, result.headers, result.read()
        finally:
            conn.close()


def serve():
    owner = Owner()
    ticket = "/" + secrets.token_urlsafe(32)
    session = secrets.token_urlsafe(32)
    last_used = time.monotonic()

    class Local(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            nonlocal ticket, last_used
            if self.headers.get("Host") != address or self.headers.get("Origin", origin) != origin:
                return self.send_error(403)
            if ticket and self.command == "GET" and secrets.compare_digest(self.path, ticket):
                ticket = None
                self.send_response(303)
                self.send_header("Set-Cookie", f"errand_local={session}; Path=/; HttpOnly; SameSite=Strict")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Location", "/")
                self.end_headers()
                return
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
            if "errand_local" not in cookies or not secrets.compare_digest(cookies["errand_local"].value, session):
                return self.send_error(403, "Start the Errand console to open a new session.")
            if self.path not in ("/", "/jobs", "/keys", "/ask", "/connect", "/rotate", "/revoke",
                                 "/resolve", "/manual", "/remove"):
                return self.send_error(404)
            body = None
            if self.command == "POST":
                if self.headers.get("Origin") != origin:
                    return self.send_error(403)
                length = self.headers.get("Content-Length", "")
                if not length.isdigit() or not 0 < int(length) <= 4096:
                    return self.send_error(400)
                body = self.rfile.read(int(length))
            last_used = time.monotonic()
            try:
                status, headers, data = owner.request(self.path, body)
            except Exception:
                return self.send_error(502, "Unable to reach Errand. Check the AWS profile and reload.")
            self.send_response(status)
            for name in ("Content-Type", "Cache-Control", "Content-Security-Policy", "Location"):
                if headers.get(name):
                    self.send_header(name, headers[name])
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_POST = do_GET

    with HTTPServer(("127.0.0.1", 0), Local) as server:
        address = f"127.0.0.1:{server.server_port}"
        origin = "http://" + address
        server.timeout = 2
        if not webbrowser.open(origin + ticket):
            raise SystemExit("Run the console on a computer with a web browser.")
        print("Errand is open. Ctrl-C stops the local console. Scheduled jobs continue on AWS.")
        try:
            while time.monotonic() - last_used < 1800:
                server.handle_request()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    serve()
