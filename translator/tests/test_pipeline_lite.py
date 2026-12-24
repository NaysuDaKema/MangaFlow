"""End-to-end lite pipeline (no ML models, no OCR engine, no network)."""

from __future__ import annotations

import asyncio
import base64
import io

import numpy as np
import pytest
from PIL import Image

from worker.cache import DiskCache
from worker.config import Settings
from worker.pipeline import translate_page

PAGE_KEYS = {
    "page_hash",
    "width",
    "height",
    "source_lang",
    "target_lang",
    "engine",
    "cached",
    "elapsed_ms",
    "blocks",
    "image_base64",
    "image_mime",
    "warnings",
}
BLOCK_KEYS = {
    "id",
    "bbox",
    "polygon",
    "source_text",
    "translated_text",
    "confidence",
    "angle",
    "font_size",
}


def _b64(image: bytes) -> str:
    return base64.b64encode(image).decode("ascii")


def _page_payload(synthetic_png: bytes, **overrides) -> dict:
    payload = {
        "image_base64": _b64(synthetic_png),
        "source_lang": "auto",
        "target_lang": "ru",
        "engine": "echo",
        "render": True,
        "force": False,
        "ocr_only": False,
    }
    payload.update(overrides)
    return payload


def test_translate_page_contract_and_result(client, synthetic_png: bytes, synthetic_page: Image.Image) -> None:
    response = client.post("/translate-page", json=_page_payload(synthetic_png))
    assert response.status_code == 200
    body = response.json()
    assert set(body) == PAGE_KEYS
    assert body["width"] == 800 and body["height"] == 1200
    assert body["target_lang"] == "ru" and body["engine"] == "echo"
    assert body["cached"] is False
    assert body["image_mime"] == "image/png"
    assert len(body["page_hash"]) == 64
    assert body["elapsed_ms"] >= 0

    blocks = body["blocks"]
    assert len(blocks) >= 1, "the lite detector must find lettering on the synthetic page"
    for block in blocks:
        assert set(block) == BLOCK_KEYS
        x, y, width, height = block["bbox"]
        assert width > 0 and height > 0
        assert 0 <= x < 800 and 0 <= y < 1200 and x + width <= 800 and y + height <= 1200
        assert len(block["polygon"]) >= 3
        assert block["translated_text"].startswith("[ru] ")
        assert block["confidence"] > 0
        assert block["angle"] == 0.0

    font_sizes = [block["font_size"] for block in blocks]
    assert all(size is None or size >= 9 for size in font_sizes)
    assert any(size and size >= 9 for size in font_sizes), "at least one block must be typeset"

    rendered = Image.open(io.BytesIO(base64.b64decode(body["image_base64"])))
    assert rendered.size == (800, 1200)
    before = np.asarray(synthetic_page.convert("RGB"), dtype=np.int16)
    after = np.asarray(rendered.convert("RGB"), dtype=np.int16)
    assert before.shape == after.shape
    assert np.any(before != after), "the rendered page must differ from the original"

    warnings = body["warnings"]
    assert isinstance(warnings, list)
    assert any("OCR" in warning or "ocr" in warning for warning in warnings)


def test_second_request_is_served_from_cache(client, synthetic_png: bytes) -> None:
    payload = _page_payload(synthetic_png)
    first = client.post("/translate-page", json=payload).json()
    second = client.post("/translate-page", json=payload).json()
    assert first["cached"] is False and second["cached"] is True
    assert second["page_hash"] == first["page_hash"]
    assert second["blocks"] == first["blocks"]
    assert second["image_base64"] == first["image_base64"]
    assert second["elapsed_ms"] <= first["elapsed_ms"] + 5


def test_force_bypasses_the_cache(client, synthetic_png: bytes) -> None:
    payload = _page_payload(synthetic_png)
    client.post("/translate-page", json=payload)
    forced = client.post("/translate-page", json=_page_payload(synthetic_png, force=True)).json()
    assert forced["cached"] is False


def test_ocr_only_omits_the_image(client, synthetic_png: bytes) -> None:
    body = client.post("/translate-page", json=_page_payload(synthetic_png, ocr_only=True)).json()
    assert "image_base64" not in body
    assert body["blocks"], "ocr_only still returns the detected blocks"
    assert all(block["translated_text"] == "" for block in body["blocks"])
    assert all(block["font_size"] is None for block in body["blocks"])


