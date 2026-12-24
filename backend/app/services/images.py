"""Image helpers: SSRF validation, upstream download, WebP re-encoding, proxy URLs.

The SSRF guard is the security-critical part of the image proxy: only ``http`` and
``https`` are allowed, and every resolved address must be a public one unless
``MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS=true`` (needed for local/Docker setups).
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass, field
from io import BytesIO
from urllib.parse import quote, urlsplit

import httpx
from PIL import Image, UnidentifiedImageError

from app.core.config import Settings, get_settings
from app.core.errors import BadRequestError, SSRFBlockedError, UpstreamError
from app.core.logging import get_logger

logger = get_logger("images")

ALLOWED_SCHEMES = frozenset({"http", "https"})
WEBP_SUPPORTED_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"})

#: Upper bound for decoded pixels; protects against decompression bombs.
MAX_DECODED_PIXELS = 200_000_000
Image.MAX_IMAGE_PIXELS = MAX_DECODED_PIXELS

_CONTENT_TYPE_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
    "image/bmp": ".bmp",
}


@dataclass(frozen=True)
class ImageTarget:
    """A validated upstream image URL."""

    url: str
    scheme: str
    host: str
    port: int
    addresses: tuple[str, ...] = field(default_factory=tuple)


def proxy_url_for(url: str | None, width: int | None = None) -> str | None:
    """Build the ``/api/v1/image?...`` proxy URL for an upstream image."""
    if not url:
        return None
    encoded = quote(url, safe="")
    result = f"/api/v1/image?url={encoded}"
    if width:
        result += f"&w={int(width)}"
    return result


def local_file_url(token: str) -> str:
    """Build the signed local-file URL used by the ``local_folder`` source."""
    return f"/api/v1/local/file/{token}"


def extension_for_content_type(content_type: str | None) -> str:
    """Map a content type onto a safe file extension (``.bin`` when unknown)."""
    if not content_type:
        return ".bin"
    return _CONTENT_TYPE_EXTENSIONS.get(content_type.split(";")[0].strip().lower(), ".bin")


def content_type_for_extension(extension: str) -> str:
    """Inverse of :func:`extension_for_content_type`."""
    normalized = extension if extension.startswith(".") else f".{extension}"
    for content_type, ext in _CONTENT_TYPE_EXTENSIONS.items():
        if ext == normalized:
            return content_type
    return "application/octet-stream"


def accepts_webp(accept_header: str | None) -> bool:
    """True when the client advertises WebP support."""
    if not accept_header:
        return False
    lowered = accept_header.lower()
    return "image/webp" in lowered or "image/*" in lowered or "*/*" in lowered


def _is_forbidden_ip(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True for loopback/private/link-local/reserved/multicast/unspecified targets."""
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    ):
        return True
    return not address.is_global


async def validate_image_url(url: str, settings: Settings | None = None) -> ImageTarget:
    """Validate an upstream image URL against the SSRF policy.

    Raises:
        SSRFBlockedError: non-http(s) scheme, credentials in the URL, unresolvable
            host, or a host resolving to a non-public address while
            ``MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS`` is false.
    """
    settings = settings or get_settings()
    candidate = (url or "").strip()
    if not candidate:
        raise SSRFBlockedError("Missing 'url' parameter")
    try:
        parts = urlsplit(candidate)
    except ValueError as exc:
        raise SSRFBlockedError("Malformed URL") from exc

    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise SSRFBlockedError(
            f"Scheme '{parts.scheme or '(none)'}' is not allowed; only http and https"
        )
    if parts.username or parts.password:
        raise SSRFBlockedError("URLs with embedded credentials are not allowed")
    host = parts.hostname
    if not host:
        raise SSRFBlockedError("URL has no host")
    try:
        port = parts.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise SSRFBlockedError("URL has an invalid port") from exc

    if settings.allow_private_image_hosts:
        return ImageTarget(url=candidate, scheme=scheme, host=host, port=port)

    try:
        infos = await asyncio.to_thread(
            socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM
        )
    except socket.gaierror as exc:
        raise SSRFBlockedError(f"Could not resolve image host '{host}'") from exc

    addresses: list[str] = []
    for info in infos:
        raw_address = info[4][0]
        try:
            parsed = ipaddress.ip_address(raw_address.split("%")[0])
        except ValueError:
            continue
        if _is_forbidden_ip(parsed):
            raise SSRFBlockedError(
                f"Host '{host}' resolves to a non-public address ({parsed})"
            )
        addresses.append(str(parsed))
    if not addresses:
        raise SSRFBlockedError(f"Could not resolve image host '{host}'")
    return ImageTarget(
        url=candidate, scheme=scheme, host=host, port=port, addresses=tuple(addresses)
    )


