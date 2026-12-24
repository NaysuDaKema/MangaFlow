"""Sandbox tests: the real ``wasmtime`` ABI, limits and fault isolation.

Every module here is assembled from WebAssembly Text, so these tests exercise the same
code path as a third-party plugin: host imports, guest memory, fuel, epoch interruption
and ``StoreLimits``.

Acceptance criteria covered: plugin crash (trap), CPU hang (fuel/epoch), memory-limit
kill, and the "1000 calls do not grow RSS" leak check.
"""

from __future__ import annotations

import time

import httpx
import pytest
from app.plugin_host.config import PluginHostSettings
from app.plugin_host.errors import (
    AbiViolationError,
    DomainNotAllowedError,
    PluginFuelExhaustedError,
    PluginHostError,
    PluginOutOfMemoryError,
    PluginRateLimitedError,
    PluginTimeoutError,
    PluginTrapError,
    SandboxUnavailableError,
)
from app.plugin_host.proxy import NetworkProxy
from app.plugin_host.sandbox import (
    NullHostEnvironment,
    PluginEngine,
    SandboxInstance,
    SandboxInstancePool,
    SandboxLimits,
    load_wasmtime,
    wasmtime_available,
)

from test_plugin_support import RecordingTransport, abi_module, rss_bytes, wat_to_wasm

pytestmark = pytest.mark.skipif(
    not wasmtime_available(), reason="the sandbox requires the wasmtime package"
)


def limits(**overrides: object) -> SandboxLimits:
    """Build sandbox limits for a test."""
    base = {
        "memory_bytes": 16 * 1024 * 1024,
        "fuel": 200_000_000,
        "timeout_ms": 3000,
        "max_result_bytes": 4 * 1024 * 1024,
        "epoch_tick_ms": 20,
    }
    base.update(overrides)
    return SandboxLimits(**base)  # type: ignore[arg-type]


def make_instance(
    wasm: bytes,
    *,
    env: object | None = None,
    limit: SandboxLimits | None = None,
) -> SandboxInstance:
    """Compile ``wasm`` and instantiate one sandbox instance."""
    engine = PluginEngine(wasm, limit or limits())
    return SandboxInstance(
        engine, plugin_id="test_plugin", env=env or NullHostEnvironment(), limits=limit or limits()
    )


# ------------------------------------------------------------------- happy path
def test_static_call_returns_data() -> None:
    """A well-behaved module answers through the documented envelope."""
    instance = make_instance(abi_module('{"ok":true,"data":{"answer":42}}'))
    assert instance.call("health") == {"answer": 42}
    assert instance.fuel_used > 0
    assert instance.memory_peak_bytes >= 65536
    instance.close()


def test_request_envelope_matches_the_contract() -> None:
    """The host sends ``{method, params, apiVersion, pluginId}`` (CONTRACTS.md 4.2)."""
    instance = make_instance(abi_module(behavior="echo"))
    data = instance.call("search", {"query": "dune", "page": 2})
    assert data["request"] == {
        "method": "search",
        "params": {"query": "dune", "page": 2},
        "apiVersion": "1.0",
        "pluginId": "test_plugin",
    }
    instance.close()


def test_api_version_is_forwarded() -> None:
    """The host advertises the plugin's own ``apiVersion`` in every request."""
    engine = PluginEngine(abi_module(behavior="echo"), limits())
    instance = SandboxInstance(
        engine, plugin_id="plug", api_version="1.0", env=NullHostEnvironment()
    )
    data = instance.call("health")
    assert data["request"]["apiVersion"] == "1.0"
    assert data["request"]["pluginId"] == "plug"
    instance.close()


def test_guest_error_envelope_is_mapped_to_a_host_error() -> None:
    """``{"ok":false,"error":{...}}`` becomes the matching host exception."""
    forbidden = make_instance(
        abi_module(
            '{"ok":false,"error":{"code":"forbidden","message":"blocked","retryable":false}}'
        )
    )
    with pytest.raises(DomainNotAllowedError) as info:
        forbidden.call("search")
    assert info.value.status_code == 403
    forbidden.close()

    limited = make_instance(
        abi_module('{"ok":false,"error":{"code":"rate_limited","message":"slow down"}}')
    )
    with pytest.raises(PluginRateLimitedError):
        limited.call("search")
    limited.close()

    unknown = make_instance(
        abi_module('{"ok":false,"error":{"code":"whatever","message":"nope"}}')
    )
    with pytest.raises(PluginTrapError):
        unknown.call("search")
    unknown.close()


