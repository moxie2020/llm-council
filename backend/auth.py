"""Single-owner password authentication using signed session cookies.

No database or extra dependency: a session is an expiry timestamp signed with
HMAC-SHA256. The signing key mixes SESSION_SECRET with COUNCIL_PASSWORD, so
changing the password in the Render dashboard logs out every existing session.
"""

import base64
import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque
from typing import Optional

from .config import COUNCIL_PASSWORD, SESSION_SECRET, SESSION_DAYS

COOKIE_NAME = "council_session"
SESSION_SECONDS = SESSION_DAYS * 24 * 60 * 60

# Login throttling: at most MAX_FAILURES failed attempts per IP per window.
MAX_FAILURES = 5
FAILURE_WINDOW_SECONDS = 15 * 60

_secret = SESSION_SECRET or secrets.token_urlsafe(32)
if not SESSION_SECRET:
    print("WARNING: SESSION_SECRET is not set; sessions will reset on every restart.")
if not COUNCIL_PASSWORD:
    print("WARNING: COUNCIL_PASSWORD is not set; all logins will be refused.")

_signing_key = hashlib.sha256(f"{_secret}\x00{COUNCIL_PASSWORD}".encode()).digest()
_failures: dict[str, deque] = defaultdict(deque)


def auth_configured() -> bool:
    return bool(COUNCIL_PASSWORD)


def _sign(payload: bytes) -> str:
    sig = hmac.new(_signing_key, payload, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(sig).decode().rstrip("=")


def create_session_token() -> str:
    expires = str(int(time.time()) + SESSION_SECONDS).encode()
    return f"{expires.decode()}.{_sign(expires)}"


def verify_session_token(token: Optional[str]) -> bool:
    if not token or not auth_configured():
        return False
    try:
        expires_str, sig = token.split(".", 1)
        expires = int(expires_str)
    except ValueError:
        return False
    if not hmac.compare_digest(sig, _sign(expires_str.encode())):
        return False
    return expires > time.time()


def check_password(candidate: str) -> bool:
    if not auth_configured():
        return False
    return hmac.compare_digest(candidate.encode(), COUNCIL_PASSWORD.encode())


def _prune(ip: str) -> deque:
    attempts = _failures[ip]
    cutoff = time.time() - FAILURE_WINDOW_SECONDS
    while attempts and attempts[0] < cutoff:
        attempts.popleft()
    return attempts


def is_locked_out(ip: str) -> bool:
    return len(_prune(ip)) >= MAX_FAILURES


def record_failure(ip: str) -> None:
    _prune(ip).append(time.time())


def clear_failures(ip: str) -> None:
    _failures.pop(ip, None)
