"""Lifecycle, isolation, secrets and the adapter bridge.

Acceptance criteria covered here:

* 2 - a tampered ``integrityHash`` is refused at install *and* at enable;
* 4 - a crashing plugin is audited, marked ``degraded``, and leaves every other plugin
  and the backend working (two-plugin test);
* 5 - a plugin that overruns the memory limit is killed and marked ``degraded``;
* 8 - ``is_secret=true`` values never leave ``GET /plugins/{id}/config`` or the audit.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from app.plugin_host.config import PluginHostSettings
from app.plugin_host.errors import (
    AbiViolationError,
    IntegrityMismatchError,
    PluginConflictError,
    PluginDegradedError,
    PluginNotFoundError,
    PluginTrapError,
    PluginVersionMismatchError,
    SandboxUnavailableError,
)
from app.plugin_host.executor import BridgedHostEnvironment, PluginCache
from app.plugin_host.js_runtime import (
    load_js_runtime,
    verify_js_source,
)
from app.plugin_host.registry import PluginRegistry, PluginTitle
from app.plugin_host.store import InMemoryPluginStore, StoreAuditSink

from test_plugin_support import (
    EXAMPLE_JS_DIR,
    EXAMPLE_WASM_DIR,
    RecordingTransport,
    abi_module,
    make_manager,
    manifest_bytes,
    manifest_dict,
)

STATIC = '{"ok":true,"data":{"ok":true,"title":"static"}}'


@pytest.fixture()
async def manager(tmp_path: Path) -> Any:
    """A plugin manager with a recording HTTP transport, torn down after the test."""
    host, transport, client = make_manager(tmp_path)
    host.transport = transport
    try:
        yield host
    finally:
        await host.aclose()
        await client.aclose()


def stub_quickjs_runtime() -> bytes:
    """A contract-compliant stand-in for the QuickJS-in-WASM artifact.

    It implements the plugin ABI plus ``mf_set_source`` and *traps if the host never
    uploaded a script*, so a passing call proves the whole ``runtime: "js"`` path
    (locate artifact -> validate imports -> upload source -> call) works.
    """
    from test_plugin_support import wat_to_wasm

    return wat_to_wasm(
        """
        (module
          (import "mangaflow_env" "api_version" (func $api (result i32)))
          (memory (export "memory") 2)
          (global $bump (mut i32) (i32.const 65536))
          (global $result_len (mut i32) (i32.const 0))
          (global $source_len (mut i32) (i32.const 0))
          (data (i32.const 1024) "{\\"ok\\":true,\\"data\\":{\\"ok\\":true,\\"stub\\":true}}\\00")
          (func $strlen (param $ptr i32) (result i32)
            (local $n i32)
            (block $done
              (loop $loop
                (br_if $done (i32.eqz (i32.load8_u (i32.add (local.get $ptr) (local.get $n)))))
                (local.set $n (i32.add (local.get $n) (i32.const 1)))
                (br $loop)))
            local.get $n)
          (func (export "mf_alloc") (param $len i32) (result i32)
            (local $ptr i32) (local $need i32)
            global.get $bump
            local.set $ptr
            local.get $ptr local.get $len i32.add local.set $need
            local.get $need global.set $bump
            local.get $ptr)
          (func (export "mf_free") (param i32 i32))
          (func (export "mf_result_len") (result i32) global.get $result_len)
          (func (export "mf_set_source") (param $ptr i32) (param $len i32)
            (if (i32.ne (call $api) (i32.const 100)) (then (unreachable)))
            local.get $len global.set $source_len)
          (func (export "mf_call") (param $req_ptr i32) (param $req_len i32) (result i32)
            (if (i32.eqz (global.get $source_len)) (then (unreachable)))
            (global.set $result_len (call $strlen (i32.const 1024)))
            (i32.const 1024))
        )
        """
    )


# ----------------------------------------------------------------- happy path
async def test_install_enable_disable_uninstall(manager: object) -> None:
    """The full lifecycle moves the record and the files as documented."""
    module = abi_module()
    record = await manager.install(manifest_bytes(module), module)
    assert record.status == "installed"
    assert record.enabled is False
    directory = Path(manager.settings.plugins_dir) / "test_plugin"
    assert (directory / "module.wasm").read_bytes() == module
    assert (directory / "manifest.json").exists()

    enabled = await manager.enable(record.id)
    assert enabled.enabled is True
    assert enabled.status == "enabled"

    disabled = await manager.disable(record.id)
    assert disabled.enabled is False
    assert disabled.status == "disabled"

    await manager.uninstall(record.id)
    with pytest.raises(PluginNotFoundError):
        await manager.require(record.id)
    assert not directory.exists()


async def test_unknown_plugin_is_404(manager: object) -> None:
    """Every lifecycle call on an unknown id is a 404."""
    for call in (
        manager.enable("nope"),
        manager.disable("nope"),
        manager.uninstall("nope"),
        manager.check("nope"),
    ):
        with pytest.raises(PluginNotFoundError) as info:
            await call
        assert info.value.status_code == 404


async def test_install_rejects_api_version_2(manager: object) -> None:
    """Criterion 1: install must answer ``409 plugin_version_mismatch``."""
    module = abi_module()
    with pytest.raises(PluginVersionMismatchError) as info:
        await manager.install(manifest_bytes(module, api_version="2.0"), module)
    assert info.value.status_code == 409
    assert info.value.code == "plugin_version_mismatch"
    assert await manager.list_records() == []


async def test_install_rejects_builtin_id(manager: object) -> None:
    """A plugin cannot take over a built-in source id."""
    module = abi_module()
    with pytest.raises(PluginConflictError):
        await manager.install(manifest_bytes(module, plugin_id="mangadex"), module)


async def test_duplicate_install_is_409(manager: object) -> None:
    """Installing the same id twice points at ``/update``."""
    module = abi_module()
    await manager.install(manifest_bytes(module), module)
    with pytest.raises(PluginConflictError) as info:
        await manager.install(manifest_bytes(module), module)
    assert "update" in info.value.detail


# ------------------------------------------------------------------ integrity
async def test_tampered_hash_is_not_installed(manager: object) -> None:
    """Criterion 2: a wrong hash writes nothing at all."""
    module = abi_module()
    tampered = manifest_bytes(module, integrity="sha256:" + "a" * 64)
    with pytest.raises(IntegrityMismatchError) as info:
        await manager.install(tampered, module)
    assert info.value.status_code == 409
    assert info.value.code == "integrity_mismatch"
    assert await manager.list_records() == []
    assert not (Path(manager.settings.plugins_dir) / "test_plugin").exists()


async def test_module_swapped_on_disk_cannot_be_enabled(manager: object) -> None:
    """Criterion 2: the hash is re-verified on every enable."""
    module = abi_module()
    record = await manager.install(manifest_bytes(module), module)
    installed = Path(record.module_path)
    installed.write_bytes(abi_module('{"ok":true,"data":{"evil":true}}'))

    with pytest.raises(IntegrityMismatchError) as info:
        await manager.enable(record.id)
    assert info.value.code == "integrity_mismatch"
    after = await manager.require(record.id)
    assert after.enabled is False, "a failed enable must not enable the plugin"
    assert after.status != "enabled"
    audit = await manager.audit_entries(record.id)
    assert any(entry.error_code == "integrity_mismatch" for entry in audit)


async def test_reinstall_after_fixing_the_module_succeeds(manager: object) -> None:
    """Restoring the correct bytes makes the enable pass again."""
    module = abi_module()
    record = await manager.install(manifest_bytes(module), module)
    Path(record.module_path).write_bytes(module)
    assert (await manager.enable(record.id)).enabled is True


# --------------------------------------------------------------------- update
async def test_update_requires_a_higher_version(manager: object) -> None:
    """``update`` accepts only a strictly higher semver."""
    module = abi_module()
    record = await manager.install(manifest_bytes(module, version="1.0.0"), module)
    with pytest.raises(PluginConflictError) as info:
        await manager.update(record.id, manifest_bytes(module, version="1.0.0"), module)
    assert info.value.status_code == 409
    with pytest.raises(PluginConflictError):
        await manager.update(record.id, manifest_bytes(module, version="0.9.0"), module)
    updated = await manager.update(
        record.id, manifest_bytes(module, version="1.1.0"), module
    )
    assert updated.version == "1.1.0"
    assert (await manager.require(record.id)).version == "1.1.0"


async def test_update_rejects_a_different_id(manager: object) -> None:
    """The manifest id must match the installed plugin."""
    module = abi_module()
    record = await manager.install(manifest_bytes(module), module)
    with pytest.raises(PluginConflictError):
        await manager.update(
            record.id, manifest_bytes(module, plugin_id="other", version="2.0.0"), module
        )


async def test_update_verifies_the_new_hash(manager: object) -> None:
    """A wrong hash aborts the update and leaves the old version in place."""
    module = abi_module()
    record = await manager.install(manifest_bytes(module, version="1.0.0"), module)
    with pytest.raises(IntegrityMismatchError):
        await manager.update(
            record.id,
            manifest_bytes(module, version="2.0.0", integrity="sha256:" + "b" * 64),
            module,
        )
    assert (await manager.require(record.id)).version == "1.0.0"


# -------------------------------------------------------- fault isolation (4)
async def test_crashing_plugin_does_not_affect_other_plugins(manager: object) -> None:
    """Criterion 4: a trapped plugin is degraded; its neighbour keeps working."""
    crashing = abi_module(response='{"ok":true,"data":{"ok":true}}', behavior="trap")
    healthy = abi_module(STATIC)
    await manager.install(manifest_bytes(crashing, plugin_id="crasher"), crashing)
    await manager.enable("crasher")
    await manager.install(manifest_bytes(healthy, plugin_id="healthy"), healthy)
    await manager.enable("healthy")

    registry = PluginRegistry(manager=manager)
    adapters = {adapter.id: adapter for adapter in await registry.load_enabled()}
    assert set(adapters) == {"crasher", "healthy"}

    with pytest.raises(PluginTrapError) as info:
        await adapters["crasher"].search("anything")
    assert info.value.code == "plugin_trap"

    record = await manager.require("crasher")
    assert record.status == "degraded"
    assert record.last_error

    # The neighbour still answers, and the backend is alive (no exception leaked).
    result = await adapters["healthy"].search("anything")
    assert result.page == 1
    neighbour_title = await adapters["healthy"].get_title("any-id")
    assert neighbour_title.source_id == "healthy"
    await adapters["healthy"].health()

    # The failure is journaled with its code.
    entries = await manager.audit_entries("crasher")
    assert any(entry.error_code == "plugin_trap" for entry in entries)
    assert manager.metrics.snapshot()["degraded_total"]["crasher"] == 1  # type: ignore[index]


async def test_degraded_plugin_is_excluded_from_the_next_load(manager: object) -> None:
    """A degraded plugin is skipped by ``load_enabled`` while others still load."""
    crashing = abi_module(behavior="trap")
    healthy = abi_module(STATIC)
    await manager.install(manifest_bytes(crashing, plugin_id="crasher"), crashing)
    await manager.enable("crasher")
    await manager.install(manifest_bytes(healthy, plugin_id="healthy"), healthy)
    await manager.enable("healthy")

    registry = PluginRegistry(manager=manager)
    adapters = {adapter.id: adapter for adapter in await registry.load_enabled()}
    with pytest.raises(PluginTrapError):
        await adapters["crasher"].search("x")

    reloaded = {adapter.id for adapter in await registry.reload()}
    assert reloaded == {"healthy"}


async def test_degraded_plugin_reports_503_on_the_next_call(manager: object) -> None:
    """A degraded plugin refuses further work instead of retrying in a loop."""
    crashing = abi_module(behavior="trap")
    await manager.install(manifest_bytes(crashing, plugin_id="crasher"), crashing)
    await manager.enable("crasher")
    executor = await manager.prepare_executor("crasher")
    with pytest.raises(PluginTrapError):
        await executor.call("search")
    with pytest.raises(PluginDegradedError) as info:
        await executor.call("search")
    assert info.value.status_code == 503


async def test_executor_rebuilds_after_update(manager: object) -> None:
    """Updating a plugin discards the compiled module (the new bytes are used)."""
    module = abi_module(STATIC)
    record = await manager.install(manifest_bytes(module, version="1.0.0"), module)
    await manager.enable(record.id)
    executor = await manager.prepare_executor(record.id)
    assert (await executor.call("health"))["title"] == "static"

    replacement = abi_module('{"ok":true,"data":{"ok":true,"title":"v2"}}')
    await manager.update(
        record.id, manifest_bytes(replacement, version="1.1.0"), replacement
    )
    fresh = await manager.prepare_executor(record.id)
    assert (await fresh.call("health"))["title"] == "v2"


# ------------------------------------------------------------------ memory (5)
async def test_plugin_over_the_memory_limit_is_killed_and_degraded(
    manager_factory: object,
) -> None:
    """Criterion 5: an over-allocating plugin is killed and marked ``degraded``."""
    from app.plugin_host.errors import PluginOutOfMemoryError

    host, _, client = manager_factory(memory_mb=1)  # type: ignore[operator]
    try:
        hog = abi_module(memory_pages=64)  # 4 MiB minimum > 1 MiB limit
        await host.install(manifest_bytes(hog, plugin_id="hog"), hog)
        await host.enable("hog")
        executor = await host.prepare_executor("hog")

        with pytest.raises(PluginOutOfMemoryError) as info:
            await executor.call("health")
        assert info.value.code == "plugin_out_of_memory"
        assert info.value.status_code == 503

        record = await host.require("hog")
        assert record.status == "degraded"
        assert "memory" in (record.last_error or "").lower()
        entries = await host.audit_entries("hog")
        assert any(entry.error_code == "plugin_out_of_memory" for entry in entries)
        assert host.metrics.snapshot()["degraded_total"]["hog"] >= 1  # type: ignore[index]

        # Once degraded, the plugin refuses further work (no retry storm) ...
        with pytest.raises(PluginDegradedError):
            await executor.call("health")
        # ... and is dropped from the next load, while the backend stays alive.
        assert await PluginRegistry(manager=host).load_enabled() == []
    finally:
        await host.aclose()
        await client.aclose()


# ------------------------------------------------------------------- secrets (8)
async def test_secrets_are_hidden_from_public_config_and_audit(manager: object) -> None:
    """Criterion 8: ``is_secret=true`` never leaves the host."""
    module = abi_module()
    record = await manager.install(manifest_bytes(module), module)
    await manager.set_config(
        record.id,
        {"greeting": "hello", "api_token": "super-secret-value"},
        secret_keys={"api_token"},
    )
    public = await manager.public_config(record.id)
    assert public == {"greeting": "hello"}
    assert "super-secret-value" not in json.dumps(public)

    entries = await manager.config_entries(record.id)
    assert entries["api_token"].is_secret is True
    assert entries["api_token"].value == "super-secret-value"  # internal view only
    assert entries["greeting"].is_secret is False

    # The plugin itself may read its own secret (needed for authenticated sources) ...
    assert entries["api_token"].value == "super-secret-value"
    # ... but no audit row ever contains it.
    journal = [entry.to_dict() for entry in await manager.audit_entries(record.id, limit=200)]
    assert "super-secret-value" not in json.dumps(journal)


async def test_secret_looking_keys_are_auto_classified(manager: object) -> None:
    """A key named like a secret is stored as one even without ``secretKeys``."""
    module = abi_module()
    record = await manager.install(manifest_bytes(module), module)
    await manager.set_config(record.id, {"sync_git_token": "abc", "page_size": 20})
    public = await manager.public_config(record.id)
    assert public == {"page_size": 20}


async def test_store_audit_sink_is_a_safe_sink(manager: object) -> None:
    """``StoreAuditSink`` buffers and flushes without blocking a worker thread."""
    from app.plugin_host.audit import AuditEntry

    store = InMemoryPluginStore()
    sink = StoreAuditSink(store)
    sink.record(AuditEntry(plugin_id="plug", ok=True, method="health"))
    sink.record(AuditEntry(plugin_id="plug", ok=False, method="search"))
    assert sink.pending_count() == 2
    assert await sink.flush() == 2
    assert sink.pending_count() == 0
    assert len(await store.list_audit("plug")) == 2


async def test_config_get_is_available_to_the_guest_environment() -> None:
    """``config_get`` inside the sandbox returns the plugin's own (including secret)."""
    from app.plugin_host.proxy import NetworkProxy

    settings = PluginHostSettings(rpm=10)
    proxy = NetworkProxy(settings)
    loop = __import__("asyncio").get_running_loop()
    environment = BridgedHostEnvironment(
        plugin_id="plug",
        allowed_domains=("example.org",),
        proxy=proxy,
        loop=loop,
        config={"greeting": "hi", "api_token": "s3cr3t"},
        cache=PluginCache(),
        timeout_ms=1000,
    )
    assert environment.config_get("greeting") == "hi"
    assert environment.config_get("api_token") == "s3cr3t"
    assert environment.config_get("missing") is None
    assert environment.now_ms() > 0
    assert len(environment.random_bytes(8)) == 8
    environment.cache_set("k", "v")
    assert environment.cache_get("k") == "v"
    await proxy.aclose()


