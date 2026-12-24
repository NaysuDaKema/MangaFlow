"""Erase-stage inpainting backends (D-06).

Modes, in the order the decision freezes:

=============  ====================================================================
``opencv``     Telea / Navier-Stokes inpainting (``cv2.inpaint``); the default.
               Without OpenCV a pure-numpy diffusive fill takes over, so the lite
               install still removes the lettering without a hard dependency.
``lama``       LaMa ONNX checkpoint -- **only** when the weights exist *and* a GPU
               provider is available; otherwise the call degrades to ``opencv``.
``diffusion``  diffusion inpainting -- only ever used on an explicit request; it
               needs torch + diffusers, otherwise it degrades to ``opencv``.
``overlay``    never inpaints: the renderer draws a translucent plate over the
               original lettering (the safest fallback, and the last resort).
=============  ====================================================================

Degradation is never an error: :func:`resolve_plan` returns the *effective* plan
plus human-readable warnings, and :func:`inpaint_region` only touches the mask
crop, so a page is always returned.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageChops, ImageFilter

log = logging.getLogger("mangaflow.worker.inpaint")

ROOT = Path(__file__).resolve().parents[1]

INPAINT_MODES: tuple[str, ...] = ("opencv", "lama", "diffusion", "overlay")
DEFAULT_INPAINT_MODE = "opencv"
DEFAULT_LAMA_WEIGHTS = "models/lama.onnx"
DEFAULT_LAMA_RADIUS = 4
DEFAULT_DIFFUSION_STEPS = 20
MAX_LAMA_SIDE = 1024

_BACKEND_OPENCV = "opencv"
_BACKEND_OPENCV_NUMPY = "opencv-numpy"
_BACKEND_LAMA = "lama"
_BACKEND_DIFFUSION = "diffusion"
_BACKEND_OVERLAY = "overlay"


@dataclass
class InpaintPlan:
    """Requested vs. effective inpainting configuration."""

    requested: str = DEFAULT_INPAINT_MODE
    mode: str = DEFAULT_INPAINT_MODE
    backend: str = _BACKEND_OPENCV
    degraded: bool = False
    warnings: list[str] = field(default_factory=list)
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def erases(self) -> bool:
        """True when the plan removes the original lettering (vs. overlay plate)."""
        return self.mode != "overlay"

    def as_dict(self) -> dict[str, Any]:
        return {
            "requested": self.requested,
            "mode": self.mode,
            "backend": self.backend,
            "degraded": self.degraded,
            "warnings": list(self.warnings),
        }


# ---------------------------------------------------------------------------
# availability probes (all lazy: the lite install has none of this)
# ---------------------------------------------------------------------------
def opencv_available() -> bool:
    """True when ``cv2`` can be imported (``opencv-python-headless``)."""
    try:  # pragma: no cover - depends on the install
        import cv2  # noqa: F401

        return True
    except Exception:
        return False


def onnxruntime_available() -> bool:
    try:  # pragma: no cover - depends on the install
        import onnxruntime  # noqa: F401

        return True
    except Exception:
        return False


def torch_available() -> bool:
    try:  # pragma: no cover - depends on the install
        import torch  # noqa: F401

        return True
    except Exception:
        return False


def gpu_available() -> bool:
    """True when torch sees a CUDA device or onnxruntime exposes a GPU provider."""
    try:  # pragma: no cover - depends on the install
        import torch

        if torch.cuda.is_available():
            return True
    except Exception:
        pass
    try:  # pragma: no cover - depends on the install
        import onnxruntime

        providers = set(onnxruntime.get_available_providers())
        return bool(providers & {"CUDAExecutionProvider", "TensorrtExecutionProvider", "DmlExecutionProvider"})
    except Exception:
        return False


def lama_weights_path(weights: str | os.PathLike[str] | None = None) -> Path:
    """Resolve ``MANGAFLOW_LAMA_WEIGHTS`` against ``translator/``."""
    raw = weights or os.environ.get("MANGAFLOW_LAMA_WEIGHTS") or DEFAULT_LAMA_WEIGHTS
    path = Path(str(raw)).expanduser()
    if not path.is_absolute():
        path = (ROOT / path).resolve()
    return path


def lama_available(weights: str | os.PathLike[str] | None = None) -> bool:
    """LaMa needs the ONNX weights *and* onnxruntime (D-06: weights + GPU)."""
    return lama_weights_path(weights).is_file() and onnxruntime_available()


def diffusion_available() -> bool:
    try:  # pragma: no cover - depends on the install
        import diffusers  # noqa: F401
        import torch  # noqa: F401

        return True
    except Exception:
        return False


def normalize_mode(value: str | None) -> str:
    """Normalise an inpainting mode name (unknown values fall back to opencv)."""
    text = str(value or "").strip().lower()
    return text if text in INPAINT_MODES else DEFAULT_INPAINT_MODE


# ---------------------------------------------------------------------------
# plan resolution
# ---------------------------------------------------------------------------
def resolve_plan(
    requested: str | None = None,
    *,
    weights: str | os.PathLike[str] | None = None,
    settings_mode: str | None = None,
) -> InpaintPlan:
    """Pick the effective backend for a request, degrading per D-06."""
    asked = normalize_mode(requested or settings_mode or os.environ.get("MANGAFLOW_INPAINT_MODE") or DEFAULT_INPAINT_MODE)
    plan = InpaintPlan(requested=asked, mode=asked)
    if asked == "overlay":
        plan.backend = _BACKEND_OVERLAY
        plan.mode = "overlay"
        return plan

    if asked == "lama":
        model = lama_weights_path(weights)
        if not model.is_file():
            return _degrade(plan, f"LaMa weights not found ({model})", weights=str(model))
        if not onnxruntime_available():
            return _degrade(plan, "onnxruntime is not installed", weights=str(model))
        if not gpu_available():
            return _degrade(plan, "no GPU provider available for LaMa", weights=str(model))
        plan.backend = _BACKEND_LAMA
        plan.detail["weights"] = str(model)
        return plan

    if asked == "diffusion":
        if not diffusion_available():
            return _degrade(plan, "torch/diffusers are not installed (diffusion inpainting needs both)")
        if not (torch_available() and gpu_available()):
            return _degrade(plan, "no GPU available for diffusion inpainting")
        plan.backend = _BACKEND_DIFFUSION
        return plan

    # ``opencv`` -- Telea when cv2 is around, the numpy fill otherwise.
    if opencv_available():
        plan.backend = _BACKEND_OPENCV
        return plan
    plan.backend = _BACKEND_OPENCV_NUMPY
    plan.warnings.append(
        "inpaint: OpenCV (cv2) is not installed -> using the numpy diffusive fill "
        "(install requirements-full.txt for cv2.inpaint/Telea)"
    )
    return plan


def _degrade(plan: InpaintPlan, reason: str, **detail: Any) -> InpaintPlan:
    plan.degraded = True
    plan.mode = "opencv"
    plan.backend = _BACKEND_OPENCV if opencv_available() else _BACKEND_OPENCV_NUMPY
    plan.detail.update(detail)
    plan.warnings.append(f"inpaint: requested '{plan.requested}' is unavailable ({reason}) -> using '{plan.mode}'")
    if plan.backend == _BACKEND_OPENCV_NUMPY:
        plan.warnings.append(
            "inpaint: OpenCV (cv2) is not installed either -> using the numpy diffusive fill "
            "(install requirements-full.txt for cv2.inpaint/Telea)"
        )
    return plan


def describe(plan: InpaintPlan) -> dict[str, Any]:
    """Compact, loggable description of a resolved plan."""
    return plan.as_dict()


# ---------------------------------------------------------------------------
# region inpainting
# ---------------------------------------------------------------------------
def inpaint_region(
    image: Image.Image,
    mask: Image.Image,
    *,
    plan: InpaintPlan | None = None,
    feather: int = 3,
    radius: int = DEFAULT_LAMA_RADIUS,
) -> tuple[Image.Image, InpaintPlan]:
    """Inpaint the masked area of ``image`` and return ``(image, used_plan)``.

    The mask is expected to be an ``L`` image (255 = erase).  ``overlay`` plans
    leave the image untouched -- the renderer paints a plate instead.
    """
    resolved = plan or resolve_plan()
    if not resolved.erases or mask.getbbox() is None:
        return image, resolved

    width, height = image.size
    box = mask.getbbox() or (0, 0, width, height)
    pad = max(8, 4 * max(1, int(radius)), 3 * max(0, int(feather)) + 2)
    crop_box = (
        max(0, box[0] - pad),
        max(0, box[1] - pad),
        min(width, box[2] + pad),
        min(height, box[3] + pad),
    )
    if crop_box[2] <= crop_box[0] or crop_box[3] <= crop_box[1]:  # pragma: no cover - degenerate
        crop_box = (0, 0, width, height)
    region = image.convert("RGB").crop(crop_box)
    local_mask = mask.crop(crop_box)

    if resolved.backend == _BACKEND_LAMA:  # pragma: no cover - needs onnxruntime + weights
        filled = _lama_fill(region, local_mask, resolved)
    elif resolved.backend == _BACKEND_DIFFUSION:  # pragma: no cover - needs torch + GPU
        filled = _diffusion_fill(region, local_mask, resolved)
    elif resolved.backend == _BACKEND_OPENCV:  # pragma: no cover - needs cv2
        filled = _opencv_fill(region, local_mask, radius)
    else:
        filled = _numpy_fill(region, local_mask)

    out = image.copy()
    out.paste(_blend(region, filled, local_mask, feather), crop_box)
    return out, resolved


def _blend(
    region: Image.Image,
    filled: Image.Image,
    mask: Image.Image,
    feather: int,
) -> Image.Image:
    """Composite the inpainted patch through a (optionally feathered) mask."""
    soft = mask
    if feather > 0:
        soft = ImageChops.lighter(mask, mask.filter(ImageFilter.GaussianBlur(feather)))
    return Image.composite(filled.convert("RGB"), region.convert("RGB"), soft)


def _opencv_fill(region: Image.Image, mask: Image.Image, radius: int) -> Image.Image:  # pragma: no cover - needs cv2
    import cv2

    array = np.asarray(region.convert("RGB"), dtype=np.uint8)
    binary = (np.asarray(mask.convert("L"), dtype=np.uint8) > 127).astype(np.uint8) * 255
    if not binary.any():
        return region
    filled = cv2.inpaint(array, binary, max(1, int(radius)), cv2.INPAINT_TELEA)
    return Image.fromarray(np.asarray(filled, dtype=np.uint8))


def _numpy_fill(region: Image.Image, mask: Image.Image) -> Image.Image:
    """Dependency-free diffusive fill: known pixels bleed into the hole.

    A masked pixel takes the average of its known neighbours; repeating the box
    filter propagates the surrounding colours inwards.  It is slower and slightly
    softer than Telea, but it is a genuine inpainting fill (not a flat colour) and
    it runs everywhere Pillow + numpy do.
    """
    array = np.asarray(region.convert("RGB"), dtype=np.float32)
    hole = np.asarray(mask.convert("L"), dtype=np.uint8) > 127
    if not hole.any():
        return region
    height, width = hole.shape
    known = ~hole
    radius = max(1, min(8, int(round(min(height, width) / 24.0)) or 1))
    iterations = int(max(height, width) / (2 * radius)) + 6
    fill = array.copy()
    fill[hole] = 0.0
    # ``valid`` marks pixels that already hold a trustworthy colour: the known
    # ones at the start, plus everything the fill front has reached since.
    valid = known.astype(np.float32)
    for _ in range(max(4, iterations)):
        weighted = _box_blur(fill * valid[..., None], radius)
        weight_sum = _box_blur(valid[..., None], radius)[..., 0]
        safe = np.maximum(weight_sum, 1e-6)
        candidate = weighted / safe[..., None]
        fill = np.where(known[..., None], array, candidate)
        valid = np.where(known | (weight_sum > 0), 1.0, 0.0).astype(np.float32)
    return Image.fromarray(np.clip(fill, 0, 255).astype(np.uint8))


def _box_blur(array: np.ndarray, radius: int) -> np.ndarray:
    """Separable box blur through summed-area tables (any channel count)."""
    if radius <= 0:
        return array
    height, width = array.shape[:2]
    channels = array.shape[2] if array.ndim == 3 else 0
    data = array if array.ndim == 3 else array[..., None]
    padded = np.zeros((height + 1, width + 1, data.shape[2]), dtype=np.float64)
    padded[1:, 1:, :] = data
    integral = padded.cumsum(axis=0).cumsum(axis=1)
    ys = np.arange(height)
    xs = np.arange(width)
    y0 = np.clip(ys - radius, 0, height)
    y1 = np.clip(ys + radius + 1, 0, height)
    x0 = np.clip(xs - radius, 0, width)
    x1 = np.clip(xs + radius + 1, 0, width)
    total = (
        integral[np.ix_(y1, x1)]
        - integral[np.ix_(y0, x1)]
        - integral[np.ix_(y1, x0)]
        + integral[np.ix_(y0, x0)]
    )
    counts = ((y1 - y0)[:, None] * (x1 - x0)[None, :]).astype(np.float64)
    counts[counts == 0] = 1.0
    out = total / counts[..., None]
    return out if channels else out[..., 0]


def _lama_fill(  # pragma: no cover - needs onnxruntime + weights + GPU
    region: Image.Image,
    mask: Image.Image,
    plan: InpaintPlan,
) -> Image.Image:
    """LaMa ONNX inference (resize -> run -> resize back)."""
    import onnxruntime

    weights = str(plan.detail.get("weights") or lama_weights_path())
    providers = [
        name
        for name in ("CUDAExecutionProvider", "TensorrtExecutionProvider", "CPUExecutionProvider")
        if name in onnxruntime.get_available_providers()
    ]
    session = _lama_session(weights, tuple(providers))
    original = region.convert("RGB")
    scale = min(1.0, MAX_LAMA_SIDE / float(max(original.size)))
    work = original
    if scale < 1.0:
        work = original.resize((max(8, int(original.width * scale)), max(8, int(original.height * scale))), Image.LANCZOS)
    image_array = np.asarray(work, dtype=np.float32).transpose(2, 0, 1) / 255.0
    mask_array = (np.asarray(mask.resize(work.size, Image.NEAREST).convert("L"), dtype=np.float32) > 127).astype(
        np.float32
    )[None, :, :]
    inputs = {
        "image": image_array[None, ...],
        "mask": mask_array[None, ...],
    }
    output = session.run(None, inputs)[0]
    result = np.clip(np.asarray(output, dtype=np.float32)[0].transpose(1, 2, 0) * 255.0, 0, 255).astype(np.uint8)
    filled = Image.fromarray(result)
    if filled.size != original.size:
        filled = filled.resize(original.size, Image.LANCZOS)
    return filled


_LAMA_SESSIONS: dict[tuple[str, tuple[str, ...]], Any] = {}


def _lama_session(weights: str, providers: tuple[str, ...]) -> Any:  # pragma: no cover - needs onnxruntime
    key = (weights, providers)
    cached = _LAMA_SESSIONS.get(key)
    if cached is None:
        import onnxruntime

        options = onnxruntime.SessionOptions()
        options.graph_optimization_level = onnxruntime.GraphOptimizationLevel.ORT_ENABLE_ALL
        cached = onnxruntime.InferenceSession(weights, sess_options=options, providers=list(providers))
        _LAMA_SESSIONS[key] = cached
    return cached


def _diffusion_fill(  # pragma: no cover - needs torch + diffusers + GPU
    region: Image.Image,
    mask: Image.Image,
    plan: InpaintPlan,
) -> Image.Image:
    """Stable-Diffusion inpainting pipeline (explicit opt-in only, D-06)."""
    import torch

    model = os.environ.get("MANGAFLOW_INPAINT_DIFFUSION_MODEL", "runwayml/stable-diffusion-inpainting")
    steps = int(os.environ.get("MANGAFLOW_INPAINT_DIFFUSION_STEPS", DEFAULT_DIFFUSION_STEPS))
    pipeline = _diffusion_pipeline(model)
    size = (512, 512)
    prompts = os.environ.get(
        "MANGAFLOW_INPAINT_DIFFUSION_PROMPT",
        "clean manga background, no text, matching art style",
    )
    with torch.inference_mode():
        result = pipeline(
            prompt=prompts,
            image=region.convert("RGB").resize(size, Image.LANCZOS),
            mask_image=mask.convert("L").resize(size, Image.NEAREST),
            num_inference_steps=max(4, steps),
            guidance_scale=float(os.environ.get("MANGAFLOW_INPAINT_DIFFUSION_GUIDANCE", 7.5)),
        ).images[0]
    plan.detail["model"] = model
    return result.resize(region.size, Image.LANCZOS)


_DIFFUSION_PIPELINES: dict[str, Any] = {}


def _diffusion_pipeline(model: str) -> Any:  # pragma: no cover - needs torch + diffusers
    cached = _DIFFUSION_PIPELINES.get(model)
    if cached is None:
        import torch
        from diffusers import StableDiffusionInpaintPipeline

        device = "cuda" if torch.cuda.is_available() else "cpu"
        cached = StableDiffusionInpaintPipeline.from_pretrained(model, torch_dtype=torch.float16).to(device)
        _DIFFUSION_PIPELINES[model] = cached
    return cached


def available_modes() -> dict[str, bool]:
    """Health-payload view of what each mode would actually do."""
    return {
        "opencv": True,
        "lama": lama_available(),
        "diffusion": diffusion_available(),
        "overlay": True,
    }


__all__ = [
    "DEFAULT_INPAINT_MODE",
    "DEFAULT_LAMA_WEIGHTS",
    "INPAINT_MODES",
    "InpaintPlan",
    "available_modes",
    "describe",
    "diffusion_available",
    "gpu_available",
    "inpaint_region",
    "lama_available",
    "lama_weights_path",
    "normalize_mode",
    "onnxruntime_available",
    "opencv_available",
    "resolve_plan",
]
