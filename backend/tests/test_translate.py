"""Translation endpoints with a mocked worker and the real cache path."""

from __future__ import annotations

import base64

import pytest
from app.core.config import Settings
from app.services.images import ImageTarget
from app.services.translator_client import (
    TranslatedBlock,
    TranslatedPage,
    TranslatorClient,
)

#: 1x1 transparent PNG.
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)
PAGE_URL = "https://cdn.example.invalid/1.png"


class FakeTranslator:
    """Stand-in for :class:`TranslatorClient` returning a fixed page."""

    enabled = True

    def __init__(self, cached: bool = False) -> None:
        self.calls = 0
        self.cached = cached

    async def translate_page(self, **kwargs: object) -> TranslatedPage:
        """Return one deterministic translated page."""
        self.calls += 1
        return TranslatedPage(
            page_hash="hash-abc",
            width=800,
            height=1200,
            source_lang="ja",
            target_lang=str(kwargs.get("target_lang") or "ru"),
            engine="echo",
            cached=self.cached,
            elapsed_ms=42,
            blocks=[TranslatedBlock(id=0, bbox=[0.0, 0.0, 10.0, 10.0])],
            image_bytes=PNG_BYTES,
            image_mime="image/png",
        )

    async def aclose(self) -> None:
        """Nothing to release."""
        return None


@pytest.fixture
def fake_page_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip DNS validation of the page URL inside the translate routes."""

    async def _validate(url: str, settings: Settings | None = None) -> ImageTarget:
        return ImageTarget(url=url, scheme="https", host="cdn.example.invalid", port=443)

    monkeypatch.setattr("app.api.v1.translate.validate_image_url", _validate)


async def test_translate_persists_and_serves_png(app, client, fake_page_url) -> None:
    """A successful translation is cached, served and counted as a miss."""
    translator = FakeTranslator()
    app.state.translator = translator
    response = await client.post(
        "/translate",
        json={
            "page_url": PAGE_URL,
            "target_lang": "ru",
            "chapter_id": "fake:t1-c1",
            "page_index": 0,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["page_hash"] == "hash-abc"
    assert body["cached"] is False
    assert body["engine"] == "echo"
    assert body["blocks"] == 1
    assert body["image_url"] == "/api/v1/translate/hash-abc"
    assert body["width"] == 800 and body["height"] == 1200
    assert body["elapsed_ms"] == 42

    image = await client.get("/translate/hash-abc")
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/png"
    assert image.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert image.content == PNG_BYTES

    stats = (await client.get("/translate/cache/stats")).json()
    assert stats["entries"] == 1
    assert stats["bytes"] == len(PNG_BYTES)
    assert stats["misses"] == 1


async def test_translate_second_call_is_cached(app, client, fake_page_url) -> None:
    """Our own store makes a repeat request a cache hit."""
    translator = FakeTranslator()
    app.state.translator = translator
    await client.post("/translate", json={"page_url": PAGE_URL})
    again = await client.post("/translate", json={"page_url": PAGE_URL})
    assert again.json()["cached"] is True
    stats = (await client.get("/translate/cache/stats")).json()
    assert stats["hits"] == 1
    assert stats["misses"] == 1
    assert stats["hit_rate"] == 0.5


async def test_translate_unknown_hash_is_404(client) -> None:
    """Unknown or evicted hashes are ``404``."""
    response = await client.get("/translate/deadbeef")
    assert response.status_code == 404
    assert "detail" in response.json()


async def test_translate_rejects_relative_page_url(app, client, fake_page_url) -> None:
    """Only absolute http(s) pages can be handed to the worker."""
    app.state.translator = FakeTranslator()
    response = await client.post(
        "/translate", json={"page_url": "/api/v1/local/file/abc"}
    )
    assert response.status_code == 400


async def test_translate_worker_disabled_is_503(app, client, fake_page_url) -> None:
    """A disabled worker yields ``503`` with a clear detail, not a 500."""
    app.state.translator = TranslatorClient(Settings(translator_enabled=False))
    response = await client.post("/translate", json={"page_url": PAGE_URL})
    assert response.status_code == 503
    detail = response.json()["detail"].lower()
    assert "disabled" in detail or "unreachable" in detail
    # The rest of the API keeps working.
    assert (await client.get("/health")).status_code == 200


async def test_batch_translate_returns_completed(app, client, fake_page_url) -> None:
    """Batches are processed inline and report per-page results."""
    app.state.translator = FakeTranslator()
    response = await client.post(
        "/translate/batch",
        json={
            "pages": [
                {"page_url": PAGE_URL, "page_index": 0},
                {"page_url": "https://cdn.example.invalid/2.png", "page_index": 1},
            ],
            "target_lang": "ru",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "completed"
    assert body["job_id"]
    assert len(body["results"]) == 2
    assert body["results"][0]["image_url"] == "/api/v1/translate/hash-abc"
    assert body["failed"] == []


async def test_batch_translate_empty_and_clear_cache(app, client, fake_page_url) -> None:
    """An empty batch is a no-op; clearing the cache frees the entries."""
    empty = (await client.post("/translate/batch", json={"pages": []})).json()
    assert empty["status"] == "completed"
    assert empty["results"] == [] and empty["failed"] == [] and empty["job_id"]

    app.state.translator = FakeTranslator()
    await client.post("/translate", json={"page_url": PAGE_URL})
    cleared = await client.delete("/translate/cache", params={"older_than_days": 0})
    assert cleared.json() == {"cleared": 1, "bytes_freed": len(PNG_BYTES)}
    assert (await client.get("/translate/hash-abc")).status_code == 404
    assert (await client.get("/translate/cache/stats")).json()["entries"] == 0