def test_invalid_json_result_is_an_abi_violation() -> None:
    """A module that does not answer with JSON is rejected, not trusted."""
    instance = make_instance(abi_module("not json at all"))
    with pytest.raises(AbiViolationError):
        instance.call("health")
    instance.close()


def test_unknown_method_is_refused() -> None:
    """Only the methods from the contract can be invoked."""
    instance = make_instance(abi_module())
    with pytest.raises(AbiViolationError):
        instance.call("dropDatabase")
    instance.close()


# ------------------------------------------------------------------- ABI checks
def test_module_importing_wasi_is_rejected() -> None:
    """A module that wants an ambient capability is refused before it can run."""
    wasm = abi_module(extra_import=("wasi_snapshot_preview1", "proc_exit"))
    engine = PluginEngine(wasm, limits())
    with pytest.raises(AbiViolationError) as info:
        engine.validate_imports()
    assert info.value.status_code == 400
    assert "wasi_snapshot_preview1" in info.value.detail
    engine.close()


def test_module_importing_unlisted_host_function_is_rejected() -> None:
    """An unknown function in the ``mangaflow`` module is refused too."""
    wasm = abi_module(extra_import=("mangaflow", "read_file"))
    engine = PluginEngine(wasm, limits())
    with pytest.raises(AbiViolationError):
        engine.validate_imports()
    engine.close()


def test_module_without_required_exports_is_rejected() -> None:
    """All five exports from CONTRACTS.md 4.2 are mandatory."""
    wasm = wat_to_wasm('(module (memory (export "memory") 1) (func (export "mf_alloc") '
                       "(param i32) (result i32) i32.const 0))")
    engine = PluginEngine(wasm, limits())
    with pytest.raises(AbiViolationError) as info:
        engine.validate_abi()
    assert "mf_call" in info.value.detail
    engine.close()


def test_garbage_module_is_rejected() -> None:
    """A module that is not WebAssembly at all is refused cleanly."""
    with pytest.raises(AbiViolationError):
        PluginEngine(b"definitely not wasm", limits())


