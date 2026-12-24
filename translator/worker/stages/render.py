"""Erase + typeset stage -- the visual core.

For every block:

1. build a mask from the polygon (feathered with a Gaussian blur),
2. sample the dominant local background colour (median of the pixels in a ring
   just outside the mask) and fill the mask with it -- ``Image.composite``
   blends a solid fill through the feathered mask, so the original lettering
   disappears without visible seams,
3. binary-search the largest font size that fits ``bbox`` minus padding, with
   greedy word wrapping, syllable-aware hyphenation for long Russian words and a
   hard 9 px floor,
4. pick black or white ink from the luminance of the erased region, centre the
   text vertically and align per line (tall blocks centred, wide blocks left),
5. draw through an RGBA overlay so rotated blocks can be rotated back with
   ``Image.rotate`` before compositing.

Guard rails: padding shrinks before the font goes below ``min_font``, text is
truncated with ``…`` (plus a warning) when it still cannot fit, and the drawn
box is always clamped inside the block.

``render_mode``: ``replace`` (default) erases the original text, ``overlay``
keeps it and draws a translucent panel + translation on top (safe fallback).

Erasing is delegated to :mod:`worker.inpaint` (D-06): ``opencv`` Telea by
default, LaMa/diffusion only when their weights and a GPU are really there,
``overlay`` as the always-available last resort.  A missing model is never an
error -- it degrades to the next mode and adds a warning.
"""

from __future__ import annotations

import logging
import math
import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from .. import inpaint
from .detect import Block

log = logging.getLogger("mangaflow.worker.stages.render")

_ROOT = Path(__file__).resolve().parents[2]
FONT_SEARCH_ROOT = _ROOT / "fonts"

MIN_FONT_SIZE = 9
MAX_FONT_SIZE = 200
DEFAULT_LINE_SPACING = 1.12
DEFAULT_PADDING_RATIO = 0.10
DEFAULT_FEATHER = 3
#: Erase-mask expansion as a fraction of the lettering box, capped in pixels.
DEFAULT_MASK_EXPAND_RATIO = 0.15
MAX_MASK_EXPAND_PX = 6.0
ELLIPSIS = "…"

RENDER_MODES = ("replace", "overlay")

_RU_VOWELS = set("аеёиоуыэюяАЕЁИОУЫЭЮЯ")

#: Platform fallbacks, in order of preference.
_PLATFORM_FONT_CANDIDATES: tuple[str, ...] = (
    r"C:\Windows\Fonts\NotoSans-Regular.ttf",
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\verdana.ttf",
    r"C:\Windows\Fonts\tahoma.ttf",
    r"C:\Windows\Fonts\calibri.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/Library/Fonts/Arial.ttf",
)

#: Names resolved by fontconfig / the system font path.
_NAMED_FONT_CANDIDATES: tuple[str, ...] = ("DejaVuSans.ttf", "NotoSans-Regular.ttf", "Arial.ttf", "arial.ttf")


class FontResolutionError(RuntimeError):
    """Raised when no Cyrillic-capable TTF could be found."""


@dataclass
class TextLayout:
    """A fitted text block."""

    lines: list[str] = field(default_factory=list)
    font_size: int = 0
    width: int = 0
    height: int = 0
    line_gap: int = 0
    truncated: bool = False
    font_path: str = ""
    box_w: int = 0
    box_h: int = 0

    @property
    def ok(self) -> bool:
        return bool(self.lines) and self.font_size > 0


@dataclass
class RenderResult:
    image: Image.Image
    blocks: list[Block]
    warnings: list[str] = field(default_factory=list)
    font_sizes: list[int] = field(default_factory=list)
    drawn: dict[int, tuple[int, int, int, int]] = field(default_factory=dict)
    rendered_blocks: int = 0
    font_path: str = ""
    #: Effective inpainting configuration (D-06), for warnings/health/debugging.
    inpaint: dict[str, object] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# font resolution
