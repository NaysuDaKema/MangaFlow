"""Global id encoding/decoding."""

from __future__ import annotations

import pytest
from app.core.errors import InvalidGlobalIdError
from app.core.ids import (
    decode_global_id,
    encode_global_id,
    is_global_id,
    native_id_of,
    source_id_of,
)


def test_roundtrip_uuid_native_id() -> None:
    """Typical MangaDex ids survive a round trip unchanged."""
    identifier = encode_global_id("mangadex", "80145cd2-6f4e-4f5a-9a1e-2f1a6a3f9d10")
    assert identifier == "mangadex:80145cd2-6f4e-4f5a-9a1e-2f1a6a3f9d10"
    assert decode_global_id(identifier) == (
        "mangadex",
        "80145cd2-6f4e-4f5a-9a1e-2f1a6a3f9d10",
    )


def test_native_id_with_separators_is_url_safe() -> None:
    """Slash-bearing native ids are percent-encoded but still decodable."""
    identifier = encode_global_id("localfolder", "Title/Chapter 01/01.jpg")
    assert " " not in identifier
    assert "/" not in identifier.split(":", 1)[1]
    assert decode_global_id(identifier) == ("localfolder", "Title/Chapter 01/01.jpg")
    assert source_id_of(identifier) == "localfolder"
    assert native_id_of(identifier) == "Title/Chapter 01/01.jpg"


def test_integer_native_id() -> None:
    """Integers are accepted for convenience."""
    assert encode_global_id("fake", 42) == "fake:42"
    assert decode_global_id("fake:42") == ("fake", "42")


@pytest.mark.parametrize(
    "value",
    ["", "no-separator", ":missing-source", "fake:", "bad source:x", "fake:   "],
)
def test_invalid_ids_raise(value: str) -> None:
    """Malformed ids raise the 400-mapped error and never parse."""
    with pytest.raises(InvalidGlobalIdError):
        decode_global_id(value)
    assert is_global_id(value) is False


def test_is_global_id_never_raises() -> None:
    """``is_global_id`` is a predicate, not a parser."""
    assert is_global_id("fake:t1") is True
    assert is_global_id("nope") is False
