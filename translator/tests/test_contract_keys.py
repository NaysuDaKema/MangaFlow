"""Response contract: exactly 12 top-level keys and 8 keys per block.

``docs/API.md`` freezes those names; the v2 fields (glossary, context, title_id,
inpaint_mode) are *request-only* and must never leak into the response.
"""

from __future__ import annotations

import base64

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
TEXT_KEYS = {"translations", "engine", "cached"}


def _payload(synthetic_png: bytes, **overrides) -> dict:
    payload = {
        "image_base64": base64.b64encode(synthetic_png).decode("ascii"),
        "source_lang": "auto",
        "target_lang": "ru",
        "engine": "echo",
        "render": True,
        "force": True,
        "ocr_only": False,
    }
    payload.update(overrides)
    return payload


def test_page_response_has_exactly_twelve_keys(client, synthetic_png: bytes) -> None:
    body = client.post("/translate-page", json=_payload(synthetic_png)).json()
    assert set(body) == PAGE_KEYS
    assert len(body) == 12
    assert set(body) == PAGE_KEYS, set(body) ^ PAGE_KEYS


def test_every_block_has_exactly_eight_keys(client, synthetic_png: bytes) -> None:
    body = client.post("/translate-page", json=_payload(synthetic_png)).json()
    assert body["blocks"]
    for block in body["blocks"]:
        assert set(block) == BLOCK_KEYS, set(block) ^ BLOCK_KEYS
        assert len(block) == 8


def test_ocr_only_drops_image_base64_and_keeps_eleven_keys(client, synthetic_png: bytes) -> None:
    body = client.post("/translate-page", json=_payload(synthetic_png, ocr_only=True)).json()
    assert "image_base64" not in body
    assert set(body) == PAGE_KEYS - {"image_base64"}
    assert len(body) == 11


def test_v2_request_fields_do_not_leak_into_the_response(client, synthetic_png: bytes) -> None:
    payload = _payload(
        synthetic_png,
        glossary={"a": "б"},
        context="тайтл про школу",
        title_id="title-1",
        inpaint_mode="opencv",
    )
    body = client.post("/translate-page", json=payload).json()
    assert set(body) == PAGE_KEYS
    assert not ({"glossary", "context", "title_id", "inpaint_mode"} & set(body))
    for block in body["blocks"]:
        assert set(block) == BLOCK_KEYS


def test_translate_text_response_has_three_keys(client) -> None:
    body = client.post("/translate-text", json={"texts": ["привет"], "target_lang": "ru", "engine": "echo"}).json()
    assert set(body) == TEXT_KEYS


def test_cache_endpoints_keep_their_contract(client) -> None:
    assert set(client.get("/cache/stats").json()) == {"entries", "bytes"}
    assert set(client.delete("/cache").json()) == {"cleared"}


def test_health_keeps_the_six_frozen_keys(client) -> None:
    body = client.get("/health").json()
    frozen = {"status", "version", "device", "models", "engines", "fonts"}
    assert frozen <= set(body), "the v1 health keys must never disappear"
    assert set(body["models"]) == {"detector", "ocr_ja", "ocr_cjk"}
