"""Synthetic owner enrollment over the guest's trusted provisioning channel."""
import hashlib
import secrets
from database import connection
import time


def fingerprint(secret):
    return hashlib.sha256(secret.encode()).hexdigest()


def enroll(root, owner_digest):
    if len(bytes.fromhex(owner_digest)) != 32:
        raise ValueError("Expected an owner credential fingerprint")
    claim = secrets.token_urlsafe(32)
    with connection(root / "registry.db") as db:
        db.execute("INSERT INTO owner SELECT id,?,?,?,0 FROM tenant",
                   (owner_digest, fingerprint(claim), time.time()+300))
    return claim


def redeem(root, vm, claim, credential):
    with connection(root / "registry.db") as db:
        return bool(db.execute("""UPDATE owner SET active=1,claim=NULL WHERE vm=?
            AND active=0 AND claim=? AND credential=? AND expiry>?""",
            (vm, fingerprint(claim), fingerprint(credential), time.time())).rowcount)


def authenticated(root, authorization):
    scheme, _, secret = authorization.partition(" ")
    if scheme != "Bearer" or not secret:
        return False
    with connection(root / "registry.db") as db:
        return bool(db.execute("SELECT 1 FROM owner WHERE vm=(SELECT id FROM tenant) AND active=1 AND credential=?",
                               (fingerprint(secret),)).fetchone())
