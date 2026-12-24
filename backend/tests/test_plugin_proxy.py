"""Network proxy tests: the only path from a plugin to the network (CONTRACTS.md 4.3/4.4).

The important assertion style here is the **mock transport**, not a mocked function:
``RecordingTransport.calls`` records what the HTTP layer was actually asked to send, so
``calls == []`` proves a blocked request never left the proxy - the domain check is
enforced before the transport is touched.
"""

from __future__ import annotations

import httpx
import pytest
from app.plugin_host.audit import AuditEntry, MemoryAuditSink, is_secret_key, scrub_mapping
from app.plugin_host.config import PluginHostSettings
from app.plugin_host.errors import (
    DomainNotAllowedError,
    FetchRequestError,
    PluginHostError,
    PluginRateLimitedError,
    PluginTimeoutError,
    ResponseTooLargeError,
)
from app.plugin_host.metrics import PluginMetrics
from app.plugin_host.proxy import MAX_REQUEST_BYTES, NetworkProxy
from app.plugin_host.ratelimit import PluginRateLimiter

from test_plugin_support import RecordingTransport

ALLOWED = ["example.org", "*.example.org"]


def build_proxy(
    transport: RecordingTransport,
    *,
    audit: MemoryAuditSink | None = None,
    **overrides: object,
) -> tuple[NetworkProxy, PluginMetrics, MemoryAuditSink]:
    """Build a proxy over a recording transport."""
    settings = PluginHostSettings(
        max_response_bytes=int(overrides.pop("max_response_bytes", 1024 * 1024)),
        rpm=int(overrides.pop("rpm", 1000)),
        timeout_seconds=float(overrides.pop("timeout_seconds", 5)),
        max_redirects=int(overrides.pop("max_redirects", 5)),
    )
    metrics = PluginMetrics()
    sink = audit or MemoryAuditSink()
    proxy = NetworkProxy(
        settings,
        client=httpx.AsyncClient(transport=transport),
        limiter=PluginRateLimiter(per_minute=settings.rpm),
        audit=sink,
        metrics=metrics,
    )
    return proxy, metrics, sink


# ------------------------------------------------------- allowedDomains policy
async def test_request_to_disallowed_domain_is_403_and_never_sent() -> None:
    """Criterion 3: a domain outside allowedDomains is 403 and no request goes out."""
    transport = RecordingTransport()
    proxy, metrics, sink = build_proxy(transport)
    with pytest.raises(DomainNotAllowedError) as info:
        await proxy.fetch("plug", ALLOWED, "GET", "https://evil.test/steal")
    assert info.value.status_code == 403
    assert info.value.code == "forbidden"
    assert transport.calls == [], "the request must not reach the transport"
    entries = sink.entries("plug")
    assert [entry.error_code for entry in entries] == ["forbidden"]
    assert entries[0].ok is False
    assert entries[0].domain == "evil.test"
    assert metrics.network_requests_total == {}
    await proxy.aclose()


async def test_lookalike_domain_is_denied() -> None:
    """``notexample.org`` is not a sub-domain of ``example.org``."""
    transport = RecordingTransport()
    proxy, _, _ = build_proxy(transport)
    with pytest.raises(DomainNotAllowedError):
        await proxy.fetch("plug", ALLOWED, "GET", "https://notexample.org/")
    with pytest.raises(DomainNotAllowedError):
        await proxy.fetch("plug", ALLOWED, "GET", "https://example.org.evil.test/")
    assert transport.calls == []
    await proxy.aclose()


async def test_allowed_domain_is_fetched_once() -> None:
    """An allowed host reaches the transport exactly once."""
    transport = RecordingTransport(lambda request: httpx.Response(200, text="hello"))
    proxy, metrics, sink = build_proxy(transport)
    response = await proxy.fetch("plug", ALLOWED, "GET", "https://example.org/search?q=1")
    assert response.status == 200
    assert response.body == "hello"
    assert [str(call.url) for call in transport.calls] == ["https://example.org/search?q=1"]
    assert sink.entries("plug")[0].domain == "example.org"
    assert sink.entries("plug")[0].status_code == 200
    assert sink.entries("plug")[0].bytes_in == 5
    assert metrics.network_requests_total["plug"] == 1
    await proxy.aclose()


async def test_wildcard_subdomain_is_allowed_but_bare_suffix_is_not() -> None:
    """``*.example.org`` covers sub-domains only."""
    transport = RecordingTransport()
    proxy, _, _ = build_proxy(transport)
    response = await proxy.fetch("plug", ["*.example.org"], "GET", "https://cdn.example.org/")
    assert response.status == 200
    with pytest.raises(DomainNotAllowedError):
        await proxy.fetch("plug", ["*.example.org"], "GET", "https://example.org/")
    assert len(transport.calls) == 1
    await proxy.aclose()


