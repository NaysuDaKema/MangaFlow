"""HMAC token helpers."""

from __future__ import annotations

import pytest
from app.core.tokens import (
    TokenError,
    create_file_token,
    create_token,
    hash_device_id,
    verify_file_token,
    verify_token,
)

SECRET = "unit-test-secret"


def test_auth_token_roundtrip() -> None:
    """A freshly created token verifies and carries no raw device id."""
    token = create_token("u_abc", SECRET, ttl_seconds=60, device="device-123", now=1000)
    claims = verify_token(token, SECRET, now=1000)
    assert claims.subject == "u_abc"
    assert claims.expires_at == 1060
    assert claims.device_hash == hash_device_id("device-123")[:32]
    assert "device-123" not in token


def test_token_is_opaque_and_url_safe() -> None:
    """Tokens are two base64url segments separated by a dot."""
    token = create_token("u_abc", SECRET, ttl_seconds=60)
    payload, signature = token.split(".")
    assert payload and signature
    assert all(char.isalnum() or char in "-_" for char in payload + signature)


def test_tampered_token_is_rejected() -> None:
    """Flipping a payload character invalidates the signature."""
    token = create_token("u_abc", SECRET, ttl_seconds=60)
    payload, signature = token.split(".")
    tampered = f"{payload[:-1]}{'A' if payload[-1] != 'A' else 'B'}.{signature}"
    with pytest.raises(TokenError):
        verify_token(tampered, SECRET)


def test_wrong_secret_is_rejected() -> None:
    """A token signed with another secret does not verify."""
    token = create_token("u_abc", SECRET, ttl_seconds=60)
    with pytest.raises(TokenError):
        verify_token(token, "another-secret")


def test_expired_token_is_rejected() -> None:
    """Expiry is enforced (with optional leeway)."""
    token = create_token("u_abc", SECRET, ttl_seconds=10, now=1000)
    with pytest.raises(TokenError):
        verify_token(token, SECRET, now=1001 + 10)
    assert verify_token(token, SECRET, now=1012, leeway=5).subject == "u_abc"


def test_file_token_roundtrip_and_scope() -> None:
    """File tokens carry a path and cannot be used as auth tokens."""
    token = create_file_token("/data/manga/1.png", SECRET)
    assert verify_file_token(token, SECRET) == "/data/manga/1.png"
    with pytest.raises(TokenError):
        verify_token(token, SECRET)
    auth_token = create_token("u_abc", SECRET, ttl_seconds=60)
    with pytest.raises(TokenError):
        verify_file_token(auth_token, SECRET)


def test_malformed_tokens_raise() -> None:
    """Garbage never verifies."""
    for value in ("", "a", "a.b", "!!!.???", "a.b.c"):
        with pytest.raises(TokenError):
            verify_token(value, SECRET)


def test_device_hash_is_stable_and_short() -> None:
    """Device ids are hashed deterministically (no PII in storage)."""
    assert hash_device_id("device-123") == hash_device_id("device-123")
    assert hash_device_id("device-123") != hash_device_id("device-124")
    # ``hash_device_id`` keeps a 128-bit prefix of the SHA-256 digest (the v1
    # implementation and the ``Profile.device_hash`` comment say "truncated"); the
    # assertion used to require the full 64 hex chars and therefore failed before v2.
    assert len(hash_device_id("device-123")) == 32
    assert all(char in "0123456789abcdef" for char in hash_device_id("device-123"))
