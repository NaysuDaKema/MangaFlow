"""Bubble detection.

Two backends:

* ``yolo`` -- Ultralytics YOLOv8 (``models/bubble_yolov8n.pt``), imported lazily
  inside the function so the module imports fine without torch/ultralytics.
* ``lite`` -- the mandatory fallback: pure numpy/Pillow (OpenCV optional).
  Local-mean adaptive binarisation, run-length connected components, filtering
  by area / aspect / fill-ratio / solidity, box merging and a small expansion.
  It produces plausible text-bubble boxes on a synthetic page, which is what
  keeps the whole worker runnable with zero ML dependencies.

``MANGAFLOW_DEVICE=auto|cpu|cuda`` and ``MANGAFLOW_DETECTOR_MODE=auto|yolo|lite``
control backend selection.
"""

from __future__ import annotations

import logging
import math
import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

log = logging.getLogger("mangaflow.worker.stages.detect")

_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_WEIGHTS = _ROOT / "models" / "bubble_yolov8n.pt"

DEVICE_VALUES = ("auto", "cpu", "cuda")
MODE_VALUES = ("auto", "yolo", "lite")

# lite detector tuning (env overridable, see worker/config.py)
LITE_MIN_COMPONENT_AREA = 4
LITE_MIN_COMPONENT_HEIGHT = 3
LITE_MIN_FILL_RATIO = 0.05
LITE_HOLLOW_AREA = 4000
LITE_HOLLOW_FILL = 0.12
LITE_MIN_BLOCK_SIDE = 8
LITE_MAX_ASPECT = 40.0
LITE_GROW_MAX_INK = 0.10
#: Percentile of component heights taken as the "reference glyph height"
#: (the median is dragged down by ruby/dakuten marks on display lettering).
LITE_REFERENCE_HEIGHT_PERCENTILE = 75.0


