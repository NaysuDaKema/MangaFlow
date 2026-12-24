"""``GET /metrics`` - Prometheus text format (D-14).

The endpoint is open on a loopback bind; when ``MANGAFLOW_HOST`` is not loopback a
``MANGAFLOW_METRICS_TOKEN`` is required (``Authorization: Bearer <token>`` or
``?token=``), exactly as frozen in D-14.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, Query, Request, Response

from app.api.deps import SettingsDep
from app.core.errors import UnauthorizedError
from app.core.metrics import render_prometheus, set_build_info

router = APIRouter(tags=["meta"])

#: Content type of the Prometheus text exposition format.
PROMETHEUS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def _authorize(
    request: Request | None, settings: SettingsDep, token: str | None
) -> None:
    """D-14 guard: a token is mandatory on a non-loopback bind."""
    if not settings.metrics_require_token:
        return
    expected = settings.metrics_token_value
    if not expected:
        raise UnauthorizedError(
            "MANGAFLOW_METRICS_TOKEN must be set when MANGAFLOW_HOST is not loopback"
        )
    supplied = token
    if not supplied and request is not None:
        header = request.headers.get("authorization", "")
        if header.casefold().startswith("bearer "):
            supplied = header[7:].strip()
    if not supplied or supplied != expected:
        raise UnauthorizedError("Invalid metrics token")


@router.get("/metrics", summary="Prometheus metrics", response_class=Response)
async def metrics(
    request: Request,
    settings: SettingsDep,
    token: Annotated[str | None, Query(include_in_schema=False)] = None,
    x_metrics_token: Annotated[str | None, Header(include_in_schema=False)] = None,
) -> Response:
    """Render every metric family in the Prometheus text exposition format."""
    _authorize(request, settings, token or x_metrics_token)
    set_build_info(settings.version, str(settings.api_version))
    body = render_prometheus()
    return Response(
        content=body,
        media_type=PROMETHEUS_CONTENT_TYPE,
        headers={"Cache-Control": "no-store"},
    )
