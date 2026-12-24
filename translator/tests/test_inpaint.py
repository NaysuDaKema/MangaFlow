"""Inpainting backends (D-06): modes, degradation without failure, overlay."""

from __future__ import annotations

import base64

import numpy as np
import pytest
from PIL import Image, ImageDraw

from worker import inpaint
from worker.stages import render
from worker.stages.detect import Block


def _page_with_text() -> Image.Image:
    image = Image.new("RGB", (400, 400), (250, 250, 248))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle([80, 80, 320, 200], radius=16, fill=(255, 255, 255), outline=(30, 30, 30), width=3)
    for index in range(3):
        draw.text((100, 100 + index * 26), "wa ta shi wa", fill=(15, 15, 15))
    return image


def test_modes_are_the_frozen_ones() -> None:
    assert inpaint.INPAINT_MODES == ("opencv", "lama", "diffusion", "overlay")
    assert inpaint.normalize_mode("LAMA") == "lama"
    assert inpaint.normalize_mode("nonsense") == "opencv"


def test_opencv_mode_works_without_cv2() -> None:
    """The lite tier has no cv2 -- the numpy diffusive fill must take over."""
    plan = inpaint.resolve_plan("opencv")
    assert plan.mode == "opencv"
    assert plan.backend in {"opencv", "opencv-numpy"}
    assert plan.erases is True
    if not inpaint.opencv_available():
        assert plan.backend == "opencv-numpy"
        assert any("numpy" in warning for warning in plan.warnings)


def test_lama_without_weights_degrades_to_opencv(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Acceptance: MANGAFLOW_INPAINT_MODE=lama + no weights -> opencv + warning."""
    monkeypatch.setenv("MANGAFLOW_LAMA_WEIGHTS", str(tmp_path / "missing.onnx"))
    plan = inpaint.resolve_plan("lama")
    assert plan.mode == "opencv"
    assert plan.backend.startswith("opencv")
    assert plan.degraded is True
    assert any("LaMa weights not found" in warning for warning in plan.warnings)
    assert any("-> using 'opencv'" in warning for warning in plan.warnings)


def test_lama_with_weights_but_no_gpu_degrades(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    weights = tmp_path / "lama.onnx"
    weights.write_bytes(b"not-a-real-model")
    monkeypatch.setenv("MANGAFLOW_LAMA_WEIGHTS", str(weights))
    monkeypatch.setattr(inpaint, "onnxruntime_available", lambda: True)
    monkeypatch.setattr(inpaint, "gpu_available", lambda: False)
    plan = inpaint.resolve_plan("lama")
    assert plan.mode == "opencv" and plan.degraded is True
    assert any("no GPU" in warning for warning in plan.warnings)


def test_diffusion_without_torch_degrades(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(inpaint, "diffusion_available", lambda: False)
    plan = inpaint.resolve_plan("diffusion")
    assert plan.mode == "opencv" and plan.degraded is True
    assert any("torch/diffusers" in warning for warning in plan.warnings)


def test_overlay_mode_never_erases() -> None:
    plan = inpaint.resolve_plan("overlay")
    assert plan.mode == "overlay"
    assert plan.erases is False
    image = _page_with_text()
    mask = Image.new("L", image.size, 0)
    ImageDraw.Draw(mask).rectangle([80, 80, 320, 200], fill=255)
    out, used = inpaint.inpaint_region(image, mask, plan=plan)
    assert np.array_equal(np.asarray(out), np.asarray(image)), "overlay must leave the page alone"
    assert used.erases is False


def test_inpaint_region_replaces_the_lettering() -> None:
    image = _page_with_text()
    block = Block(id=0, bbox=[80, 80, 240, 120])
    block.ensure_polygon()
    mask = render.block_mask(image.size, block, polygon=block.mask_polygon())
    before = np.asarray(image, dtype=np.int16)
    out, used = inpaint.inpaint_region(image, mask, plan=inpaint.resolve_plan("opencv"), feather=0)
    after = np.asarray(out, dtype=np.int16)
    assert used.erases is True
    changed = (before != after).any(axis=2)
    assert changed.sum() > 500, "the lettering inside the mask must actually change"
    outside = changed.copy()
    outside[80:201, 80:321] = False  # polygon rasterisation is inclusive
    assert outside.sum() == 0, "inpainting must stay inside the mask"


def test_render_page_reports_the_effective_backend() -> None:
    image = _page_with_text()
    block = Block(id=0, bbox=[80, 80, 240, 120])
    block.ensure_polygon()
    block.translated_text = "Привет"
    result = render.render_page(image, [block], mode="replace", inpaint_mode="lama", expand_ratio=0.0)
    assert result.rendered_blocks == 1
    assert result.inpaint["requested"] == "lama"
    assert result.inpaint["mode"] == "opencv"
    assert result.inpaint["degraded"] is True
    assert any("inpaint: requested 'lama'" in warning for warning in result.warnings)


def test_render_page_overlay_mode_draws_a_plate() -> None:
    image = _page_with_text()
    block = Block(id=0, bbox=[80, 80, 240, 120])
    block.ensure_polygon()
    block.translated_text = "Привет"
    result = render.render_page(image, [block], mode="replace", inpaint_mode="overlay", expand_ratio=0.0)
    assert result.rendered_blocks == 1
    assert any("safe fallback" in warning for warning in result.warnings)


# ---------------------------------------------------------------------------
# API surface: degradation is a warning, never a 500
# ---------------------------------------------------------------------------
def test_page_with_lama_mode_is_served_with_a_warning(client, synthetic_png, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MANGAFLOW_LAMA_WEIGHTS", "models/definitely-missing-lama.onnx")
    payload = {
        "image_base64": base64.b64encode(synthetic_png).decode("ascii"),
        "source_lang": "auto",
        "target_lang": "ru",
        "engine": "echo",
        "inpaint_mode": "lama",
    }
    response = client.post("/translate-page", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["image_base64"], "the page must still come back rendered"
    assert any("inpaint: requested 'lama'" in warning for warning in body["warnings"]), body["warnings"]


def test_env_inpaint_mode_is_honoured(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from worker.config import Settings

    monkeypatch.setenv("MANGAFLOW_INPAINT_MODE", "lama")
    monkeypatch.setenv("MANGAFLOW_LAMA_WEIGHTS", str(tmp_path / "nope.onnx"))
    settings = Settings()
    assert settings.inpaint_mode == "lama"
    plan = inpaint.resolve_plan(None, settings_mode=settings.inpaint_mode, weights=settings.lama_weights_file)
    assert plan.degraded is True and plan.mode == "opencv"


def test_unknown_inpaint_mode_is_rejected_by_the_api(client, synthetic_png) -> None:
    payload = {
        "image_base64": base64.b64encode(synthetic_png).decode("ascii"),
        "target_lang": "ru",
        "engine": "echo",
        "inpaint_mode": "teleport",
    }
    assert client.post("/translate-page", json=payload).status_code == 422