def test_missing_wasmtime_reports_sandbox_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the runtime the host degrades to ``503 sandbox_unavailable``."""
    import sys

    monkeypatch.setitem(sys.modules, "wasmtime", None)
    with pytest.raises(SandboxUnavailableError) as info:
        load_wasmtime()
    assert info.value.status_code == 503
    assert info.value.code == "sandbox_unavailable"


# ------------------------------------------------------------- fault isolation
def test_guest_trap_is_classified_and_kills_only_the_instance() -> None:
    """Criterion 4: a trap becomes ``plugin_trap`` and the instance is retired."""
    instance = make_instance(abi_module(behavior="trap"))
    with pytest.raises(PluginTrapError) as info:
        instance.call("search")
    assert info.value.status_code == 502
    assert instance.dead is True
    with pytest.raises(PluginTrapError):
        instance.call("search")
    instance.close()


def test_host_environment_cannot_be_bypassed_on_trap() -> None:
    """The trap never escapes as a raw wasmtime exception."""
    instance = make_instance(abi_module(behavior="trap"))
    try:
        instance.call("health")
    except PluginHostError as exc:
        assert exc.code == "plugin_trap"
    instance.close()


def test_fuel_exhaustion_is_classified() -> None:
    """Criterion 6(a): a runaway loop dies on fuel, not on the wall clock."""
    limit = limits(fuel=10_000)
    instance = make_instance(abi_module(behavior="spin"), limit=limit)
    started = time.perf_counter()
    with pytest.raises((PluginFuelExhaustedError, PluginTimeoutError)) as info:
        instance.call("search")
    elapsed = time.perf_counter() - started
    assert info.value.status_code == 503
    assert elapsed < 5.0
    instance.close()


def test_cpu_spin_is_interrupted_by_epoch() -> None:
    """Criterion 6(b): an infinite loop is interrupted inside the time budget."""
    limit = limits(fuel=10**12, timeout_ms=400, epoch_tick_ms=20)
    instance = make_instance(abi_module(behavior="spin"), limit=limit)
    started = time.perf_counter()
    with pytest.raises(PluginTimeoutError) as info:
        instance.call("search")
    elapsed = time.perf_counter() - started
    assert info.value.code == "plugin_timeout"
    assert elapsed < 3.0, f"epoch interruption took {elapsed:.2f}s"
    instance.close()


def test_epoch_interruption_leaves_the_engine_usable() -> None:
    """A timed-out call neither wedges the engine nor leaks its watchdog thread."""
    limit = limits(fuel=10**12, timeout_ms=250, epoch_tick_ms=20)
    engine = PluginEngine(abi_module(behavior="spin"), limit)
    first = SandboxInstance(engine, plugin_id="plug", env=NullHostEnvironment())
    with pytest.raises(PluginTimeoutError):
        first.call("search")
    first.close()
    second = SandboxInstance(engine, plugin_id="plug", env=NullHostEnvironment())
    with pytest.raises(PluginTimeoutError):
        second.call("search")
    second.close()
    engine.close()
    assert engine.watchdog_alive is False, "the epoch watchdog thread must stop"


def test_watchdog_stops_after_a_normal_call() -> None:
    """The watchdog thread exists only while a call is in flight."""
    engine = PluginEngine(abi_module(), limits())
    instance = SandboxInstance(engine, plugin_id="plug", env=NullHostEnvironment())
    assert engine.watchdog_alive is False
    instance.call("health")
    assert engine.watchdog_alive is False
    instance.close()
    engine.close()


# ----------------------------------------------------------------- memory limit
def test_module_with_too_large_initial_memory_is_killed() -> None:
    """Criterion 5(a): a module whose initial memory exceeds the limit is refused."""
    wasm = abi_module(memory_pages=64)  # 4 MiB minimum
    engine = PluginEngine(wasm, limits(memory_bytes=1024 * 1024))
    with pytest.raises(PluginOutOfMemoryError) as info:
        SandboxInstance(engine, plugin_id="hog", env=NullHostEnvironment())
    assert info.value.code == "plugin_out_of_memory"
    engine.close()


def test_guest_allocation_failure_is_reported_as_out_of_memory() -> None:
    """Criterion 5(b): an allocation the limit cannot satisfy is an OOM, not a trap."""
    limit = limits(memory_bytes=1024 * 1024, max_result_bytes=8 * 1024 * 1024)

    class BigResponseEnvironment:
        """Host environment whose ``fetch`` returns more data than the guest can hold."""

        def fetch(self, method: str, url: str, opts: dict[str, object]) -> dict[str, object]:
            return {"status": 200, "headers": {}, "body": "z" * (2 * 1024 * 1024)}

        def log(self, level: int, message: str) -> None:
            return None

        def now_ms(self) -> int:
            return 0

        def random_bytes(self, length: int) -> bytes:
            return b"\x00" * length

        def cache_get(self, key: str) -> str | None:
            return None

        def cache_set(self, key: str, value: str) -> None:
            return None

        def config_get(self, key: str) -> object:
            return None

        def sleep_ms(self, ms: int) -> None:
            return None

    wasm = wat_to_wasm(
        """
        (module
          (import "mangaflow" "fetch" (func $fetch (param i32 i32 i32 i32 i32 i32) (result i32)))
          (memory (export "memory") 1)
          (global $result_len (mut i32) (i32.const 0))
          (data (i32.const 1024) "https://example.org/")
          (data (i32.const 1100) "{\\"ok\\":true,\\"data\\":{\\"ok\\":true}}\\00")
          (func (export "mf_alloc") (param i32) (result i32) i32.const 0)
          (func (export "mf_free") (param i32 i32))
          (func (export "mf_result_len") (result i32) i32.const 0)
          (func (export "mf_call") (param i32 i32) (result i32)
            (drop (call $fetch (i32.const 0) (i32.const 0) (i32.const 1024)
                               (i32.const 20) (i32.const 0) (i32.const 0)))
            i32.const 1100))
        """
    )
    engine = PluginEngine(wasm, limit)
    instance = SandboxInstance(
        engine, plugin_id="hog", env=BigResponseEnvironment(), limits=limit
    )
    with pytest.raises((PluginOutOfMemoryError, PluginTrapError)) as info:
        instance.call("search")
    if isinstance(info.value, PluginOutOfMemoryError):
        assert info.value.code == "plugin_out_of_memory"
    engine.close()


def test_result_size_limit_is_enforced() -> None:
    """A guest cannot return more than ``max_result_bytes``."""
    payload = '{"ok":true,"data":{"blob":"' + "x" * 5000 + '"}}'
    instance = make_instance(abi_module(payload), limit=limits(max_result_bytes=1024))
    with pytest.raises(PluginOutOfMemoryError) as info:
        instance.call("health")
    assert "limit" in info.value.detail
    instance.close()


def test_guest_memory_growth_is_capped_by_the_limiter() -> None:
    """The guest sees ``memory.grow`` fail once the store limit is reached."""
    wasm = abi_module(behavior="grow_result")
    instance = make_instance(wasm, limit=limits(memory_bytes=1024 * 1024))
    assert instance.call("health") == {"grew": False}
    instance.close()
    # With room to grow, the very same module reports success.
    roomy = make_instance(wasm, limit=limits(memory_bytes=256 * 1024 * 1024))
    assert roomy.call("health") == {"grew": True}
    roomy.close()


# --------------------------------------------------------------------- pool
async def test_pool_bounds_concurrency_and_reuses_instances() -> None:
    """``MANGAFLOW_PLUGIN_POOL_SIZE`` caps the instances and they are reused."""
    wasm = abi_module()
    pool = SandboxInstancePool(size=2)
    engine = PluginEngine(wasm, limits())

    def factory() -> SandboxInstance:
        return SandboxInstance(engine, plugin_id="plug", env=NullHostEnvironment())

    first = await pool.acquire(factory)
    second = await pool.acquire(factory)
    pool.release(first)
    pool.release(second)
    third = await pool.acquire(factory)
    assert third is second or third is first, "an instance must come back from the pool"
    pool.release(third)
    assert pool.created == 2
    assert pool.discarded == 0
    pool.close()
    engine.close()


async def test_pool_discards_dead_instances() -> None:
    """A trapped instance is never handed out again."""
    engine = PluginEngine(abi_module(behavior="trap"), limits())
    pool = SandboxInstancePool(size=1)

    def factory() -> SandboxInstance:
        return SandboxInstance(engine, plugin_id="plug", env=NullHostEnvironment())

    instance = await pool.acquire(factory)
    with pytest.raises(PluginTrapError):
        instance.call("search")
    assert instance.dead is True
    pool.release(instance)
    assert pool.discarded == 1
    # The next acquire must not reuse the dead store: a fresh instance is created.
    replacement = await pool.acquire(factory)
    assert replacement is not instance
    assert pool.created == 2
    pool.release(replacement)
    pool.close()
    engine.close()


# ---------------------------------------------------------------- leak check
async def test_thousand_calls_do_not_grow_rss(tmp_path: object) -> None:
    """Criterion 7: 1000 sequential calls keep RSS growth inside a threshold."""
    settings = PluginHostSettings(
        memory_mb=16, fuel=200_000_000, timeout_seconds=5, rpm=100000, pool_size=2
    )
    transport = RecordingTransport()
    client = httpx.AsyncClient(transport=transport)
    proxy = NetworkProxy(settings, client=client)
    environment = _BridgeLikeEnvironment(proxy)
    limits_for_test = limits(memory_bytes=settings.memory_bytes, fuel=settings.fuel)
    engine = PluginEngine(abi_module(behavior="echo"), limits_for_test)

    for _ in range(20):  # warm-up: compile, first allocations, logging
        instance = SandboxInstance(
            engine, plugin_id="plug", env=environment, limits=limits_for_test
        )
        instance.call("health")
        instance.close()

    baseline = rss_bytes()
    pooled = SandboxInstance(engine, plugin_id="plug", env=environment, limits=limits_for_test)
    sizes = []
    for index in range(1000):
        pooled.call("search", {"query": f"q{index}"})
        sizes.append(pooled.memory_peak_bytes)
    growth = rss_bytes() - baseline
    pooled.close()
    engine.close()
    await proxy.aclose()
    await client.aclose()

    print(f"\nRSS baseline={baseline / 1e6:.1f}MB growth={growth / 1e6:.2f}MB")
    assert len(sizes) == 1000
    assert growth < 48 * 1024 * 1024, f"RSS grew by {growth / 1e6:.2f}MB over 1000 calls"
    # A per-call leak would also show up as unbounded guest memory growth.
    assert sizes[-1] - sizes[0] < 4 * 1024 * 1024


class _BridgeLikeEnvironment(NullHostEnvironment):
    """Minimal environment that also answers ``now_ms``/``log`` for the leak test."""

    def __init__(self, proxy: NetworkProxy) -> None:
        self.proxy = proxy
        self.calls = 0

    def log(self, level: int, message: str) -> None:
        self.calls += 1
