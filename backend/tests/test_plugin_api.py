"""API tests for ``/api/v1/plugins`` (CONTRACTS.md 1.8).

The router is mounted on a minimal app so the tests exercise the HTTP contract
(status codes, ``{"detail", "code"}`` bodies, multipart upload) without pulling in the
whole backend application (database, translator, ...).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from app.api.v1.plugins import MAX_MODULE_BYTES, router
from app.plugin_host.registry import PluginRegistry
from fastapi import FastAPI

from test_plugin_support import (
    EXAMPLE_WASM_DIR,
    abi_module,
    make_manager,
    manifest_bytes,
    manifest_dict,
)

STATIC = '{"ok":true,"data":{"ok":true}}'


def build_app(host: Any) -> FastAPI:
    """Mount the plugin router on a bare application."""
    app = FastAPI()
    app.state.plugin_manager = host
    app.state.plugin_registry = PluginRegistry(manager=host)
    app.include_router(router, prefix="/api/v1")
    return app


@pytest.fixture()
async def api(tmp_path: Path) -> Any:
    """``(client, manager)`` bound to a minimal app."""
    host, transport, http_client = make_manager(tmp_path)
    app = build_app(host)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )
    try:
        yield client, host, transport
    finally:
        await client.aclose()
        await host.aclose()
        await http_client.aclose()


def upload(module: bytes, **manifest_kwargs: Any) -> dict[str, Any]:
    """Multipart payload for install/update."""
    return {
        "files": {
            "manifest": ("manifest.json", manifest_bytes(module, **manifest_kwargs), "application/json"),
            "module": ("module.wasm", module, "application/wasm"),
        }
    }


# -------------------------------------------------------------------- install
async def test_install_reports_plugin_version_mismatch(api: Any) -> None:
    """Criterion 1 over HTTP: 409 + ``plugin_version_mismatch``."""
    client, host, _ = api
    module = abi_module()
    response = await client.post(
        "/api/v1/plugins/install", **upload(module, api_version="2.0")
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "plugin_version_mismatch"
    assert body["detail"]
    assert (await client.get("/api/v1/plugins")).json() == {"items": [], "total": 0}


async def test_install_reports_integrity_mismatch(api: Any) -> None:
    """Criterion 2 over HTTP: 409 + ``integrity_mismatch``, nothing installed."""
    client, _, _ = api
    module = abi_module()
    response = await client.post(
        "/api/v1/plugins/install", **upload(module, integrity="sha256:" + "c" * 64)
    )
    assert response.status_code == 409
    assert response.json()["code"] == "integrity_mismatch"
    assert (await client.get("/api/v1/plugins")).json()["total"] == 0


async def test_install_then_registry_card_and_audit(api: Any) -> None:
    """A successful install is visible through the registry, the card and the audit."""
    client, _, _ = api
    module = abi_module(STATIC)
    response = await client.post("/api/v1/plugins/install", **upload(module, plugin_id="api_plug"))
    assert response.status_code == 201, response.text
    card = response.json()
    assert card["id"] == "api_plug"
    assert card["status"] == "installed"
    assert card["enabled"] is False
    assert card["integrityHash"].startswith("sha256:")

    listing = (await client.get("/api/v1/plugins")).json()
    assert listing["total"] == 1
    assert listing["items"][0]["id"] == "api_plug"

    detail = await client.get("/api/v1/plugins/api_plug")
    assert detail.status_code == 200
    assert detail.json()["manifest"]["runtime"] == "wasm"
    assert any(entry["method"] == "install" for entry in detail.json()["audit"])


async def test_oversized_manifest_is_413(api: Any) -> None:
    """The 32 KiB manifest ceiling is enforced on the upload."""
    client, _, _ = api
    module = abi_module()
    payload = manifest_dict(module=module)
    payload["configSchema"] = {"type": "object", "description": "z" * (33 * 1024)}
    response = await client.post(
        "/api/v1/plugins/install",
        files={
            "manifest": ("manifest.json", json.dumps(payload).encode(), "application/json"),
            "module": ("module.wasm", module, "application/wasm"),
        },
    )
    assert response.status_code == 413
    assert response.json()["code"] == "payload_too_large"


async def test_oversized_module_is_413(api: Any) -> None:
    """A module above the upload ceiling is refused."""
    client, _, _ = api
    module = abi_module()
    response = await client.post(
        "/api/v1/plugins/install",
        files={
            "manifest": ("manifest.json", manifest_bytes(module), "application/json"),
            "module": ("module.wasm", b"\x00" * (MAX_MODULE_BYTES + 1), "application/wasm"),
        },
    )
    assert response.status_code == 413


async def test_unknown_plugin_is_404_with_code(api: Any) -> None:
    """Errors carry the machine code from CONTRACTS.md section 0."""
    client, _, _ = api
    response = await client.get("/api/v1/plugins/missing")
    assert response.status_code == 404
    assert response.json()["code"] == "plugin_not_found"


async def test_shipped_example_installs_over_http(api: Any) -> None:
    """The bundled ``example_wasm`` artifact installs and enables through the API."""
    client, _, _ = api
    response = await client.post(
        "/api/v1/plugins/install",
        files={
            "manifest": (
                "manifest.json",
                (EXAMPLE_WASM_DIR / "manifest.json").read_bytes(),
                "application/json",
            ),
            "module": (
                "module.wasm",
                (EXAMPLE_WASM_DIR / "module.wasm").read_bytes(),
                "application/wasm",
            ),
        },
    )
    assert response.status_code == 201, response.text
    enabled = await client.post("/api/v1/plugins/example_wasm/enable")
    assert enabled.status_code == 200
    assert enabled.json()["status"] == "enabled"
    check = await client.post("/api/v1/plugins/example_wasm/check")
    assert check.status_code == 200
    assert check.json()["healthy"] is True


# ------------------------------------------------------------------- lifecycle
async def test_enable_rejects_a_tampered_module(api: Any) -> None:
    """Criterion 2 over HTTP: enabling a swapped module is 409 and leaves it disabled."""
    client, host, _ = api
    module = abi_module(STATIC)
    await client.post("/api/v1/plugins/install", **upload(module, plugin_id="api_plug"))
    record = await host.require("api_plug")
    Path(record.module_path).write_bytes(abi_module('{"ok":true,"data":{"evil":true}}'))

    response = await client.post("/api/v1/plugins/api_plug/enable")
    assert response.status_code == 409
    assert response.json()["code"] == "integrity_mismatch"
    assert (await client.get("/api/v1/plugins/api_plug")).json()["enabled"] is False


async def test_disable_and_delete(api: Any) -> None:
    """``POST /disable`` and ``DELETE`` behave as documented."""
    client, _, _ = api
    module = abi_module(STATIC)
    await client.post("/api/v1/plugins/install", **upload(module, plugin_id="api_plug"))
    await client.post("/api/v1/plugins/api_plug/enable")
    disabled = await client.post("/api/v1/plugins/api_plug/disable")
    assert disabled.json()["status"] == "disabled"

    deleted = await client.delete("/api/v1/plugins/api_plug")
    assert deleted.status_code == 204
    assert (await client.get("/api/v1/plugins/api_plug")).status_code == 404


async def test_update_requires_a_higher_version(api: Any) -> None:
    """``POST /update`` refuses an equal or lower semver with 409 conflict."""
    client, _, _ = api
    module = abi_module(STATIC)
    await client.post(
        "/api/v1/plugins/install", **upload(module, plugin_id="api_plug", version="1.0.0")
    )
    same = await client.post(
        "/api/v1/plugins/api_plug/update",
        **upload(module, plugin_id="api_plug", version="1.0.0"),
    )
    assert same.status_code == 409
    assert same.json()["code"] == "conflict"
    newer_module = abi_module('{"ok":true,"data":{"v":2}}')
    newer = await client.post(
        "/api/v1/plugins/api_plug/update",
        **upload(newer_module, plugin_id="api_plug", version="2.0.0"),
    )
    assert newer.status_code == 200
    assert newer.json()["version"] == "2.0.0"


async def test_validate_endpoint_does_not_persist(api: Any) -> None:
    """``POST /plugins/{id}/validate`` checks a manifest without installing it."""
    client, _, _ = api
    module = abi_module()
    response = await client.post(
        "/api/v1/plugins/api_plug/validate",
        files={
            "manifest": ("manifest.json", manifest_bytes(module, plugin_id="draft"), "application/json"),
            "module": ("module.wasm", module, "application/wasm"),
        },
    )
    assert response.status_code == 200
    assert response.json() == {
        "id": "draft",
        "version": "1.0.0",
        "apiVersion": "1.0",
        "runtime": "wasm",
        "allowedDomains": ["example.org", "*.example.org"],
        "permissions": ["net", "cache", "config"],
        "valid": True,
    }
    assert (await client.get("/api/v1/plugins/draft")).status_code == 404


async def test_reload_returns_loaded_adapters(api: Any) -> None:
    """``POST /plugins/reload`` re-reads enabled plugins."""
    client, _, _ = api
    module = abi_module(STATIC)
    await client.post("/api/v1/plugins/install", **upload(module, plugin_id="api_plug"))
    await client.post("/api/v1/plugins/api_plug/enable")
    response = await client.post("/api/v1/plugins/reload")
    assert response.status_code == 200
    assert response.json() == {"items": ["api_plug"], "total": 1}


# ---------------------------------------------------------------------- config
async def test_config_never_exposes_secrets(api: Any) -> None:
    """Criterion 8: ``GET /plugins/{id}/config`` hides ``is_secret=true`` values."""
    client, _, _ = api
    module = abi_module(STATIC)
    await client.post("/api/v1/plugins/install", **upload(module, plugin_id="api_plug"))
    written = await client.post(
        "/api/v1/plugins/api_plug/config",
        json={"values": {"greeting": "hi", "api_token": "top-secret"}, "secretKeys": ["api_token"]},
    )
    assert written.status_code == 200
    assert written.json()["values"] == {"greeting": "hi"}

    fetched = await client.get("/api/v1/plugins/api_plug/config")
    assert fetched.status_code == 200
    body = fetched.json()
    assert body["values"] == {"greeting": "hi"}
    assert "top-secret" not in json.dumps(body)

    entries = {entry["key"]: entry for entry in body["entries"]}
    assert entries["greeting"]["value"] == "hi"
    assert entries["api_token"]["is_secret"] is True
    assert "value" not in entries["api_token"]


async def test_secret_never_appears_in_the_audit_endpoint(api: Any) -> None:
    """The audit journal cannot leak a secret either."""
    client, _, _ = api
    module = abi_module(STATIC)
    await client.post("/api/v1/plugins/install", **upload(module, plugin_id="api_plug"))
    await client.post(
        "/api/v1/plugins/api_plug/config",
        json={"values": {"sync_git_token": "very-secret"}},
    )
    audit = await client.get("/api/v1/plugins/api_plug/audit")
    assert audit.status_code == 200
    assert "very-secret" not in json.dumps(audit.json())
    assert any(entry["method"] == "config" for entry in audit.json()["items"])


async def test_audit_limit_is_clamped(api: Any) -> None:
    """``limit`` is bounded so the endpoint cannot be used to dump the journal."""
    client, _, _ = api
    module = abi_module(STATIC)
    await client.post("/api/v1/plugins/install", **upload(module, plugin_id="api_plug"))
    response = await client.get("/api/v1/plugins/api_plug/audit?limit=99999")
    assert response.status_code == 200
    assert response.json()["total"] <= 1000
