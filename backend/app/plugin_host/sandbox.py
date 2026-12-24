"""The ``wasmtime`` sandbox (D-01, CONTRACTS.md 4.2/4.3/4.4).

Design rules that matter for the threat model:

* **No plugin code ever runs in the Python process.** ``mf_call`` executes inside the
  WASM linear memory of a single ``Store``; the only way out is the ``mangaflow``
  import module.
* **Capability-based:** the linker defines exactly the eight documented imports. A
  module that imports anything else (``wasi_snapshot_preview1``, ``env.fs``, ...) is
  rejected before it can run, because the linker has nothing to offer it.
* **Hard limits:** ``store.set_limits(memory_size=...)`` (64 MiB default), fuel per
  call, and an epoch watchdog that interrupts a spinning call after the time budget.
  Exceeding any of them kills the *instance*, not the host.
"""

from __future__ import annotations

import contextlib
import json
import math
import threading
import time
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from app.core.logging import get_logger
from app.plugin_host.config import (
    SUPPORTED_API_MAJOR,
    SUPPORTED_API_MINOR,
    PluginHostSettings,
)
from app.plugin_host.errors import (
    AbiViolationError,
    DomainNotAllowedError,
    IntegrityMismatchError,
    PluginFuelExhaustedError,
    PluginHostError,
    PluginOutOfMemoryError,
    PluginRateLimitedError,
    PluginTimeoutError,
    PluginTrapError,
    PluginVersionMismatchError,
    SandboxUnavailableError,
)

logger = get_logger("plugin_host.sandbox")

#: WASM page size.
WASM_PAGE_BYTES: int = 64 * 1024

#: Exports a plugin module must provide (CONTRACTS.md 4.2).
REQUIRED_EXPORTS: tuple[str, ...] = (
    "memory",
    "mf_alloc",
    "mf_free",
    "mf_call",
    "mf_result_len",
)

#: The only import module a plugin may use (CONTRACTS.md 4.3).
ALLOWED_IMPORT_MODULE: str = "mangaflow"

#: Additional import module allowed for the QuickJS-in-WASM runtime itself.
ALLOWED_RUNTIME_IMPORT_MODULES: frozenset[str] = frozenset(
    {ALLOWED_IMPORT_MODULE, "mangaflow_env"}
)

#: The runtime-only import module (the QuickJS wrapper may use it; plugins may not).
RUNTIME_IMPORT_MODULE: str = "mangaflow_env"

#: Functions the host provides in the runtime-only import module.
RUNTIME_ENV_FUNCTIONS: tuple[str, ...] = ("api_version",)

#: Host functions exposed to the guest (CONTRACTS.md 4.3).
HOST_FUNCTIONS: tuple[str, ...] = (
    "fetch",
    "log",
    "now_ms",
    "random",
    "cache_get",
    "cache_set",
    "config_get",
    "sleep_ms",
)

#: Plugin call methods (CONTRACTS.md 4.2).
CALL_METHODS: tuple[str, ...] = (
    "search",
    "getTitle",
    "getChapters",
    "getPages",
    "latest",
    "newTitles",
    "manifest",
    "health",
)

#: Guest error codes mapped back onto host error classes.
_GUEST_ERROR_MAP: dict[str, type[PluginHostError]] = {
    "forbidden": DomainNotAllowedError,
    "domain_not_allowed": DomainNotAllowedError,
    "rate_limited": PluginRateLimitedError,
    "timeout": PluginTimeoutError,
    "fuel_exhausted": PluginFuelExhaustedError,
    "out_of_memory": PluginOutOfMemoryError,
    "trap": PluginTrapError,
    "integrity_mismatch": IntegrityMismatchError,
    "plugin_version_mismatch": PluginVersionMismatchError,
}


