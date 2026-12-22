"""Cognito authorization code flow and revocable sessions for the HTTP API."""
import base64
from functools import lru_cache
import hashlib
from html import escape
import http.client
import json
import os
import re
import secrets
import time
from urllib.parse import parse_qs, urlencode

import boto3
import jwt

from app import FAVICON, LOGO, STYLE

LOGIN = "__Host-errand-login"
SESSION = "__Host-errand"
PAGES = {"chat": "/", "jobs": "/jobs", "keys": "/keys"}
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
           "X-Content-Type-Options": "nosniff", "Strict-Transport-Security": "max-age=31536000"}


def cookie(name, value="", age=0):
    return f"{name}={value}; Max-Age={age}; Path=/; Secure; HttpOnly; SameSite=Lax"


def read_cookie(event, name):
    # HTTP API payload v2 can put several cookie pairs in one entry. Fail closed
    # on duplicates. Our cookie values contain neither quoting nor delimiters.
    values = [pair.strip()[len(name)+1:] for line in event.get("cookies", [])
              for pair in re.split("[;,]", line) if pair.strip().startswith(name + "=")]
    return values[0] if len(values) == 1 else ""


def redirect(url, *cookies):
    return {"statusCode": 303, "headers": {**HEADERS, "Location": url}, "cookies": list(cookies), "body": ""}


def page(status, heading, text, *cookies, destination=None):
    # End the form POST on our own origin before navigating to Cognito for logout.
    url = escape(destination or "/")
    refresh = f'<meta http-equiv="refresh" content="0;url={url}">' if destination else ""
    link = "Finish signing out" if destination else "Sign in"
    body = ('<!doctype html><html lang="en"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'{refresh}<title>{heading} · Errand</title><link rel="icon" href="{FAVICON}">'
            f'<style>{STYLE}main{{max-width:32rem;margin:12vh auto}}</style>'
            f'<main><header class="brand">{LOGO}</header><section><h1>{heading}</h1>'
            f'<p>{text}</p><a href="{url}">{link}</a></section></main></html>')
    csp = "default-src 'none'; img-src data:; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
    return {"statusCode": status, "headers": {**HEADERS, "Content-Type": "text/html; charset=utf-8",
            "Content-Security-Policy": csp}, "cookies": list(cookies), "body": body}


def digest(value):
    return base64.urlsafe_b64encode(hashlib.sha256(value.encode()).digest()).decode().rstrip("=")


def login(path):
    verifier = secrets.token_urlsafe(32)
    target = next(name for name, route in PAGES.items() if route == path)
    pending = verifier + "." + target
    query = urlencode(dict(response_type="code", client_id=os.environ["LOGIN_CLIENT"], scope="openid",
                           redirect_uri=os.environ["BROWSER_ORIGIN"] + "/callback",
                           state=digest("state:" + pending), nonce=digest("nonce:" + pending),
                           code_challenge_method="S256", code_challenge=digest(verifier)))
    return redirect("https://" + os.environ["LOGIN_HOST"] + "/oauth2/authorize?" + query,
                    cookie(LOGIN, pending, 600), cookie(SESSION))


def exchange(code, verifier):
    # Send the one-time code only to the configured pool, without following redirects.
    form = urlencode(dict(grant_type="authorization_code", client_id=os.environ["LOGIN_CLIENT"],
                          redirect_uri=os.environ["BROWSER_ORIGIN"] + "/callback",
                          code=code, code_verifier=verifier))
    conn = http.client.HTTPSConnection(os.environ["LOGIN_HOST"], timeout=5)
    try:
        conn.request("POST", "/oauth2/token", form, {"Content-Type": "application/x-www-form-urlencoded"})
        result = conn.getresponse()
        if result.status != 200:
            raise ValueError("Code exchange failed")
        return json.loads(result.read(65536))["id_token"]
    finally:
        conn.close()


@lru_cache(maxsize=1)
def keys(issuer):
    return jwt.PyJWKClient(issuer + "/.well-known/jwks.json", timeout=5)


