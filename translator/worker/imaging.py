"""Image fetch / decode / normalise / encode helpers.

Everything here is Pillow + numpy.  HTTP is optional: ``httpx`` is used when it
is importable, otherwise we fall back to ``urllib.request`` on a worker thread
so image download still works in a bare environment.
"""

from __future__ import annotations

import base64
import binascii
import io
import ipaddress
import logging
import socket
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import numpy as np
from PIL import Image, ImageFile, ImageOps, UnidentifiedImageError

ImageFile.LOAD_TRUNCATED_IMAGES = True
Image.MAX_IMAGE_PIXELS = 200_000_000

log = logging.getLogger("mangaflow.worker.imaging")

DEFAULT_USER_AGENT = "MangaFlow-Translator/1.0 (+self-hosted)"

IMAGE_MIME_BY_FORMAT = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
    "BMP": "image/bmp",
    "GIF": "image/gif",
    "TIFF": "image/tiff",
}


class ImageError(ValueError):
    """Raised when an image cannot be fetched, decoded or encoded."""


@dataclass(frozen=True)
class PreparedImage:
    """A decoded page plus the scale applied to it."""

    image: Image.Image
    scale: float
    original_width: int
    original_height: int

    @property
    def resized(self) -> bool:
        return abs(self.scale - 1.0) > 1e-9


# --------------------------------------------------------------------------
# base64 / bytes
# --------------------------------------------------------------------------
def strip_base64_prefix(value: str) -> str:
    text = value.strip()
    if text.startswith("data:"):
        _, _, text = text.partition(",")
    return "".join(text.split())


def decode_base64(value: str | bytes) -> bytes:
    """Decode base64 (tolerating data-URL prefixes and missing padding)."""
    if isinstance(value, bytes):
        raw = value
    else:
        raw = strip_base64_prefix(value).encode("ascii", "ignore")
    padding = (-len(raw)) % 4
    if padding:
        raw += b"=" * padding
    try:
        return base64.b64decode(raw, validate=False)
    except (binascii.Error, ValueError) as exc:  # pragma: no cover - defensive
        raise ImageError(f"invalid base64 image data: {exc}") from exc


def encode_png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=False)
    return buffer.getvalue()


def image_to_base64(image: Image.Image, fmt: str = "PNG") -> str:
    buffer = io.BytesIO()
    image.save(buffer, format=fmt)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def bytes_to_base64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def detect_mime(data: bytes) -> str:
    try:
        with Image.open(io.BytesIO(data)) as probe:
            return IMAGE_MIME_BY_FORMAT.get(probe.format or "", "application/octet-stream")
    except Exception:  # pragma: no cover - defensive
        return "application/octet-stream"


# --------------------------------------------------------------------------
# decode / normalise
# --------------------------------------------------------------------------
def ensure_rgb(image: Image.Image) -> Image.Image:
    if image.mode == "RGB":
        return image
    if image.mode in ("RGBA", "LA", "P"):
        rgba = image.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(background, rgba).convert("RGB")
    return image.convert("RGB")


def decode_image(data: bytes) -> Image.Image:
    """Decode bytes to an upright RGB image (honours EXIF orientation)."""
    if not data:
        raise ImageError("empty image payload")
    try:
        with Image.open(io.BytesIO(data)) as opened:
            opened.load()
            upright = ImageOps.exif_transpose(opened)
            return ensure_rgb(upright)
    except UnidentifiedImageError as exc:
        raise ImageError("unsupported or corrupt image data") from exc
    except OSError as exc:
        raise ImageError(f"could not decode image: {exc}") from exc


def prepare_image(image: Image.Image, max_side: int = 0) -> PreparedImage:
    """Normalise a page: RGB, optionally downscaled to ``max_side``.

    The returned ``scale`` lets the caller map detection coordinates back to the
    original pixels (the API contract always reports original-image pixels).
    """
    rgb = ensure_rgb(image)
    width, height = rgb.size
    scale = 1.0
    if max_side and max(width, height) > max_side > 0:
        scale = max_side / float(max(width, height))
        new_size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
        rgb = rgb.resize(new_size, Image.LANCZOS)
    return PreparedImage(image=rgb, scale=scale, original_width=width, original_height=height)


def region_mean_luminance(image: Image.Image, box: tuple[int, int, int, int]) -> float:
    """Average luminance of the region (used for auto text colour)."""
    x0, y0, x1, y1 = _clamp_box(box, image.size)
    if x1 <= x0 or y1 <= y0:
        return 255.0
    crop = np.asarray(image.convert("L").crop((x0, y0, x1, y1)), dtype=np.float32)
    return float(crop.mean())


def _clamp_box(box: tuple[int, int, int, int], size: tuple[int, int]) -> tuple[int, int, int, int]:
    width, height = size
    x0, y0, x1, y1 = box
    x0 = max(0, min(int(x0), width))
    x1 = max(0, min(int(x1), width))
    y0 = max(0, min(int(y0), height))
    y1 = max(0, min(int(y1), height))
    return x0, y0, x1, y1