async def test_case_and_port_insensitive_host_match() -> None:
    """Host comparison lower-cases and ignores the port."""
    transport = RecordingTransport()
    proxy, _, _ = build_proxy(transport)
    await proxy.fetch("plug", ["example.org"], "GET", "https://EXAMPLE.ORG:8443/x")
    assert len(transport.calls) == 1
    await proxy.aclose()


@pytest.mark.parametrize("url", ["ftp://example.org/", "file:///etc/passwd", "", "https://"])
async def test_bad_urls_are_rejected(url: str) -> None:
    """Only http(s) URLs with a host are accepted."""
    transport = RecordingTransport()
    proxy, _, _ = build_proxy(transport)
    with pytest.raises(FetchRequestError) as info:
        await proxy.fetch("plug", ALLOWED, "GET", url)
    assert info.value.status_code == 400
    assert transport.calls == []
    await proxy.aclose()


async def test_unsupported_method_is_rejected() -> None:
    """A method outside the allowlist is a 400."""
    transport = RecordingTransport()
    proxy, _, _ = build_proxy(transport)
    with pytest.raises(FetchRequestError):
        await proxy.fetch("plug", ALLOWED, "TRACE", "https://example.org/")
    assert transport.calls == []
    await proxy.aclose()


# ------------------------------------------------------------------- redirects
async def test_redirect_outside_allowed_domains_is_blocked() -> None:
    """A redirect to a hostile host is refused and the target is never requested."""
    transport = RecordingTransport(
        lambda request: httpx.Response(302, headers={"location": "https://evil.test/x"})
    )
    proxy, _, sink = build_proxy(transport)
    with pytest.raises(DomainNotAllowedError):
        await proxy.fetch("plug", ALLOWED, "GET", "https://example.org/start")
    assert [str(call.url) for call in transport.calls] == ["https://example.org/start"]
    assert sink.entries("plug")[-1].error_code == "redirect_forbidden"
    await proxy.aclose()


async def test_redirect_inside_allowed_domains_is_followed() -> None:
    """A redirect within the allowlist is followed and audited once."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "https://cdn.example.org/final"})
        return httpx.Response(200, text="done")

    transport = RecordingTransport(handler)
    proxy, _, sink = build_proxy(transport)
    response = await proxy.fetch("plug", ALLOWED, "GET", "https://example.org/start")
    assert response.status == 200
    assert response.body == "done"
    assert response.redirects == 1
    assert [str(call.url) for call in transport.calls] == [
        "https://example.org/start",
        "https://cdn.example.org/final",
    ]
    assert sink.entries("plug")[0].domain == "cdn.example.org"
    await proxy.aclose()


async def test_redirect_loop_is_capped() -> None:
    """The redirect budget is finite: a loop stops with a blocked-domain error."""
    transport = RecordingTransport(
        lambda request: httpx.Response(302, headers={"location": "/again"})
    )
    proxy, _, _ = build_proxy(transport, max_redirects=2)
    with pytest.raises(DomainNotAllowedError):
        await proxy.fetch("plug", ALLOWED, "GET", "https://example.org/start")
    assert len(transport.calls) == 3  # initial + 2 followed hops
    await proxy.aclose()


# ----------------------------------------------------------------- rate limit
async def test_rate_limit_blocks_and_does_not_reach_the_transport() -> None:
    """The per-plugin budget is enforced before the request is built."""
    transport = RecordingTransport()
    proxy, metrics, sink = build_proxy(transport, rpm=4)
    first = await proxy.fetch("plug", ALLOWED, "GET", "https://example.org/1")
    assert first.status == 200
    with pytest.raises(PluginRateLimitedError) as info:
        await proxy.fetch("plug", ALLOWED, "GET", "https://example.org/2")
    assert info.value.status_code == 429
    assert info.value.retry_after > 0
    assert len(transport.calls) == 1, "the throttled request must not be sent"
    assert sink.entries("plug")[-1].error_code == "rate_limited"
    assert metrics.errors_total[("plug", "rate_limited")] == 1
    await proxy.aclose()


async def test_rate_limit_is_per_plugin() -> None:
    """One chatty plugin cannot exhaust another plugin's budget."""
    transport = RecordingTransport()
    proxy, _, _ = build_proxy(transport, rpm=4)
    await proxy.fetch("loud", ALLOWED, "GET", "https://example.org/1")
    with pytest.raises(PluginRateLimitedError):
        await proxy.fetch("loud", ALLOWED, "GET", "https://example.org/2")
    quiet = await proxy.fetch("quiet", ALLOWED, "GET", "https://example.org/3")
    assert quiet.status == 200
    await proxy.aclose()


async def test_rate_limit_refills_over_time() -> None:
    """A drained bucket refills (the limiter uses a monotonic clock)."""
    now = [1000.0]
    limiter = PluginRateLimiter(per_minute=60, clock=lambda: now[0])
    assert limiter.acquire("plug") == 0.0
    assert limiter.capacity == 15  # a quarter of the per-minute budget
    for _ in range(int(limiter.capacity) - 1):
        assert limiter.acquire("plug") == 0.0
    assert limiter.acquire("plug") > 0
    now[0] += 1.0  # one second -> one token at 60 rpm
    assert limiter.acquire("plug") == 0.0


