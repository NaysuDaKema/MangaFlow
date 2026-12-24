"""In-process token-bucket rate limiting.

One bucket per client key (usually the client IP). Idle buckets are swept
periodically so a long-running process cannot leak memory, and the bucket table is
hard-capped as a second safety net.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass, field

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

logger = logging.getLogger("mangaflow.ratelimit")

DEFAULT_EXEMPT_PATHS: frozenset[str] = frozenset({"/health", "/api/v1/health"})


@dataclass
class _Bucket:
    """Token bucket state for a single client key."""

    tokens: float
    updated: float
    last_seen: float


@dataclass
class RateLimiter:
    """Token bucket limiter shared by all requests of one process."""

    rate_per_second: float
    burst: int
    sweep_interval: float = 300.0
    idle_seconds: float = 600.0
    max_buckets: int = 50000
    _buckets: dict[str, _Bucket] = field(default_factory=dict, repr=False)
    _last_sweep: float = field(default=0.0, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _sweeps: int = field(default=0, repr=False)
    _rejected: int = field(default=0, repr=False)

    def _take(self, bucket: _Bucket, now: float) -> tuple[bool, float]:
        """Refill ``bucket`` and consume one token; returns (allowed, retry_after)."""
        elapsed = max(0.0, now - bucket.updated)
        bucket.tokens = min(float(self.burst), bucket.tokens + elapsed * self.rate_per_second)
        bucket.updated = now
        bucket.last_seen = now
        if bucket.tokens >= 1.0:
            bucket.tokens -= 1.0
            return True, 0.0
        missing = 1.0 - bucket.tokens
        return False, missing / self.rate_per_second if self.rate_per_second > 0 else 1.0

    def _sweep(self, now: float) -> None:
        """Drop idle buckets; also enforced when the table exceeds ``max_buckets``."""
        if now - self._last_sweep < self.sweep_interval and len(self._buckets) <= self.max_buckets:
            return
        self._last_sweep = now
        self._sweeps += 1
        cutoff = now - self.idle_seconds
        stale = [key for key, bucket in self._buckets.items() if bucket.last_seen < cutoff]
        for key in stale:
            self._buckets.pop(key, None)
        if len(self._buckets) > self.max_buckets:
            ordered = sorted(self._buckets.items(), key=lambda item: item[1].last_seen)
            for key, _ in ordered[: len(self._buckets) - self.max_buckets]:
                self._buckets.pop(key, None)
        if stale:
            logger.debug("rate limiter swept %d idle buckets", len(stale))

    def check(self, key: str, now: float | None = None) -> tuple[bool, float]:
        """Consume a token for ``key``; returns ``(allowed, retry_after_seconds)``."""
        moment = time.monotonic() if now is None else now
        with self._lock:
            self._sweep(moment)
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = _Bucket(tokens=float(self.burst), updated=moment, last_seen=moment)
                self._buckets[key] = bucket
            allowed, retry_after = self._take(bucket, moment)
            if not allowed:
                self._rejected += 1
            return allowed, retry_after

    def reset(self) -> None:
        """Forget all buckets (used by tests)."""
        with self._lock:
            self._buckets.clear()

    def stats(self) -> dict[str, int | float]:
        """Small introspection payload (bucket count, sweeps, rejections)."""
        with self._lock:
            return {
                "buckets": len(self._buckets),
                "sweeps": self._sweeps,
                "rejected": self._rejected,
                "rate_per_second": self.rate_per_second,
                "burst": self.burst,
            }


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Starlette middleware enforcing :class:`RateLimiter` per client IP."""

    def __init__(
        self,
        app: object,
        limiter: RateLimiter,
        exempt_paths: frozenset[str] = DEFAULT_EXEMPT_PATHS,
        enabled: bool = True,
    ) -> None:
        super().__init__(app)  # type: ignore[arg-type]
        self.limiter = limiter
        self.exempt_paths = exempt_paths
        self.enabled = enabled

    @staticmethod
    def client_key(request: Request) -> str:
        """Best-effort client identity (IP address, ``unknown`` as fallback)."""
        if request.client and request.client.host:
            return request.client.host
        return "unknown"

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        if not self.enabled or request.url.path in self.exempt_paths:
            return await call_next(request)
        allowed, retry_after = self.limiter.check(self.client_key(request))
        if not allowed:
            seconds = max(1, int(math.ceil(retry_after)))
            return JSONResponse(
                status_code=429,
                content={"detail": f"Rate limit exceeded. Retry after {seconds} s."},
                headers={"Retry-After": str(seconds)},
            )
        return await call_next(request)