@dataclass
class Block:
    """A detected text block -- the pipeline's central atom.

    ``bbox`` is ``[x, y, w, h]`` in **original image** pixels, as frozen by
    ``docs/API.md``.  ``to_api()`` emits exactly the eight contract fields;
    everything else is worker-internal state.
    """

    id: int = 0
    bbox: list[int] = field(default_factory=lambda: [0, 0, 0, 0])
    polygon: list[list[int]] = field(default_factory=list)
    confidence: float = 0.0
    angle: float = 0.0
    source_text: str = ""
    translated_text: str = ""
    font_size: int | None = None
    # ---- internal, never serialised ----
    detected_lang: str | None = None
    ocr_backend: str | None = None
    ocr_confidence: float | None = None
    ink_ratio: float | None = None
    ink_color: tuple[int, int, int] | None = None
    #: Tight ink extent of the original lettering (used for the erase mask so a
    #: grown bubble box never eats the balloon outline).
    text_box: list[int] | None = None

    # -- geometry helpers ------------------------------------------------
    @property
    def x(self) -> int:
        return int(self.bbox[0])

    @property
    def y(self) -> int:
        return int(self.bbox[1])

    @property
    def w(self) -> int:
        return int(self.bbox[2])

    @property
    def h(self) -> int:
        return int(self.bbox[3])

    @property
    def xyxy(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.x + self.w, self.y + self.h

    @property
    def center(self) -> tuple[float, float]:
        return self.x + self.w / 2.0, self.y + self.h / 2.0

    @property
    def area(self) -> int:
        return max(0, self.w) * max(0, self.h)

    @property
    def aspect(self) -> float:
        return (self.w / self.h) if self.h else 0.0

    def ensure_polygon(self) -> list[list[int]]:
        if self.polygon:
            return self.polygon
        x0, y0, x1, y1 = self.xyxy
        self.polygon = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
        return self.polygon

    def mask_polygon(self) -> list[list[int]]:
        """Polygon to erase: the detected polygon, or the tight text box."""
        if self.text_box:
            x0, y0, w, h = self.text_box
            return [[x0, y0], [x0 + w, y0], [x0 + w, y0 + h], [x0, y0 + h]]
        return self.ensure_polygon()

    def mask_size(self) -> tuple[int, int]:
        if self.text_box:
            return max(1, int(self.text_box[2])), max(1, int(self.text_box[3]))
        return max(1, self.w), max(1, self.h)

    # -- serialisation ---------------------------------------------------
    def to_api(self) -> dict[str, Any]:
        """Exactly the block fields frozen in ``docs/API.md``."""
        return {
            "id": int(self.id),
            "bbox": [int(v) for v in self.bbox],
            "polygon": [[int(px), int(py)] for px, py in (self.polygon or self.ensure_polygon())],
            "source_text": self.source_text or "",
            "translated_text": self.translated_text or "",
            "confidence": round(float(self.confidence), 3),
            "angle": round(float(self.angle), 2),
            "font_size": int(self.font_size) if self.font_size else None,
        }

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> Block:
        return cls(
            id=int(data.get("id", 0)),
            bbox=[int(v) for v in data.get("bbox", [0, 0, 0, 0])],
            polygon=[[int(p[0]), int(p[1])] for p in data.get("polygon") or []],
            confidence=float(data.get("confidence", 0.0)),
            angle=float(data.get("angle", 0.0)),
            source_text=data.get("source_text", "") or "",
            translated_text=data.get("translated_text", "") or "",
            font_size=data.get("font_size"),
        )

    def clipped(self, width: int, height: int) -> Block:
        """Clamp the block to the page bounds (in place, returns self)."""
        x0 = max(0, min(self.x, width - 1))
        y0 = max(0, min(self.y, height - 1))
        x1 = max(x0 + 1, min(self.x + max(1, self.w), width))
        y1 = max(y0 + 1, min(self.y + max(1, self.h), height))
        self.bbox = [x0, y0, x1 - x0, y1 - y0]
        self.ensure_polygon()
        self.polygon = [[max(0, min(px, width)), max(0, min(py, height))] for px, py in self.polygon]
        return self


@dataclass
class DetectionResult:
    blocks: list[Block]
    backend: str
    device: str
    warnings: list[str] = field(default_factory=list)


@dataclass
class Component:
    """A connected ink component."""

    label: int
    x0: int
    y0: int
    x1: int
    y1: int
    area: int
    runs: int = 0

    @property
    def w(self) -> int:
        return self.x1 - self.x0

    @property
    def h(self) -> int:
        return self.y1 - self.y0

    @property
    def box_area(self) -> int:
        return max(1, self.w) * max(1, self.h)

    @property
    def fill_ratio(self) -> float:
        return self.area / self.box_area


# ---------------------------------------------------------------------------
# environment / availability
# ---------------------------------------------------------------------------
def resolve_device(device: str | None = None) -> str:
    """``auto`` -> ``cuda`` when torch reports a GPU, else ``cpu``."""
    requested = (device or os.environ.get("MANGAFLOW_DEVICE") or "auto").strip().lower()
    if requested not in DEVICE_VALUES:
        requested = "auto"
    if requested != "auto":
        return requested
    try:  # pragma: no cover - depends on the host
        import torch

        if torch.cuda.is_available():
            return "cuda"
    except Exception:
        pass
    return "cpu"


def ultralytics_available() -> bool:
    try:  # pragma: no cover - depends on the host
        import ultralytics  # noqa: F401

        return True
    except Exception:
        return False


def weights_path(weights: str | os.PathLike[str] | None = None) -> Path:
    raw = weights or os.environ.get("MANGAFLOW_DETECTOR_WEIGHTS") or str(DEFAULT_WEIGHTS)
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = (_ROOT / path).resolve()
    return path


def detector_model_available(weights: str | os.PathLike[str] | None = None) -> bool:
    """True when the YOLO weights exist *and* ultralytics is importable.

    The lite fallback is always available, so a ``False`` here does not disable
    detection -- it only means the neural detector is not installed.
    """
    return weights_path(weights).exists() and ultralytics_available()


_YOLO_CACHE: dict[tuple[str, str], Any] = {}


def _load_yolo(path: Path, device: str) -> Any:  # pragma: no cover - needs torch
    key = (str(path), device)
    cached = _YOLO_CACHE.get(key)
    if cached is not None:
        return cached
    from ultralytics import YOLO

    model = YOLO(str(path))
    _YOLO_CACHE[key] = model
    return model


# ---------------------------------------------------------------------------
# public entry point
# ---------------------------------------------------------------------------
def detect_blocks(
    image: Image.Image,
    *,
    device: str | None = None,
    weights: str | os.PathLike[str] | None = None,
    mode: str | None = None,
    conf: float | None = None,
    max_blocks: int | None = None,
) -> DetectionResult:
    """Detect text bubbles on ``image``.

    Tries YOLOv8 first (unless ``mode='lite'``) and always falls back to the
    dependency-free lite detector.
    """
    requested_mode = (mode or os.environ.get("MANGAFLOW_DETECTOR_MODE") or "auto").strip().lower()
    if requested_mode not in MODE_VALUES:
        requested_mode = "auto"
    resolved_device = resolve_device(device)
    threshold = float(conf if conf is not None else os.environ.get("MANGAFLOW_DETECTOR_CONF", 0.25))
    limit = int(max_blocks or os.environ.get("MANGAFLOW_LITE_MAX_BLOCKS", 64))
    warnings: list[str] = []

    if requested_mode in ("auto", "yolo"):
        weights_file = weights_path(weights)
        if not weights_file.exists():
            warnings.append(
                f"detector: weights {weights_file.name} not found -> using the numpy lite detector "
                "(see models/README.md to install bubble_yolov8n.pt)"
            )
        elif not ultralytics_available():
            warnings.append(
                "detector: ultralytics/torch not installed -> using the numpy lite detector "
                "(pip install -r requirements-full.txt for YOLOv8)"
            )
        else:
            try:
                blocks = _detect_yolo(image, weights_file, resolved_device, threshold)
                if blocks:
                    blocks = _finalise(blocks, image.size, limit, warnings)
                    return DetectionResult(blocks, "yolo", resolved_device, warnings)
                warnings.append("detector: YOLO returned no boxes -> falling back to the lite detector")
            except Exception as exc:  # pragma: no cover - host dependent
                log.warning("YOLO detection failed: %s: %s", type(exc).__name__, exc)
                warnings.append(f"detector: YOLO failed ({type(exc).__name__}) -> lite detector")

    blocks = detect_lite(image, max_blocks=limit, warnings=warnings)
    return DetectionResult(blocks, "lite", resolved_device, warnings)


def _finalise(blocks: list[Block], size: tuple[int, int], max_blocks: int, warnings: list[str]) -> list[Block]:
    width, height = size
    kept = [block.clipped(width, height) for block in blocks if block.w > 2 and block.h > 2]
    kept = sort_blocks(kept)
    if max_blocks > 0 and len(kept) > max_blocks:
        warnings.append(f"detector: {len(kept)} blocks exceeded the {max_blocks} cap; kept the largest")
        kept = sorted(kept, key=lambda b: b.area, reverse=True)[:max_blocks]
        kept = sort_blocks(kept)
    for index, block in enumerate(kept):
        block.id = index
    return kept


def _detect_yolo(  # pragma: no cover - requires torch + weights
    image: Image.Image,
    weights_file: Path,
    device: str,
    conf: float,
) -> list[Block]:
    model = _load_yolo(weights_file, device)
    kwargs: dict[str, Any] = {"conf": conf, "verbose": False}
    if device in ("cpu", "cuda"):
        kwargs["device"] = device
    results = model.predict(source=np.asarray(image.convert("RGB")), **kwargs)
    if not results:
        return []
    result = results[0]
    boxes = getattr(result, "boxes", None)
    if boxes is None or len(boxes) == 0:
        return []
    xyxy = boxes.xyxy.detach().cpu().numpy()
    confs = boxes.conf.detach().cpu().numpy() if boxes.conf is not None else np.ones(len(xyxy))
    masks = getattr(result, "masks", None)
    polygons: list[list[list[int]]] = []
    if masks is not None and getattr(masks, "xy", None) is not None:
        for raw in masks.xy:
            polygons.append([[int(round(px)), int(round(py))] for px, py in np.asarray(raw).reshape(-1, 2)])
    obb = getattr(result, "obb", None)
    angles: list[float] = []
    if obb is not None and getattr(obb, "xywhr", None) is not None:
        for row in obb.xywhr.detach().cpu().numpy():
            width, height, _cx, _cy, rotation = row.tolist()
            angle = math.degrees(rotation)
            if width < height:
                angle += 90.0
            angles.append(((angle + 90) % 180) - 90)
    blocks: list[Block] = []
    for index, (x0, y0, x1, y1) in enumerate(xyxy.tolist()):
        box = [
            int(math.floor(x0)),
            int(math.floor(y0)),
            max(1, int(math.ceil(x1 - x0))),
            max(1, int(math.ceil(y1 - y0))),
        ]
        block = Block(bbox=box, confidence=float(confs[index]) if index < len(confs) else 0.5)
        if index < len(polygons) and len(polygons[index]) >= 3:
            block.polygon = polygons[index]
        else:
            block.ensure_polygon()
        if index < len(angles):
            block.angle = float(angles[index])
        blocks.append(block)
    return blocks


# ---------------------------------------------------------------------------
# lite detector
# ---------------------------------------------------------------------------
def detect_lite(
    image: Image.Image,
    *,
    max_blocks: int = 64,
    warnings: list[str] | None = None,
    threshold: int | None = None,
) -> list[Block]:
    """Dependency-free bubble/text detector (numpy + Pillow, optional OpenCV)."""
    warnings = warnings if warnings is not None else []
    gray = np.asarray(image.convert("L"), dtype=np.float32)
    height, width = gray.shape
    if height < 8 or width < 8:
        warnings.append("detector: image too small to detect text blocks")
        return []

    radius = int(max(6, min(40, min(height, width) // 24)))
    local_mean = _local_mean(gray, radius)
    cutoff = float(threshold if threshold is not None else os.environ.get("MANGAFLOW_LITE_THRESHOLD", 8))
    ink = (gray < (local_mean - cutoff)) & (gray < 250)
    if not ink.any():
        warnings.append("detector: lite detector found no ink on the page")
        return []

    components = _components_of(ink)
    if not components:
        warnings.append("detector: lite detector found no text-like components")
        return []

    kept = _filter_components(components)
    if not kept:
        warnings.append("detector: lite detector rejected every component (area/aspect/fill)")
        return []

    ref_h = float(np.median([comp.h for comp in kept])) or 8.0
    ref_h = max(4.0, min(ref_h, height / 4.0))
    line_h = _estimate_line_height(kept, fallback=ref_h, max_height=height / 4.0)
    gap_x = max(6.0, float(os.environ.get("MANGAFLOW_LITE_MERGE_DX", 0.7)) * line_h)
    gap_y = max(5.0, float(os.environ.get("MANGAFLOW_LITE_MERGE_DY", 1.6)) * line_h)

    blocks = _merge_into_blocks(kept, gap_x, gap_y, line_h, ink, image.size)
    if not blocks:
        warnings.append("detector: lite detector merged nothing into blocks")
        return []
    blocks = _finalise(blocks, image.size, max_blocks, warnings)
    log.info(
        "lite detector blocks=%d components=%d ref_h=%.1f line_h=%.1f gap_x=%.1f gap_y=%.1f",
        len(blocks),
        len(kept),
        ref_h,
        line_h,
        gap_x,
        gap_y,
    )
    return blocks


def _estimate_line_height(
    components: list[Component],
    *,
    fallback: float,
    max_height: float,
) -> float:
    """Height of a full text line, from the row coverage of the glyph components.

    Stroke components are much shorter than the glyphs they belong to, so
    vertical merging is scaled by the *row band* height (a whole line of ink).
    The profile is built from the filtered components only, so panel borders and
    balloon outlines cannot inflate it.
    """
    if not components:
        return fallback
    top = min(comp.y0 for comp in components)
    bottom = max(comp.y1 for comp in components)
    span = max(1, bottom - top)
    profile = np.zeros(span, dtype=np.int8)
    for comp in components:
        profile[comp.y0 - top : comp.y1 - top] = 1
    edges = np.flatnonzero(np.diff(np.concatenate(([0], profile, [0]))))
    if edges.size < 2:
        return fallback
    pairs = edges.reshape(-1, 2)
    heights = [int(end - start) for start, end in pairs.tolist() if end - start >= 3]
    if not heights:
        return fallback
    estimate = float(np.median(heights))
    return max(fallback, min(estimate, max(4.0, max_height)))


def _local_mean(arr: np.ndarray, radius: int) -> np.ndarray:
    """Box-filter local mean via an integral image (no OpenCV needed)."""
    height, width = arr.shape
    padded = np.zeros((height + 1, width + 1), dtype=np.float64)
    padded[1:, 1:] = arr
    integral = padded.cumsum(axis=0).cumsum(axis=1)
    ys = np.arange(height)
    xs = np.arange(width)
    y0 = np.clip(ys - radius, 0, height)
    y1 = np.clip(ys + radius + 1, 0, height)
    x0 = np.clip(xs - radius, 0, width)
    x1 = np.clip(xs + radius + 1, 0, width)
    total = integral[np.ix_(y1, x1)] - integral[np.ix_(y0, x1)] - integral[np.ix_(y1, x0)] + integral[np.ix_(y0, x0)]
    counts = ((y1 - y0)[:, None] * (x1 - x0)[None, :]).astype(np.float64)
    counts[counts == 0] = 1
    return (total / counts).astype(np.float32)


def label_components(mask: np.ndarray) -> tuple[np.ndarray, int]:
    """4-connected run-length labelling.

    Returns ``(labels, count)`` where ``labels`` is an int32 array holding
    ``1..count`` (0 = background).  Pure numpy + python, no scipy/OpenCV.
    """
    height, width = mask.shape
    labels = np.zeros((height, width), dtype=np.int32)
    runs: list[tuple[int, int, int]] = []
    rows: dict[int, list[int]] = {}
    for y in range(height):
        row = mask[y]
        if not row.any():
            continue
        edges = np.flatnonzero(np.diff(np.concatenate(([0], row.astype(np.int8), [0]))))
        first = len(runs)
        for k in range(0, len(edges), 2):
            runs.append((y, int(edges[k]), int(edges[k + 1])))
        rows[y] = list(range(first, len(runs)))
    total = len(runs)
    if not total:
        return labels, 0
    parent = list(range(total))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    for y in range(height - 1):
        upper = rows.get(y)
        lower = rows.get(y + 1)
        if not upper or not lower:
            continue
        i = j = 0
        while i < len(upper) and j < len(lower):
            _, ax0, ax1 = runs[upper[i]]
            _, bx0, bx1 = runs[lower[j]]
            if ax0 < bx1 and bx0 < ax1:
                union(upper[i], lower[j])
            if ax1 <= bx1:
                i += 1
            else:
                j += 1
    roots: dict[int, int] = {}
    for index, (y, x0, x1) in enumerate(runs):
        root = find(index)
        label = roots.get(root)
        if label is None:
            label = len(roots) + 1
            roots[root] = label
        labels[y, x0:x1] = label
    return labels, len(roots)


def _components_of(mask: np.ndarray) -> list[Component]:
    labels, count = label_components(mask)
    if count == 0:
        return []
    ys, xs = np.nonzero(labels)
    flat = labels[ys, xs]
    order = np.argsort(flat, kind="stable")
    flat = flat[order]
    ys = ys[order]
    xs = xs[order]
    boundaries = np.flatnonzero(np.diff(flat)) + 1
    starts = np.concatenate(([0], boundaries))
    ends = np.concatenate((boundaries, [flat.size]))
    min_x = np.minimum.reduceat(xs, starts)
    max_x = np.maximum.reduceat(xs, starts)
    min_y = np.minimum.reduceat(ys, starts)
    max_y = np.maximum.reduceat(ys, starts)
    comps: list[Component] = []
    for index, (start, end) in enumerate(zip(starts.tolist(), ends.tolist(), strict=False)):
        comps.append(
            Component(
                label=int(flat[start]),
                x0=int(min_x[index]),
                y0=int(min_y[index]),
                x1=int(max_x[index]) + 1,
                y1=int(max_y[index]) + 1,
                area=int(end - start),
            )
        )
    return comps


def _filter_components(components: list[Component]) -> list[Component]:
    """Drop noise, rules/frames and other non-glyph blobs.

    The reference glyph height is a **high percentile**, not the median: on a
    page with display lettering the component heights are bimodal (large glyph
    strokes plus small ruby/dakuten/period marks), and the median would sit on
    the small ones -- which made the large strokes look like panel borders and
    get thrown away.
    """
    heights = sorted(comp.h for comp in components if comp.area >= LITE_MIN_COMPONENT_AREA)
    reference_h = float(np.percentile(heights, LITE_REFERENCE_HEIGHT_PERCENTILE)) if heights else 0.0
    if reference_h <= 0:
        return []
    max_h = max(4.0 * reference_h, reference_h + 12.0)
    max_w = 12.0 * reference_h
    kept: list[Component] = []
    for comp in components:
        if comp.area < LITE_MIN_COMPONENT_AREA or comp.h < LITE_MIN_COMPONENT_HEIGHT:
            continue
        if comp.h > max_h or comp.w > max_w:
            continue  # panel borders / speech-balloon frames / page rules
        if comp.fill_ratio < LITE_MIN_FILL_RATIO:
            continue  # extremely sparse: dashed rule, dust
        if comp.box_area > LITE_HOLLOW_AREA and comp.fill_ratio < LITE_HOLLOW_FILL:
            continue  # large hollow rectangle = balloon outline, not text
        kept.append(comp)
    return kept


def _merge_into_blocks(
    components: list[Component],
    gap_x: float,
    gap_y: float,
    line_h: float,
    ink_mask: np.ndarray,
    size: tuple[int, int],
) -> list[Block]:
    """Union nearby components into lines/paragraphs, then expand each block."""
    count = len(components)
    parent = list(range(count))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    order = sorted(range(count), key=lambda i: (components[i].x0, components[i].y0))
    for position, i in enumerate(order):
        left = components[i]
        for j in order[position + 1 :]:
            right = components[j]
            if right.x0 - gap_x > left.x1:
                break
            if left.y0 - gap_y <= right.y1 and right.y0 - gap_y <= left.y1:
                union(i, j)

    groups: dict[int, list[Component]] = {}
    for index, comp in enumerate(components):
        groups.setdefault(find(index), []).append(comp)

    width, height = size
    page_area = float(max(1, width * height))
    blocks: list[Block] = []
    for members in groups.values():
        x0 = min(comp.x0 for comp in members)
        y0 = min(comp.y0 for comp in members)
        x1 = max(comp.x1 for comp in members)
        y1 = max(comp.y1 for comp in members)
        ink_area = sum(comp.area for comp in members)
        pad = max(4, int(round(0.35 * line_h)))
        box = [x0 - pad, y0 - pad, (x1 - x0) + 2 * pad, (y1 - y0) + 2 * pad]
        box = _grow_to_background(box, ink_mask, int(round(3 * line_h)), line_h)
        box = _clamp_box(box, width, height)
        block_width, block_height = box[2], box[3]
        if block_width < LITE_MIN_BLOCK_SIDE or block_height < LITE_MIN_BLOCK_SIDE:
            continue
        box_area = float(block_width * block_height)
        if box_area > 0.5 * page_area:
            continue  # a page-sized blob is a panel, not a bubble
        solidity = ink_area / box_area
        if solidity < 0.01 or solidity > 0.9:
            continue
        if block_width / max(1, block_height) > LITE_MAX_ASPECT:
            continue
        if len(members) < 2 and ink_area < 25:
            continue  # single speck of dust
        density = min(1.0, solidity / 0.25)
        glyphs = min(1.0, (block_height / max(line_h, 1.0)) / 6.0)
        confidence = 0.35 + 0.45 * density + 0.15 * glyphs
        block = Block(
            bbox=box,
            confidence=min(0.95, max(0.30, confidence)),
            angle=0.0,
        )
        block.text_box = _clamp_box([x0, y0, x1 - x0, y1 - y0], width, height)
        block.ensure_polygon()
        block.ink_ratio = round(solidity, 4)
        blocks.append(block)
    return blocks


def _grow_to_background(
    box: list[int],
    ink_mask: np.ndarray,
    limit: int,
    line_h: float,
    max_ink: float = LITE_GROW_MAX_INK,
) -> list[int]:
    """Grow a tight text box outwards while the surrounding ring stays clean.

    Stops at a dark balloon outline, which is what gives the renderer a bit of
    breathing room for longer Russian text.
    """
    height, width = ink_mask.shape
    x0, y0, w, h = box
    x1, y1 = x0 + w, y0 + h
    limit = max(2, min(limit, int(4 * line_h) + 8))
    for _ in range(limit):
        if x0 - 1 < 0:
            break
        if _line_is_blocked(ink_mask[y0:y1, x0 - 1], max_ink):
            break
        x0 -= 1
    for _ in range(limit):
        if x1 >= width:
            break
        if _line_is_blocked(ink_mask[y0:y1, x1], max_ink):
            break
        x1 += 1
    for _ in range(limit):
        if y0 - 1 < 0:
            break
        if _line_is_blocked(ink_mask[y0 - 1, x0:x1], max_ink):
            break
        y0 -= 1
    for _ in range(limit):
        if y1 >= height:
            break
        if _line_is_blocked(ink_mask[y1, x0:x1], max_ink):
            break
        y1 += 1
    return [x0, y0, x1 - x0, y1 - y0]


def _line_is_blocked(line: np.ndarray, max_ink: float = LITE_GROW_MAX_INK) -> bool:
    """True when a candidate border line runs into a stroke, outline or panel."""
    if line.size == 0 or not line.any():
        return False
    if float(line.mean()) > max_ink:
        return True
    # a run of >= 2 adjacent ink pixels is structure (line art), a lone pixel is noise
    return bool(np.any(line[:-1] & line[1:])) if line.size > 1 else False


def _clamp_box(box: Sequence[int], width: int, height: int) -> list[int]:
    x0 = max(0, min(int(box[0]), width - 1))
    y0 = max(0, min(int(box[1]), height - 1))
    x1 = max(x0 + 1, min(int(box[0]) + int(box[2]), width))
    y1 = max(y0 + 1, min(int(box[1]) + int(box[3]), height))
    return [x0, y0, x1 - x0, y1 - y0]


def sort_blocks(blocks: list[Block], *, row_tolerance: float = 0.6) -> list[Block]:
    """Reading order: top-to-bottom, then left-to-right (row tolerant)."""
    if not blocks:
        return []
    heights = [block.h for block in blocks]
    band = max(6.0, float(np.median(heights)) * row_tolerance)
    ordered = sorted(blocks, key=lambda block: (block.y + block.h / 2.0, block.x))
    # stable banding: keep the y-sorted order but order items inside a band by x
    result: list[Block] = []
    current: list[Block] = []
    band_start = ordered[0].y + ordered[0].h / 2.0
    for block in ordered:
        center_y = block.y + block.h / 2.0
        if center_y - band_start > band and current:
            result.extend(sorted(current, key=lambda item: item.x))
            current = []
            band_start = center_y
        current.append(block)
    result.extend(sorted(current, key=lambda item: item.x))
    return result


def scale_blocks(blocks: list[Block], factor: float) -> list[Block]:
    """Scale block geometry (used when the page was downscaled internally)."""
    if abs(factor - 1.0) < 1e-9:
        return blocks
    for block in blocks:
        x, y, w, h = block.bbox
        block.bbox = [
            int(round(x * factor)),
            int(round(y * factor)),
            max(1, int(round(w * factor))),
            max(1, int(round(h * factor))),
        ]
        if block.polygon:
            block.polygon = [[int(round(px * factor)), int(round(py * factor))] for px, py in block.polygon]
        else:
            block.ensure_polygon()
    return blocks


__all__ = [
    "DEFAULT_WEIGHTS",
    "Block",
    "Component",
    "DetectionResult",
    "detect_blocks",
    "detect_lite",
    "detector_model_available",
    "label_components",
    "resolve_device",
    "scale_blocks",
    "sort_blocks",
    "ultralytics_available",
    "weights_path",
]
