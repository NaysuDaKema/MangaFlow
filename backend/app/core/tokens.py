"""HMAC-SHA256 signed opaque tokens (standard library only).

Two payload shapes share one wire format, ``base64url(json).base64url(hmac)``:

* **auth tokens** - identify a local profile (``scope="auth"``);
* **file tokens** - grant access to one local folder path (``scope="file"``), used
  by the ``local_folder`` source so the image proxy itself can stay http(s)-only.

No PII is stored in a token: the subject is a profile id and the device id is only
present as a truncated SHA-256 digest.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass, field
from typing import Any


class TokenError(Exception):
    """Raised when a token is malformed, expired or has a bad signature."""


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _sign(payload: bytes, secret: str) -> bytes:
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()


def sign_blob(payload: dict[str, Any], secret: str) -> str:
    """Serialize ``payload`` and return its signed, URL-safe token string."""
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return f"{_b64encode(raw)}.{_b64encode(_sign(raw, secret))}"


def verify_blob(token: str, secret: str) -> dict[str, Any]:
    """Verify a token produced by :func:`sign_blob` and return its payload.

    Raises:
        TokenError: signature mismatch, malformed token or invalid JSON payload.
    """
    parts = token.split(".")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise TokenError("Malformed token")
    try:
        raw = _b64decode(parts[0])
        signature = _b64decode(parts[1])
    except (ValueError, TypeError) as exc:
        raise TokenError("Malformed token encoding") from exc
    expected = _sign(raw, secret)
    if not hmac.compare_digest(signature, expected):
        raise TokenError("Invalid token signature")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise TokenError("Malformed token payload") from exc
    if not isinstance(payload, dict):
        raise TokenError("Malformed token payload")
    return payload


def hash_device_id(device_id: str) -> str:
    """Return a short, non-reversible digest of a client device id."""
    digest = hashlib.sha256(device_id.encode("utf-8")).hexdigest()
    return digest[:32]


def create_token(
    subject: str,
    secret: str,
    *,
    ttl_seconds: int,
    device: str | None = None,
    now: int | None = None,
) -> str:
    """Create a signed auth token for ``subject`` (a profile id)."""
    issued = int(time.time() if now is None else now)
    payload: dict[str, Any] = {
        "v": 1,
        "scope": "auth",
        "sub": subject,
        "iat": issued,
        "exp": issued + max(1, int(ttl_seconds)),
    }
    if device:
        payload["dev"] = hash_device_id(device)
    return sign_blob(payload, secret)


@dataclass(frozen=True)
class TokenClaims:
    """Decoded, verified auth token payload."""

    subject: str
    issued_at: int
    expires_at: int
    device_hash: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)


def verify_token(
    token: str,
    secret: str,
    *,
    now: int | None = None,
    leeway: int = 0,
) -> TokenClaims:
    """Verify an auth token and return its claims.

    Raises:
        TokenError: bad signature, wrong scope, missing fields or expiry.
    """
    payload = verify_blob(token, secret)
    if payload.get("scope") != "auth":
        raise TokenError("Unexpected token scope")
    subject = payload.get("sub")
    issued = payload.get("iat")
    expires = payload.get("exp")
    if not isinstance(subject, str) or not subject:
        raise TokenError("Token subject missing")
    if not isinstance(issued, int) or not isinstance(expires, int):
        raise TokenError("Token timestamps invalid")
    moment = int(time.time() if now is None else now)
    if moment > expires + leeway:
        raise TokenError("Token expired")
    return TokenClaims(
        subject=subject,
        issued_at=issued,
        expires_at=expires,
        device_hash=payload.get("dev") if isinstance(payload.get("dev"), str) else None,
        payload=payload,
    )


def create_file_token(path: str, secret: str, *, ttl_seconds: int | None = None) -> str:
    """Create a signed token that authorises streaming one local file path."""
    issued = int(time.time())
    payload: dict[str, Any] = {"v": 1, "scope": "file", "path": path, "iat": issued}
    if ttl_seconds:
        payload["exp"] = issued + int(ttl_seconds)
    return sign_blob(payload, secret)


def verify_file_token(token: str, secret: str, *, now: int | None = None) -> str:
    """Verify a file token and return the path it authorises.

    Raises:
        TokenError: bad signature, wrong scope, missing path or expiry.
    """
    payload = verify_blob(token, secret)
    if payload.get("scope") != "file":
        raise TokenError("Unexpected token scope")
    path = payload.get("path")
    if not isinstance(path, str) or not path:
        raise TokenError("Token path missing")
    expires = payload.get("exp")
    if isinstance(expires, int):
        moment = int(time.time() if now is None else now)
        if moment > expires:
            raise TokenError("Token expired")
    return path
