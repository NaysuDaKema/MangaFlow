"""Shared fixtures: synthetic manga page, temp cache, HTTP client."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from worker.cache import DiskCache  # noqa: E402

PAGE_SIZE = (800, 1200)

#: ``(x, y, w, h)`` of the speech balloons on the synthetic page.
BUBBLES: tuple[tuple[int, int, int, int], ...] = (
    (60, 80, 300, 180),
    (420, 200, 340, 150),
    (90, 520, 320, 200),
    (430, 760, 330, 170),
)

#: Pseudo-lettering used inside the balloons (3 lines each).
PSEUDO_LINES = ("wa ta shi wa", "ma nn ga no", "te ki de su")

#: A dark panel with no lettering -- the detector must not report it as text.
PANEL = (40, 950, 760, 1150)


def pseudo_font(size: int = 15) -> ImageFont.ImageFont:
    """A scalable Pillow font (no host fonts required)."""
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # pragma: no cover - Pillow < 10.1
        return ImageFont.load_default()


def make_synthetic_page(
    size: tuple[int, int] = PAGE_SIZE,
    *,
    bubbles: tuple[tuple[int, int, int, int], ...] = BUBBLES,
    lines: tuple[str, ...] = PSEUDO_LINES,
) -> Image.Image:
    """White page with dark rounded balloons holding pseudo-lettering."""
    image = Image.new("RGB", size, (255, 255, 255))
    draw = ImageDraw.Draw(image)
    font = pseudo_font(15)
    for bx, by, bw, bh in bubbles:
        draw.rounded_rectangle([bx, by, bx + bw, by + bh], radius=18, outline=(40, 40, 40), width=3)
        for index, line in enumerate(lines):
            draw.text((bx + 22, by + 24 + index * 22), line, font=font, fill=(20, 20, 20))
    draw.rectangle(list(PANEL), fill=(25, 25, 30))
    return image


def png_bytes(image: Image.Image) -> bytes:
    import io

    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture()
def synthetic_page() -> Image.Image:
    return make_synthetic_page()


@pytest.fixture()
def synthetic_png(synthetic_page: Image.Image) -> bytes:
    return png_bytes(synthetic_page)


@pytest.fixture()
def tmp_cache(tmp_path: Path) -> DiskCache:
    return DiskCache(tmp_path / "cache", ttl_seconds=3600, max_bytes=64 * 1024 * 1024)


@pytest.fixture()
def api_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Environment for the API tests (isolated cache, offline echo engine)."""
    from worker.config import get_settings

    values = {
        "MANGAFLOW_CACHE_DIR": str(tmp_path / "cache"),
        "MANGAFLOW_CACHE_TTL_SECONDS": "3600",
        "MANGAFLOW_MT_ENGINE": "echo",
        "MANGAFLOW_DEVICE": "cpu",
        "MANGAFLOW_DETECTOR_MODE": "lite",
        "MANGAFLOW_OCR_JA_BACKEND": "stub",
        "MANGAFLOW_OCR_CJK_BACKEND": "stub",
        "MANGAFLOW_FONT_PATH": "fonts/NotoSans-Regular.ttf",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    yield values
    get_settings.cache_clear()


@pytest.fixture()
def client(api_env: dict[str, str]):
    """FastAPI test client with the worker configured for a laptop install."""
    from fastapi.testclient import TestClient

    from worker.main import app

    with TestClient(app) as test_client:
        yield test_client
