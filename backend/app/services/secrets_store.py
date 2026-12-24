"""Encrypted secret storage.

``docs/CONTRACTS.md`` section 5 requires a ``secrets`` table whose values are stored
encrypted (``value_encrypted BYTEA``) and which is *never* synchronized (D-08) and never
serialized into an API response.

Two backends are supported, transparently:

* **Fernet** (``cryptography``) when the optional dependency is installed - the
  preferred, audited construction;
* a **dependency-free authenticated stream** built from SHA-256 (counter mode) plus an
  HMAC-SHA256 tag, so a minimal self-hosted install keeps working without
  ``cryptography``. It is explicitly labelled with its own version marker.

Both derive the key from ``MANGAFLOW_SECRET_KEY`` with SHA-256; the key never leaves
this module and is never logged.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.core.timeutil import utcnow
from app.db.models_v2 import Secret

logger = get_logger("secrets")

#: Marker of the Fernet-backed ciphertext.
FERNET_PREFIX = b"mff1:"
#: Marker of the dependency-free SHA-256/HMAC ciphertext.
STREAM_PREFIX = b"mfc1:"
#: Nonce and tag sizes of the stream construction.
NONCE_SIZE = 16
TAG_SIZE = 16

#: What a masked secret looks like in API responses.
MASK = "***"


def derive_key(secret_key: str) -> bytes:
    """32-byte key derived from the application secret (deterministic)."""
    return hashlib.sha256(f"mangaflow:secrets:{secret_key}".encode()).digest()


def _xor_keystream(key: bytes, nonce: bytes, data: bytes) -> bytes:
    """SHA-256 counter-mode keystream (no external dependency)."""
    output = bytearray()
    counter = 0
    while len(output) < len(data):
        block = hashlib.sha256(key + nonce + counter.to_bytes(8, "big")).digest()
        output.extend(block)
        counter += 1
    return bytes(left ^ right for left, right in zip(data, output, strict=False))


def _stream_encrypt(key: bytes, plaintext: bytes) -> bytes:
    """Encrypt with the fallback construction (authenticated, random nonce)."""
    nonce = os.urandom(NONCE_SIZE)
    ciphertext = _xor_keystream(key, nonce, plaintext)
    tag = hmac.new(key, nonce + ciphertext, hashlib.sha256).digest()[:TAG_SIZE]
    return STREAM_PREFIX + nonce + tag + ciphertext


def _stream_decrypt(key: bytes, payload: bytes) -> bytes:
    """Decrypt (and authenticate) the fallback construction."""
    body = payload[len(STREAM_PREFIX) :]
    nonce, tag, ciphertext = (
        body[:NONCE_SIZE],
        body[NONCE_SIZE : NONCE_SIZE + TAG_SIZE],
        body[NONCE_SIZE + TAG_SIZE :],
    )
    expected = hmac.new(key, nonce + ciphertext, hashlib.sha256).digest()[:TAG_SIZE]
    if not hmac.compare_digest(tag, expected):
        raise ValueError("secret integrity check failed")
    return _xor_keystream(key, nonce, ciphertext)


def _fernet(secret_key: str) -> object | None:
    """Build a Fernet instance when ``cryptography`` is importable."""
    try:
        from cryptography.fernet import Fernet
    except ModuleNotFoundError:  # pragma: no cover - optional dependency
        return None
    material = base64.urlsafe_b64encode(derive_key(secret_key))
    return Fernet(material)


def encrypt(secret_key: str, plaintext: str) -> bytes:
    """Encrypt ``plaintext``; the marker byte tells the format apart."""
    payload = plaintext.encode("utf-8")
    fernet = _fernet(secret_key)
    if fernet is not None:
        return FERNET_PREFIX + fernet.encrypt(payload)  # type: ignore[attr-defined]
    return _stream_encrypt(derive_key(secret_key), payload)


def decrypt(secret_key: str, stored: bytes) -> str:
    """Decrypt a stored value."""
    if stored.startswith(FERNET_PREFIX):
        fernet = _fernet(secret_key)
        if fernet is None:  # pragma: no cover - a value written with cryptography
            raise ValueError(
                "secret was encrypted with Fernet but 'cryptography' is not installed"
            )
        body = stored[len(FERNET_PREFIX) :]
        return fernet.decrypt(body).decode("utf-8")  # type: ignore[attr-defined]
    if stored.startswith(STREAM_PREFIX):
        return _stream_decrypt(derive_key(secret_key), stored).decode("utf-8")
    raise ValueError("unknown secret ciphertext format")


def mask(value: str | None) -> str:
    """Never echo a secret: report only whether something is configured."""
    return MASK if value else ""


@dataclass
class SecretStore:
    """CRUD over the ``secrets`` table (encrypted at rest)."""

    session: AsyncSession
    secret_key: str

    async def put(self, scope: str, key: str, value: str) -> Secret:
        """Create or replace one secret."""
        stored = encrypt(self.secret_key, value)
        row = await self.session.get(Secret, (scope, key))
        if row is None:
            row = Secret(
                scope=scope,
                key=key,
                value_encrypted=stored,
                created_at=utcnow(),
                updated_at=utcnow(),
            )
            self.session.add(row)
        else:
            row.value_encrypted = stored
            row.updated_at = utcnow()
        await self.session.flush()
        logger.debug("secret %s/%s stored", scope, key)
        return row

    async def get(self, scope: str, key: str) -> str | None:
        """Read and decrypt one secret."""
        row = await self.session.get(Secret, (scope, key))
        if row is None:
            return None
        return decrypt(self.secret_key, bytes(row.value_encrypted))

    async def has(self, scope: str, key: str) -> bool:
        """True when the secret exists."""
        return await self.session.get(Secret, (scope, key)) is not None

    async def delete(self, scope: str, key: str) -> bool:
        """Delete one secret; returns whether it existed."""
        row = await self.session.get(Secret, (scope, key))
        if row is None:
            return False
        await self.session.delete(row)
        await self.session.flush()
        return True

    async def keys(self, scope: str) -> list[str]:
        """Every secret key of a scope (values are never returned)."""
        rows = await self.session.scalars(
            select(Secret.key).where(Secret.scope == scope).order_by(Secret.key.asc())
        )
        return [str(item) for item in rows.all()]

    async def as_mapping(self, scope: str) -> dict[str, str]:
        """Decrypted mapping of a scope (used by the plugin runtime, never by the API)."""
        rows = list((await self.session.scalars(select(Secret).where(Secret.scope == scope))).all())
        return {
            row.key: decrypt(self.secret_key, bytes(row.value_encrypted)) for row in rows
        }