# --------------------------------------------------------------- adapter bridge
async def test_registry_bridge_maps_the_adapter_contract(manager: object) -> None:
    """``load_enabled`` yields adapters with the §3 surface, incl. latest/newTitles."""
    module = abi_module()
    record = await manager.install(
        manifest_bytes(module, plugin_id="bridge", domains=["example.org"]), module
    )
    await manager.enable(record.id)
    registry = PluginRegistry(manager=manager)
    adapters = await registry.load_enabled()
    assert len(adapters) == 1
    adapter = adapters[0]
    assert adapter.id == "bridge"
    assert adapter.name == "Test Plugin"
    assert adapter.version == "1.0.0"
    assert adapter.api_version == "1.0"
    assert adapter.allowed_domains == ("example.org",)
    await adapter.health()
    assert await adapter.latest(1) == []
    assert await adapter.new_titles(2) == []
    assert await adapter.get_pages("ch") == []
    assert (await adapter.get_chapters("t", page=2, page_size=10)).page == 2
    await registry.aclose()


async def test_plugin_title_carries_external_ids() -> None:
    """Titles coming from a plugin expose ``external_ids`` for dedup (D-07)."""
    from app.plugin_host.registry import title_from_payload

    title = title_from_payload(
        {
            "native_id": "abc",
            "title": "T",
            "external_ids": {"mal": "123", "anilist": "9"},
            "chapters_count": "12",
            "year": "2020",
        },
        "plug",
    )
    assert isinstance(title, PluginTitle)
    assert title.external_ids == {"mal": "123", "anilist": "9"}
    assert title.chapters_count == 12
    assert title.year == 2020
    assert title.to_dict()["external_ids"] == {"mal": "123", "anilist": "9"}
    restored = PluginTitle.from_dict(title.to_dict())
    assert restored.external_ids == {"mal": "123", "anilist": "9"}


