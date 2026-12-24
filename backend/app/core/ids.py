"""Global id encoding: ``"<source_id>:<native_id>"``.

Clients receive global ids and pass them back verbatim (URL-encoded when used in a
path). Native ids keep their readable characters (``mangadex:80145cd2-6f4e-...``)
while anything unsafe for a path segment is percent-encoded.
"""

from __future__ import annotations

import re
from urllib.parse import quote, unquote

from app.core.errors import InvalidGlobalIdError

SEPARATOR = ":"
_SOURCE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_NATIVE_SAFE = "._~-"


def is_valid_source_id(source_id: str) -> bool:
    """True when ``source_id`` looks like a plugin id slug."""
    return bool(source_id) and _SOURCE_ID_RE.match(source_id) is not None


def encode_global_id(source_id: str, native_id: str | int) -> str:
    """Build the global id for ``native_id`` inside ``source_id``.

    Raises:
        InvalidGlobalIdError: when ``source_id`` is not a valid slug or the native id
            is empty.
    """
    if not is_valid_source_id(source_id):
        raise InvalidGlobalIdError(f"Invalid source id: {source_id!r}")
    native = str(native_id).strip()
    if not native:
        raise InvalidGlobalIdError("Native id must not be empty")
    return f"{source_id}{SEPARATOR}{quote(native, safe=_NATIVE_SAFE)}"


def decode_global_id(global_id: str) -> tuple[str, str]:
    """Split ``global_id`` into ``(source_id, native_id)``.

    Raises:
        InvalidGlobalIdError: when the value is not a well-formed global id.
    """
    if not global_id or SEPARATOR not in global_id:
        raise InvalidGlobalIdError(
            f"Malformed id {global_id!r}, expected '<source_id>:<native_id>'"
        )
    source_id, _, native = global_id.partition(SEPARATOR)
    if not is_valid_source_id(source_id):
        raise InvalidGlobalIdError(f"Invalid source id: {source_id!r}")
    native = unquote(native).strip()
    if not native:
        raise InvalidGlobalIdError("Native id must not be empty")
    return source_id, native


def source_id_of(global_id: str) -> str:
    """Return only the source part of ``global_id``."""
    return decode_global_id(global_id)[0]


def native_id_of(global_id: str) -> str:
    """Return only the native (upstream) part of ``global_id``."""
    return decode_global_id(global_id)[1]


def is_global_id(value: str) -> bool:
    """True when ``value`` parses as a global id (never raises)."""
    try:
        decode_global_id(value)
    except InvalidGlobalIdError:
        return False
    return True
