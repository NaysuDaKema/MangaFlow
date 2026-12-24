"""Per-domain network governance for source crawling (D-11).

Cloudflare and friends punish naive crawlers. What is implemented here is the frozen
"browser-like" behaviour, without shipping a headless browser:

* browser-like headers and a per-domain cookie jar (so a ``cf_clearance`` cookie issued
  after a challenge is replayed);
* exponential backoff with jitter, capped by ``MANGAFLOW_SOURCE_BACKOFF_MAX_SECONDS``;
* a per-domain semaphore (``MANGAFLOW_UPDATE_CONCURRENCY``) and a request delay;
* challenge recognition: a CF interstitial or ``429``/``503`` puts the *domain* on pause
  and marks the source ``degraded``, while the crawl continues with the other sources.

The class is intentionally synchronous (no I/O): the update worker consults it before
and after each adapter call.
"""

from __future__ import annotations

import asyncio
import random
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import urlparse

from app.core.timeutil import coerce_utc, utcnow

#: Substrings that betray a Cloudflare challenge page.
CF_MARKERS: tuple[str, ...] = (
    "cf-chl",
    "cf_chl",
    "cloudflare",
    "just a moment",
    "attention required",
    "checking your browser",
    "__cf_bm",
    "cf_clearance",
    "enable javascript and cookies to continue",
)

#: Error codes used by ``mangaflow_updates_source_errors_total``.
CODE_TIMEOUT = "timeout"
CODE_RATE_LIMITED = "rate_limited"
CODE_CLOUDFLARE = "cloudflare"
CODE_UPSTREAM = "upstream"
CODE_NOT_IMPLEMENTED = "not_implemented"
CODE_UNKNOWN = "unknown"


def looks_like_cloudflare(
    *, status: int | None = None, headers: dict[str, str] | None = None, body: str | None = None
) -> bool:
    """True when a response looks like a Cloudflare challenge/block page."""
    header_map = {str(key).casefold(): str(value) for key, value in (headers or {}).items()}
    if header_map.get("cf-mitigated") == "challenge":
        return True
    if header_map.get("server", "").casefold() == "cloudflare" and status in {403, 429, 503}:
        return True
    if body:
        lowered = body[:4096].casefold()
        if any(marker in lowered for marker in CF_MARKERS):
            return True
    return False


def host_of(url: str | None) -> str:
    """Registrable host of ``url`` (``""`` when unknown)."""
    if not url:
        return ""
    try:
        parsed = urlparse(url)
    except ValueError:  # pragma: no cover - malformed url
        return ""
    return (parsed.hostname or "").casefold()


def classify_error(exc: BaseException) -> str:
    """Map an exception onto one of the metric codes."""
    name = type(exc).__name__.casefold()
    text = str(exc).casefold()
    if "timeout" in name or "timed out" in text or "timeout" in text:
        return CODE_TIMEOUT
    if "429" in text or "rate limit" in text or "too many requests" in text:
        return CODE_RATE_LIMITED
    if "cloudflare" in text or "challenge" in text or "cf-mitigated" in text:
        return CODE_CLOUDFLARE
    if isinstance(exc, NotImplementedError):
        return CODE_NOT_IMPLEMENTED
    if name == "upstreamerror" or "source '" in text:
        return CODE_UPSTREAM
    return CODE_UNKNOWN


@dataclass
class DomainState:
    """Runtime state of one domain."""

    failures: int = 0
    pause_until: datetime | None = None
    cookies: dict[str, str] = field(default_factory=dict)
    last_status: int | None = None

    def paused(self, now: datetime) -> bool:
        """True while the domain is in a penalty box."""
        moment = coerce_utc(self.pause_until)
        return moment is not None and moment > now


