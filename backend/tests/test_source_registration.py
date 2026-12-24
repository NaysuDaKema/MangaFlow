"""QA gap F-2: a plugin installed over HTTP must become a *source* and survive a restart.

The wiring under test is the backend's: ``PluginManager`` over ``SqlPluginStore`` (not
the in-memory default), one shared runtime per process, and
``PluginRegistry.register_into()`` called by ``/plugins/reload`` and ``/plugins/{id}/enable``.

The plugin module itself is a real, ABI-compliant WASM artifact built with the helper the
sandbox tests ship (``tests/test_plugin_support.py``), so the check is end to end:
install → enable → reload → ``/sources`` → ``/catalog?source=<plugin>`` → restart.
"""

from __future__ import annotations

import json
from typing import Any

from app.db.models_v2 import Plugin
from app.services.plugins import build_plugin_runtime, register_enabled_plugins
from app.sources.registry import SourceRegistry

from test_plugin_support import abi_module, manifest_bytes

#: What the fixture module answers to every ABI call: one searchable title.
SEARCH_PAYLOAD = json.dumps(
    {
        "ok": True,
        "data": {
            "items": [
                {
                    "native_id": "p1",
                    "title": "Plugin Title",
                    "type": "manga",
                    "original_language": "ja",
                    "external_ids": {"mal": "9001"},
                }
            ],
            "total": 1,
            "page": 1,
            "has_more": False,
        },
    }
)

PLUGIN_ID = "probe_evidence"


def _module() -> bytes:
    """A working plugin module returning :data:`SEARCH_PAYLOAD`."""
    return abi_module(SEARCH_PAYLOAD)


