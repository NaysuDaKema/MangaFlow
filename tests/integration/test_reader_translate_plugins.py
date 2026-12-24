"""End-to-end reader path, translation round-trip and the plugin sandbox.

Covers, against the real application and the real translation worker:

* ``/catalog`` -> ``/titles/{id}`` -> ``/titles/{id}/chapters`` -> ``/chapters/{id}``
  -> ``/pages`` for a fake source (CONTRACTS.md 1.2, 1.3);
* ``POST /translate`` -> PNG -> second call ``cached: true`` (1.4, criterion 5);
* the SSRF guard still refuses a loopback page URL when the operator did not opt in;
* plugin install -> enable -> search **through the sandbox** (1.8, criteria 2/11);
* ``409 integrity_mismatch`` for a wrong ``integrityHash`` (invariant 4);
* ``403`` for a ``host.fetch`` outside ``allowedDomains`` with nothing sent (invariant 5).
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from app.plugin_host.errors import PluginHostError
from fakes import (
    abi_module,
    manifest_dict,
    plugin_upload,
    search_response,
)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

#: Where the suite writes the machine-readable evidence quoted in ``docs/QA_REPORT.md``.
EVIDENCE_DIR = Path(__file__).resolve().parent / "evidence"

#: One title as returned by the fixture WASM plugin.
PLUGIN_TITLE = {
    "id": "wasm-1",
    "title": "Sandbox Chronicle",
    "external_ids": {"mal": "77701"},
    "type": "manga",
    "year": 2023,
    "original_language": "ja",
    "genres": ["action"],
    "description": "Served by the WASM fixture plugin.",
}


async def test_catalog_title_chapter_pages_against_the_fake_source(client: httpx.AsyncClient) -> None:
    """The reader path is served from the connected (fake) source."""
    catalog = await client.get(
        "/catalog", params={"source": "fakealpha", "page_size": 10}
    )
    assert catalog.status_code == 200, catalog.text
    payload = catalog.json()
    ids = [item["id"] for item in payload["items"]]
    assert ids == ["fakealpha:alpha-1", "fakealpha:alpha-2"]
    assert payload["total"] == 2

    merged = await client.get("/catalog", params={"page_size": 10})
    assert merged.status_code == 200, merged.text
    assert len(merged.json()["items"]) == 4  # both fixture sources contribute

    title = await client.get("/titles/fakealpha:alpha-1")
    assert title.status_code == 200, title.text
    card = title.json()
    assert card["title"] == "Alpha Chronicle"
    assert card["source_ids"] == ["fakealpha:alpha-1"] or card["id"] == "fakealpha:alpha-1"

    chapters = await client.get("/titles/fakealpha:alpha-1/chapters")
    assert chapters.status_code == 200, chapters.text
    chapter_ids = [item["id"] for item in chapters.json()["items"]]
    assert chapter_ids == ["fakealpha:alpha-1-c1", "fakealpha:alpha-1-c2"]

    chapter = await client.get("/chapters/fakealpha:alpha-1-c2")
    assert chapter.status_code == 200, chapter.text
    detail = chapter.json()
    assert len(detail["pages"]) == 3
    assert detail["pages"][0]["url"].startswith("http://127.0.0.1:")

    pages = await client.get("/pages", params={"chapter_id": "fakealpha:alpha-1-c2"})
    assert pages.status_code == 200, pages.text
    assert len(pages.json()["pages"]) == 3


async def test_translate_returns_a_png_and_the_second_call_is_cached(
    client: httpx.AsyncClient, page_server: Any
) -> None:
    """``POST /translate`` renders a PNG through the worker; the repeat call is cached."""
    body = {
        "page_url": page_server.url("page1.png"),
        "source_lang": "ja",
        "target_lang": "ru",
    }
    started = time.perf_counter()
    first = await client.post("/translate", json=body)
    first_wall_ms = (time.perf_counter() - started) * 1000
    assert first.status_code == 200, first.text
    first_payload = first.json()
    assert first_payload["cached"] is False
    assert first_payload["engine"], first_payload
    assert first_payload["page_hash"]
    assert first_payload["width"] == 600 and first_payload["height"] == 800

    image = await client.get(f"/translate/{first_payload['page_hash']}")
    assert image.status_code == 200, image.text
    assert image.headers["content-type"].startswith("image/png")
    assert image.content.startswith(PNG_MAGIC)

    started = time.perf_counter()
    second = await client.post("/translate", json=body)
    second_wall_ms = (time.perf_counter() - started) * 1000
    assert second.status_code == 200, second.text
    second_payload = second.json()
    assert second_payload["cached"] is True
    assert second_payload["page_hash"] == first_payload["page_hash"]

    stats = await client.get("/translate/cache/stats")
    assert stats.status_code == 200, stats.text
    assert stats.json()["hits"] >= 1

    # Measurement for criterion 5 ("second call < 50 ms"): recorded, not asserted, so a
    # slow CI machine cannot turn a performance observation into a false failure.
    (EVIDENCE_DIR / "translate_cache.json").write_text(
        json.dumps(
            {
                "first_call_wall_ms": round(first_wall_ms, 2),
                "first_call_reported_elapsed_ms": first_payload["elapsed_ms"],
                "second_call_wall_ms": round(second_wall_ms, 2),
                "second_call_reported_elapsed_ms": second_payload["elapsed_ms"],
                "cached": second_payload["cached"],
                "cache_stats": stats.json(),
                "page_hash": first_payload["page_hash"],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


async def test_translate_refuses_a_loopback_page_when_the_operator_did_not_opt_in(
    make_app: Any, page_server: Any
) -> None:
    """The SSRF guard is active in the integration environment too (not disabled)."""
    strict_app = await make_app(MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS="false")
    transport = httpx.ASGITransport(app=strict_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as http:
        response = await http.post(
            "/translate", json={"page_url": page_server.url("page1.png"), "target_lang": "ru"}
        )
    assert response.status_code == 400, response.text
    assert response.json()["code"] == "blocked_url"


async def test_plugin_install_enable_and_search_through_the_sandbox(
    app: Any, client: httpx.AsyncClient
) -> None:
    """Install -> enable -> the plugin answers ``search`` from inside the WASM sandbox."""
    module = abi_module(search_response([PLUGIN_TITLE]))
    manifest = manifest_dict(module, plugin_id="fixture_wasm")

    installed = await client.post("/plugins/install", files=plugin_upload(module, manifest))
    assert installed.status_code == 201, installed.text
    card = installed.json()
    assert card["id"] == "fixture_wasm"
    assert card["status"] == "installed"
    assert card["integrityHash"] == manifest["integrityHash"]

    enabled = await client.post("/plugins/fixture_wasm/enable")
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["enabled"] is True

    reloaded = await client.post("/plugins/reload")
    assert reloaded.status_code == 200, reloaded.text
    assert reloaded.json()["items"] == ["fixture_wasm"]

    # F-2 is closed: ``enable``/``reload`` register the loaded adapter themselves, so the
    # plugin serves ``/catalog`` without a manual ``register_into`` call.
    assert "fixture_wasm" in app.state.registry.ids()

    catalog = await client.get("/catalog", params={"source": "fixture_wasm"})
    assert catalog.status_code == 200, catalog.text
    items = catalog.json()["items"]
    assert [item["id"] for item in items] == ["fixture_wasm:wasm-1"]
    assert items[0]["title"] == "Sandbox Chronicle"

    adapter = app.state.plugin_registry.get("fixture_wasm")
    assert adapter is not None
    result = await adapter.search("chronicle")
    assert result.items[0].external_ids == {"mal": "77701"}


async def test_install_refuses_a_wrong_integrity_hash(client: httpx.AsyncClient) -> None:
    """Invariant 4: a mismatching ``integrityHash`` is ``409`` and installs nothing."""
    module = abi_module()
    manifest = manifest_dict(
        module, plugin_id="fixture_bad_hash", integrity="sha256:" + "c" * 64
    )
    response = await client.post("/plugins/install", files=plugin_upload(module, manifest))
    assert response.status_code == 409, response.text
    body = response.json()
    assert body["code"] == "integrity_mismatch"
    assert (await client.get("/plugins")).json()["total"] == 0


async def test_install_accepts_the_hash_of_the_uploaded_module(client: httpx.AsyncClient) -> None:
    """Control for the previous test: the same module with the right hash installs."""
    module = abi_module()
    expected = "sha256:" + hashlib.sha256(module).hexdigest()
    manifest = manifest_dict(module, plugin_id="fixture_good_hash")
    assert manifest["integrityHash"] == expected
    response = await client.post("/plugins/install", files=plugin_upload(module, manifest))
    assert response.status_code == 201, response.text


async def test_host_fetch_outside_allowed_domains_is_refused_without_network(
    app: Any, client: httpx.AsyncClient
) -> None:
    """Invariant 5: a domain outside ``allowedDomains`` raises 403 and sends nothing."""
    module = abi_module()
    manifest = manifest_dict(module, plugin_id="fixture_domains", domains=["example.org"])
    installed = await client.post("/plugins/install", files=plugin_upload(module, manifest))
    assert installed.status_code == 201, installed.text

    proxy = app.state.plugin_manager.proxy
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"ok": True})

    original = proxy.client
    proxy._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(PluginHostError) as excinfo:
            await proxy.fetch(
                "fixture_domains",
                ["example.org"],
                "GET",
                "https://evil.example.net/catalog.json",
            )
        assert excinfo.value.status_code == 403
        assert sent == []  # denied before any transport call, not even DNS
        assert "example.org" in str(excinfo.value.detail)

        allowed = await proxy.fetch(
            "fixture_domains", ["example.org"], "GET", "https://example.org/catalog.json"
        )
        assert json.loads(allowed.body) == {"ok": True}
        assert [str(request.url) for request in sent] == [
            "https://example.org/catalog.json"
        ]
    finally:
        await proxy._client.aclose()
        proxy._client = original
