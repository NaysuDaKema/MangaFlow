"""Plugin audit journal (``plugin_audit`` in CONTRACTS.md section 5).

Every plugin call - successful or not - produces one :class:`AuditEntry`. The journal
is the single place where plugin behaviour becomes visible to the operator, so it must
be *safe*: values whose key looks like a secret are never written, and payload bodies
never are.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

#: Substrings that mark a key as secret (case-insensitive).
SECRET_KEY_PATTERN = re.compile(
    r"(secret|token|password|passwd|pwd|cookie|authorization|auth|api[_-]?key|"
    r"credential|session|private[_-]?key)",
    re.IGNORECASE,
)

#: Placeholder written instead of a secret value.
REDACTED = "[redacted]"

#: Keys that are always dropped from an audit payload (bodies may contain secrets that
#: no key-name heuristic can find). Headers are *kept* but scrubbed per key, which is
#: what makes the journal useful when debugging a plugin.
_DROP_KEYS = frozenset({"body", "response_body", "request_body", "content"})


def is_secret_key(key: object) -> bool:
    """True when a config/header key must never be journaled."""
    return bool(SECRET_KEY_PATTERN.search(str(key)))


def scrub_mapping(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Return ``payload`` with secret values redacted and bodies dropped."""
    if not payload:
        return {}
    clean: dict[str, Any] = {}
    for key, value in payload.items():
        name = str(key)
        if name.lower() in _DROP_KEYS:
            continue
        if is_secret_key(name):
            clean[name] = REDACTED
            continue
        if isinstance(value, dict):
            clean[name] = scrub_mapping(value)
        elif isinstance(value, list | tuple):
            clean[name] = [
                scrub_mapping(item) if isinstance(item, dict) else item for item in value
            ]
        else:
            clean[name] = value
    return clean


def sanitize_error(message: object, *, limit: int = 300) -> str:
    """Collapse an error message to one bounded, scrubbed line for the journal."""
    text = " ".join(str(message or "").split())
    text = SECRET_KEY_PATTERN.sub(REDACTED, text)
    return text[:limit]


@dataclass(slots=True)
class AuditEntry:
    """One row of ``plugin_audit``.

    Field names follow the SQL schema so a store implementation can map them 1:1.
    """

    plugin_id: str
    ok: bool
    at: datetime = field(default_factory=lambda: datetime.now(UTC))
    method: str | None = None
    domain: str | None = None
    url_host: str | None = None
    status_code: int | None = None
    duration_ms: int | None = None
    fuel_used: int | None = None
    memory_peak_bytes: int | None = None
    error_code: str | None = None
    bytes_in: int | None = None
    bytes_out: int | None = None
    detail: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe view returned by ``GET /plugins/{id}/audit``."""
        return {
            "plugin_id": self.plugin_id,
            "at": self.at.isoformat(),
            "method": self.method,
            "domain": self.domain,
            "url_host": self.url_host,
            "status_code": self.status_code,
            "duration_ms": self.duration_ms,
            "fuel_used": self.fuel_used,
            "memory_peak_bytes": self.memory_peak_bytes,
            "ok": self.ok,
            "error_code": self.error_code,
            "bytes_in": self.bytes_in,
            "bytes_out": self.bytes_out,
            "detail": self.detail,
            "extra": scrub_mapping(self.extra),
        }


@runtime_checkable
class AuditSink(Protocol):
    """Where audit entries go."""

    def record(self, entry: AuditEntry) -> None:
        """Append one entry; implementations must never raise."""
        ...


class NullAuditSink:
    """Discards every entry (used when auditing is disabled)."""

    def record(self, entry: AuditEntry) -> None:
        """Drop the entry."""
        return None


class MemoryAuditSink:
    """Bounded in-memory ring buffer (tests, ``--no-db`` operation)."""

    def __init__(self, max_entries: int = 1000) -> None:
        self._entries: deque[AuditEntry] = deque(maxlen=max(1, max_entries))

    def record(self, entry: AuditEntry) -> None:
        """Append the entry, evicting the oldest when full."""
        self._entries.append(entry)

    def entries(self, plugin_id: str | None = None) -> list[AuditEntry]:
        """All entries, optionally filtered by plugin (oldest first)."""
        if plugin_id is None:
            return list(self._entries)
        return [item for item in self._entries if item.plugin_id == plugin_id]

    def clear(self) -> None:
        """Drop every entry."""
        self._entries.clear()


class FanoutAuditSink:
    """Write to several sinks; a failing sink never breaks the call path."""

    def __init__(self, *sinks: AuditSink) -> None:
        self._sinks = list(sinks)

    def record(self, entry: AuditEntry) -> None:
        """Fan the entry out, swallowing sink errors."""
        for sink in self._sinks:
            try:
                sink.record(entry)
            except Exception:  # pragma: no cover - defensive
                continue

    async def flush(self) -> int:
        """Flush every sink that buffers; returns the number of rows written.

        Unlike :meth:`record`, a schema mismatch is **not** swallowed here: it means the
        host and the database disagree about the contract's tables, and silently losing
        audit rows is what let such a divergence reach an integration run.
        """
        import inspect

        from app.plugin_host.errors import PluginSchemaMismatchError

        written = 0
        for sink in self._sinks:
            flush = getattr(sink, "flush", None)
            if flush is None:
                continue
            try:
                result = flush()
                if inspect.isawaitable(result):
                    result = await result
                written += int(result or 0)
            except PluginSchemaMismatchError:
                raise
            except Exception:  # pragma: no cover - auditing must not break a call
                continue
        return written
