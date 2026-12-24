"""The only network path available to a plugin: ``host.fetch`` (CONTRACTS.md 4.3).

Order of checks is part of the security contract and is enforced here, not in the
guest: **parse -> allowedDomains -> rate limit -> timeout -> size -> redirects**.
A denied host never reaches the HTTP transport, so a blocked plugin cannot even leak
the request (DNS resolution, TLS handshake) to the outside world.

Redirects are followed manually: every hop is re-validated against ``allowedDomains``,
which is what stops ``allowed.example.org -> 302 -> evil.test``.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from app.core.logging import get_logger
from app.plugin_host.audit import AuditEntry, AuditSink, NullAuditSink, scrub_mapping
from app.plugin_host.config import PluginHostSettings
from app.plugin_host.errors import (
    DomainNotAllowedError,
    FetchRequestError,
    PluginHostError,
    PluginRateLimitedError,
    PluginTimeoutError,
    ResponseTooLargeError,
)
from app.plugin_host.manifest import domain_allowed, normalize_host
from app.plugin_host.metrics import PluginMetrics
from app.plugin_host.ratelimit import PluginRateLimiter

logger = get_logger("plugin_host.proxy")

#: HTTP methods a plugin may use.
ALLOWED_METHODS: frozenset[str] = frozenset({"GET", "POST", "PUT", "PATCH", "HEAD", "DELETE"})

#: Request-body ceiling for ``host.fetch`` (plugins never upload large payloads).
MAX_REQUEST_BYTES: int = 1024 * 1024

#: Response headers exposed to the guest (allowlist: no ``set-cookie`` leakage).
EXPOSED_RESPONSE_HEADERS: frozenset[str] = frozenset(
    {
        "content-type",
        "content-length",
        "content-encoding",
        "cache-control",
        "etag",
        "last-modified",
        "location",
        "retry-after",
        "date",
        "server",
    }
)


@dataclass(slots=True)
class FetchResponse:
    """A completed ``host.fetch`` call."""

    status: int
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    body: str = ""
    bytes_in: int = 0
    redirects: int = 0

    def to_json(self) -> dict[str, Any]:
        """The ABI payload handed back to the guest (CONTRACTS.md 4.3)."""
        return {
            "status": self.status,
            "url": self.url,
            "headers": dict(self.headers),
            "body": self.body,
        }


def parse_fetch_url(url: str) -> tuple[str, str, int | None]:
    """Split ``url`` into ``(scheme, host, port)``; raise on anything unusable."""
    raw = (url or "").strip()
    if not raw:
        raise FetchRequestError("host.fetch requires a non-empty url")
    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise FetchRequestError(
            f"host.fetch only supports http(s) URLs, got scheme {parts.scheme!r}"
        )
    host = normalize_host(parts.hostname or "")
    if not host:
        raise FetchRequestError(f"host.fetch URL has no host: {raw!r}")
    return scheme, host, parts.port


class NetworkProxy:
    """Host-side HTTP client with domain policy, rate limiting, limits and auditing."""

    def __init__(
        self,
        settings: PluginHostSettings | None = None,
        *,
        client: httpx.AsyncClient | None = None,
        limiter: PluginRateLimiter | None = None,
        audit: AuditSink | None = None,
        metrics: PluginMetrics | None = None,
    ) -> None:
        self.settings = settings or PluginHostSettings()
        self.limiter = limiter or PluginRateLimiter(per_minute=self.settings.rpm)
        self.audit: AuditSink = audit or NullAuditSink()
        self.metrics = metrics or PluginMetrics()
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(self.settings.timeout_seconds),
            follow_redirects=False,
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
        )

    # ------------------------------------------------------------------ helpers
    @property
    def client(self) -> httpx.AsyncClient:
        """The underlying HTTP client (tests inject a ``MockTransport`` one)."""
        return self._client

    async def aclose(self) -> None:
        """Close the client when the proxy created it."""
        if self._owns_client:
            await self._client.aclose()

    def _audit(self, entry: AuditEntry) -> None:
        self.audit.record(entry)

    # ------------------------------------------------------------------- fetch
    async def fetch(
        self,
        plugin_id: str,
        allowed_domains: tuple[str, ...] | list[str],
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        body: str | bytes | None = None,
        timeout_ms: int | None = None,
    ) -> FetchResponse:
        """Perform one policy-checked request on behalf of ``plugin_id``.

        Raises:
            FetchRequestError: malformed request (400).
            DomainNotAllowedError: host (or a redirect target) outside the allowlist (403).
            PluginRateLimitedError: per-plugin network budget exhausted (429).
            PluginTimeoutError: the upstream did not answer in time (503).
        """
        verb = (method or "GET").strip().upper()
        if verb not in ALLOWED_METHODS:
            raise FetchRequestError(f"host.fetch method {method!r} is not allowed")

        _scheme, host, port = parse_fetch_url(url)
        if not domain_allowed(host, allowed_domains):
            # Denied before any transport call: nothing is sent, not even DNS.
            self._deny(plugin_id, verb, url, host, "forbidden")
            raise DomainNotAllowedError(
                f"Plugin {plugin_id!r} is not allowed to fetch {host!r} "
                f"(allowedDomains={list(allowed_domains)})",
                plugin_id=plugin_id,
            )

        wait = self.limiter.acquire(plugin_id)
        if wait > 0:
            self._deny(plugin_id, verb, url, host, "rate_limited")
            raise PluginRateLimitedError(
                f"Plugin {plugin_id!r} exceeded {self.settings.rpm} network requests/min; "
                f"retry in {wait:.1f}s",
                retry_after=wait,
                plugin_id=plugin_id,
            )

        payload = self._encode_body(body)
        timeout = (
            max(0.1, min(60.0, timeout_ms / 1000.0))
            if timeout_ms
            else self.settings.timeout_seconds
        )
        request_headers = {str(k): str(v) for k, v in (headers or {}).items()}
        current_url = url
        current_host = host
        current_port = port
        redirects = 0
        started = time.perf_counter()

        while True:
            try:
                response_status, response_headers, text, size, location = (
                    await self._single_request(
                        verb, current_url, request_headers, payload, timeout
                    )
                )
            except httpx.TimeoutException as exc:
                self._fail(
                    plugin_id, verb, current_url, current_host, "plugin_timeout",
                    time.perf_counter() - started,
                )
                raise PluginTimeoutError(
                    f"host.fetch timed out after {timeout:.1f}s ({current_host})",
                    plugin_id=plugin_id,
                ) from exc
            except httpx.HTTPError as exc:
                self._fail(
                    plugin_id, verb, current_url, current_host, "source_error",
                    time.perf_counter() - started, detail=exc,
                )
                raise PluginHostError(
                    f"host.fetch transport error for {current_host}: "
                    f"{type(exc).__name__}",
                    plugin_id=plugin_id,
                ) from exc
            except PluginHostError as exc:
                # A limit violation raised while reading the body (413).
                self._fail(
                    plugin_id, verb, current_url, current_host, exc.code,
                    time.perf_counter() - started, detail=exc.detail,
                )
                raise

            if response_status in {301, 302, 303, 307, 308} and location:
                redirects += 1
                if redirects > self.settings.max_redirects:
                    self._deny(
                        plugin_id, verb, current_url, current_host,
                        "too_many_redirects", status=response_status,
                    )
                    raise DomainNotAllowedError(
                        f"host.fetch exceeded {self.settings.max_redirects} redirects",
                        plugin_id=plugin_id,
                    )
                target = urljoin(current_url, location)
                _next_scheme, next_host, _next_port = parse_fetch_url(target)
                if not domain_allowed(next_host, allowed_domains):
                    self._deny(
                        plugin_id, verb, target, next_host, "redirect_forbidden",
                        status=response_status,
                    )
                    raise DomainNotAllowedError(
                        f"Redirect from {current_host!r} to {next_host!r} is outside "
                        f"allowedDomains",
                        plugin_id=plugin_id,
                    )
                # 303 (and 301/302 on POST) become GET, per RFC 9110.
                if response_status == 303 or (
                    response_status in {301, 302} and verb == "POST"
                ):
                    verb = "GET"
                    payload = None
                current_url = target
                current_host = next_host
                continue

            duration_ms = int((time.perf_counter() - started) * 1000)
            self.metrics.record_network(plugin_id, bytes_in=size)
            self._audit(
                AuditEntry(
                    plugin_id=plugin_id,
                    ok=200 <= response_status < 400,
                    method=verb,
                    domain=current_host,
                    url_host=current_host,
                    status_code=response_status,
                    duration_ms=duration_ms,
                    bytes_in=size,
                    bytes_out=len(payload) if payload else 0,
                    error_code=None if response_status < 400 else "upstream_status",
                    extra={"headers": scrub_mapping(request_headers), "port": current_port},
                )
            )
            return FetchResponse(
                status=response_status,
                url=current_url,
                headers=response_headers,
                body=text,
                bytes_in=size,
                redirects=redirects,
            )

    # ------------------------------------------------------------- internals
    @staticmethod
    def _encode_body(body: str | bytes | None) -> bytes | None:
        """Validate and encode a request body."""
        if body is None:
            return None
        data = body.encode("utf-8") if isinstance(body, str) else bytes(body)
        if len(data) > MAX_REQUEST_BYTES:
            raise FetchRequestError(
                f"host.fetch request body is {len(data)} bytes; "
                f"the limit is {MAX_REQUEST_BYTES}"
            )
        return data

    async def _single_request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        payload: bytes | None,
        timeout: float,
    ) -> tuple[int, dict[str, str], str, int, str | None]:
        """Perform exactly one hop, enforcing the response-size limit while streaming."""
        request = self._client.build_request(
            method, url, headers=headers or None, content=payload, timeout=timeout
        )
        response = await self._client.send(request, stream=True, follow_redirects=False)
        try:
            limit = self.settings.max_response_bytes
            declared = response.headers.get("content-length")
            if declared is not None:
                try:
                    if int(declared) > limit:
                        raise ResponseTooLargeError(
                            f"host.fetch response declares {declared} bytes; "
                            f"the limit is {limit}"
                        )
                except ValueError:
                    pass
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > limit:
                    raise ResponseTooLargeError(
                        f"host.fetch response exceeded {limit} bytes"
                    )
                chunks.append(chunk)
            raw = b"".join(chunks)
            exposed = {
                key.lower(): value
                for key, value in response.headers.items()
                if key.lower() in EXPOSED_RESPONSE_HEADERS
            }
            text = raw.decode(response.encoding or "utf-8", errors="replace")
            return (
                response.status_code,
                exposed,
                text,
                size,
                response.headers.get("location"),
            )
        finally:
            await response.aclose()

    def _deny(
        self,
        plugin_id: str,
        method: str,
        url: str,
        host: str,
        reason: str,
        *,
        status: int | None = None,
    ) -> None:
        """Journal a policy denial (no request was made)."""
        self.metrics.record_error(plugin_id, reason)
        self._audit(
            AuditEntry(
                plugin_id=plugin_id,
                ok=False,
                method=method,
                domain=host,
                url_host=host,
                status_code=status,
                error_code=reason,
                detail=f"blocked by host policy: {reason}",
                extra={"url": url},
            )
        )

    def _fail(
        self,
        plugin_id: str,
        method: str,
        url: str,
        host: str,
        code: str,
        elapsed: float,
        *,
        detail: object | None = None,
    ) -> None:
        """Journal a transport-level failure."""
        self.metrics.record_error(plugin_id, code)
        self._audit(
            AuditEntry(
                plugin_id=plugin_id,
                ok=False,
                method=method,
                domain=host,
                url_host=host,
                duration_ms=int(elapsed * 1000),
                error_code=code,
                detail=str(detail) if detail is not None else None,
                extra={"url": url},
            )
        )