def load_wasmtime() -> Any:
    """Import ``wasmtime`` lazily.

    Raises:
        SandboxUnavailableError: the package is not installed (HTTP 503,
            ``code=sandbox_unavailable``), so the API degrades instead of crashing.
    """
    try:
        import wasmtime
    except ModuleNotFoundError as exc:  # pragma: no cover - depends on the environment
        raise SandboxUnavailableError(
            "the 'wasmtime' package is not installed; "
            "install it (pip install wasmtime) to run plugins"
        ) from exc
    return wasmtime


def wasmtime_available() -> bool:
    """True when the sandbox runtime can be imported."""
    try:
        load_wasmtime()
    except SandboxUnavailableError:
        return False
    return True


@dataclass(frozen=True, slots=True)
class SandboxLimits:
    """Effective per-instance limits (CONTRACTS.md 4.4)."""

    memory_bytes: int = 64 * 1024 * 1024
    fuel: int = 500_000_000
    timeout_ms: int = 10_000
    max_result_bytes: int = 4 * 1024 * 1024
    epoch_tick_ms: int = 50

    @classmethod
    def from_settings(cls, settings: PluginHostSettings) -> SandboxLimits:
        """Derive limits from the plugin-host settings."""
        return cls(
            memory_bytes=settings.memory_bytes,
            fuel=settings.fuel,
            timeout_ms=settings.timeout_ms,
            max_result_bytes=settings.max_call_bytes,
            epoch_tick_ms=settings.epoch_tick_ms,
        )

    @property
    def epoch_deadline_ticks(self) -> int:
        """Epoch ticks that fit into one call budget (plus one safety tick)."""
        return max(1, math.ceil(self.timeout_ms / max(1, self.epoch_tick_ms))) + 1

    @property
    def memory_pages(self) -> int:
        """Memory ceiling expressed in WASM pages."""
        return max(1, self.memory_bytes // WASM_PAGE_BYTES)


@runtime_checkable
class HostEnvironment(Protocol):
    """Host services available to the guest through the ``mangaflow`` module.

    Every method is **synchronous**: it is called from inside the sandbox worker
    thread while the guest is executing. Implementations that need async I/O bridge
    back to the event loop themselves (see
    :class:`app.plugin_host.executor.BridgedHostEnvironment`).
    """

    def fetch(self, method: str, url: str, opts: dict[str, Any]) -> dict[str, Any]:
        """Perform a policy-checked HTTP request."""
        ...

    def log(self, level: int, message: str) -> None:
        """Write a guest log line."""
        ...

    def now_ms(self) -> int:
        """Current wall-clock time in milliseconds."""
        ...

    def random_bytes(self, length: int) -> bytes:
        """Cryptographically strong random bytes."""
        ...

    def cache_get(self, key: str) -> str | None:
        """Read one cache entry."""
        ...

    def cache_set(self, key: str, value: str) -> None:
        """Write one cache entry."""
        ...

    def config_get(self, key: str) -> Any:
        """Read one plugin config value (secrets included)."""
        ...

    def sleep_ms(self, ms: int) -> None:
        """Sleep inside the host call, bounded by the call budget."""
        ...


class NullHostEnvironment:
    """Host environment that denies network access (safe default)."""

    def fetch(self, method: str, url: str, opts: dict[str, Any]) -> dict[str, Any]:
        """Refuse network access."""
        raise DomainNotAllowedError("this plugin instance has no host environment bound")

    def log(self, level: int, message: str) -> None:
        """Log to the process logger."""
        logger.debug("plugin log[%s]: %s", level, message)

    def now_ms(self) -> int:
        """Current wall-clock time in milliseconds."""
        return int(time.time() * 1000)

    def random_bytes(self, length: int) -> bytes:
        """Delegate to ``os.urandom``."""
        import os

        return os.urandom(max(0, length))

    def cache_get(self, key: str) -> str | None:
        """No cache."""
        return None

    def cache_set(self, key: str, value: str) -> None:
        """No cache."""
        return None

    def config_get(self, key: str) -> Any:
        """No config."""
        return None

    def sleep_ms(self, ms: int) -> None:
        """Sleep briefly."""
        time.sleep(max(0, ms) / 1000.0)


class _EpochWatchdog:
    """Advances the engine epoch while at least one call is executing.

    Preemption is cooperative at function granularity, but a tight loop is interrupted
    within ``tick_ms`` - which is what the abort-on-hang test relies on.
    """

    def __init__(self, engine: Any, tick_ms: int) -> None:
        self._engine = engine
        self._tick = max(1, tick_ms) / 1000.0
        self._active = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def begin(self) -> None:
        """Register an active call, starting the watchdog on the first one."""
        with self._lock:
            self._active += 1
            if self._thread is None or not self._thread.is_alive():
                self._stop = threading.Event()
                self._thread = threading.Thread(
                    target=self._run, name="mf-plugin-epoch", daemon=True
                )
                self._thread.start()

    def end(self) -> None:
        """Unregister an active call, stopping the watchdog when idle.

        The thread is joined (bounded) so that "no watchdog runs outside a call" is a
        deterministic property rather than a race, and so a long-lived host never
        accumulates threads.
        """
        with self._lock:
            self._active = max(0, self._active - 1)
            if self._active == 0:
                self._stop.set()
                thread = self._thread
            else:
                thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(0.5, 4 * self._tick))

    def _run(self) -> None:
        while not self._stop.wait(self._tick):
            try:
                self._engine.increment_epoch()
            except Exception:  # pragma: no cover - engine already closed
                return

    def shutdown(self) -> None:
        """Stop the watchdog thread."""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)
        self._thread = None


