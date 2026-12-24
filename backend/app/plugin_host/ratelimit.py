"""Per-plugin network rate limiting (``MANGAFLOW_PLUGIN_RPM``, CONTRACTS.md 4.4).

A token bucket is deliberate: it allows a short burst (a plugin legitimately fetches a
search page plus a few covers) while enforcing a hard long-run budget of ``rpm``
requests per minute per plugin. The limiter is thread-safe because ``host.fetch`` runs
inside the sandbox worker thread.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass
class _Bucket:
    """Token bucket state for one plugin."""

    tokens: float
    updated_at: float


@dataclass
class PluginRateLimiter:
    """Token bucket keyed by plugin id."""

    per_minute: int = 60
    burst: int | None = None
    clock: Callable[[], float] = time.monotonic
    _buckets: dict[str, _Bucket] = field(default_factory=dict, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def capacity(self) -> float:
        """Bucket size: ``burst`` or a quarter of the per-minute budget."""
        if self.burst is not None:
            return float(max(1, self.burst))
        return float(max(1, min(self.per_minute, max(1, self.per_minute // 4))))

    @property
    def refill_per_second(self) -> float:
        """Tokens added per second."""
        return max(1.0, float(self.per_minute)) / 60.0

    def retry_after(self, plugin_id: str) -> float:
        """Seconds until the next token is available for ``plugin_id``."""
        with self._lock:
            bucket = self._buckets.get(plugin_id)
            if bucket is None:
                return 0.0
            missing = 1.0 - bucket.tokens
            if missing <= 0:
                return 0.0
            return missing / self.refill_per_second

    def acquire(self, plugin_id: str, *, tokens: float = 1.0) -> float:
        """Consume ``tokens``; return ``0.0`` on success or seconds to wait."""
        now = self.clock()
        with self._lock:
            bucket = self._buckets.get(plugin_id)
            if bucket is None:
                bucket = _Bucket(tokens=self.capacity, updated_at=now)
                self._buckets[plugin_id] = bucket
            elapsed = max(0.0, now - bucket.updated_at)
            bucket.tokens = min(
                self.capacity, bucket.tokens + elapsed * self.refill_per_second
            )
            bucket.updated_at = now
            if bucket.tokens >= tokens:
                bucket.tokens -= tokens
                return 0.0
            missing = tokens - bucket.tokens
            return missing / self.refill_per_second

    def reset(self, plugin_id: str | None = None) -> None:
        """Drop limiter state for one plugin or all of them (tests)."""
        with self._lock:
            if plugin_id is None:
                self._buckets.clear()
            else:
                self._buckets.pop(plugin_id, None)
