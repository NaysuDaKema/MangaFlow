"""Plugin discovery, enable/disable, hot reload and the circuit breaker."""

from __future__ import annotations

from pathlib import Path

import pytest
from app.core.config import Settings
from app.core.errors import (
    CircuitOpenError,
    SourceConfigRequiredError,
    SourceDisabledError,
    SourceNotFoundError,
    UpstreamError,
)
from app.sources.base import SourceAdapter
from app.sources.registry import SourceRegistry, title_source

PLUGIN_V1 = '''
"""Fixture plugin."""
from app.sources.base import SourceAdapter, SourceCapabilities
from app.sources.models import RawTitle, SearchResult


class HelloSource(SourceAdapter):
    id = "hello"
    name = "Hello"
    legal_note = "fixture"
    capabilities = SourceCapabilities()

    async def search(self, query):
        return SearchResult(items=[], total=0)

    async def get_title(self, native_id):
        return RawTitle(source_id=self.id, native_id=native_id, title="Hello")


SOURCES = [HelloSource]
'''

PLUGIN_V2 = PLUGIN_V1.replace('name = "Hello"', 'name = "Hello v2"')

PLUGIN_IMPLICIT = '''
from app.sources.base import SourceAdapter


class ImplicitSource(SourceAdapter):
    id = "implicit"
    name = "Implicit"
'''

PLUGIN_BROKEN = "def broken(:\n    pass\n"


class FailingSource(SourceAdapter):
    """Adapter that always raises, used to trip the breaker."""

    id = "failing"
    name = "Failing"

    async def get_title(self, native_id: str):
        raise RuntimeError("boom")


class UnhealthySource(SourceAdapter):
    """Adapter whose health probe reports a failure."""

    id = "unhealthy"
    name = "Unhealthy"

    async def health(self) -> None:
        raise RuntimeError("unreachable")


def make_registry(plugins: Path) -> SourceRegistry:
    """A registry with a fast breaker and a temporary plugin directory."""
    settings = Settings(
        plugins_dir=str(plugins),
        source_breaker_failures=1,
        source_breaker_seconds=60,
        log_level="WARNING",
    )
    return SourceRegistry(settings=settings, plugins_dir=plugins)


async def test_discovery_skips_broken_plugins(tmp_path: Path) -> None:
    """A plugin with a syntax error is logged and skipped, never fatal."""
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    (plugins / "hello.py").write_text(PLUGIN_V1, encoding="utf-8")
    (plugins / "broken.py").write_text(PLUGIN_BROKEN, encoding="utf-8")
    registry = make_registry(plugins)
    try:
        total = await registry.discover()
        assert total >= 3  # mangadex + localfolder + hello
        assert "hello" in registry.ids()
        assert registry.get("hello").name == "Hello"
        assert registry.get("hello").legal_note == "fixture"
    finally:
        await registry.aclose()


async def test_implicit_subclass_is_discovered(tmp_path: Path) -> None:
    """A subclass with a non-empty id is found without a ``SOURCES`` list."""
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    (plugins / "implicit.py").write_text(PLUGIN_IMPLICIT, encoding="utf-8")
    registry = make_registry(plugins)
    try:
        await registry.discover()
        assert "implicit" in registry.ids()
    finally:
        await registry.aclose()


async def test_reload_picks_up_edits_and_keeps_overrides(tmp_path: Path) -> None:
    """``reload()`` re-imports in a fresh namespace and keeps enabled overrides."""
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    (plugins / "hello.py").write_text(PLUGIN_V1, encoding="utf-8")
    registry = make_registry(plugins)
    try:
        await registry.discover()
        registry.enable("hello", False)
        assert registry.get("hello").enabled is False
        (plugins / "hello.py").write_text(PLUGIN_V2, encoding="utf-8")
        loaded, items = await registry.reload()
        assert loaded == len(items)
        assert registry.get("hello").name == "Hello v2"
        assert registry.get("hello").enabled is False
        assert "hello" in {item.id for item in items}
    finally:
        await registry.aclose()


async def test_enable_disable_and_resolution_errors(tmp_path: Path) -> None:
    """Disabled sources answer 409 and unknown sources answer 404."""
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    registry = make_registry(plugins)
    try:
        await registry.discover()
        registry.enable("mangadex", False)
        with pytest.raises(SourceDisabledError):
            registry.resolve("mangadex")
        with pytest.raises(SourceNotFoundError):
            registry.resolve("nope")
        # The local folder needs configuration -> 409 and is not "enabled".
        with pytest.raises(SourceConfigRequiredError):
            registry.resolve("localfolder")
        assert "localfolder" not in {adapter.id for adapter in registry.enabled()}
        total, enabled = registry.counts()
        assert total >= 2
        assert enabled == 0
    finally:
        await registry.aclose()


async def test_circuit_breaker_opens_and_reports_503(tmp_path: Path) -> None:
    """One failure trips the breaker when the threshold is 1."""
    registry = make_registry(tmp_path)
    await registry.discover()
    try:
        registry.register(FailingSource())
        with pytest.raises(UpstreamError):
            await registry.execute("failing", title_source, "x")
        assert registry.state("failing").is_open() is True
        with pytest.raises(CircuitOpenError):
            await registry.execute("failing", title_source, "x")
        assert registry.info(registry.get("failing")).healthy is False
    finally:
        await registry.aclose()


async def test_check_reports_health(tmp_path: Path) -> None:
    """``check()`` returns the documented shape for healthy and failing sources."""
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    (plugins / "hello.py").write_text(PLUGIN_V1, encoding="utf-8")
    # The fixture writes the plugin into ``plugins``; the registry must scan that
    # directory (passing ``tmp_path`` made ``hello`` undiscoverable).
    registry = make_registry(plugins)
    try:
        await registry.discover()
        health = await registry.check("hello")
        assert health.id == "hello"
        assert health.healthy is True
        assert health.latency_ms is not None
        assert health.error is None
        registry.register(UnhealthySource())
        broken = await registry.check("unhealthy")
        assert broken.healthy is False
        assert broken.error and "unreachable" in broken.error
        assert registry.info(registry.get("unhealthy")).healthy is False
    finally:
        await registry.aclose()
