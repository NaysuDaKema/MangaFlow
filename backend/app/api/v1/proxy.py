"""Image proxy and signed local-file streaming (``docs/API.md`` section 6).

``GET /image`` is the SSRF-guarded proxy for remote covers and pages. Local files
(``localfolder``) are served by ``GET /local/file/{token}`` using HMAC-signed,
short-lived locators, so the proxy itself can stay http(s)-only.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response

from app.api.deps import HttpClientDep, ImageCacheDep, RegistryDep, SettingsDep
from app.core.config import Settings
from app.core.errors import NotFoundError, SSRFBlockedError
from app.core.tokens import TokenError, verify_file_token
from app.services.cache import cache_key
from app.services.images import (
    accepts_webp,
    content_type_for_extension,
    extension_for_content_type,
    fetch_image,
    reencode_webp,
    validate_image_url,
)
from app.sources.builtin.local_folder import LocalFolderAdapter
from app.sources.registry import SourceRegistry

logger = logging.getLogger("mangaflow.api.proxy")

router = APIRouter(tags=["images"])


@router.get("/image", summary="Proxy and cache a remote image")
async def proxy_image(
    request: Request,
    client: HttpClientDep,
    cache: ImageCacheDep,
    settings: SettingsDep,
    url: Annotated[str, Query(description="Percent-encoded http(s) image URL")],
    referer: Annotated[str | None, Query(description="Referer to send upstream")] = None,
    w: Annotated[int | None, Query(ge=16, le=4096, description="Resize width")] = None,
) -> Response:
    """Stream an upstream image, re-encoding to WebP when ``w`` and ``Accept`` allow.

    Cached on disk keyed by ``sha256(url + w)``. Non-http(s) schemes and hosts that
    resolve into private/loopback/link-local space are rejected with ``400`` unless
    ``MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS=true``.
    """
    target = await validate_image_url(url, settings)
    webp = bool(w) and accepts_webp(request.headers.get("accept"))
    key = cache_key("image", target.url, w or 0, "webp" if webp else "orig")

    cached_path: Path | None = await asyncio.to_thread(cache.find, key)
    if cached_path is not None:
        try:
            payload = await asyncio.to_thread(cached_path.read_bytes)
        except OSError:  # pragma: no cover - racing eviction
            cached_path = None
        else:
            content_type = content_type_for_extension(cached_path.suffix)
            return _image_response(
                payload, content_type, target.url, w, settings, hit=True
            )

    payload, content_type = await fetch_image(
        client, target.url, referer=referer, settings=settings
    )
    if webp:
        payload = await asyncio.to_thread(
            reencode_webp, payload, int(w or 0), settings.image_webp_quality
        )
        content_type = "image/webp"
    await cache.put_bytes(key, payload, extension=extension_for_content_type(content_type))
    return _image_response(payload, content_type, target.url, w, settings, hit=False)


def _image_response(
    payload: bytes,
    content_type: str,
    url: str,
    width: int | None,
    settings: Settings,
    *,
    hit: bool,
) -> Response:
    """Build the image response with caching headers."""
    ttl = int(settings.cache_ttl_seconds)
    etag = f'"{cache_key(url, width or 0, content_type)[:40]}"'
    return Response(
        content=payload,
        media_type=content_type,
        headers={
            "Cache-Control": f"public, max-age={ttl}",
            "ETag": etag,
            "X-Cache": "HIT" if hit else "MISS",
            "Vary": "Accept",
        },
    )


def _local_adapter_for(registry: SourceRegistry, locator: str) -> LocalFolderAdapter:
    """Find the local source that owns ``locator`` (or raise ``404``)."""
    raw_path = locator.split("!/", 1)[0]
    try:
        candidate = Path(raw_path).resolve()
    except OSError as exc:  # pragma: no cover - invalid path
        raise NotFoundError("Local file could not be resolved") from exc
    for adapter in registry.all():
        if not isinstance(adapter, LocalFolderAdapter):
            continue
        for root in adapter.allowed_roots():
            if candidate == root or root in candidate.parents:
                return adapter
    raise NotFoundError("Local file is not inside a configured source folder")


@router.get("/local/file/{token}", summary="Stream a file from a configured local source")
async def local_file(
    token: str, registry: RegistryDep, settings: SettingsDep
) -> Response:
    """Stream an image from a local folder or CBZ/ZIP using a signed locator."""
    try:
        locator = verify_file_token(token, settings.secret_key)
    except TokenError as exc:
        raise SSRFBlockedError("Invalid or expired local file token") from exc
    adapter = _local_adapter_for(registry, locator)
    payload = await asyncio.to_thread(adapter.read_locator, locator)
    filename = locator.split("!/")[-1]
    content_type = content_type_for_extension(Path(filename).suffix)
    return Response(
        content=payload,
        media_type=content_type,
        headers={
            "Cache-Control": "private, max-age=3600",
            "ETag": f'"{token[-40:]}"',
        },
    )
