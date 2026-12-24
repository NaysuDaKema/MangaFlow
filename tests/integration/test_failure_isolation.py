"""Failure isolation (invariant 6) and the JS sandbox limitation (CONTRACTS.md 4.5).

* two plugins are installed, one traps on every call: the neighbour still answers and
  the backend keeps serving ``/catalog``, ``/health`` and ``/metrics``;
* a source adapter that raises does not fail the whole catalog request;
* a ``runtime: "js"`` plugin is refused with ``503 sandbox_unavailable`` because the
  QuickJS-in-WASM artifact is not shipped, and the host does **not** fall back to
  running JavaScript inside the Python process (D-01).
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from app.plugin_host.errors import PluginHostError
from fakes import (
    abi_module,
    install_fake_sources,
    manifest_dict,
    plugin_upload,
    repo_root,
    search_response,
)

GOOD_TITLE = {
    "id": "isolation-1",
    "title": "Isolation Chronicle",
    "external_ids": {"mal": "88001"},
    "type": "manga",
    "year": 2024,
}
JS_SOURCE = (
    "globalThis.mangaflow_handlers = {"
    "  async search(query, filters) { return { items: [] }; },"
    "  async health() { return { ok: true }; },"
    "};"
)


async def test_one_trapping_plugin_does_not_break_its_neighbour_or_the_backend(
    app: Any, client: httpx.AsyncClient
) -> None:
    """Invariant 6 across the sandbox boundary."""
    good_module = abi_module(search_response([GOOD_TITLE]))
    good_manifest = manifest_dict(good_module, plugin_id="fixture_good")
    trap_module = abi_module(behavior="trap")
    trap_manifest = manifest_dict(trap_module, plugin_id="fixture_trap")

    for module, manifest in ((good_module, good_manifest), (trap_module, trap_manifest)):
        installed = await client.post("/plugins/install", files=plugin_upload(module, manifest))
        assert installed.status_code == 201, installed.text
        enabled = await client.post(f"/plugins/{manifest['id']}/enable")
        assert enabled.status_code == 200, enabled.text

    reloaded = await client.post("/plugins/reload")
    assert reloaded.status_code == 200, reloaded.text
    assert sorted(reloaded.json()["items"]) == ["fixture_good", "fixture_trap"]

    # ``enable`` registers both adapters as sources (F-2 fix); no manual wiring here.
    assert {"fixture_good", "fixture_trap"} <= set(app.state.registry.ids())

    catalog = await client.get("/catalog")
    assert catalog.status_code == 200, catalog.text
    ids = {item["id"] for item in catalog.json()["items"]}
    assert "fixture_good:isolation-1" in ids  # the healthy neighbour answered
    assert all("fixture_trap" not in item for item in ids)

    health = await client.get("/health")
    assert health.status_code == 200, health.text
    assert health.json()["status"] in {"ok", "degraded"}

    metrics = await client.get("/metrics")
    assert metrics.status_code == 200, metrics.text
    assert "mangaflow_" in metrics.text

    trap = app.state.plugin_registry.get("fixture_trap")
    assert trap is not None
    with pytest.raises(PluginHostError):
        await trap.search("anything")

    # The good plugin is still usable after its neighbour trapped.
    good = app.state.plugin_registry.get("fixture_good")
    assert good is not None
    result = await good.search("anything")
    assert [item.native_id for item in result.items] == ["isolation-1"]


async def test_a_failing_source_does_not_fail_the_whole_catalog_request(
    make_app: Any, page_server: Any, open_client: Any
) -> None:
    """The catalog isolates a broken adapter (same property as the plugin case)."""
    application = await make_app()
    install_fake_sources(application, page_server, exploding=True)
    client = await open_client(application)

    catalog = await client.get("/catalog")
    assert catalog.status_code == 200, catalog.text
    assert {item["id"] for item in catalog.json()["items"]} >= {
        "fakealpha:alpha-1",
        "fakebeta:beta-1",
    }

    single = await client.get("/catalog", params={"source": "fakeexplode"})
    assert single.status_code == 502, single.text
    assert single.json()["code"] == "upstream_error"

    health = await client.get("/health")
    assert health.status_code == 200, health.text


async def test_js_plugin_is_sandbox_unavailable_and_never_falls_back_to_python(
    app: Any, client: httpx.AsyncClient
) -> None:
    """CONTRACTS.md 4.5 / D-01: no QuickJS artifact -> ``503 sandbox_unavailable``."""
    runtime_artifact = repo_root() / "backend" / "app" / "plugin_host" / "runtime" / "quickjs.wasm"
    assert not runtime_artifact.is_file(), (
        "the QuickJS artifact appeared: this test documents the 'not shipped' state and "
        "must be revisited (see docs/QA_REPORT.md)"
    )

    module = JS_SOURCE.encode("utf-8")
    manifest = manifest_dict(module, plugin_id="fixture_js", runtime="js")
    installed = await client.post("/plugins/install", files=plugin_upload(module, manifest))
    assert installed.status_code == 201, installed.text
    assert installed.json()["runtime"] == "js"

    enabled = await client.post("/plugins/fixture_js/enable")
    assert enabled.status_code == 200, enabled.text
    card = enabled.json()
    assert card["enabled"] is True
    assert "sandbox_unavailable" in str(card["lastError"])

    reloaded = await client.post("/plugins/reload")
    assert reloaded.status_code == 200, reloaded.text
    assert reloaded.json()["items"] == []  # never loaded, never executed

    assert "fixture_js" not in app.state.registry.ids()
    catalog = await client.get("/catalog", params={"source": "fixture_js"})
    assert catalog.status_code == 404, catalog.text
    assert catalog.json()["code"] == "source_not_found"

    audit = await client.get("/plugins/fixture_js/audit")
    assert audit.status_code == 200, audit.text
    codes = {entry["error_code"] for entry in audit.json()["items"]}
    assert "sandbox_unavailable" in codes

    check = await client.post("/plugins/fixture_js/check")
    assert check.status_code == 200, check.text

    backend_alive = await client.get("/health")
    assert backend_alive.status_code == 200, backend_alive.text
