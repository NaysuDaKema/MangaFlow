"""ASGI middlewares: API version guard and Prometheus request metrics.

Both are deliberately pure ASGI middlewares (not ``BaseHTTPMiddleware``) so they add no
task-per-request overhead and cannot swallow streaming/SSE responses.

* :class:`ApiVersionMiddleware` enforces ``X-MangaFlow-Api-Version`` (section 0:
  a MAJOR mismatch is ``400 bad_request``);
* :class:`MetricsMiddleware` records request counters and a latency histogram with the
  **route template** as the path label, keeping label cardinality bounded (D-14).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from typing import Any

from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import Settings
from app.core.logging import get_logger
from app.core.metrics import observe_http

logger = get_logger("middleware")

#: Paths the version guard applies to.
VERSIONED_PREFIX = "/api/v1"

#: Label used when no route matched (keeps cardinality bounded).
UNMATCHED = "unmatched"


def resolve_route_template(routes: Iterable[Any], path: str, method: str) -> str:
    """Return the route template that matches ``path`` (``unmatched`` otherwise)."""
    scope = {"type": "http", "path": path, "method": method}
    for route in routes:
        try:
            match, _child = route.matches(scope)
        except Exception:  # pragma: no cover - defensive, a route must never break metrics
            continue
        if match is Match.FULL:
            return str(getattr(route, "path", UNMATCHED))
    return UNMATCHED


def api_version_major(value: str | None) -> int | None:
    """MAJOR component of an ``X-MangaFlow-Api-Version`` header value."""
    if not value:
        return None
    head = value.strip().split(".")[0].strip()
    try:
        return int(head)
    except ValueError:
        return None


class ApiVersionMiddleware:
    """Reject a request that speaks a different MAJOR API version."""

    def __init__(self, app: ASGIApp, *, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not str(scope.get("path", "")).startswith(
            VERSIONED_PREFIX
        ):
            await self.app(scope, receive, send)
            return
        headers = {
            key.decode("latin-1").casefold(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }
        supplied = headers.get("x-mangaflow-api-version")
        major = api_version_major(supplied)
        if supplied is not None and major != int(self.settings.api_version):
            body = (
                b'{"detail":"Unsupported API version","code":"bad_request",'
                b'"expected":"' + str(self.settings.api_version).encode() + b'"}'
            )
            await send(
                {
                    "type": "http.response.start",
                    "status": 400,
                    "headers": [
                        (b"content-type", b"application/json; charset=utf-8"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


class MetricsMiddleware:
    """Count requests and observe their latency, labelled by route template."""

    def __init__(self, app: ASGIApp, *, resolver: Callable[[str, str], str]) -> None:
        self.app = app
        self.resolver = resolver

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        status = {"code": 500}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status["code"] = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            path = str(scope.get("path", ""))
            method = str(scope.get("method", "?"))
            try:
                template = self.resolver(path, method)
            except Exception:  # pragma: no cover - metrics must never break a request
                template = UNMATCHED
            observe_http(method, template, status["code"], time.perf_counter() - started)


def app_resolver(routes_provider: Callable[[], Iterable[Any]]) -> Callable[[str, str], str]:
    """Build a resolver that reads the (late-bound) route table of the app."""

    def _resolve(path: str, method: str) -> str:
        return resolve_route_template(routes_provider(), path, method)

    return _resolve


__all__ = [
    "UNMATCHED",
    "ApiVersionMiddleware",
    "MetricsMiddleware",
    "api_version_major",
    "app_resolver",
    "resolve_route_template",
]