class DomainGovernor:
    """Browser-like headers, cookie jar, backoff and pausing per domain."""

    def __init__(
        self,
        *,
        concurrency: int = 2,
        delay_ms: int = 300,
        backoff_max_seconds: int = 3600,
        cookie_jar_enabled: bool = True,
        cloudflare_pause_seconds: int = 300,
    ) -> None:
        self.concurrency = max(1, concurrency)
        self.delay_ms = max(0, delay_ms)
        self.backoff_max_seconds = max(1, backoff_max_seconds)
        self.cookie_jar_enabled = cookie_jar_enabled
        self.cloudflare_pause_seconds = max(1, cloudflare_pause_seconds)
        self._domains: dict[str, DomainState] = {}
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------- accessors
    def state(self, host: str) -> DomainState:
        """Get-or-create the state of ``host``."""
        key = host.casefold()
        with self._lock:
            state = self._domains.get(key)
            if state is None:
                state = DomainState()
                self._domains[key] = state
            return state

    @property
    def delay_seconds(self) -> float:
        """The configured delay between two requests to the same domain."""
        return self.delay_ms / 1000.0

    def semaphore(self, host: str) -> asyncio.Semaphore:
        """Per-domain concurrency limiter (created lazily, one event loop)."""
        key = host.casefold()
        with self._lock:
            semaphore = self._semaphores.get(key)
            if semaphore is None:
                semaphore = asyncio.Semaphore(self.concurrency)
                self._semaphores[key] = semaphore
            return semaphore

    @asynccontextmanager
    async def limit(self, host: str) -> AsyncIterator[None]:
        """Hold the per-domain slot, then apply the politeness delay."""
        async with self.semaphore(host):
            yield
            if self.delay_seconds:
                await asyncio.sleep(self.delay_seconds)

    def hosts(self) -> list[str]:
        """Every domain the governor has seen."""
        return sorted(self._domains)

    # -------------------------------------------------------------- headers
    def headers_for(self, url: str | None, extra: dict[str, str] | None = None) -> dict[str, str]:
        """Browser-like headers plus the domain's cookies."""
        headers = {
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9,ru;q=0.8",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Upgrade-Insecure-Requests": "1",
        }
        host = host_of(url)
        if self.cookie_jar_enabled and host:
            state = self.state(host)
            if state.cookies:
                headers["Cookie"] = "; ".join(
                    f"{key}={value}" for key, value in sorted(state.cookies.items())
                )
        headers.update(extra or {})
        return headers

    def store_cookies(self, url: str | None, headers: dict[str, str] | None) -> int:
        """Remember ``Set-Cookie`` values of a response; returns how many were stored."""
        if not self.cookie_jar_enabled:
            return 0
        host = host_of(url)
        if not host:
            return 0
        raw = None
        for key, value in (headers or {}).items():
            if str(key).casefold() == "set-cookie":
                raw = value
                break
        if not raw:
            return 0
        state = self.state(host)
        stored = 0
        for chunk in str(raw).split(","):
            pair = chunk.split(";", 1)[0].strip()
            if "=" not in pair:
                continue
            name, _, value = pair.partition("=")
            state.cookies[name.strip()] = value.strip()
            stored += 1
        return stored

    # --------------------------------------------------------------- pauses
    def pause(self, host: str, seconds: int | None = None) -> datetime:
        """Put ``host`` in a penalty box and return the deadline."""
        state = self.state(host)
        deadline = utcnow() + timedelta(seconds=seconds or self.cloudflare_pause_seconds)
        state.pause_until = deadline
        return deadline

    def pause_remaining(self, host: str) -> float:
        """Seconds left in the penalty box (0 when not paused)."""
        state = self.state(host)
        moment = coerce_utc(state.pause_until)
        if moment is None:
            return 0.0
        return max(0.0, (moment - utcnow()).total_seconds())

    def degraded_until(self, host: str) -> datetime | None:
        """Deadline while the domain is paused (persisted into ``source_settings``)."""
        return coerce_utc(self.state(host).pause_until)

    # -------------------------------------------------------------- backoff
    def backoff_delay(self, host: str) -> float:
        """Exponential backoff with deterministic jitter for ``host``."""
        state = self.state(host)
        attempt = max(1, state.failures)
        base = min(self.backoff_max_seconds, 2 ** (attempt - 1))
        rng = random.Random(f"{host}:{attempt}")
        return round(base * (0.5 + rng.random() * 0.5), 3)

    def record_failure(
        self, host: str, *, code: str | None = None, retry_after: float | None = None
    ) -> float:
        """Count a failure, pause the domain when appropriate, return the delay."""
        state = self.state(host)
        state.failures += 1
        if code == CODE_CLOUDFLARE:
            seconds = int(retry_after) if retry_after else self.cloudflare_pause_seconds
            self.pause(host, seconds)
            return float(seconds)
        if code == CODE_RATE_LIMITED:
            seconds = int(retry_after) if retry_after else min(300, self.backoff_max_seconds)
            self.pause(host, seconds)
            return float(seconds)
        delay = self.backoff_delay(host)
        if delay >= self.backoff_max_seconds:
            self.pause(host, int(delay))
        return delay

    def record_success(self, host: str) -> None:
        """Reset the failure counter of ``host``."""
        state = self.state(host)
        state.failures = 0
        state.pause_until = None

    def note_status(self, host: str, status: int) -> None:
        """Remember the last HTTP status of ``host``."""
        self.state(host).last_status = status