def test_multipart_upload_path(client, synthetic_png: bytes) -> None:
    response = client.post(
        "/translate-page",
        files={"file": ("page.png", synthetic_png, "image/png")},
        data={"target_lang": "ru", "engine": "echo", "source_lang": "auto"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["height"] == 1200 and body["blocks"]
    assert body["image_base64"]


def test_image_url_is_rejected_for_private_hosts(client) -> None:
    response = client.post(
        "/translate-page",
        json={"image_url": "http://127.0.0.1:9/private.png", "target_lang": "ru", "engine": "echo"},
    )
    assert response.status_code == 400
    assert "private" in response.json()["detail"]


def test_missing_image_is_a_clear_400(client) -> None:
    response = client.post("/translate-page", json={"target_lang": "ru", "engine": "echo"})
    assert response.status_code == 400
    assert "no image provided" in response.json()["detail"]


def test_two_image_sources_are_rejected(client, synthetic_png: bytes) -> None:
    response = client.post(
        "/translate-page",
        json=_page_payload(synthetic_png, image_url="https://example.com/1.png"),
    )
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "exactly one image source" in detail and "image_url" in detail and "image_base64" in detail


def test_bad_target_language_is_a_clear_400(client, synthetic_png: bytes) -> None:
    response = client.post("/translate-page", json=_page_payload(synthetic_png, target_lang="tlh"))
    assert response.status_code == 400
    assert "unsupported target language" in response.json()["detail"]


def test_undecodable_image_is_a_clear_400(client) -> None:
    response = client.post(
        "/translate-page",
        json={"image_base64": _b64(b"not an image at all"), "target_lang": "ru", "engine": "echo"},
    )
    assert response.status_code == 400
    assert "image" in response.json()["detail"].lower()


def test_oversized_payload_is_a_clear_400(client, synthetic_png: bytes, monkeypatch: pytest.MonkeyPatch) -> None:
    client.app.state.settings.max_upload_bytes = 64  # type: ignore[attr-defined]
    response = client.post("/translate-page", json=_page_payload(synthetic_png))
    assert response.status_code == 400
    assert "too large" in response.json()["detail"]


def test_cache_stats_and_clear(client, synthetic_png: bytes) -> None:
    client.post("/translate-page", json=_page_payload(synthetic_png))

    stats = client.get("/cache/stats")
    assert stats.status_code == 200
    assert set(stats.json()) == {"entries", "bytes"}
    assert stats.json()["entries"] >= 1 and stats.json()["bytes"] > 0

    cleared = client.delete("/cache")
    assert cleared.status_code == 200
    assert set(cleared.json()) == {"cleared"}
    assert cleared.json()["cleared"] >= 1
    assert client.get("/cache/stats").json() == {"entries": 0, "bytes": 0}


def test_direct_pipeline_run_without_http(tmp_path, synthetic_png: bytes, synthetic_page: Image.Image) -> None:
    """The pipeline function itself, with lite fallbacks and the echo engine."""
    settings = Settings(
        cache_dir=str(tmp_path / "cache"),
        mt_engine="echo",
        device="cpu",
        detector_mode="lite",
        ocr_ja_backend="stub",
        ocr_cjk_backend="stub",
        max_concurrency=1,
    )
    cache = DiskCache(tmp_path / "cache", ttl_seconds=60, max_bytes=8 * 1024 * 1024)
    result = asyncio.run(
        translate_page(
            synthetic_png,
            settings=settings,
            cache=cache,
            source_lang="auto",
            target_lang="ru",
            engine="echo",
        )
    )
    assert result.detector == "lite"
    assert result.ocr_backend == "stub"
    assert result.engine == "echo"
    assert result.cached is False
    assert len(result.blocks) >= 1
    assert result.image_png and len(result.image_png) > 1000
    assert all(block.font_size and block.font_size >= 9 for block in result.blocks if block.translated_text)
    assert result.font_sizes and min(result.font_sizes) >= 9
    for stage in ("detect_ms", "ocr_ms", "translate_ms", "render_ms", "total_ms"):
        assert stage in result.timings
    assert any("OCR" in warning for warning in result.warnings)

    rendered = Image.open(io.BytesIO(result.image_png))
    assert rendered.size == (800, 1200)

    # the cached copy carries the same block metadata
    again = asyncio.run(
        translate_page(
            synthetic_png,
            settings=settings,
            cache=cache,
            source_lang="auto",
            target_lang="ru",
            engine="echo",
        )
    )
    assert again.cached is True
    assert [block.to_api() for block in again.blocks] == [block.to_api() for block in result.blocks]


def test_unconfigured_engine_on_page_is_a_clear_400(
    client, synthetic_png: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page request that asks for an unconfigured engine fails with a clear 400."""
    monkeypatch.delenv("MANGAFLOW_YANDEX_API_KEY", raising=False)
    monkeypatch.delenv("MANGAFLOW_YANDEX_FOLDER_ID", raising=False)
    client.app.state.settings.yandex_api_key = ""  # type: ignore[attr-defined]
    client.app.state.settings.yandex_folder_id = ""  # type: ignore[attr-defined]
    response = client.post("/translate-page", json=_page_payload(synthetic_png, engine="yandex"))
    assert response.status_code == 400
    assert "not configured" in response.json()["detail"]