def identity(encoded, pending):
    issuer = f'https://cognito-idp.{os.environ["AWS_REGION"]}.amazonaws.com/{os.environ["LOGIN_POOL"]}'
    key = keys(issuer).get_signing_key_from_jwt(encoded).key
    claims = jwt.decode(encoded, key, algorithms=["RS256"], issuer=issuer, audience=os.environ["LOGIN_CLIENT"],
                        options={"require": ["sub", "iat", "exp", "nonce"], "strict_aud": True})
    if claims.get("token_use") != "id" or claims["nonce"] != digest("nonce:" + pending):
        raise ValueError("Unexpected identity")
    return claims["sub"], min(int(claims["exp"]), int(time.time()) + 3600)


@lru_cache(maxsize=1)
def db():
    return boto3.client("dynamodb")


def record(key):
    return db().get_item(TableName=os.environ["SESSION_TABLE"], Key={"id": {"S": key}},
                         ConsistentRead=True).get("Item", {})


def owner(subject):
    binding = record("owner")
    return bool(subject and binding.get("pool") == {"S": os.environ["LOGIN_POOL"]}
                and binding.get("subject") == {"S": subject})


def callback(event):
    pending = read_cookie(event, LOGIN)
    verifier, _, target = pending.partition(".")
    try:
        query = parse_qs(event.get("rawQueryString", ""), keep_blank_values=True, max_num_fields=8)
        if (not re.fullmatch(r"[\w-]{43}", verifier, re.ASCII) or target not in PAGES
                or query.get("state") != [digest("state:" + pending)] or "error" in query):
            raise ValueError("Invalid sign-in")
        code, = query["code"]
        if not code or len(code) > 2048:
            raise ValueError("Invalid code")
        subject, expires = identity(exchange(code, verifier), pending)
    except (KeyError, ValueError, TypeError, OSError, http.client.HTTPException, jwt.PyJWTError):
        return page(403, "Sign-in failed", "Start again from Errand in the same browser.", cookie(LOGIN))
    if not owner(subject):
        return page(403, "Owner access required", "Use the account invited to this workspace.", cookie(LOGIN))
    sid = secrets.token_urlsafe(32)
    db().put_item(TableName=os.environ["SESSION_TABLE"], ConditionExpression="attribute_not_exists(id)",
                  Item={"id": {"S": "session/" + digest(sid)}, "subject": {"S": subject},
                        "expires": {"N": str(expires)}})
    return redirect(PAGES[target], cookie(LOGIN), cookie(SESSION, sid, expires - int(time.time())))


def handle(event, method, path, body, serve):
    origin = os.environ["BROWSER_ORIGIN"]
    headers = event.get("headers") or {}
    if ("https://" + event["requestContext"].get("domainName", "") != origin
            or "https://" + headers.get("host", "") != origin):
        return page(403, "Unknown address", "Open the original Errand link.")
    if method == "GET" and path == "/callback":
        return callback(event)
    if method == "GET" and path == "/signed-out":
        return page(200, "Signed out", "Your scheduled jobs continue to run on AWS.")
    if method == "POST":
        if (headers.get("origin") != origin or path == "/webhook"
                or headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded"):
            return page(403, "Request refused", "Open Errand and try again.")
    elif method != "GET" or path not in PAGES.values():
        return {"statusCode": 404, "headers": HEADERS, "body": "Unknown route."}

    sid = read_cookie(event, SESSION)
    key = "session/" + digest(sid)
    item = record(key) if re.fullmatch(r"[\w-]{43}", sid, re.ASCII) else {}
    if (int(item.get("expires", {}).get("N", 0)) <= time.time()
            or not owner(item.get("subject", {}).get("S"))):
        if method == "GET":
            return login(path)
        return page(401, "Sign in again", "Your session ended. No changes were saved.", cookie(SESSION))

    csrf = digest("form:" + sid)
    if method == "POST" and path == "/logout":
        if not secrets.compare_digest(body, ("csrf=" + csrf).encode()):
            return page(403, "Request refused", "Refresh the workspace before signing out.")
        db().delete_item(TableName=os.environ["SESSION_TABLE"], Key={"id": {"S": key}})
        query = urlencode(dict(client_id=os.environ["LOGIN_CLIENT"], logout_uri=origin + "/signed-out"))
        return page(200, "Signing out", "Your Errand session has ended.", cookie(SESSION), cookie(LOGIN),
                    destination="https://" + os.environ["LOGIN_HOST"] + "/logout?" + query)

    response = serve(method, path, body, csrf)
    response["headers"].update(HEADERS)
    return response
