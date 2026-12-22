"""Exercise the HTTP API and actual owner UI with a local Cognito signing key."""
import os
import re
import secrets
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from test_backend import MemoryTable, Store, backend
import browser
import deploy

HOST = "personal.execute-api.us-east-1.amazonaws.com"
ORIGIN = "https://" + HOST
POOL = "us-east-1_example"
ISSUER = "https://cognito-idp.us-east-1.amazonaws.com/" + POOL
OWNER = {"id": {"S": "owner"}, "pool": {"S": POOL}, "subject": {"S": "owner-id"}}


class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.signer = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        self.table = MemoryTable()
        self.table.items["owner"] = OWNER
        self.store = Store(MemoryTable(), "workspace", secrets.token_bytes(32))
        self.store.initialize(300)
        self.storage = Mock(return_value=self.store)
        self.keys = Mock()
        self.keys.get_signing_key_from_jwt.return_value.key = self.signer.public_key()
        for scope in (patch.dict(os.environ, OWNER_ARN="owner", BROWSER_API="personal", BROWSER_ORIGIN=ORIGIN,
                                 LOGIN_HOST="login.example.test", LOGIN_CLIENT="client", LOGIN_POOL=POOL,
                                 SESSION_TABLE="sessions", AWS_REGION="us-east-1"),
                      patch.object(browser, "keys", return_value=self.keys),
                      patch.object(browser, "db", return_value=self.table),
                      patch.object(backend, "storage", self.storage)):
            scope.start()
            self.addCleanup(scope.stop)

    def visit(self, path="/", status=200, cookies=(), post=None, query="", origin=ORIGIN, api="personal"):
        headers = {"host": HOST, "origin": origin, "content-type": "application/x-www-form-urlencoded"}
        request = {"apiId": api, "domainName": HOST, "http": {"method": "POST" if post is not None else "GET"}}
        event = {"requestContext": request, "rawPath": path, "headers": headers, "cookies": cookies,
                 "rawQueryString": query, "body": urlencode(post or {})}
        result = backend.web(event, None)
        self.assertEqual(result["statusCode"], status, path)
        self.assertEqual(result["headers"]["Cache-Control"], "no-store")
        return result

    def begin(self):
        response = self.visit("/jobs", 303)
        url = urlsplit(response["headers"]["Location"])
        self.assertEqual((url.scheme, url.netloc, url.path), ("https", "login.example.test", "/oauth2/authorize"))
        args = parse_qs(url.query)
        self.assertEqual(args["redirect_uri"], [ORIGIN + "/callback"])
        self.assertEqual(args["code_challenge_method"], ["S256"])
        self.pending = response["cookies"][0].split(";")[0]
        self.verifier = self.pending.split("=")[1].split(".")[0]
        self.assertEqual(args["code_challenge"], [browser.digest(self.verifier)])
        self.assertNotIn(self.verifier, url.query)
        self.query = urlencode({"state": args["state"][0], "code": "temporary"})
        self.claims = dict(sub="owner-id", iss=ISSUER, aud="client", token_use="id", nonce=args["nonce"][0],
                           iat=int(time.time()), exp=int(time.time()) + 3600)

    def complete(self, status=303, **changes):
        encoded = jwt.encode(self.claims | changes, self.signer, algorithm="RS256", headers={"kid": "local"})
        with patch.object(browser, "exchange", return_value=encoded) as exchange:
            response = self.visit("/callback", status, [self.pending], query=self.query)
            exchange.assert_called_once_with("temporary", self.verifier)
        self.assertNotIn(encoded, str(response))
        if status == 303:
            self.assertEqual(response["headers"]["Location"], "/jobs")
            sid = response["cookies"][1]
            self.assertIn("Secure; HttpOnly; SameSite=Lax", sid)
            self.assertNotIn(sid.split(";")[0].split("=")[1], str(self.table.items))
            return [sid.split(";")[0]]

    def test_pages_forms_logout_and_replay(self):
        self.begin()
        session = self.complete()
        for path in ("/", "/jobs", "/keys"):
            page = self.visit(path, cookies=session)["body"]
            self.assertIn("Sign out", page)
            self.assertIn('action="/logout"', page)
            self.assertIn("Help", page)
        csrf = re.search('name="csrf" value="([^"]+)"', page)[1]
        self.assertNotEqual(csrf, self.store.csrf)
        self.visit("/ask", 403, session, {"csrf": self.store.csrf})
        self.visit("/ask", 403, session, {"csrf": csrf}, origin="https://elsewhere.test")
        self.visit("/webhook", 403, session, {"csrf": csrf})
        self.visit("/ask", 303, session, {"csrf": csrf, "ask": "Sync CRM leads to the warehouse"})
        self.visit("/logout", 403, session, {"csrf": "invalid"})
        result = self.visit("/logout", 200, session, {"csrf": csrf})
        self.assertIn("https://login.example.test/logout?", result["body"])
        self.assertIn("Max-Age=0", result["cookies"][0])
        self.assertEqual(list(self.table.items), ["owner"])
        self.visit("/", 303, session)
        self.visit("/ask", 401, session, {"csrf": csrf})
        self.assertIn("Signed out", self.visit("/signed-out")["body"])

    def test_invalid_login_never_reaches_workspace(self):
        self.begin()
        with patch.object(browser, "exchange") as exchange:
            self.visit("/callback", 403, query=self.query)
            for query in ("state=wrong&code=unknown", self.query + "&code=two", self.query + "&error=refused"):
                self.visit("/callback", 403, [self.pending], query=query)
            exchange.assert_not_called()
        for claims in ({"aud": "other"}, {"iss": "other"}, {"nonce": "other"}, {"token_use": "access"},
                       {"exp": 1}, {"sub": "other"}):
            self.complete(403, **claims)
        self.keys.get_signing_key_from_jwt.return_value.key = rsa.generate_private_key(
            public_exponent=65537, key_size=2048).public_key()
        self.complete(403)
        self.assertEqual(list(self.table.items), ["owner"])
        self.storage.assert_not_called()

    def test_expiry_subject_binding_and_unauthenticated_requests(self):
        self.begin()
        self.visit("/ask", 401, post={"csrf": "forged"})
        self.visit("/", 403, api="unrelated")
        self.visit("/claim", 404)
        self.visit("/keys", 303, [browser.SESSION + "=" + secrets.token_urlsafe(32)])
        session = self.complete()
        self.visit("/", 303, session * 2)
        key = next(k for k in self.table.items if k.startswith("session/"))
        self.table.items[key]["expires"] = {"N": "1"}
        self.visit("/keys", 303, session)
        session = self.complete()
        self.table.items.pop("owner")
        self.visit("/", 303, session)
        self.complete(403)
        self.storage.assert_not_called()

    def test_invite_only_once_and_only_after_binding(self):
        session, cognito = Mock(), Mock()
        session.client.return_value = self.table
        self.table.items.clear()
        cognito.list_users.return_value = {"Users": []}
        cognito.admin_get_user.return_value = {"UserAttributes": [{"Name": "sub", "Value": "owner-id"}]}
        outputs = {"UserPool": POOL, "SessionTable": "sessions"}
        with patch.object(deploy, "check_browser", return_value=cognito):
            deploy.invite(session, outputs, "owner@example.test")
            self.assertEqual(self.table.items, {"owner": OWNER})
            with self.assertRaises(SystemExit):
                deploy.invite(session, outputs, "another@example.test")
            self.assertEqual([call.kwargs["MessageAction"] for call in cognito.admin_create_user.call_args_list],
                             ["SUPPRESS", "RESEND"])
            self.table.items.clear()
            self.table.unavailable = True
            with self.assertRaises(TimeoutError):
                deploy.invite(session, outputs, "owner@example.test")
            self.assertEqual(cognito.admin_create_user.call_args.kwargs["MessageAction"], "SUPPRESS")


if __name__ == "__main__":
    unittest.main()
