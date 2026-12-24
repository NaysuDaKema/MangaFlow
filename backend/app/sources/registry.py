"""Source registry: dynamic plugin discovery, enabling, health checks, breaker.

Discovery rules (the "plugin seam"):

* every ``*.py`` file in the plugins directory is imported in a **fresh module
  namespace**;
* a module contributes adapters either through ``SOURCES = [AdapterClass, ...]`` or
  through any class in the module that subclasses ``SourceAdapter`` with a non-empty
  ``id``;
* a plugin that fails to import, or whose adapter raises while being constructed, is
  logged and **skipped** - startup never fails because of a broken plugin;
* ``POST /sources/reload`` re-imports everything (``importlib.reload`` for known
  modules, a brand-new namespace otherwise) and keeps per-source overrides.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import importlib.util
import sys
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from app.core.config import Settings, get_settings
from app.core.errors import (
    AppError,
    CircuitOpenError,
    SourceConfigRequiredError,
    SourceDisabledError,
    SourceNotFoundError,
    UpstreamError,
)
from app.core.logging import get_logger
from app.schemas.common import SourceHealth, SourceInfo
from app.sources.base import SourceAdapter
from app.sources.models import (
    ChapterList,
    RawChapter,
    RawPage,
    RawTitle,
    SearchQuery,
    SearchResult,
)

logger = get_logger("registry")

T = TypeVar("T")

#: Built-in adapter modules (imported explicitly, never scanned as plugins).
BUILTIN_MODULES: tuple[str, ...] = (
    "app.sources.builtin.mangadex",
    "app.sources.builtin.local_folder",
)

PLUGIN_PREFIX = "mangaflow_plugin_"

#: Strong references to fire-and-forget tasks (``loop.create_task`` alone can be
#: garbage collected before it runs).
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()


def plugin_module_name(path: Path) -> str:
    """Stable, path-specific module name for a plugin file.

    The path digest keeps two plugin directories with the same file name apart
    (``plugins/foo.py`` vs ``extra_plugins/foo.py``) while staying stable across
    reloads of the *same* file, which is what ``importlib.reload`` needs.
    """
    digest = hashlib.sha1(str(path.resolve()).encode("utf-8")).hexdigest()[:8]
    return f"{PLUGIN_PREFIX}{path.stem}_{digest}"


@dataclass
class SourceState:
    """Runtime state of one source: breaker, last health check, overrides."""

    failures: int = 0
    open_until: float = 0.0
    healthy: bool | None = None
    latency_ms: int | None = None
    error: str | None = None
    checked_at: float | None = None
    config_override: dict[str, Any] | None = None
    enabled_override: bool | None = None

    def is_open(self, now: float | None = None) -> bool:
        """True while the circuit breaker blocks this source."""
        return self.open_until > (time.monotonic() if now is None else now)

    def retry_after(self, now: float | None = None) -> float:
        """Seconds until the breaker closes again (0 when closed)."""
        moment = time.monotonic() if now is None else now
        return max(0.0, self.open_until - moment)


@dataclass
class SourceRegistry:
    """Holds every discovered adapter plus per-source runtime state."""

    settings: Settings = field(default_factory=get_settings)
    plugins_dir: Path | None = None
    _adapters: dict[str, SourceAdapter] = field(default_factory=dict, repr=False)
    _states: dict[str, SourceState] = field(default_factory=dict, repr=False)
    _origins: dict[str, str] = field(default_factory=dict, repr=False)
    _builtin_ids: set[str] = field(default_factory=set, repr=False)

    # ------------------------------------------------------------- discovery
    @property
    def plugins_path(self) -> Path:
        """Directory scanned for plugins (``MANGAFLOW_PLUGINS_DIR`` override)."""
        return self.plugins_dir or self.settings.plugins_path

    async def discover(self) -> int:
        """Import built-ins and plugins; returns the number of adapters registered."""
        await self._load_builtins()
        await self._load_plugins(fresh=False)
        total, enabled = self.counts()
        logger.info("source discovery finished: %d adapter(s), %d enabled", total, enabled)
        return total

    async def _load_builtins(self) -> None:
        for module_path in BUILTIN_MODULES:
            try:
                module = importlib.import_module(module_path)
            except Exception as exc:  # pragma: no cover - shipped code must import
                logger.error("built-in module %s failed to import: %s", module_path, exc)
                continue
            for adapter in self._adapters_from_module(module, module_path):
                adapter.enabled = self._default_enabled(adapter.id, builtin=True)
                self._register_adapter(adapter, module=module_path, builtin=True)

    async def _load_plugins(self, *, fresh: bool) -> int:
        directory = self.plugins_path
        if not directory.is_dir():
            logger.info("plugin directory %s does not exist; skipping", directory)
            return 0
        loaded = 0
        for path in sorted(directory.glob("*.py")):
            if path.name.startswith("_"):
                continue
            module = self._import_plugin(path, fresh=fresh)
            if module is None:
                continue
            adapters = self._adapters_from_module(module, str(path))
            if not adapters:
                logger.warning("plugin %s defines no source adapters; skipped", path.name)
                continue
            for adapter in adapters:
                self._register_adapter(
                    adapter, module=getattr(module, "__name__", str(path)), builtin=False
                )
                loaded += 1
        return loaded

    def _default_enabled(self, source_id: str, *, builtin: bool) -> bool:
        """Built-ins honour ``MANGAFLOW_SOURCES``; plugins are enabled by default."""
        if not builtin:
            return True
        allowlist = self.settings.source_id_list
        if not allowlist or "*" in allowlist:
            return True
        return source_id.lower() in allowlist

    def _import_plugin(self, path: Path, *, fresh: bool) -> Any | None:
        """Import (or re-import) one plugin file; never raises."""
        stable_name = plugin_module_name(path)
        try:
            existing = sys.modules.get(stable_name)
            if existing is not None:
                if fresh:
                    try:
                        return importlib.reload(existing)
                    except Exception as exc:
                        logger.warning(
                            "plugin %s failed to reload (%s); loading a fresh namespace",
                            path.name,
                            exc,
                        )
                        sys.modules.pop(stable_name, None)
                else:
                    return existing
            module_name = stable_name
            if fresh and sys.modules.get(stable_name) is None:
                # Fresh namespace: unique module name so no stale code is reused.
                stamp = int(time.time() * 1000)
                module_name = f"{stable_name}_{stamp}_{abs(hash(str(path))) % 9973}"
            spec = importlib.util.spec_from_file_location(module_name, path)
            if spec is None or spec.loader is None:
                logger.warning("plugin %s could not be loaded (no import spec)", path.name)
                return None
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            try:
                spec.loader.exec_module(module)
            except Exception:
                sys.modules.pop(module_name, None)
                raise
            return module
        except Exception as exc:
            logger.warning("plugin %s failed to import and was skipped: %s", path.name, exc)
            return None

    def _adapters_from_module(self, module: Any, origin: str) -> list[SourceAdapter]:
        """Collect instantiated adapters from a module (``SOURCES`` or subclasses)."""
        classes: list[type[SourceAdapter]] = []
        declared = getattr(module, "SOURCES", None)
        if declared is not None:
            if isinstance(declared, list | tuple | set):
                classes.extend(item for item in declared if isinstance(item, type))
            else:
                logger.warning(
                    "%s defines SOURCES but it is not a list of classes; ignored", origin
                )
        for value in list(vars(module).values()):
            if (
                isinstance(value, type)
                and issubclass(value, SourceAdapter)
                and value is not SourceAdapter
                and value not in classes
            ):
                classes.append(value)

        adapters: list[SourceAdapter] = []
        for cls in classes:
            source_id = str(getattr(cls, "id", "") or "")
            if not source_id:
                logger.warning(
                    "adapter %s in %s has an empty id and was skipped", cls.__name__, origin
                )
                continue
            try:
                adapters.append(cls(settings=self.settings))
            except Exception as exc:
                logger.warning(
                    "adapter %s from %s could not be constructed and was skipped: %s",
                    cls.__name__,
                    origin,
                    exc,
                )
        return adapters

    def _register_adapter(self, adapter: SourceAdapter, *, module: str, builtin: bool) -> None:
        existing = self._adapters.get(adapter.id)
        if existing is not None and existing is not adapter:
            self._schedule_close(existing)
        state = self._states.setdefault(adapter.id, SourceState())
        if state.config_override is not None:
            adapter.configure(state.config_override)
        if state.enabled_override is not None:
            adapter.enabled = state.enabled_override
        self._adapters[adapter.id] = adapter
        self._origins[adapter.id] = module
        if builtin:
            self._builtin_ids.add(adapter.id)
        logger.debug("registered source %s from %s", adapter.id, module)

    @staticmethod
    def _schedule_close(adapter: SourceAdapter) -> None:
        """Best-effort close of a replaced adapter without blocking the caller."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # pragma: no cover - no loop (sync context)
            return
        # Keep a strong reference: a bare task may be garbage collected mid-flight.
        task = loop.create_task(adapter.aclose())
        _BACKGROUND_TASKS.add(task)
        task.add_done_callback(_BACKGROUND_TASKS.discard)

    def register(self, adapter: SourceAdapter, *, builtin: bool = False) -> SourceAdapter:
        """Register an already constructed adapter (tests, embedders)."""
        self._register_adapter(adapter, module=f"<{type(adapter).__name__}>", builtin=builtin)
        return adapter

    # ------------------------------------------------------------- accessors
    def all(self) -> list[SourceAdapter]:
        """Every registered adapter, sorted by id."""
        return [self._adapters[key] for key in sorted(self._adapters)]

    def ids(self) -> list[str]:
        """Registered source ids."""
        return sorted(self._adapters)

    def enabled(self) -> list[SourceAdapter]:
        """Adapters that are enabled and configured."""
        return [
            adapter for adapter in self.all() if adapter.enabled and adapter.is_configured()
        ]

    def get(self, source_id: str) -> SourceAdapter:
        """Return one adapter or raise ``404``."""
        adapter = self._adapters.get(source_id)
        if adapter is None:
            raise SourceNotFoundError(f"Unknown source: {source_id}")
        return adapter

    def resolve(self, source_id: str, *, require_configured: bool = True) -> SourceAdapter:
        """Return a *usable* adapter or raise the documented 404/409."""
        adapter = self.get(source_id)
        if not adapter.enabled:
            raise SourceDisabledError(f"Source '{source_id}' is disabled")
        if require_configured:
            ready, message = adapter.config_status()
            if not ready:
                raise SourceConfigRequiredError(
                    message or f"Source '{source_id}' is not ready"
                )
        return adapter

    def info(self, adapter: SourceAdapter) -> SourceInfo:
        """Build the public description of an adapter, including known health."""
        state = self._states.get(adapter.id)
        healthy = True
        if state is not None:
            if state.healthy is not None:
                healthy = state.healthy
            elif state.is_open():
                healthy = False
        return adapter.to_info(enabled=adapter.enabled, healthy=healthy)

    def infos(self) -> list[SourceInfo]:
        """Public descriptions of every registered adapter."""
        return [self.info(adapter) for adapter in self.all()]

    def counts(self) -> tuple[int, int]:
        """``(total, enabled)`` for the health endpoint."""
        return len(self._adapters), len(self.enabled())

    def local_roots(self) -> list[Path]:
        """Configured roots of ``localfolder`` sources (used by the file endpoint)."""
        roots: list[Path] = []
        for adapter in self.all():
            if adapter.id != "localfolder":
                continue
            raw = adapter.config.get("path") if isinstance(adapter.config, dict) else None
            if isinstance(raw, str) and raw.strip():
                try:
                    roots.append(Path(raw).expanduser().resolve())
                except OSError:  # pragma: no cover - invalid path
                    continue
        return roots

    # ----------------------------------------------------------------- state
    def state(self, source_id: str) -> SourceState:
        """Runtime state for ``source_id`` (created on demand)."""
        return self._states.setdefault(source_id, SourceState())

    def enable(self, source_id: str, enabled: bool) -> SourceAdapter:
        """Enable/disable a source and remember the override across reloads."""
        adapter = self.get(source_id)
        adapter.enabled = enabled
        self.state(source_id).enabled_override = enabled
        logger.info("source %s %s", source_id, "enabled" if enabled else "disabled")
        return adapter

    def configure(self, source_id: str, config: dict[str, Any]) -> SourceAdapter:
        """Apply and remember a configuration object for a source."""
        adapter = self.get(source_id)
        adapter.configure(config)
        self.state(source_id).config_override = dict(config)
        return adapter

    def apply_persisted(
        self,
        source_id: str,
        *,
        enabled: bool | None = None,
        config: dict[str, Any] | None = None,
    ) -> None:
        """Apply a persisted ``SourceConfig`` row on startup (or after reload)."""
        state = self.state(source_id)
        if config is not None:
            state.config_override = dict(config)
        if enabled is not None:
            state.enabled_override = bool(enabled)
        adapter = self._adapters.get(source_id)
        if adapter is not None:
            if config is not None:
                adapter.configure(config)
            if enabled is not None:
                adapter.enabled = bool(enabled)

    # --------------------------------------------------------------- breaker
    def guard(self, source_id: str) -> None:
        """Raise ``503`` while the source's circuit breaker is open."""
        state = self.state(source_id)
        if state.is_open():
            wait = int(state.retry_after()) + 1
            raise CircuitOpenError(
                f"Source '{source_id}' is temporarily unavailable "
                f"(circuit breaker open, retry in {wait}s)"
            )

    def record_failure(self, source_id: str) -> None:
        """Count a failure and open the breaker past the threshold."""
        state = self.state(source_id)
        state.failures += 1
        state.healthy = False
        if state.failures >= max(1, self.settings.source_breaker_failures):
            state.open_until = time.monotonic() + max(
                1, self.settings.source_breaker_seconds
            )
            logger.warning(
                "circuit breaker opened for source %s after %d failure(s) for %ds",
                source_id,
                state.failures,
                self.settings.source_breaker_seconds,
            )

    def record_success(self, source_id: str) -> None:
        """Reset the breaker after a successful call."""
        state = self.state(source_id)
        state.failures = 0
        state.open_until = 0.0
        state.healthy = True

    async def execute(
        self,
        source_id: str,
        func: Callable[..., Coroutine[Any, Any, T]],
        *args: Any,
        **kwargs: Any,
    ) -> T:
        """Run ``func(adapter, *args, **kwargs)`` with breaker bookkeeping."""
        self.guard(source_id)
        adapter = self.get(source_id)
        try:
            result = await func(adapter, *args, **kwargs)
        except AppError:
            # Already-mapped errors (a 404 from upstream, a 409, ...) pass through.
            raise
        except NotImplementedError as exc:
            raise UpstreamError(
                f"Source '{source_id}' does not support this operation"
            ) from exc
        except Exception as exc:
            self.record_failure(source_id)
            logger.warning(
                "source %s call failed: %s: %s", source_id, type(exc).__name__, exc
            )
            raise UpstreamError(f"Source '{source_id}' failed: {type(exc).__name__}") from exc
        self.record_success(source_id)
        return result

    # ---------------------------------------------------------------- health
    async def check(self, source_id: str) -> SourceHealth:
        """Run a health probe and update breaker state."""
        adapter = self.get(source_id)
        started = time.perf_counter()
        state = self.state(source_id)
        try:
            await adapter.health()
        except Exception as exc:
            elapsed = int((time.perf_counter() - started) * 1000)
            state.healthy = False
            state.error = f"{type(exc).__name__}: {exc}"
            state.latency_ms = elapsed
            state.checked_at = time.time()
            state.failures += 1
            logger.info("source %s health check failed: %s", source_id, state.error)
            return SourceHealth(
                id=source_id, healthy=False, latency_ms=elapsed, error=state.error
            )
        elapsed = int((time.perf_counter() - started) * 1000)
        state.healthy = True
        state.error = None
        state.latency_ms = elapsed
        state.checked_at = time.time()
        state.failures = 0
        state.open_until = 0.0
        return SourceHealth(id=source_id, healthy=True, latency_ms=elapsed, error=None)

    # ---------------------------------------------------------------- reload
    async def reload(self) -> tuple[int, list[SourceInfo]]:
        """Re-import built-ins and plugins; returns ``(loaded, items)``."""
        for source_id, adapter in list(self._adapters.items()):
            if source_id in self._builtin_ids:
                continue
            try:
                await adapter.aclose()
            except Exception:  # pragma: no cover - defensive
                logger.debug("closing plugin adapter %s failed", source_id)
            self._adapters.pop(source_id, None)
            self._origins.pop(source_id, None)
        await self._load_builtins()
        await self._load_plugins(fresh=True)
        items = self.infos()
        logger.info("sources reloaded: %d adapter(s)", len(items))
        return len(items), items

    async def aclose(self) -> None:
        """Close every adapter."""
        for adapter in self.all():
            try:
                await adapter.aclose()
            except Exception:  # pragma: no cover - defensive
                logger.debug("closing adapter %s failed", adapter.id)

    def plugin_files(self) -> list[Path]:
        """Plugin files currently considered for discovery."""
        directory = self.plugins_path
        if not directory.is_dir():
            return []
        return sorted(
            path for path in directory.glob("*.py") if not path.name.startswith("_")
        )

    def describe_sources(self) -> list[dict[str, Any]]:
        """Log summary of all sources."""
        return [adapter.describe() for adapter in self.all()]