class PluginEngine:
    """One compiled plugin module plus its engine and epoch watchdog.

    The engine is per plugin so that epoch interruption of one plugin can never
    preempt another plugin's call.
    """

    def __init__(self, wasm_bytes: bytes, limits: SandboxLimits) -> None:
        wasmtime = load_wasmtime()
        config = wasmtime.Config()
        config.consume_fuel = True
        config.epoch_interruption = True
        self.limits = limits
        self.engine = wasmtime.Engine(config)
        try:
            self.module = wasmtime.Module(self.engine, wasm_bytes)
        except Exception as exc:
            raise AbiViolationError(
                f"module is not a valid WebAssembly binary: {type(exc).__name__}: {exc}"
            ) from exc
        self._wasmtime = wasmtime
        self._watchdog = _EpochWatchdog(self.engine, limits.epoch_tick_ms)

    # ------------------------------------------------------------------ checks
    def validate_imports(
        self, *, allowed_modules: frozenset[str] | None = None
    ) -> tuple[tuple[str, str], ...]:
        """Reject any import outside the documented capability set.

        This is the "no ambient authority" rule: a plugin cannot reach the filesystem,
        the clock or the process, because the host never provides those imports.
        """
        allowed = allowed_modules or frozenset({ALLOWED_IMPORT_MODULE})
        imports = tuple((item.module, item.name) for item in self.module.imports)
        offenders = [pair for pair in imports if pair[0] not in allowed]
        if offenders:
            joined = ", ".join(f"{module}.{name}" for module, name in offenders)
            raise AbiViolationError(
                f"plugin module imports unsupported host function(s): {joined}; "
                f"only {sorted(allowed)} is available"
            )
        unknown = [
            pair
            for pair in imports
            if pair[0] == ALLOWED_IMPORT_MODULE and pair[1] not in HOST_FUNCTIONS
        ]
        if unknown:
            joined = ", ".join(name for _, name in unknown)
            raise AbiViolationError(
                f"plugin module imports unknown host function(s): {joined}"
            )
        unknown_env = [
            pair
            for pair in imports
            if pair[0] == RUNTIME_IMPORT_MODULE and pair[1] not in RUNTIME_ENV_FUNCTIONS
        ]
        if unknown_env:
            joined = ", ".join(name for _, name in unknown_env)
            raise AbiViolationError(
                f"module imports unknown runtime function(s): {joined}"
            )
        return imports

    def export_names(self) -> tuple[str, ...]:
        """Names exported by the module."""
        return tuple(item.name for item in self.module.exports)

    def validate_abi(self, *, required: tuple[str, ...] = REQUIRED_EXPORTS) -> None:
        """Ensure every export required by CONTRACTS.md 4.2 exists."""
        present = set(self.export_names())
        missing = [name for name in required if name not in present]
        if missing:
            raise AbiViolationError(
                f"plugin module does not export: {', '.join(missing)}"
            )

    # ------------------------------------------------------------------- calls
    def begin_call(self) -> None:
        """Start an epoch watch window."""
        self._watchdog.begin()

    def end_call(self) -> None:
        """Close an epoch watch window."""
        self._watchdog.end()

    @property
    def watchdog_alive(self) -> bool:
        """True while the epoch watchdog thread is running (leak check)."""
        thread = self._watchdog._thread
        return thread is not None and thread.is_alive()

    def close(self) -> None:
        """Stop the watchdog and release the module."""
        self._watchdog.shutdown()
        with contextlib.suppress(Exception):  # pragma: no cover - defensive
            self.module.close()


