"""Timestamp helpers shared by the v2 features.

``docs/CONTRACTS.md`` section 0 fixes the wire format: ISO-8601 UTC with ``Z``, and
millisecond precision inside the sync envelope. Naive datetimes coming back from
SQLite are treated as UTC; ``str`` values that do not parse are passed through.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


def utcnow() -> datetime:
    """Timezone-aware UTC "now"."""
    return datetime.now(UTC)


def coerce_utc(value: datetime | str | None) -> datetime | None:
    """Return ``value`` as a timezone-aware UTC datetime (``None`` when unparsable)."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            value = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def iso_ms(value: datetime | str | None) -> str | None:
    """Render a timestamp with millisecond precision (``...T18:22:31.123Z``)."""
    moment = coerce_utc(value)
    if moment is None:
        return value if isinstance(value, str) and value.strip() else None
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def iso_seconds(value: datetime | str | None) -> str | None:
    """Render a timestamp with second precision (``...T18:22:31Z``)."""
    moment = coerce_utc(value)
    if moment is None:
        return value if isinstance(value, str) and value.strip() else None
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def skew_seconds(left: datetime | str | None, right: datetime | str | None) -> float | None:
    """Absolute difference between two timestamps in seconds (``None`` if unknown)."""
    first, second = coerce_utc(left), coerce_utc(right)
    if first is None or second is None:
        return None
    return abs((first - second).total_seconds())


def within_skew(
    left: datetime | str | None, right: datetime | str | None, skew: int
) -> bool:
    """True when both timestamps are known and closer than ``skew`` seconds."""
    delta = skew_seconds(left, right)
    return delta is not None and delta <= max(0, skew)


def sleeping_until(seconds: int) -> datetime:
    """A UTC deadline ``seconds`` in the future (used by the domain backoff)."""
    return utcnow() + timedelta(seconds=max(0, seconds))