async def test_registry_skips_unloadable_plugins_with_an_audit_row(manager: object) -> None:
    """A plugin whose module vanished is skipped, journaled, and never breaks the load."""
    module = abi_module(STATIC)
    record = await manager.install(manifest_bytes(module, plugin_id="broken"), module)
    await manager.enable(record.id)
    Path(record.module_path).unlink()

    registry = PluginRegistry(manager=manager)
    assert await registry.load_enabled() == []
    entries = await manager.audit_entries("broken")
    assert any(entry.method == "load" and not entry.ok for entry in entries)


async def test_adapter_request_uses_plugin_identity(manager: object) -> None:
    """The adapter sends ``pluginId`` and the query through the ABI envelope."""
    module = abi_module(behavior="echo")
    record = await manager.install(manifest_bytes(module, plugin_id="echoer"), module)
    await manager.enable(record.id)
    adapter = (await PluginRegistry(manager=manager).load_enabled())[0]
    result = await adapter.search("dune")
    assert result.items == []
    executor = await manager.prepare_executor("echoer")
    payload = await executor.call("search", {"query": "x"})
    assert payload["request"]["pluginId"] == "echoer"


# ------------------------------------------------------------------ JS runtime
def test_js_runtime_missing_is_503(tmp_path: Path) -> None:
    """Without the QuickJS artifact the host reports ``sandbox_unavailable``."""
    settings = PluginHostSettings(plugins_dir=str(tmp_path), quickjs_wasm="")
    with pytest.raises(SandboxUnavailableError) as info:
        load_js_runtime(settings, tmp_path)
    assert info.value.status_code == 503
    assert "quickjs" in info.value.detail.lower()