# ------------------------------------------------------------- response limits
async def test_oversized_response_is_rejected_from_content_length() -> None:
    """A declared size above the limit is refused without buffering the body."""
    transport = RecordingTransport(
        lambda request: httpx.Response(
            200, content=b"x" * 5000, headers={"content-length": "5000"}
        )
    )
    proxy, _, sink = build_proxy(transport, max_response_bytes=1024)
    with pytest.raises(ResponseTooLargeError) as info:
        await proxy.fetch("plug", ALLOWED, "GET", "https://example.org/big")
    assert info.value.status_code == 413
    assert sink.entries("plug")[-1].error_code == "payload_too_large"
    await proxy.aclose()


async def test_oversized_streamed_response_is_rejected() -> None:
    """A body larger than the limit is cut off even without content-length."""

    def handler(request: httpx.Request) -> httpx.Response:
        async def chunks():  # pragma: no cover - exercised through httpx
            for _ in range(10):
                yield b"y" * 512

        return httpx.Response(200, content=chunks())

    transport = RecordingTransport(handler)
    proxy, _, _ = build_proxy(transport, max_response_bytes=1024)
    with pytest.raises(ResponseTooLargeError):
        await proxy.fetch("plug", ALLOWED, "GET", "https://example.org/stream")
    await proxy.aclose()


async def test_oversized_request_body_is_rejected() -> None:
    """A plugin cannot upload an unbounded body."""
    transport = RecordingTransport()
    proxy, _, _ = build_proxy(transport)
    with pytest.raises(FetchRequestError):
        await proxy.fetch("plug", ALLOWED, "POST", "https://example.org/", body="z" * (MAX_REQUEST_BYTES + 1))
    assert transport.calls == []
    await proxy.aclose()


# --------------------------------------------------------------------- errors
async def test_timeout_maps_to_plugin_timeout() -> None:
    """An upstream timeout becomes ``plugin_timeout`` (503) and is audited."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    transport = RecordingTransport(handler)
    proxy, _, sink = build_proxy(transport)
    with pytest.raises(PluginTimeoutError) as info:
        await proxy.fetch("plug", ALLOWED, "GET", "https://example.org/slow")
    assert info.value.status_code == 503
    assert sink.entries("plug")[-1].error_code == "plugin_timeout"
    await proxy.aclose()


async def test_transport_error_is_audited() -> None:
    """A connection error becomes a plugin-host error with an audit row."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    transport = RecordingTransport(handler)
    proxy, _, sink = build_proxy(transport)
    with pytest.raises(PluginHostError):
        await proxy.fetch("plug", ALLOWED, "GET", "https://example.org/down")
    assert sink.entries("plug")[-1].error_code == "source_error"
    await proxy.aclose()


async def test_response_headers_are_allowlisted() -> None:
    """Only documented response headers reach the guest (no cookie leakage)."""
    transport = RecordingTransport(
        lambda request: httpx.Response(
            200,
            text="ok",
            headers={"content-type": "text/html", "set-cookie": "session=abc"},
        )
    )
    proxy, _, _ = build_proxy(transport)
    response = await proxy.fetch("plug", ALLOWED, "GET", "https://example.org/")
    assert response.headers["content-type"] == "text/html"
    assert "set-cookie" not in response.headers
    assert response.to_json()["status"] == 200
    await proxy.aclose()


# --------------------------------------------------------------------- audit
def test_secret_values_never_reach_the_audit_journal() -> None:
    """Auth headers and secret-looking keys are redacted before journaling."""
    payload = {
        "headers": {"Authorization": "Bearer super-secret", "Accept": "text/html"},
        "api_token": "abc",
        "body": "should be dropped",
        "nested": {"client_secret": "shh", "page": 1},
    }
    clean = scrub_mapping(payload)
    assert clean["headers"]["Authorization"] == "[redacted]"
    assert clean["headers"]["Accept"] == "text/html"
    assert clean["api_token"] == "[redacted]"
    assert "body" not in clean
    assert clean["nested"]["client_secret"] == "[redacted]"
    assert clean["nested"]["page"] == 1
    assert is_secret_key("MANGAFLOW_SYNC_GIT_TOKEN") is True
    assert is_secret_key("page") is False


def test_audit_entry_redacts_its_extra_payload() -> None:
    """``AuditEntry.to_dict`` scrubs the free-form ``extra`` mapping too."""
    entry = AuditEntry(
        plugin_id="plug",
        ok=False,
        method="GET",
        error_code="forbidden",
        extra={"headers": {"authorization": "Bearer x"}, "url": "https://example.org/"},
    )
    rendered = entry.to_dict()
    assert rendered["extra"]["headers"]["authorization"] == "[redacted]"
    assert rendered["extra"]["url"] == "https://example.org/"
    assert rendered["ok"] is False