class SandboxInstance:
    """A single ``Store``/``Instance`` pair with the documented host bindings.

    An instance is **not** reentrant and not thread-safe: the pool hands it to exactly
    one call at a time.
    """

    def __init__(
        self,
        plugin_engine: PluginEngine,
        *,
        plugin_id: str,
        api_version: str = "1.0",
        env: HostEnvironment | None = None,
        limits: SandboxLimits | None = None,
        allowed_import_modules: frozenset[str] | None = None,
        require_abi: bool = True,
    ) -> None:
        self.plugin_id = plugin_id
        self.api_version = api_version
        self.limits = limits or plugin_engine.limits
        self.env: HostEnvironment = env or NullHostEnvironment()
        self.engine = plugin_engine
        self.fuel_used: int = 0
        self.memory_peak_bytes: int = 0
        self.dead = False
        self._call_deadline: float | None = None
        self._wasmtime = plugin_engine._wasmtime
        self.engine.validate_imports(allowed_modules=allowed_import_modules)
        if require_abi:
            self.engine.validate_abi()
        self._store = self._new_store()
        self._exports = self._instantiate()
        self._memory = self._exports["memory"]

    # -------------------------------------------------------------- internals
    def _new_store(self) -> Any:
        store = self._wasmtime.Store(self.engine.engine)
        store.set_limits(memory_size=self.limits.memory_bytes)
        # Instantiation itself consumes fuel and is subject to epoch interruption.
        store.set_fuel(max(self.limits.fuel, 1_000_000))
        store.set_epoch_deadline(self.limits.epoch_deadline_ticks)
        return store

    def _instantiate(self) -> dict[str, Any]:
        wasmtime = self._wasmtime
        linker = wasmtime.Linker(self.engine.engine)
        self._define_host_functions(linker)
        try:
            instance = linker.instantiate(self._store, self.engine.module)
        except PluginHostError:
            raise
        except Exception as exc:
            raise self._classify(exc, phase="instantiate") from exc
        return dict(instance.exports(self._store))

    def _define_host_functions(self, linker: Any) -> None:
        wasmtime = self._wasmtime
        i32 = wasmtime.ValType.i32()
        i64 = wasmtime.ValType.i64()

        def three_params() -> Any:
            return wasmtime.FuncType([i32, i32, i32], [])

        linker.define_func(
            ALLOWED_IMPORT_MODULE,
            "fetch",
            wasmtime.FuncType([i32, i32, i32, i32, i32, i32], [i32]),
            self._host_fetch,
            access_caller=True,
        )
        linker.define_func(
            ALLOWED_IMPORT_MODULE, "log", three_params(), self._host_log, access_caller=True
        )
        linker.define_func(
            ALLOWED_IMPORT_MODULE,
            "now_ms",
            wasmtime.FuncType([], [i64]),
            lambda: self.env.now_ms(),
        )
        linker.define_func(
            ALLOWED_IMPORT_MODULE,
            "random",
            wasmtime.FuncType([i32, i32], []),
            self._host_random,
            access_caller=True,
        )
        linker.define_func(
            ALLOWED_IMPORT_MODULE,
            "cache_get",
            wasmtime.FuncType([i32, i32], [i32]),
            self._host_cache_get,
            access_caller=True,
        )
        linker.define_func(
            ALLOWED_IMPORT_MODULE,
            "cache_set",
            wasmtime.FuncType([i32, i32, i32, i32], []),
            self._host_cache_set,
            access_caller=True,
        )
        linker.define_func(
            ALLOWED_IMPORT_MODULE,
            "config_get",
            wasmtime.FuncType([i32, i32], [i32]),
            self._host_config_get,
            access_caller=True,
        )
        linker.define_func(
            ALLOWED_IMPORT_MODULE,
            "sleep_ms",
            wasmtime.FuncType([i32], []),
            self._host_sleep,
        )
        # Runtime-only helper for the QuickJS-in-WASM wrapper: it reports the contract
        # version the host implements, so a mismatched runtime fails loudly instead of
        # misbehaving. A plain plugin module importing it is rejected by
        # ``validate_imports`` before instantiation.
        linker.define_func(
            RUNTIME_IMPORT_MODULE,
            "api_version",
            wasmtime.FuncType([], [i32]),
            lambda: SUPPORTED_API_MAJOR * 100 + SUPPORTED_API_MINOR,
        )

    # ------------------------------------------------------------ guest memory
    def _read(self, caller: Any, ptr: int, length: int) -> bytes:
        if length <= 0:
            return b""
        if ptr < 0:
            raise AbiViolationError("plugin passed a negative buffer pointer")
        memory = caller.get("memory") if caller is not None else self._memory
        store = caller if caller is not None else self._store
        try:
            return bytes(memory.read(store, ptr, ptr + length))
        except Exception as exc:
            raise PluginTrapError(
                f"plugin passed an out-of-bounds buffer ({ptr}+{length})"
            ) from exc

    def _write(self, data: bytes, *, caller: Any = None) -> int:
        """Allocate guest memory through ``mf_alloc`` and copy ``data`` into it."""
        alloc = caller.get("mf_alloc") if caller is not None else self._exports["mf_alloc"]
        store = caller if caller is not None else self._store
        try:
            ptr = int(alloc(store, len(data)))
        except PluginHostError:
            raise
        except Exception as exc:
            raise self._classify(exc, phase="alloc") from exc
        if ptr == 0:
            raise PluginOutOfMemoryError(
                f"plugin {self.plugin_id!r} could not allocate {len(data)} bytes "
                f"(memory limit {self.limits.memory_bytes} bytes)",
                plugin_id=self.plugin_id,
            )
        memory = caller.get("memory") if caller is not None else self._memory
        memory.write(store, data, ptr)
        return ptr

    def _free(self, ptr: int, length: int) -> None:
        try:
            self._exports["mf_free"](self._store, ptr, length)
        except Exception:  # pragma: no cover - freeing must never fail a call
            logger.debug("plugin %s mf_free failed", self.plugin_id)

    # ------------------------------------------------------------- host funcs
    def _host_fetch(
        self,
        caller: Any,
        m_ptr: int,
        m_len: int,
        u_ptr: int,
        u_len: int,
        o_ptr: int,
        o_len: int,
    ) -> int:
        method = self._read(caller, m_ptr, m_len).decode("utf-8", errors="replace")
        url = self._read(caller, u_ptr, u_len).decode("utf-8", errors="replace")
        raw_opts = self._read(caller, o_ptr, o_len)
        opts: dict[str, Any] = {}
        if raw_opts:
            try:
                decoded = json.loads(raw_opts.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise AbiViolationError(
                    f"host.fetch options are not valid JSON: {exc}"
                ) from exc
            if isinstance(decoded, dict):
                opts = decoded
        # Policy violations raise (the call fails with 403/429); transient upstream
        # errors are returned as an ABI error envelope so the plugin can react.
        try:
            result = self.env.fetch(method, url, opts)
        except (DomainNotAllowedError, PluginRateLimitedError, IntegrityMismatchError):
            raise
        except PluginHostError as exc:
            result = {
                "error": {"code": exc.code, "message": exc.detail, "retryable": True}
            }
        payload = json.dumps(result, ensure_ascii=False, default=str).encode("utf-8")
        return self._write(payload, caller=caller)

    def _host_log(self, caller: Any, level: int, ptr: int, length: int) -> None:
        message = self._read(caller, ptr, length).decode("utf-8", errors="replace")
        self.env.log(int(level), message)

    def _host_random(self, caller: Any, ptr: int, length: int) -> None:
        if length <= 0:
            return
        data = self.env.random_bytes(int(length))
        memory = caller.get("memory")
        memory.write(caller, data, ptr)

    def _host_cache_get(self, caller: Any, k_ptr: int, k_len: int) -> int:
        key = self._read(caller, k_ptr, k_len).decode("utf-8", errors="replace")
        value = self.env.cache_get(key)
        if value is None:
            return 0
        return self._write(str(value).encode("utf-8"), caller=caller)

    def _host_cache_set(
        self, caller: Any, k_ptr: int, k_len: int, v_ptr: int, v_len: int
    ) -> None:
        key = self._read(caller, k_ptr, k_len).decode("utf-8", errors="replace")
        value = self._read(caller, v_ptr, v_len).decode("utf-8", errors="replace")
        self.env.cache_set(key, value)

    def _host_config_get(self, caller: Any, k_ptr: int, k_len: int) -> int:
        key = self._read(caller, k_ptr, k_len).decode("utf-8", errors="replace")
        value = self.env.config_get(key)
        if value is None:
            return 0
        encoded = (
            value.encode("utf-8")
            if isinstance(value, str)
            else json.dumps(value, ensure_ascii=False, default=str).encode("utf-8")
        )
        return self._write(encoded, caller=caller)

    def _host_sleep(self, ms: int) -> None:
        requested = max(0, int(ms))
        remaining = self.remaining_ms()
        if remaining is not None and requested > remaining:
            raise PluginTimeoutError(
                f"plugin {self.plugin_id!r} requested sleep_ms({requested}) with only "
                f"{remaining}ms of its call budget left",
                plugin_id=self.plugin_id,
            )
        self.env.sleep_ms(requested)

    def remaining_ms(self) -> int | None:
        """Milliseconds left in the current call budget (``None`` outside a call)."""
        if self._call_deadline is None:
            return None
        return max(0, int((self._call_deadline - time.monotonic()) * 1000))

    # --------------------------------------------------------------- the call
    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        """Invoke ``mf_call`` and return the decoded ``data`` object.

        Raises:
            PluginHostError: a classified failure (trap, timeout, OOM, fuel, policy).
        """
        if self.dead:
            raise PluginTrapError(
                f"sandbox instance for {self.plugin_id!r} was killed by a previous "
                "failure",
                plugin_id=self.plugin_id,
            )
        if method not in CALL_METHODS:
            raise AbiViolationError(f"unknown plugin method {method!r}")

        request = json.dumps(
            {
                "method": method,
                "params": params or {},
                "apiVersion": self.api_version,
                "pluginId": self.plugin_id,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")

        budget_ms = timeout_ms or self.limits.timeout_ms
        self._call_deadline = time.monotonic() + budget_ms / 1000.0
        self._store.set_fuel(self.limits.fuel)
        self._store.set_epoch_deadline(
            max(1, math.ceil(budget_ms / max(1, self.limits.epoch_tick_ms))) + 1
        )
        fuel_before = int(self._store.get_fuel())
        baseline = self._memory_len()
        self.engine.begin_call()
        try:
            req_ptr = self._write(request)
            ptr = int(self._exports["mf_call"](self._store, req_ptr, len(request)))
            result_len = int(self._exports["mf_result_len"](self._store))
            self._free(req_ptr, len(request))
            if result_len > self.limits.max_result_bytes:
                raise PluginOutOfMemoryError(
                    f"plugin {self.plugin_id!r} returned {result_len} bytes; "
                    f"the limit is {self.limits.max_result_bytes}",
                    plugin_id=self.plugin_id,
                )
            if ptr == 0 and result_len <= 0:
                raise PluginTrapError(
                    f"plugin {self.plugin_id!r} reported a failure without a body",
                    plugin_id=self.plugin_id,
                )
            if result_len <= 0:
                raise AbiViolationError(
                    f"plugin {self.plugin_id!r} returned an empty result"
                )
            raw = self._read(None, ptr, result_len)
            self._free(ptr, result_len)
        except PluginHostError:
            raise
        except Exception as exc:
            self.dead = True
            raise self._classify(exc, phase="call") from exc
        finally:
            self.fuel_used = max(0, fuel_before - int(self._store.get_fuel()))
            self.memory_peak_bytes = max(baseline, self._memory_len())
            self.engine.end_call()
            self._call_deadline = None

        return self._decode_result(raw)

    def _memory_len(self) -> int:
        try:
            return int(self._memory.data_len(self._store))
        except Exception:  # pragma: no cover - defensive
            return 0

    def _decode_result(self, raw: bytes) -> dict[str, Any]:
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AbiViolationError(
                f"plugin {self.plugin_id!r} returned invalid JSON: {exc}"
            ) from exc
        if not isinstance(payload, dict):
            raise AbiViolationError(
                f"plugin {self.plugin_id!r} returned {type(payload).__name__}, "
                "expected an object"
            )
        if payload.get("ok"):
            data = payload.get("data")
            return data if isinstance(data, dict) else {"value": data}
        error = payload.get("error") or {}
        if not isinstance(error, dict):
            error = {"code": "trap", "message": str(error)}
        code = str(error.get("code") or "trap")
        message = str(error.get("message") or code)
        error_cls = _GUEST_ERROR_MAP.get(code)
        if error_cls is DomainNotAllowedError:
            raise DomainNotAllowedError(message, plugin_id=self.plugin_id)
        if error_cls is PluginRateLimitedError:
            raise PluginRateLimitedError(message, plugin_id=self.plugin_id)
        if error_cls is not None:
            raise error_cls(message, plugin_id=self.plugin_id)
        raise PluginTrapError(
            f"plugin {self.plugin_id!r} failed: {code}: {message}",
            plugin_id=self.plugin_id,
        )

    # ---------------------------------------------------------- classification
    def _classify(self, exc: BaseException, *, phase: str) -> PluginHostError:
        """Map a wasmtime failure onto the documented plugin-host errors."""
        wasmtime = self._wasmtime
        message = " ".join(str(exc).split())
        trap_code = getattr(exc, "trap_code", None)
        if trap_code is not None:
            out_of_fuel = getattr(wasmtime.TrapCode, "OUT_OF_FUEL", None)
            interrupt = getattr(wasmtime.TrapCode, "INTERRUPT", None)
            if out_of_fuel is not None and trap_code == out_of_fuel:
                return PluginFuelExhaustedError(
                    f"plugin {self.plugin_id!r} exhausted its CPU fuel "
                    f"({self.limits.fuel})",
                    plugin_id=self.plugin_id,
                )
            if interrupt is not None and trap_code == interrupt:
                return PluginTimeoutError(
                    f"plugin {self.plugin_id!r} exceeded its {self.limits.timeout_ms}ms "
                    "time budget and was interrupted",
                    plugin_id=self.plugin_id,
                )
            oom_codes = {
                getattr(wasmtime.TrapCode, name, None)
                for name in (
                    "MEMORY_OUT_OF_BOUNDS",
                    "ALLOCATION_TOO_LARGE",
                    "HEAP_MISALIGNED",
                )
            }
            if trap_code in oom_codes:
                return PluginOutOfMemoryError(
                    f"plugin {self.plugin_id!r} exceeded its memory limit "
                    f"({self.limits.memory_bytes} bytes): {message[:200]}",
                    plugin_id=self.plugin_id,
                )
            return PluginTrapError(
                f"plugin {self.plugin_id!r} trapped ({trap_code}): {message[:200]}",
                plugin_id=self.plugin_id,
            )
        lowered = message.lower()
        if any(
            marker in lowered
            for marker in ("memory", "allocation", "failed to grow", "exceeds")
        ):
            return PluginOutOfMemoryError(
                f"plugin {self.plugin_id!r} exceeded its memory limit "
                f"({self.limits.memory_bytes} bytes): {message[:200]}",
                plugin_id=self.plugin_id,
            )
        if isinstance(exc, wasmtime.Trap):
            return PluginTrapError(
                f"plugin {self.plugin_id!r} trapped during {phase}: {message[:200]}",
                plugin_id=self.plugin_id,
            )
        return PluginTrapError(
            f"plugin {self.plugin_id!r} failed during {phase}: "
            f"{type(exc).__name__}: {message[:200]}",
            plugin_id=self.plugin_id,
        )

    def close(self) -> None:
        """Release the store."""
        with contextlib.suppress(Exception):  # pragma: no cover - defensive
            self._store.close()

    # ------------------------------------------------------- runtime handshake
    def supports_source_upload(self) -> bool:
        """True when the module exposes ``mf_set_source`` (QuickJS runtime)."""
        return "mf_set_source" in self._exports

    def set_source(self, source: bytes) -> None:
        """Hand the plugin script to a JS runtime module (``runtime: "js"``).

        The QuickJS-in-WASM runtime accepts the script through the ``mf_set_source``
        export instead of compiling it in the host: the host only ever copies bytes
        into the guest's linear memory, so no JavaScript is interpreted by Python
        (D-01).
        """
        if not self.supports_source_upload():
            raise SandboxUnavailableError(
                f"plugin {self.plugin_id!r} is declared as runtime='js' but its module "
                "does not export 'mf_set_source'; the QuickJS-in-WASM runtime is "
                "required (set MANGAFLOW_PLUGIN_QUICKJS_WASM)"
            )
        ptr = self._write(source)
        try:
            self._exports["mf_set_source"](self._store, ptr, len(source))
        except PluginHostError:
            raise
        except Exception as exc:
            self.dead = True
            raise self._classify(exc, phase="mf_set_source") from exc


class SandboxInstancePool:
    """Bounds concurrency per plugin (``MANGAFLOW_PLUGIN_POOL_SIZE``).

    Instances are created lazily, reused, and dropped when they died (a trapped guest
    leaves a store that must not be reused).
    """

    def __init__(self, size: int = 4) -> None:
        self.size = max(1, size)
        self._free: list[SandboxInstance] = []
        self._semaphore: Any | None = None
        self.created = 0
        self.discarded = 0

    async def acquire(self, factory: Any) -> SandboxInstance:
        """Take an instance from the pool, creating one when capacity allows."""
        import asyncio

        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(self.size)
        await self._semaphore.acquire()
        while self._free:
            instance = self._free.pop()
            if not instance.dead:
                return instance
            self.discarded += 1
            instance.close()
        self.created += 1
        return factory()

    def release(self, instance: SandboxInstance) -> None:
        """Return an instance to the pool (or discard it when it died)."""
        if instance.dead:
            self.discarded += 1
            instance.close()
        else:
            self._free.append(instance)
        if self._semaphore is not None:
            self._semaphore.release()

    def close(self) -> None:
        """Close every pooled instance."""
        for instance in self._free:
            instance.close()
        self._free.clear()
