#!/usr/bin/env python3
"""Pure-Python Ed25519 sign/verify, vendored for the release channel.

Why vendored: Python's standard library has no Ed25519, and the
install/upgrade path must never pip-install or fetch dependencies
(B-07 stage 2 brief). This is a from-spec implementation of RFC 8032
Ed25519 (curve25519 arithmetic over 2**255-19, SHA-512). It is slow
but only ever signs/verifies small release manifests.

License: written for Errand from RFC 8032 (IETF, BSD-style terms for
code components in RFCs); no third-party code copied. Public domain
style reference formulas in RFC 8032 section 6 were used as the spec.
"""
import hashlib

_B = 256
_Q = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493


def _H(m):
    return hashlib.sha512(m).digest()


def _expmod(b, e, m):
    return pow(b, e, m)


def _inv(x):
    return pow(x, _Q - 2, _Q)


_D = (-121665 * _inv(121666)) % _Q
_I = _expmod(2, (_Q - 1) // 4, _Q)


def _xrecover(y):
    xx = (y * y - 1) * _inv(_D * y * y + 1)
    x = _expmod(xx, (_Q + 3) // 8, _Q)
    if (x * x - xx) % _Q != 0:
        x = (x * _I) % _Q
    if x % 2 != 0:
        x = _Q - x
    return x


_BY = (4 * _inv(5)) % _Q
_BX = _xrecover(_BY)
_BP = [_BX % _Q, _BY % _Q]


def _edwards(P, Q):
    x1, y1 = P
    x2, y2 = Q
    denom = _inv(1 + _D * x1 * x2 * y1 * y2)
    x3 = (x1 * y2 + x2 * y1) * denom
    denom2 = _inv(1 - _D * x1 * x2 * y1 * y2)
    y3 = (y1 * y2 + x1 * x2) * denom2
    return [x3 % _Q, y3 % _Q]


def _scalarmult(P, e):
    if e == 0:
        return [0, 1]
    Q = _scalarmult(P, e // 2)
    Q = _edwards(Q, Q)
    if e & 1:
        Q = _edwards(Q, P)
    return Q


def _encodeint(y):
    bits = [(y >> i) & 1 for i in range(_B)]
    return bytes(sum(bits[i * 8 + j] << j for j in range(8)) for i in range(_B // 8))


def _encodepoint(P):
    x, y = P
    bits = [(y >> i) & 1 for i in range(_B - 1)] + [x & 1]
    return bytes(sum(bits[i * 8 + j] << j for j in range(8)) for i in range(_B // 8))


def _bit(h, i):
    return (h[i // 8] >> (i % 8)) & 1


def publickey(seed32):
    if len(seed32) != 32:
        raise ValueError("seed must be 32 bytes")
    h = _H(seed32)
    a = 2 ** (_B - 2) + sum(2 ** i * _bit(h, i) for i in range(3, _B - 2))
    A = _scalarmult(_BP, a)
    return _encodepoint(A)


def _Hint(m):
    h = _H(m)
    return sum(2 ** i * _bit(h, i) for i in range(2 * _B))


def signature(message, seed32):
    pk = publickey(seed32)
    h = _H(seed32)
    a = 2 ** (_B - 2) + sum(2 ** i * _bit(h, i) for i in range(3, _B - 2))
    r = _Hint(h[_B // 8:_B // 4] + message)
    R = _scalarmult(_BP, r)
    S = (r + _Hint(_encodepoint(R) + pk + message) * a) % _L
    return _encodepoint(R) + _encodeint(S)


def _decodeint(s):
    return sum(2 ** i * _bit(s, i) for i in range(_B))


def _decodepoint(s):
    y = sum(2 ** i * _bit(s, i) for i in range(_B - 1))
    if y >= _Q:
        raise ValueError("non-canonical y encoding")
    x = _xrecover(y)
    if x == 0 and _bit(s, _B - 1):
        raise ValueError("sign bit set for x == 0")
    if x & 1 != _bit(s, _B - 1):
        x = _Q - x
    P = [x, y]
    if not _isoncurve(P):
        raise ValueError("point not on curve")
    return P


def _isoncurve(P):
    x, y = P
    return (-x * x + y * y - 1 - _D * x * x * y * y) % _Q == 0


def checkvalid(sig, message, pk):
    if len(sig) != 64:
        raise ValueError("bad signature length")
    if len(pk) != 32:
        raise ValueError("bad public key length")
    R = _decodepoint(sig[:32])
    A = _decodepoint(pk)
    if A == [0, 1] or _scalarmult(A, _L) != [0, 1]:
        return False  # identity / small-order / non-subgroup key
    S = _decodeint(sig[32:])
    if S >= _L:
        return False
    h = _Hint(sig[:32] + pk + message)
    return _scalarmult(_BP, S) == _edwards(R, _scalarmult(A, h))
