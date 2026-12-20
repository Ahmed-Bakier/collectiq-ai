"""Demo access tokens: signed by this server, so a demo visitor needs no Clerk account.

Format: "ovdemo.<payload>.<signature>"
- payload: base64url JSON {"rid": <demo request ID>, "exp": <unix seconds>}
- signature: base64url HMAC-SHA256 of "ovdemo.<payload>" with DEMO_TOKEN_SECRET

A token says only "demo request N may use the demo until exp". It grants nothing else.
"""

import base64
import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

TOKEN_PREFIX = "ovdemo."
# Shorter secrets are treated as not configured: they are too easy to guess.
MIN_SECRET_LENGTH = 32


@dataclass(frozen=True)
class DemoClaims:
    request_id: int
    expires_at: datetime


def demo_secret_usable(secret: str) -> bool:
    return len(secret.strip()) >= MIN_SECRET_LENGTH


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(secret: str, message: str) -> str:
    return _b64encode(hmac.new(secret.strip().encode(), message.encode("ascii"), hashlib.sha256).digest())


def is_demo_token(token: str) -> bool:
    """True when the token looks like a demo token (not a Clerk session token)."""
    return token.startswith(TOKEN_PREFIX)


def issue_demo_token(secret: str, request_id: int, now: datetime, lifetime: timedelta) -> tuple[str, datetime]:
    """A signed token for one demo request, and when it expires."""
    if not demo_secret_usable(secret):
        raise ValueError("DEMO_TOKEN_SECRET is not set or too short.")
    expires_at = (now + lifetime).astimezone(timezone.utc).replace(microsecond=0)
    payload = _b64encode(
        json.dumps({"rid": request_id, "exp": int(expires_at.timestamp())}, separators=(",", ":")).encode()
    )
    unsigned = f"{TOKEN_PREFIX}{payload}"
    return f"{unsigned}.{_sign(secret, unsigned)}", expires_at


def verify_demo_token(secret: str, token: str, now: datetime) -> DemoClaims | None:
    """The token's claims when it is genuine and not expired; otherwise None (never raises)."""
    if not demo_secret_usable(secret) or not is_demo_token(token) or len(token) > 512 or not token.isascii():
        return None
    unsigned, dot, signature = token.rpartition(".")
    if not dot or not hmac.compare_digest(signature, _sign(secret, unsigned)):
        return None
    try:
        claims = json.loads(_b64decode(unsigned[len(TOKEN_PREFIX) :]))
        request_id, expires = claims["rid"], claims["exp"]
    except (ValueError, KeyError, TypeError):
        return None
    if type(request_id) is not int or type(expires) is not int or request_id < 1:
        return None
    expires_at = datetime.fromtimestamp(expires, tz=timezone.utc)
    if now >= expires_at:
        return None
    return DemoClaims(request_id=request_id, expires_at=expires_at)