# ---------------------------------------------------------------------------
def font_candidates(font_path: str | os.PathLike[str] | None = None) -> list[str]:
    """Every font we would consider, best first."""
    candidates: list[str] = []

    def add(value: str | os.PathLike[str] | None) -> None:
        if not value:
            return
        text = str(value)
        if text not in candidates:
            candidates.append(text)

    add(font_path)
    add(os.environ.get("MANGAFLOW_FONT_PATH"))
    if FONT_SEARCH_ROOT.is_dir():
        for pattern in ("*.ttf", "*.otf", "*.ttc"):
            for path in sorted(FONT_SEARCH_ROOT.glob(pattern)):
                add(path)
    try:  # pragma: no cover - optional dependency
        import matplotlib

        add(Path(matplotlib.get_data_path()) / "fonts" / "ttf" / "DejaVuSans.ttf")
    except Exception:
        pass
    try:  # Pillow >= 10 ships no fonts, older wheels do
        import PIL

        add(Path(PIL.__file__).resolve().parent / "fonts" / "DejaVuSans.ttf")
    except Exception:  # pragma: no cover - defensive
        pass
    for path in _PLATFORM_FONT_CANDIDATES:
        add(path)
    for name in _NAMED_FONT_CANDIDATES:
        add(name)
    return candidates


def _resolve_candidate(candidate: str) -> str | None:
    """Return a usable font argument (existing path or system font name)."""
    if candidate in _NAMED_FONT_CANDIDATES:
        return candidate
    path = Path(candidate).expanduser()
    if not path.is_absolute():
        path = (_ROOT / path).resolve()
    return str(path) if path.is_file() else None


def supports_cyrillic(candidate: str, *, probe: str = "Я") -> bool:
    """True when the font really has Cyrillic glyphs (not a .notdef box)."""
    try:
        font = ImageFont.truetype(candidate, 24)
    except Exception:
        return False
    try:
        rendered = _render_probe(font, probe)
        if rendered is None:
            return False
        # Compare against a code point no font defines: identical output means
        # the Cyrillic character fell back to the .notdef glyph.
        fallback = _render_probe(font, "\ue000")
        return rendered != fallback
    except Exception:  # pragma: no cover - defensive
        return False


def _render_probe(font: ImageFont.FreeTypeFont, char: str) -> bytes | None:
    image = Image.new("L", (48, 48), 0)
    ImageDraw.Draw(image).text((4, 4), char, font=font, fill=255)
    if image.getbbox() is None:
        return None if char != "\ue000" else b""
    return image.tobytes()


@lru_cache(maxsize=8)
def resolved_font_path(font_path: str | None = None) -> str:
    """First Cyrillic-capable font, or raise :class:`FontResolutionError`."""
    tried: list[str] = []
    for candidate in font_candidates(font_path):
        resolved = _resolve_candidate(candidate)
        if not resolved:
            continue
        tried.append(resolved)
        if supports_cyrillic(resolved):
            log.info("render: font=%s", resolved)
            return resolved
    raise FontResolutionError(
        "no Cyrillic-capable TTF found. Drop a font such as NotoSans-Regular.ttf or DejaVuSans.ttf "
        f"into {FONT_SEARCH_ROOT} and/or set MANGAFLOW_FONT_PATH. Tried: {', '.join(tried[:12]) or '(nothing)'}"
    )