async def _install_and_enable(client: Any, plugin_id: str = PLUGIN_ID) -> bytes:
    """``POST /plugins/install`` + ``/enable`` and return the module bytes."""
    module = _module()
    manifest = manifest_bytes(module, plugin_id=plugin_id)
    response = await client.post(
        "/plugins/install",
        files={
            "manifest": ("manifest.json", manifest, "application/json"),
            "module": ("module.wasm", module, "application/wasm"),
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["id"] == plugin_id

    enabled = await client.post(f"/plugins/{plugin_id}/enable")
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["enabled"] is True
    return module


async def test_installed_plugin_becomes_a_source_and_serves_the_catalog(
    client: Any, app: Any
) -> None:
    """QA gap F-2: install → enable → reload → ``/sources`` → non-empty ``/catalog``."""
    await _install_and_enable(client)

    # The plugin is stored in the SQL registry, not in a per-request manager.
    async with app.state.database.session() as session:
        row = await session.get(Plugin, PLUGIN_ID)
        assert row is not None
        assert row.enabled is True
        assert row.integrity_hash.startswith("sha256:")

    reloaded = await client.post("/plugins/reload")
    assert reloaded.status_code == 200
    body = reloaded.json()
    # The documented response shape is preserved for the sandbox agent's own tests.
    assert body == {"items": [PLUGIN_ID], "total": 1}, body

    sources = await client.get("/sources")
    ids = {item["id"]: item for item in sources.json()["items"]}
    assert PLUGIN_ID in ids, sorted(ids)
    assert ids[PLUGIN_ID]["enabled"] is True

    catalog = await client.get("/catalog", params={"source": PLUGIN_ID})
    assert catalog.status_code == 200, catalog.text
    items = catalog.json()["items"]
    assert items, "criterion 2: an installed plugin must serve a non-empty catalog"
    assert items[0]["source_id"] == PLUGIN_ID
    assert items[0]["id"] == f"{PLUGIN_ID}:p1"


async def test_plugin_survives_a_restart(client: Any, app: Any) -> None:
    """QA gap F-2: a fresh manager over the same database still sees the plugin.

    This is exactly what the QA probe measured (``fresh_manager_sees_plugins: []``):
    the default ``PluginManager`` store is in-memory, so a new process lost every
    installed plugin. The backend now builds the manager over ``SqlPluginStore``.
    """
    await _install_and_enable(client)
    settings = app.state.settings

    # 1. a brand-new runtime (what the next process would build) sees the plugin
    runtime = build_plugin_runtime(settings, app.state.database)
    assert runtime is not None
    records = await runtime.manager.list_records()
    assert PLUGIN_ID in {record.id for record in records}
    assert runtime.store.__class__.__name__ == "SqlPluginStore"

    # 2. and registering its adapters yields a usable source again
    fresh = SourceRegistry(settings=settings)
    try:
        async with app.state.database.session() as session:
            registered, label = await register_enabled_plugins(
                session, settings, fresh, runtime=runtime
            )
        assert registered >= 1
        assert label == "wasm"
        assert PLUGIN_ID in fresh.ids()
        adapter = fresh.get(PLUGIN_ID)
        result = await adapter.search(None)
        assert [item.native_id for item in result.items] == ["p1"]
    finally:
        await fresh.aclose()
        await runtime.aclose()


async def test_disabled_plugin_stops_being_served(client: Any, app: Any) -> None:
    """``/disable`` removes the plugin from the served set (no stale adapter)."""
    await _install_and_enable(client)
    await client.post("/plugins/reload")

    disabled = await client.post(f"/plugins/{PLUGIN_ID}/disable")
    assert disabled.status_code == 200
    assert disabled.json()["enabled"] is False

    sources = {item["id"]: item for item in (await client.get("/sources")).json()["items"]}
    assert sources[PLUGIN_ID]["enabled"] is False
    catalog = await client.get("/catalog", params={"source": PLUGIN_ID})
    assert catalog.status_code == 409, catalog.text

    async with app.state.database.session() as session:
        row = await session.get(Plugin, PLUGIN_ID)
        assert row is not None and row.enabled is False


async def test_enable_registers_without_an_explicit_reload(client: Any, app: Any) -> None:
    """``/enable`` itself wires the source, so the client needs no second call."""
    await _install_and_enable(client)
    sources = {item["id"] for item in (await client.get("/sources")).json()["items"]}
    assert PLUGIN_ID in sources

    catalog = await client.get("/catalog", params={"source": PLUGIN_ID})
    assert catalog.status_code == 200
    assert catalog.json()["items"]


async def test_plugins_use_one_directory(client: Any, app: Any) -> None:
    """Gap F-4: the sandbox and the backend agree on ``MANGAFLOW_PLUGINS_DIR``."""
    config = app.state.settings
    assert config.plugin_runtime_dir == config.plugins_path
    # ``app.main`` passes the backend's path explicitly, so the manager's effective root
    # is the backend's directory regardless of how the sandbox settings were built.
    assert app.state.plugin_manager.root == config.plugins_path

    # The installed module really lands in that directory (not in app/sources/plugins).
    await _install_and_enable(client)
    async with app.state.database.session() as session:
        row = await session.get(Plugin, PLUGIN_ID)
    assert row is not None
    from pathlib import Path

    module_path = Path(row.module_path)
    assert module_path.parent.parent == config.plugins_path
    assert module_path.is_file()


def test_default_plugins_dir_matches_the_contract() -> None:
    """``MANGAFLOW_PLUGINS_DIR`` defaults to ``./data/plugins`` (contract section 7)."""
    from pathlib import Path

    from app.core.config import BACKEND_DIR, Settings
    from app.plugin_host.config import PluginHostSettings

    settings = Settings(_env_file=None)
    assert settings.plugins_dir == "./data/plugins"
    assert settings.plugin_runtime_dir == Path(BACKEND_DIR) / "data" / "plugins"
    # A fresh sandbox settings object resolves the same relative value against the same
    # root, so both layers point at one directory by default.
    assert PluginHostSettings().plugins_path() == settings.plugins_path


def test_sandbox_plugin_title_subclass_keeps_external_ids() -> None:
    """The sandbox's ``PluginTitle`` stays compatible with the widened base model."""
    from app.plugin_host.registry import PluginTitle
    from app.sources.models import RawTitle

    title = PluginTitle(
        source_id="probe", native_id="1", title="T", external_ids={"mal": "5"}
    )
    assert isinstance(title, RawTitle)
    assert title.external_ids == {"mal": "5"}
    payload = title.to_dict()
    assert payload["external_ids"] == {"mal": "5"}
    restored = PluginTitle.from_dict(payload)
    assert restored.external_ids == {"mal": "5"}
    # The base class round-trips the same ids through its own serialisation.
    assert RawTitle.from_dict(title.to_dict()).external_ids == {"mal": "5"}
