"""Per-plugin execution façade: pool, host bridge, limits, audit and metrics.

``PluginExecutor`` is the only object the rest of the host calls. It is responsible
for the last two acceptance invariants:

* **fault isolation** - a trap, a hang or an OOM is caught, journaled, counted, and the
  plugin is marked ``degraded``; nothing escapes to the caller's other plugins or to
  the backend;
* **secret hygiene** - ``config_get`` inside the sandbox sees the plugin's own secrets,
  while everything written to the audit journal goes through
  :func:`app.plugin_host.audit.scrub_mapping`.
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.logging import get_logger
from app.plugin_host.audit import AuditEntry, AuditSink, NullAuditSink, sanitize_error
from app.plugin_host.config import PluginHostSettings
from app.plugin_host.errors import (
    PluginDegradedError,
    PluginForbiddenError,
    PluginFuelExhaustedError,
    PluginHostError,
    PluginOutOfMemoryError,
    PluginRateLimitedError,
    PluginTimeoutError,
    PluginTrapError,
    SandboxUnavailableError,
)
from app.plugin_host.js_runtime import load_js_runtime, prepare_js_instance, read_js_entry
from app.plugin_host.metrics import PluginMetrics
from app.plugin_host.proxy import FetchResponse, NetworkProxy
from app.plugin_host.sandbox import (
    PluginEngine,
    SandboxInstance,
    SandboxInstancePool,
    SandboxLimits,
    wasmtime_available,
)
from app.plugin_host.store import STATUS_DEGRADED, PluginRecord, PluginStore

logger = get_logger("plugin_host.executor")

#: Failures that mark the plugin ``degraded`` (CONTRACTS.md 4.4).
DEGRADING_ERRORS: tuple[type[PluginHostError], ...] = (
    PluginTrapError,
    PluginOutOfMemoryError,
    PluginTimeoutError,
    PluginFuelExhaustedError,
    PluginRateLimitedError,
)


@dataclass
class PluginCache:
    """Small in-memory cache behind ``mangaflow.cache`` (per plugin)."""

    max_entries: int = 512
    ttl_seconds: int = 3600
    _items: dict[str, tuple[float, str]] = field(default_factory=dict, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def get(self, key: str) -> str | None:
        """Read one entry, honouring the TTL."""
        with self._lock:
            item = self._items.get(key)
            if item is None:
                return None
            expires_at, value = item
            if expires_at < time.time():
                self._items.pop(key, None)
                return None
            return value

    def set(self, key: str, value: str) -> None:
        """Write one entry, evicting the oldest when full."""
        with self._lock:
            if len(self._items) >= self.max_entries and key not in self._items:
                oldest = min(self._items, key=lambda item: self._items[item][0])
                self._items.pop(oldest, None)
            self._items[key] = (time.time() + self.ttl_seconds, value)

    def clear(self) -> None:
        """Drop every entry."""
        with self._lock:
            self._items.clear()


class BridgedHostEnvironment:
    """Synchronous :class:`HostEnvironment` over the async host services.

    The sandbox calls this from a worker thread while the guest executes, so every
    coroutine is scheduled back onto the caller's event loop with
    ``run_coroutine_threadsafe`` and awaited through a future.
    """

    def __init__(
        self,
        *,
        plugin_id: str,
        allowed_domains: tuple[str, ...],
        proxy: NetworkProxy,
        loop: asyncio.AbstractEventLoop,
        config: dict[str, Any],
        cache: PluginCache,
        timeout_ms: int,
        logs: list[str] | None = None,
    ) -> None:
        self.plugin_id = plugin_id
        self.allowed_domains = tuple(allowed_domains)
        self.proxy = proxy
        self.loop = loop
        self.config = dict(config)
        self.cache = cache
        self.timeout_ms = timeout_ms
        self.logs = logs if logs is not None else []
        self.requests = 0
        self.bytes_in = 0

    # ------------------------------------------------------------------ bridge
    def _run(self, coro: Any, *, timeout: float) -> Any:
        """Run ``coro`` on the owning loop and return its result."""
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return future.result(timeout=timeout)

    # ------------------------------------------------------------ host surface
    def fetch(self, method: str, url: str, opts: dict[str, Any]) -> dict[str, Any]:
        """Policy-checked HTTP request (the only network path)."""
        headers = opts.get("headers") if isinstance(opts.get("headers"), dict) else None
        body = opts.get("body")
        raw_timeout = opts.get("timeoutMs")
        timeout_ms = int(raw_timeout) if isinstance(raw_timeout, int | float) else None
        response: FetchResponse = self._run(
            self.proxy.fetch(
                self.plugin_id,
                self.allowed_domains,
                method,
                url,
                headers=headers,
                body=body if isinstance(body, str | bytes) else None,
                timeout_ms=timeout_ms,
            ),
            timeout=max(1.0, (timeout_ms or self.timeout_ms) / 1000.0 + 1.0),
        )
        self.requests += 1
        self.bytes_in += response.bytes_in
        return response.to_json()

    def log(self, level: int, message: str) -> None:
        """Record a guest log line (bounded, scrubbed when journaled)."""
        text = sanitize_error(message, limit=500)
        self.logs.append(text)
        if len(self.logs) > 100:
            del self.logs[: len(self.logs) - 100]
        logger.debug("plugin %s log[%s]: %s", self.plugin_id, level, text)

    def now_ms(self) -> int:
        """Current wall-clock time in milliseconds."""
        return int(time.time() * 1000)

    def random_bytes(self, length: int) -> bytes:
        """Cryptographically strong random bytes."""
        import os

        return os.urandom(max(0, min(4096, int(length))))

    def cache_get(self, key: str) -> str | None:
        """Read a plugin-scoped cache entry."""
        return self.cache.get(key)

    def cache_set(self, key: str, value: str) -> None:
        """Write a plugin-scoped cache entry."""
        self.cache.set(key, value)

    def config_get(self, key: str) -> Any:
        """Read one config value (the plugin's own secrets included)."""
        return self.config.get(key)

    def sleep_ms(self, ms: int) -> None:
        """Sleep, never longer than the remaining call budget."""
        time.sleep(max(0, min(int(ms), self.timeout_ms)) / 1000.0)


@dataclass
class CallOutcome:
    """Bookkeeping for one plugin call (also the audit row source)."""

    method: str
    duration_ms: int = 0
    fuel_used: int = 0
    memory_peak_bytes: int = 0
    requests: int = 0
    bytes_in: int = 0
    logs: list[str] = field(default_factory=list)


class PluginExecutor:
    """Runs calls for exactly one plugin, within the documented limits."""

    def __init__(
        self,
        record: PluginRecord,
        *,
        settings: PluginHostSettings,
        proxy: NetworkProxy,
        store: PluginStore,
        audit: AuditSink | None = None,
        metrics: PluginMetrics | None = None,
        config: dict[str, Any] | None = None,
        plugins_dir: Path | None = None,
    ) -> None:
        self.record = record
        self.settings = settings
        self.proxy = proxy
        self.store = store
        self.audit: AuditSink = audit or NullAuditSink()
        self.metrics = metrics or PluginMetrics()
        self.config = dict(config or {})
        self.plugins_dir = plugins_dir
        self.limits = SandboxLimits.from_settings(settings)
        self.cache = PluginCache()
        self.pool = SandboxInstancePool(settings.pool_size)
        self.degraded = record.status == STATUS_DEGRADED
        self.last_error: str | None = record.last_error
        self._engine: PluginEngine | None = None
        self._js_source: str | None = None
        self._lock = threading.Lock()
        self._probing = False

    # ------------------------------------------------------------------ setup
    @property
    def plugin_id(self) -> str:
        """Plugin id (also the adapter id)."""
        return self.record.id

    @property
    def allowed_domains(self) -> tuple[str, ...]:
        """Domains the plugin may reach."""
        return tuple(self.record.allowed_domains)

    def module_path(self) -> Path:
        """Absolute path of the plugin's module file."""
        return Path(self.record.module_path)

    def read_module(self) -> bytes:
        """Read the module from disk.

        Raises:
            SandboxUnavailableError: the file is missing or unreadable.
        """
        path = self.module_path()
        try:
            return path.read_bytes()
        except OSError as exc:
            raise SandboxUnavailableError(
                f"plugin {self.plugin_id!r} module {path} is unreadable: {exc}"
            ) from exc

    def _load_engine(self) -> PluginEngine:
        """Compile the plugin module once (per plugin, so epochs stay isolated)."""
        if self._engine is not None:
            return self._engine
        if not wasmtime_available():
            raise SandboxUnavailableError(
                "the 'wasmtime' package is not installed; plugin execution is disabled"
            )
        if self.record.runtime == "js":
            runtime = load_js_runtime(self.settings, self.plugins_dir)
            engine = runtime.new_engine(self.limits)
            self._js_source = read_js_entry(
                self.module_path().parent, self.record.manifest.get("entry", "index.js")
            )
        else:
            engine = PluginEngine(self.read_module(), self.limits)
            engine.validate_imports()
            engine.validate_abi()
        with self._lock:
            if self._engine is None:
                self._engine = engine
        return self._engine

    def _build_instance(self, loop: asyncio.AbstractEventLoop) -> SandboxInstance:
        """Create a sandbox instance with a fresh host bridge."""
        engine = self._load_engine()
        environment = BridgedHostEnvironment(
            plugin_id=self.plugin_id,
            allowed_domains=self.allowed_domains,
            proxy=self.proxy,
            loop=loop,
            config=self.config,
            cache=self.cache,
            timeout_ms=self.limits.timeout_ms,
            logs=[],
        )
        instance = SandboxInstance(
            engine,
            plugin_id=self.plugin_id,
            api_version=self.record.api_version,
            env=environment,
            limits=self.limits,
            allowed_import_modules=None
            if self.record.runtime != "js"
            else frozenset({"mangaflow", "mangaflow_env"}),
        )
        if self.record.runtime == "js":
            prepare_js_instance(
                instance, self._js_source or "", plugin_id=self.plugin_id
            )
        return instance

    def ensure_ready(self) -> None:
        """Compile the plugin module and fail early when it cannot run."""
        self._load_engine()

    # ------------------------------------------------------------------- calls
    async def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        """Execute one plugin method and return its ``data`` object.

        Raises:
            PluginForbiddenError: the plugin is disabled.
            PluginDegradedError: the plugin is degraded (a previous fatal failure).
            PluginHostError: any classified sandbox, policy or limit failure.
        """
        if self.degraded:
            raise PluginDegradedError(
                f"plugin {self.plugin_id!r} is degraded: {self.last_error or 'unknown reason'}",
                plugin_id=self.plugin_id,
            )
        if not self.record.enabled:
            raise PluginForbiddenError(
                f"plugin {self.plugin_id!r} is disabled", plugin_id=self.plugin_id
            )

        loop = asyncio.get_running_loop()
        outcome = CallOutcome(method=method)
        instance: SandboxInstance | None = None
        started = time.perf_counter()
        succeeded = False
        try:
            instance = await self.pool.acquire(lambda: self._build_instance(loop))
            environment = instance.env
            assert isinstance(environment, BridgedHostEnvironment)
            environment.logs.clear()
            data = await asyncio.to_thread(
                instance.call, method, params or {}, timeout_ms=timeout_ms
            )
            outcome.logs = list(environment.logs)
            succeeded = True
            return data
        except PluginHostError as exc:
            outcome.logs = self._instance_logs(instance)
            await self._on_failure(exc, method=method, outcome=outcome)
            raise
        except Exception as exc:  # pragma: no cover - unexpected host bug
            outcome.logs = self._instance_logs(instance)
            wrapped = PluginTrapError(
                f"plugin {self.plugin_id!r} call failed: {type(exc).__name__}",
                plugin_id=self.plugin_id,
            )
            await self._on_failure(wrapped, method=method, outcome=outcome)
            raise wrapped from exc
        finally:
            outcome.duration_ms = int((time.perf_counter() - started) * 1000)
            if instance is not None:
                outcome.fuel_used = instance.fuel_used
                outcome.memory_peak_bytes = instance.memory_peak_bytes
                environment = instance.env
                if isinstance(environment, BridgedHostEnvironment):
                    outcome.requests = environment.requests
                    outcome.bytes_in = environment.bytes_in
                    outcome.logs = outcome.logs or list(environment.logs)
                self.pool.release(instance)
            self.metrics.record_call(
                self.plugin_id, duration_ms=outcome.duration_ms, fuel=outcome.fuel_used
            )
            if succeeded:
                self.audit.record(
                    AuditEntry(
                        plugin_id=self.plugin_id,
                        ok=True,
                        method=method,
                        duration_ms=outcome.duration_ms,
                        fuel_used=outcome.fuel_used,
                        memory_peak_bytes=outcome.memory_peak_bytes,
                        bytes_in=outcome.bytes_in,
                        extra={"requests": outcome.requests, "logs": outcome.logs[-5:]},
                    )
                )
            await self.flush_audit()

    async def flush_audit(self) -> None:
        """Persist queued audit rows when the sink supports it."""
        flush = getattr(self.audit, "flush", None)
        if flush is not None:
            await flush()

    @staticmethod
    def _instance_logs(instance: SandboxInstance | None) -> list[str]:
        """Guest log lines collected so far (empty when there is no instance)."""
        if instance is None:
            return []
        environment = instance.env
        if isinstance(environment, BridgedHostEnvironment):
            return list(environment.logs)
        return []

    async def health(self) -> dict[str, Any]:
        """Run the plugin's ``health`` method (``{}`` when it is not implemented)."""
        data = await self.call("health")
        return data if isinstance(data, dict) else {"ok": True}

    async def probe_health(self) -> tuple[bool, str | None]:
        """Run ``health`` without letting the outcome degrade the plugin.

        Used by ``enable``: a plugin that does not implement ``health`` - or that traps
        once - is still a legitimate plugin. The probe is audited and counted, but only
        a *real* call may mark the plugin ``degraded``.

        Returns:
            ``(healthy, error_code)``.
        """
        self._probing = True
        try:
            await self.call("health")
        except PluginHostError as exc:
            return False, exc.code
        finally:
            self._probing = False
        return True, None

    # -------------------------------------------------------------- isolation
    async def _on_failure(
        self, exc: PluginHostError, *, method: str, outcome: CallOutcome
    ) -> None:
        """Journal, count and (when fatal) degrade - never re-raise."""
        self.metrics.record_error(self.plugin_id, exc.code)
        self.audit.record(
            AuditEntry(
                plugin_id=self.plugin_id,
                ok=False,
                method=method,
                duration_ms=outcome.duration_ms,
                fuel_used=outcome.fuel_used,
                memory_peak_bytes=outcome.memory_peak_bytes,
                error_code=exc.code,
                detail=sanitize_error(exc.detail),
                extra={"logs": outcome.logs[-5:]},
            )
        )
        if isinstance(exc, DEGRADING_ERRORS) and not self._probing:
            await self.mark_degraded(exc)
        await self.flush_audit()

    async def mark_degraded(self, exc: BaseException) -> None:
        """Mark the plugin ``degraded`` and persist the reason (best effort)."""
        if self.degraded:
            return
        self.degraded = True
        self.last_error = sanitize_error(
            getattr(exc, "detail", None) or f"{type(exc).__name__}: {exc}"
        )
        self.metrics.record_degraded(self.plugin_id)
        logger.warning("plugin %s marked degraded: %s", self.plugin_id, self.last_error)
        try:
            await self.store.update_state(
                self.plugin_id,
                status=STATUS_DEGRADED,
                last_error=self.last_error,
            )
        except Exception:  # pragma: no cover - storage must not break isolation
            logger.exception("could not persist degraded state for %s", self.plugin_id)

    # ------------------------------------------------------------------ teardown
    async def aclose(self) -> None:
        """Release pooled instances and the compiled module."""
        self.pool.close()
        engine = self._engine
        if engine is not None:
            engine.close()
            self._engine = None