@lru_cache(maxsize=128)
def _load_font_cached(candidate: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(candidate, size)


def load_font(size: int, font_path: str | None = None) -> ImageFont.FreeTypeFont:
    """Load the resolved Cyrillic font at ``size`` px."""
    return _load_font_cached(resolved_font_path(font_path), max(1, int(size)))


def list_available_fonts() -> list[str]:
    """Font file names reported by ``GET /health``."""
    names: list[str] = []
    if FONT_SEARCH_ROOT.is_dir():
        for pattern in ("*.ttf", "*.otf", "*.ttc"):
            for path in sorted(FONT_SEARCH_ROOT.glob(pattern)):
                if path.name not in names:
                    names.append(path.name)
    try:
        resolved = resolved_font_path()
    except FontResolutionError:
        return names
    name = Path(resolved).name if os.path.sep in resolved or "/" in resolved else resolved
    if name not in names:
        names.append(name)
    return names


# ---------------------------------------------------------------------------
# measurement / wrapping / fitting
# ---------------------------------------------------------------------------
def _measure(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont) -> tuple[int, int, int]:
    """``(width, height, top_offset)`` of a text line via ``textbbox``."""
    if not text:
        return 0, 0, 0
    x0, y0, x1, y1 = draw.textbbox((0, 0), text, font=font)
    return max(0, x1 - x0), max(0, y1 - y0), y0


def hyphenate_word(
    word: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    draw: ImageDraw.ImageDraw,
) -> list[str]:
    """Split an over-long word, preferring Russian syllable boundaries."""
    parts: list[str] = []
    rest = word
    guard = 0
    while rest and guard < 200:
        guard += 1
        if _measure(draw, rest, font)[0] <= max_width:
            parts.append(rest)
            break
        limit = 0
        for index in range(2, len(rest) + 1):
            if _measure(draw, rest[:index] + "-", font)[0] <= max_width:
                limit = index
            else:
                break
        if limit <= 1:
            parts.append(rest[0] + "-")
            rest = rest[1:]
            continue
        cut = _prefer_syllable(rest, limit)
        parts.append(rest[:cut] + "-")
        rest = rest[cut:]
    return parts or [word]


def _prefer_syllable(word: str, limit: int) -> int:
    """Pull the break point back to just after a vowel when possible."""
    if len(word) - limit == 1 and limit > 2:
        limit -= 1  # never leave a one-letter orphan on the next line
    for cut in range(limit, max(1, limit - 4), -1):
        if cut < len(word) and word[cut - 1] in _RU_VOWELS:
            return cut
    return limit


def wrap_text(
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    draw: ImageDraw.ImageDraw,
    *,
    hyphenate: bool = True,
) -> list[str]:
    """Greedy word wrapping that respects word boundaries."""
    lines: list[str] = []
    for paragraph in str(text).split("\n"):
        words = paragraph.split()
        if not words:
            continue
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if _measure(draw, candidate, font)[0] <= max_width:
                current = candidate
                continue
            if current:
                lines.append(current)
                current = ""
            if _measure(draw, word, font)[0] <= max_width:
                current = word
                continue
            if hyphenate:
                parts = hyphenate_word(word, font, max_width, draw)
                lines.extend(parts[:-1])
                current = parts[-1]
            else:
                current = word
        if current:
            lines.append(current)
    return lines


def _layout_for_size(
    text: str,
    size: int,
    box_w: int,
    box_h: int,
    font_path: str | None,
    line_spacing: float,
    draw: ImageDraw.ImageDraw,
) -> TextLayout | None:
    try:
        font = load_font(size, font_path)
    except FontResolutionError:
        raise
    lines = wrap_text(text, font, box_w, draw)
    if not lines:
        return None
    metrics = [_measure(draw, line, font) for line in lines]
    width = max(item[0] for item in metrics)
    gap = max(0, int(round(size * (line_spacing - 1.0))))
    height = sum(item[1] for item in metrics) + gap * (len(lines) - 1)
    if width > box_w or height > box_h:
        return None
    return TextLayout(
        lines=lines,
        font_size=size,
        width=width,
        height=height,
        line_gap=gap,
        font_path=str(font.path) if getattr(font, "path", None) else "",
        box_w=box_w,
        box_h=box_h,
    )


def fit_text(
    text: str,
    box_w: int,
    box_h: int,
    *,
    font_path: str | None = None,
    min_size: int = MIN_FONT_SIZE,
    max_size: int | None = None,
    line_spacing: float = DEFAULT_LINE_SPACING,
    allow_truncate: bool = True,
) -> TextLayout:
    """Largest font size whose wrapped text fits ``box_w`` x ``box_h``.

    Binary search over the size, then (optionally) word-wise truncation with an
    ellipsis when nothing fits at ``min_size``.
    """
    text = str(text or "").strip()
    box_w = max(1, int(box_w))
    box_h = max(1, int(box_h))
    min_size = max(1, int(min_size))
    upper = int(max_size or min(MAX_FONT_SIZE, max(min_size, box_h)))
    draw = ImageDraw.Draw(Image.new("L", (1, 1)))
    if not text:
        return TextLayout(box_w=box_w, box_h=box_h)

    best: TextLayout | None = None
    low, high = min_size, max(min_size, upper)
    while low <= high:
        midpoint = (low + high) // 2
        candidate = _layout_for_size(text, midpoint, box_w, box_h, font_path, line_spacing, draw)
        if candidate is None:
            high = midpoint - 1
        else:
            best = candidate
            low = midpoint + 1
    if best is not None:
        return best

    if not allow_truncate:
        return TextLayout(box_w=box_w, box_h=box_h, truncated=True)

    words = text.split()
    while words:
        words.pop()
        candidate = " ".join(words) + ELLIPSIS
        layout = _layout_for_size(candidate, min_size, box_w, box_h, font_path, line_spacing, draw)
        if layout is not None:
            layout.truncated = True
            return layout
    layout = TextLayout(box_w=box_w, box_h=box_h, truncated=True)
    return layout


# ---------------------------------------------------------------------------
# mask + inpainting
# ---------------------------------------------------------------------------
def expand_polygon(
    points: Sequence[Sequence[float]],
    amount: float,
) -> list[tuple[float, float]]:
    """Push polygon vertices outwards from the centroid by ``amount`` px."""
    pts = [(float(px), float(py)) for px, py in points]
    if not pts or amount == 0:
        return pts
    cx = sum(item[0] for item in pts) / len(pts)
    cy = sum(item[1] for item in pts) / len(pts)
    out: list[tuple[float, float]] = []
    for px, py in pts:
        dx, dy = px - cx, py - cy
        distance = math.hypot(dx, dy) or 1.0
        out.append((px + dx / distance * amount, py + dy / distance * amount))
    return out


def block_mask(
    size: tuple[int, int],
    block: Block,
    *,
    expand: float = 0.0,
    polygon: Sequence[Sequence[float]] | None = None,
) -> Image.Image:
    """Binary ``L`` mask of the block (optionally expanded)."""
    points = polygon if polygon is not None else block.ensure_polygon()
    if not points:
        x0, y0, x1, y1 = block.xyxy
        points = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    expanded = expand_polygon(points, expand)
    if len(expanded) >= 3:
        draw.polygon(expanded, fill=255)
    else:  # pragma: no cover - degenerate polygon
        x0, y0, x1, y1 = block.xyxy
        draw.rectangle([x0, y0, x1, y1], fill=255)
    return mask


def mask_ring(mask: Image.Image, ring: int = 4) -> np.ndarray:
    """Boolean array of the pixels just outside ``mask``."""
    binary = mask.point(lambda value: 255 if value > 127 else 0)
    dilated = binary.filter(ImageFilter.MaxFilter(2 * max(1, int(ring)) + 1))
    inside = np.asarray(binary, dtype=np.uint8) > 127
    outside = np.asarray(dilated, dtype=np.uint8) > 127
    return outside & ~inside


def dominant_border_color(
    image: Image.Image,
    mask: Image.Image,
    *,
    ring: int = 4,
    min_pixels: int = 24,
) -> tuple[int, int, int]:
    """Median colour of the pixels ringing the mask (the local background)."""
    region, local_mask = _masked_region(image, mask, pad=3 * max(1, ring) + 2)
    for attempt in range(3):
        ring_mask = mask_ring(local_mask, ring * (attempt + 1))
        count = int(ring_mask.sum())
        if count >= min_pixels:
            pixels = np.asarray(region, dtype=np.uint8)[ring_mask]
            median = np.median(pixels, axis=0)
            return (int(median[0]), int(median[1]), int(median[2]))
    flat = np.asarray(region, dtype=np.uint8).reshape(-1, 3)
    median = np.median(flat, axis=0)
    return (int(median[0]), int(median[1]), int(median[2]))


def _masked_region(
    image: Image.Image,
    mask: Image.Image,
    *,
    pad: int = 12,
) -> tuple[Image.Image, Image.Image]:
    """Crop ``image``/``mask`` to the mask bbox plus ``pad`` (keeps ops cheap)."""
    width, height = image.size
    box = mask.getbbox() or (0, 0, width, height)
    crop = (
        max(0, box[0] - pad),
        max(0, box[1] - pad),
        min(width, box[2] + pad),
        min(height, box[3] + pad),
    )
    if crop[2] <= crop[0] or crop[3] <= crop[1]:  # pragma: no cover - degenerate
        crop = (0, 0, width, height)
    return image.convert("RGB").crop(crop), mask.crop(crop)


def erase_block(
    image: Image.Image,
    mask: Image.Image,
    color: tuple[int, int, int],
    *,
    feather: int = DEFAULT_FEATHER,
) -> Image.Image:
    """Fill the masked area with ``color``, feathering the mask edges.

    The blurred mask is combined with the hard mask (``lighter``) so the inside
    of the block is *fully* opaque: blurring alone would leave a thin or narrow
    mask translucent, which shows up as a grey ghost of the original lettering.
    """
    if mask.getbbox() is None:
        return image
    pad = 3 * max(0, int(feather)) + 2
    region, local_mask = _masked_region(image, mask, pad=pad)
    soft = local_mask
    if feather > 0:
        soft = ImageChops.lighter(local_mask, local_mask.filter(ImageFilter.GaussianBlur(feather)))
    patched = Image.composite(Image.new("RGB", region.size, color), region, soft)
    out = image.copy()
    box = mask.getbbox() or (0, 0, image.width, image.height)
    origin = (max(0, box[0] - pad), max(0, box[1] - pad))
    out.paste(patched, origin)
    return out


def luminance(color: Sequence[int]) -> float:
    channels = list(color)[:3]
    channels.extend([0] * (3 - len(channels)))
    red, green, blue = channels
    return 0.299 * red + 0.587 * green + 0.114 * blue


def contrast_color(background: Sequence[int]) -> tuple[int, int, int]:
    """Black on light backgrounds, white on dark ones."""
    return (255, 255, 255) if luminance(background) < 140 else (0, 0, 0)


# ---------------------------------------------------------------------------
# drawing
# ---------------------------------------------------------------------------
def _draw_layout(
    draw: ImageDraw.ImageDraw,
    layout: TextLayout,
    origin: tuple[int, int],
    color: tuple[int, int, int],
    *,
    align: str,
    font_path: str | None = None,
) -> tuple[int, int, int, int]:
    """Draw already-fitted lines; returns the ink bounding box ``(x0,y0,x1,y1)``."""
    font = load_font(layout.font_size, font_path)
    x0, y0 = origin
    cursor = y0
    ink_x0, ink_y0, ink_x1, ink_y1 = x0, y0, x0, y0
    for line in layout.lines:
        width, height, top = _measure(draw, line, font)
        if align == "center":
            x = x0 + max(0, (layout.box_w - width) // 2)
        else:
            x = x0
        draw.text((x, cursor - top), line, font=font, fill=color)
        ink_x0 = min(ink_x0, x)
        ink_x1 = max(ink_x1, x + width)
        ink_y0 = min(ink_y0, cursor)
        ink_y1 = max(ink_y1, cursor + height)
        cursor += height + layout.line_gap
    return ink_x0, ink_y0, ink_x1, ink_y1


def render_block(
    overlay: Image.Image,
    block: Block,
    *,
    font_path: str | None = None,
    min_font: int = MIN_FONT_SIZE,
    padding_ratio: float = DEFAULT_PADDING_RATIO,
    line_spacing: float = DEFAULT_LINE_SPACING,
    warnings: list[str] | None = None,
) -> tuple[int | None, tuple[int, int, int, int] | None]:
    """Typeset one block onto a transparent RGBA ``overlay``.

    Returns ``(font_size, drawn_box)``.
    """
    warnings = warnings if warnings is not None else []
    text = (block.translated_text or "").strip()
    if not text:
        return None, None

    x0, y0, box_w, box_h = block.bbox
    if box_w < 3 or box_h < 3:
        warnings.append(f"render: block {block.id} is too small to typeset; skipped")
        return None, None

    layout: TextLayout | None = None
    for ratio in (padding_ratio, padding_ratio * 0.5, padding_ratio * 0.25, 0.0):
        pad = min(int(round(ratio * min(box_w, box_h))), max(0, min(box_w, box_h) // 2 - 1))
        inner_w = max(3, box_w - 2 * pad)
        inner_h = max(3, box_h - 2 * pad)
        candidate = fit_text(
            text,
            inner_w,
            inner_h,
            font_path=font_path,
            min_size=min_font,
            line_spacing=line_spacing,
        )
        if candidate.lines and not candidate.truncated:
            layout = candidate
            break
        if layout is None or (
            candidate.lines and (candidate.font_size, len(candidate.lines)) > (layout.font_size, len(layout.lines))
        ):
            layout = candidate
    if layout is None or not layout.lines:
        warnings.append(f"render: '{text[:24]}…' does not fit block {block.id} even at {min_font}px; skipped")
        return None, None
    if layout.truncated:
        warnings.append(
            f"render: translation for block {block.id} did not fit at {layout.font_size}px; truncated with {ELLIPSIS}"
        )

    pad_x = max(0, (box_w - layout.box_w) // 2)
    pad_y = max(0, (box_h - layout.box_h) // 2)
    origin = (x0 + pad_x, y0 + pad_y)

    angle = float(block.angle or 0.0)
    if abs(angle) >= 0.5:
        tile = Image.new("RGBA", (layout.box_w + 4, layout.box_h + 4), (0, 0, 0, 0))
        draw = ImageDraw.Draw(tile)
        _draw_layout(
            draw,
            layout,
            (2, 2),
            _ink_color(block),
            align=_alignment(layout),
            font_path=font_path,
        )
        rotated = tile.rotate(angle, expand=True, resample=Image.BICUBIC)
        centre_x = x0 + box_w / 2.0
        centre_y = y0 + box_h / 2.0
        dest = (
            int(round(centre_x - rotated.width / 2.0)),
            int(round(centre_y - rotated.height / 2.0)),
        )
        dest = (
            min(max(dest[0], x0), max(x0, x0 + box_w - rotated.width)),
            min(max(dest[1], y0), max(y0, y0 + box_h - rotated.height)),
        )
        overlay.paste(rotated, dest, rotated)
        drawn = (
            max(x0, dest[0]),
            max(y0, dest[1]),
            min(x0 + box_w, dest[0] + rotated.width),
            min(y0 + box_h, dest[1] + rotated.height),
        )
        return layout.font_size, drawn

    draw = ImageDraw.Draw(overlay)
    ink = _draw_layout(
        draw,
        layout,
        origin,
        _ink_color(block),
        align=_alignment(layout),
        font_path=font_path,
    )
    drawn = (
        max(x0, ink[0]),
        max(y0, ink[1]),
        min(x0 + box_w, max(ink[2], ink[0] + 1)),
        min(y0 + box_h, max(ink[3], ink[1] + 1)),
    )
    return layout.font_size, drawn


def _alignment(layout: TextLayout) -> str:
    """Tall blocks are centred, wide blocks are left aligned."""
    return "center" if layout.box_h > layout.box_w else "left"


def _ink_color(block: Block) -> tuple[int, int, int]:
    color = getattr(block, "ink_color", None)
    if color:
        return tuple(int(value) for value in color)  # type: ignore[return-value]
    return (0, 0, 0)


# ---------------------------------------------------------------------------
# page entry point
# ---------------------------------------------------------------------------
def render_page(
    image: Image.Image,
    blocks: Iterable[Block],
    *,
    mode: str = "replace",
    font_path: str | None = None,
    min_font: int = MIN_FONT_SIZE,
    padding_ratio: float = DEFAULT_PADDING_RATIO,
    feather: int = DEFAULT_FEATHER,
    expand_ratio: float = DEFAULT_MASK_EXPAND_RATIO,
    line_spacing: float = DEFAULT_LINE_SPACING,
    inpaint_mode: str = "opencv",
    inpaint_plan: inpaint.InpaintPlan | None = None,
    inpaint_radius: int = inpaint.DEFAULT_LAMA_RADIUS,
    warnings: list[str] | None = None,
) -> RenderResult:
    """Erase + typeset every translated block; returns the rendered page."""
    warnings = warnings if warnings is not None else []
    resolved_mode = (mode or "replace").strip().lower()
    if resolved_mode not in RENDER_MODES:
        warnings.append(f"render: unknown render_mode '{mode}' -> using 'replace'")
        resolved_mode = "replace"

    plan = inpaint_plan or inpaint.resolve_plan(inpaint_mode)
    for message in plan.warnings:
        if message not in warnings:
            warnings.append(message)
    backends: set[str] = set()

    font_file = resolved_font_path(font_path)
    base = image.convert("RGB").copy()
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    font_sizes: list[int] = []
    drawn: dict[int, tuple[int, int, int, int]] = {}
    rendered = 0
    block_list = list(blocks)

    for block in block_list:
        text = (block.translated_text or "").strip()
        if not text:
            continue
        reference = base
        mask_w, mask_h = block.mask_size()
        expand = 0.0
        if float(expand_ratio) > 0:
            expand = min(MAX_MASK_EXPAND_PX, float(expand_ratio) * min(mask_w, mask_h))
        mask = block_mask(base.size, block, expand=expand, polygon=block.mask_polygon())
        background = dominant_border_color(reference, mask, ring=max(3, feather))
        block.ink_color = contrast_color(background)  # type: ignore[attr-defined]
        if resolved_mode == "replace" and plan.erases:
            try:
                base, used = inpaint.inpaint_region(
                    base,
                    mask,
                    plan=plan,
                    feather=feather,
                    radius=inpaint_radius,
                )
                backends.add(used.backend)
            except Exception as exc:  # pragma: no cover - backend dependent
                log.warning("inpaint backend=%s failed on block=%d: %s", plan.backend, block.id, exc)
                message = (
                    f"inpaint: backend '{plan.backend}' failed on block {block.id} "
                    f"({type(exc).__name__}); filled with the local background colour instead"
                )
                if message not in warnings:
                    warnings.append(message)
                base = erase_block(base, mask, background, feather=feather)
        else:
            panel = expand_polygon(block.ensure_polygon(), max(2.0, feather))
            ImageDraw.Draw(overlay).polygon(
                [(float(px), float(py)) for px, py in panel],
                fill=(*background, 205),
            )
        font_size, box = render_block(
            overlay,
            block,
            font_path=font_file,
            min_font=min_font,
            padding_ratio=padding_ratio,
            line_spacing=line_spacing,
            warnings=warnings,
        )
        if font_size is None:
            continue
        block.font_size = font_size
        font_sizes.append(font_size)
        if box:
            drawn[block.id] = box
        rendered += 1

    if resolved_mode == "replace" and not plan.erases:
        warnings.append(
            "render: render_mode=replace with inpaint mode 'overlay' -> drew translucent panels "
            "over the original lettering (safe fallback, no inpainting)"
        )
    if plan.erases and not backends:
        backends.add(plan.backend)

    composed = Image.alpha_composite(base.convert("RGBA"), overlay).convert("RGB")
    log.info(
        "render mode=%s inpaint=%s backend=%s blocks=%d rendered=%d font_sizes=%s",
        resolved_mode,
        plan.mode,
        ",".join(sorted(backends)) or "-",
        len(block_list),
        rendered,
        font_sizes,
    )
    return RenderResult(
        image=composed,
        blocks=block_list,
        warnings=warnings,
        font_sizes=font_sizes,
        drawn=drawn,
        rendered_blocks=rendered,
        font_path=font_file,
        inpaint={
            "requested": plan.requested,
            "mode": plan.mode,
            "backend": ",".join(sorted(backends)) or plan.backend,
            "degraded": plan.degraded,
        },
    )


__all__ = [
    "DEFAULT_FEATHER",
    "DEFAULT_PADDING_RATIO",
    "ELLIPSIS",
    "FONT_SEARCH_ROOT",
    "MIN_FONT_SIZE",
    "RENDER_MODES",
    "FontResolutionError",
    "RenderResult",
    "TextLayout",
    "block_mask",
    "contrast_color",
    "dominant_border_color",
    "erase_block",
    "expand_polygon",
    "fit_text",
    "font_candidates",
    "hyphenate_word",
    "list_available_fonts",
    "load_font",
    "luminance",
    "render_block",
    "render_page",
    "resolved_font_path",
    "supports_cyrillic",
    "wrap_text",
]