def _image_headers(url: str, referer: str | None, settings: Settings) -> dict[str, str]:
    """Upstream request headers (Referer and UA defeat most hotlink protection)."""
    headers = {
        "User-Agent": settings.user_agent,
        "Accept": "image/avif,image/webp,image/*,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if referer:
        headers["Referer"] = referer
    else:
        try:
            parts = urlsplit(url)
        except ValueError:
            parts = None
        if parts is not None and parts.scheme and parts.hostname:
            headers["Referer"] = f"{parts.scheme}://{parts.hostname}/"
    return headers


async def fetch_image(
    client: httpx.AsyncClient,
    url: str,
    *,
    referer: str | None = None,
    settings: Settings | None = None,
    max_bytes: int | None = None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[bytes, str]:
    """Download an image, enforcing the byte cap.

    Returns:
        ``(payload, content_type)``.

    Raises:
        SSRFBlockedError: a redirect left the allowed address space.
        UpstreamError: upstream error status, non-image payload or oversized body.
    """
    settings = settings or get_settings()
    limit = max_bytes or settings.image_max_bytes
    headers = _image_headers(url, referer, settings)
    if extra_headers:
        headers.update(extra_headers)

    try:
        async with client.stream(
            "GET",
            url,
            headers=headers,
            follow_redirects=True,
            timeout=settings.http_timeout,
        ) as response:
            if response.status_code >= 400:
                raise UpstreamError(
                    f"Image host returned HTTP {response.status_code}"
                )
            # Redirects are re-validated: a public URL may bounce to 127.0.0.1.
            await validate_image_url(str(response.url), settings)
            content_type = (
                response.headers.get("content-type", "application/octet-stream")
                .split(";")[0]
                .strip()
                .lower()
            )
            if not content_type.startswith("image/"):
                raise UpstreamError(
                    f"Upstream did not return an image (content-type: {content_type})"
                )
            declared = response.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > limit:
                raise UpstreamError("Remote image is larger than the configured limit")
            chunks: list[bytes] = []
            total = 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > limit:
                    raise UpstreamError(
                        "Remote image is larger than the configured limit"
                    )
                chunks.append(chunk)
    except httpx.HTTPError as exc:
        raise UpstreamError(f"Could not fetch image: {type(exc).__name__}") from exc

    if not chunks:
        raise UpstreamError("Upstream returned an empty image")
    return b"".join(chunks), content_type


def image_dimensions(payload: bytes) -> tuple[int | None, int | None]:
    """Return ``(width, height)`` of an encoded image, or ``(None, None)``."""
    try:
        with Image.open(BytesIO(payload)) as image:
            return int(image.width), int(image.height)
    except (UnidentifiedImageError, OSError, ValueError):
        return None, None


def reencode_webp(payload: bytes, width: int, quality: int | None = None) -> bytes:
    """Downscale to ``width`` and re-encode as WebP.

    Raises:
        UpstreamError: the payload is not a decodable image.
    """
    if width <= 0:
        raise BadRequestError("'w' must be a positive integer")
    try:
        with Image.open(BytesIO(payload)) as image:
            image.load()
            from PIL import ImageOps

            transposed = ImageOps.exif_transpose(image)
            resized = (
                transposed.resize(
                    (width, max(1, round(transposed.height * width / transposed.width))),
                    Image.Resampling.LANCZOS,
                )
                if transposed.width > width
                else transposed
            )
            buffer = BytesIO()
            resized.convert("RGB").save(
                buffer,
                format="WEBP",
                quality=quality or 82,
                method=4,
            )
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise UpstreamError("Upstream payload is not a decodable image") from exc
    return buffer.getvalue()
