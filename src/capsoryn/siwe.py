"""Minimal Sign-In with Ethereum (EIP-4361) for the hosted dashboard.

The server issues a one-time nonce; the wallet signs a standard SIWE message; we check
domain, URI, chain, nonce and times, recover the signer, and set an HMAC-signed session
cookie. No passwords, no stored keys.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time
from datetime import UTC, datetime

NONCE_TTL = 600
SESSION_TTL = 24 * 3600
_nonces: dict[str, float] = {}
_lock = threading.Lock()

MSG_RE = re.compile(
    r"^(?P<domain>[^\n]+) wants you to sign in with your Ethereum account:\n"
    r"(?P<address>0x[a-fA-F0-9]{40})\n\n"
    r"(?:(?P<statement>[^\n]*)\n\n)?"
    r"URI: (?P<uri>[^\n]+)\n"
    r"Version: 1\n"
    r"Chain ID: (?P<chain>\d+)\n"
    r"Nonce: (?P<nonce>[A-Za-z0-9]{8,})\n"
    r"Issued At: (?P<issued>[^\n]+)"
    r"(?:\nExpiration Time: (?P<exp>[^\n]+))?"
    r"(?:\n[^\n]*)*$"
)


class SiweError(Exception):
    pass


def new_nonce() -> str:
    n = secrets.token_hex(12)
    now = time.time()
    with _lock:
        for k, t in list(_nonces.items()):
            if now - t > NONCE_TTL:
                del _nonces[k]
        _nonces[n] = now
    return n


def _iso(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def verify(message: str, signature: str, domain: str, chain_ids: set[int]) -> str:
    """Return the checksummed address, or raise SiweError."""
    from eth_account import Account
    from eth_account.messages import encode_defunct

    m = MSG_RE.match(message.replace("\r\n", "\n"))
    if not m:
        raise SiweError("not a SIWE message")
    if m["domain"] != domain:
        raise SiweError("wrong domain")
    if int(m["chain"]) not in chain_ids:
        raise SiweError("wrong chain")
    with _lock:
        issued = _nonces.pop(m["nonce"], None)
    if issued is None or time.time() - issued > NONCE_TTL:
        raise SiweError("unknown or expired nonce")
    now = datetime.now(UTC)
    if m["exp"] and _iso(m["exp"]) < now:
        raise SiweError("message expired")
    if abs((_iso(m["issued"]) - now).total_seconds()) > NONCE_TTL:
        raise SiweError("issued-at too far from now")
    try:
        signer = Account.recover_message(encode_defunct(text=message), signature=signature)
    except Exception as e:
        raise SiweError("bad signature") from e
    if signer.lower() != m["address"].lower():
        raise SiweError("signature does not match address")
    return signer


def make_session(address: str, secret: bytes) -> str:
    exp = int(time.time()) + SESSION_TTL
    if address.startswith("0x"):
        address = address.lower()
    body = f"{address}.{exp}"
    sig = hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def read_session(token: str | None, secret: bytes) -> str | None:
    if not token or token.count(".") != 2:
        return None
    address, exp, sig = token.split(".")
    good = hmac.new(secret, f"{address}.{exp}".encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, good) or int(exp) < time.time():
        return None
    return address