# --------------------------------------------------------------------------- #
# Adapter call helpers.
#
# ``SourceRegistry.execute`` invokes ``func(adapter, *args)``; passing the methods
# themselves (``SourceAdapter.search``) would bypass subclass overrides, so the API
# layer uses these thin wrappers instead.
# --------------------------------------------------------------------------- #
async def search_source(adapter: SourceAdapter, query: SearchQuery) -> SearchResult:
    """Call ``adapter.search(query)``."""
    return await adapter.search(query)


async def title_source(adapter: SourceAdapter, native_id: str) -> RawTitle:
    """Call ``adapter.get_title(native_id)``."""
    return await adapter.get_title(native_id)


async def chapters_source(
    adapter: SourceAdapter,
    title_native_id: str,
    *,
    page: int = 1,
    page_size: int = 100,
    languages: list[str] | None = None,
) -> ChapterList:
    """Call ``adapter.get_chapters(...)``."""
    return await adapter.get_chapters(
        title_native_id, page=page, page_size=page_size, languages=languages
    )


async def chapter_source(adapter: SourceAdapter, chapter_native_id: str) -> RawChapter:
    """Call ``adapter.get_chapter(chapter_native_id)``."""
    return await adapter.get_chapter(chapter_native_id)


async def pages_source(adapter: SourceAdapter, chapter_native_id: str) -> list[RawPage]:
    """Call ``adapter.get_pages(chapter_native_id)``."""
    return await adapter.get_pages(chapter_native_id)


async def related_source(adapter: SourceAdapter, title_native_id: str) -> list[RawTitle]:
    """Call ``adapter.get_related(title_native_id)``."""
    return await adapter.get_related(title_native_id)