# --------------------------------------------------------------------------
# SSRF guard + download
# --------------------------------------------------------------------------
def _is_private_host(host: str) -> bool:
    lowered = host.strip().strip("[]").lower()
    if lowered in {"localhost", "localhost.localdomain"} or lowered.endswith(".local"):
        return True
    try:
        return ipaddress.ip_address(lowered).is_private or ipaddress.ip_address(lowered).is_loopback
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(lowered, None)
    except socket.gaierror:
        return False
    for info in infos:
        try:
            address = ipaddress.ip_address(info[4][0])
        except ValueError:  # pragma: no cover - defensive
            continue
        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_reserved
            or address.is_multicast
            or address.is_unspecified
        ):
            return True
    return False


def validate_remote_url(url: str, *, allow_private: bool = False) -> str:
    """Validate an image URL (``http``/``https`` only, SSRF guard)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ImageError(f"unsupported URL scheme: {parsed.scheme or '(none)'}")
    if not parsed.hostname:
        raise ImageError("image_url has no host")
    if not allow_private and _is_private_host(parsed.hostname):
        raise ImageError(
            "refusing to fetch a private/loopback host (set MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS=true to allow it)"
        )
    return url


def _http_get(
    url: str,
    *,
    timeout: float,
    max_bytes: int,
    user_agent: str = DEFAULT_USER_AGENT,
    headers: dict[str, str] | None = None,
) -> tuple[bytes, str]:
    merged = {"User-Agent": user_agent, "Accept": "image/*,*/*;q=0.8"}
    if headers:
        merged.update(headers)
    try:
        import httpx
    except ModuleNotFoundError:
        return _http_get_urllib(url, timeout=timeout, max_bytes=max_bytes, headers=merged)
    with (
        httpx.Client(timeout=timeout, follow_redirects=True) as client,
        client.stream("GET", url, headers=merged) as response,
    ):
        if response.status_code >= 400:
            raise ImageError(f"upstream returned HTTP {response.status_code}")
        content_type = response.headers.get("content-type", "")
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_bytes():
            total += len(chunk)
            if total > max_bytes:
                raise ImageError(f"image too large: exceeds the {max_bytes} byte limit")
            chunks.append(chunk)
    return b"".join(chunks), content_type


def _http_get_urllib(url: str, *, timeout: float, max_bytes: int, headers: dict[str, str]) -> tuple[bytes, str]:
    import urllib.request

    # urlopen is safe here: validate_remote_url() only lets http/https through.
    request = urllib.request.Request(url, headers=headers)  # noqa: S310
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        content_type = response.headers.get("Content-Type", "")
        data = response.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ImageError(f"image too large: exceeds the {max_bytes} byte limit")
    return data, content_type


def fetch_bytes(
    url: str,
    *,
    timeout: float = 30.0,
    max_bytes: int = 32 * 1024 * 1024,
    allow_private: bool = False,
    user_agent: str = DEFAULT_USER_AGENT,
    headers: dict[str, str] | None = None,
) -> tuple[bytes, str]:
    """Download ``url`` with the SSRF guard applied."""
    validate_remote_url(url, allow_private=allow_private)
    try:
        return _http_get(url, timeout=timeout, max_bytes=max_bytes, user_agent=user_agent, headers=headers)
    except ImageError:
        raise
    except Exception as exc:  # network errors -> 400 for the caller
        raise ImageError(f"could not fetch image_url: {type(exc).__name__}: {exc}") from exc


def fetch_image(
    url: str,
    *,
    timeout: float = 30.0,
    max_bytes: int = 32 * 1024 * 1024,
    allow_private: bool = False,
    user_agent: str = DEFAULT_USER_AGENT,
) -> Image.Image:
    data, _ = fetch_bytes(
        url,
        timeout=timeout,
        max_bytes=max_bytes,
        allow_private=allow_private,
        user_agent=user_agent,
    )
    return decode_image(data)


def image_from_payload(
    *,
    image_url: str | None = None,
    image_base64: str | None = None,
    raw: bytes | None = None,
    timeout: float = 30.0,
    max_bytes: int = 32 * 1024 * 1024,
    allow_private: bool = False,
    user_agent: str = DEFAULT_USER_AGENT,
) -> tuple[bytes, Image.Image]:
    """Resolve exactly one image source into ``(bytes, image)``."""
    provided = [
        name for name, value in (("image_url", image_url), ("image_base64", image_base64), ("file", raw)) if value
    ]
    if not provided:
        raise ImageError("no image provided: supply image_url, image_base64 or a multipart file field")
    if len(provided) > 1:
        raise ImageError(f"provide exactly one image source, got: {', '.join(provided)}")
    if image_url:
        data, _ = fetch_bytes(
            image_url,
            timeout=timeout,
            max_bytes=max_bytes,
            allow_private=allow_private,
            user_agent=user_agent,
        )
        return data, decode_image(data)
    data = raw if raw is not None else decode_base64(image_base64 or "")
    if len(data) > max_bytes:
        raise ImageError(f"image too large: exceeds the {max_bytes} byte limit")
    return data, decode_image(data)


def block_mask_to_bool(mask: Image.Image) -> Any:  # pragma: no cover - convenience
    return np.asarray(mask.convert("L"), dtype=np.uint8) > 127


__all__ = [
    "DEFAULT_USER_AGENT",
    "ImageError",
    "PreparedImage",
    "bytes_to_base64",
    "decode_base64",
    "decode_image",
    "detect_mime",
    "encode_png",
    "ensure_rgb",
    "fetch_bytes",
    "fetch_image",
    "image_from_payload",
    "image_to_base64",
    "prepare_image",
    "region_mean_luminance",
    "strip_base64_prefix",
    "validate_remote_url",
]