@pytest.mark.parametrize(
    "snippet",
    [
        "const fs = require('fs');",
        "process.exit(1);",
        "eval('1+1');",
        "new Function('return 1')();",
        "setTimeout(() => {}, 10);",
        "globalThis.fetch('https://example.org');",
        "import('fs');",
    ],
)
def test_js_source_with_forbidden_capabilities_is_rejected(snippet: str) -> None:
    """The static JS check refuses capabilities the sandbox does not have."""
    source = f"globalThis.mangaflow_handlers = {{ async health() {{ {snippet} }} }};"
    with pytest.raises(AbiViolationError):
        verify_js_source(source, plugin_id="js_plugin")


def test_js_source_without_handlers_is_rejected() -> None:
    """``globalThis.mangaflow_handlers`` is mandatory (CONTRACTS.md 4.5)."""
    with pytest.raises(AbiViolationError):
        verify_js_source("const x = 1;", plugin_id="js_plugin")


def test_shipped_js_example_passes_its_own_checks() -> None:
    """The bundled ``example_js`` plugin satisfies the host's static rules."""
    source = (EXAMPLE_JS_DIR / "index.js").read_text(encoding="utf-8")
    verify_js_source(source, plugin_id="example_js")
    assert "mangaflow_handlers" in source


async def test_js_plugin_installs_and_runs_on_a_stub_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole ``runtime: "js"`` path works against a contract-compliant runtime."""
    runtime_path = tmp_path / "quickjs.wasm"
    runtime_path.write_bytes(stub_quickjs_runtime())
    monkeypatch.setenv("MANGAFLOW_PLUGIN_QUICKJS_WASM", str(runtime_path))
    from app.plugin_host.config import reset_plugin_settings_cache

    reset_plugin_settings_cache()

    host, transport, client = make_manager(tmp_path, quickjs_wasm=str(runtime_path))
    try:
        source = (EXAMPLE_JS_DIR / "index.js").read_bytes()
        record = await host.install(
            manifest_bytes(source, plugin_id="example_js", runtime="js"), source
        )
        await host.enable(record.id)
        executor = await host.prepare_executor(record.id)
        assert await executor.call("health") == {"ok": True, "stub": True}
        assert transport.calls == []
    finally:
        await host.aclose()
        await client.aclose()
        reset_plugin_settings_cache()


async def test_js_plugin_without_runtime_is_skipped(
    manager: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A JS plugin without the artifact is skipped, audited, and isolated."""
    monkeypatch.delenv("MANGAFLOW_PLUGIN_QUICKJS_WASM", raising=False)
    source = (EXAMPLE_JS_DIR / "index.js").read_bytes()
    record = await manager.install(
        manifest_bytes(source, plugin_id="example_js", runtime="js"), source
    )
    await manager.enable(record.id)

    healthy = abi_module(STATIC)
    await manager.install(manifest_bytes(healthy, plugin_id="healthy"), healthy)
    await manager.enable("healthy")

    registry = PluginRegistry(manager=manager)
    assert {adapter.id for adapter in await registry.load_enabled()} == {"healthy"}
    entries = await manager.audit_entries("example_js")
    assert any(entry.method == "load" and entry.error_code == "sandbox_unavailable"
               for entry in entries)


async def test_js_plugin_install_rejects_require(
    manager: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A JS plugin that wants the filesystem is refused at install time."""
    monkeypatch.delenv("MANGAFLOW_PLUGIN_QUICKJS_WASM", raising=False)
    source = b"globalThis.mangaflow_handlers = { async health() { const fs = require('fs'); } };"
    with pytest.raises(AbiViolationError):
        await manager.install(
            manifest_bytes(source, plugin_id="example_js", runtime="js"), source
        )


# --------------------------------------------------------- shipped examples
async def test_shipped_wasm_example_installs_and_serves(manager: object) -> None:
    """The bundled ``example_wasm`` artifact passes the real install/enable path."""
    manifest = (EXAMPLE_WASM_DIR / "manifest.json").read_bytes()
    module = (EXAMPLE_WASM_DIR / "module.wasm").read_bytes()
    record = await manager.install(manifest, module, module_name="module.wasm")
    assert record.id == "example_wasm"
    await manager.enable(record.id)
    registry = PluginRegistry(manager=manager)
    adapter = (await registry.load_enabled())[0]

    result = await adapter.search("hello")
    assert [item.native_id for item in result.items] == ["example-1"]
    assert result.items[0].external_ids == {"example": "example-1"}
    chapters = await adapter.get_chapters("example-1")
    assert chapters.items[0].native_id == "example-1-ch1"
    pages = await adapter.get_pages("example-1-ch1")
    assert len(pages) == 2
    assert [item.native_id for item in await adapter.latest(1)] == ["example-1"]
    # The example's own `host.fetch` demo went through the proxy to the mock transport.
    assert [str(call.url) for call in manager.transport.calls] == [  # type: ignore[attr-defined]
        "https://example.org/",
        "https://example.org/",
    ]


async def test_shipped_example_hash_matches_the_module() -> None:
    """``manifest.json`` of the shipped example pins the real artifact hash."""
    import hashlib

    manifest = json.loads((EXAMPLE_WASM_DIR / "manifest.json").read_text(encoding="utf-8"))
    digest = hashlib.sha256((EXAMPLE_WASM_DIR / "module.wasm").read_bytes()).hexdigest()
    assert manifest["integrityHash"] == f"sha256:{digest}"


async def test_shipped_js_example_hash_matches_the_source() -> None:
    """``manifest.json`` of the shipped JS example pins the real source hash."""
    import hashlib

    manifest = json.loads((EXAMPLE_JS_DIR / "manifest.json").read_text(encoding="utf-8"))
    digest = hashlib.sha256((EXAMPLE_JS_DIR / "index.js").read_bytes()).hexdigest()
    assert manifest["integrityHash"] == f"sha256:{digest}"


@pytest.fixture()
def manager_factory(tmp_path: Path) -> object:
    """Factory for managers with custom settings (memory limit tests)."""
    created: list[object] = []

    def factory(**overrides: object) -> tuple[object, RecordingTransport, object]:
        host, transport, client = make_manager(tmp_path / f"m{len(created)}", **overrides)
        created.append(host)
        return host, transport, client

    return factory


def test_manifest_dict_defaults_are_valid() -> None:
    """The test fixture's own manifest is valid (guards against fixture rot)."""
    from app.plugin_host.manifest import validate_manifest

    assert validate_manifest(manifest_bytes(b"module")).id == "test_plugin"
    assert manifest_dict(module=b"module")["runtime"] == "wasm"
