"""Plugin host: WASM sandbox, manifest validation, lifecycle and the adapter bridge.

Layout (see ``docs/plugins.md``):

* :mod:`app.plugin_host.config` - resource limits read from ``MANGAFLOW_PLUGIN_*``.
* :mod:`app.plugin_host.manifest` - ``manifest.json`` validation (CONTRACTS.md 4.1).
* :mod:`app.plugin_host.sandbox` - the ``wasmtime`` sandbox implementing the ABI 4.2/4.3.
* :mod:`app.plugin_host.js_runtime` - QuickJS-in-WASM loader for ``runtime: "js"``.
* :mod:`app.plugin_host.proxy` - the only network path for plugins (``host.fetch``).
* :mod:`app.plugin_host.store` - persistence for ``plugins``/``plugin_configs``/``plugin_audit``.
* :mod:`app.plugin_host.lifecycle` - install/validate/enable/disable/update/uninstall.
* :mod:`app.plugin_host.registry` - ``PluginRegistry.load_enabled() -> list[SourceAdapter]``.

Nothing in this package executes plugin code inside the Python process (D-01).
"""

from __future__ import annotations

from app.plugin_host.config import PluginHostSettings, get_plugin_settings
from app.plugin_host.errors import (
    DomainNotAllowedError,
    IntegrityMismatchError,
    ManifestInvalidError,
    PluginDegradedError,
    PluginHostError,
    PluginNotFoundError,
    PluginRateLimitedError,
    PluginVersionMismatchError,
    SandboxUnavailableError,
)
from app.plugin_host.lifecycle import PluginManager
from app.plugin_host.manifest import Manifest, validate_manifest
from app.plugin_host.registry import PluginRegistry

__all__ = [
    "DomainNotAllowedError",
    "IntegrityMismatchError",
    "Manifest",
    "ManifestInvalidError",
    "PluginDegradedError",
    "PluginHostError",
    "PluginHostSettings",
    "PluginManager",
    "PluginNotFoundError",
    "PluginRateLimitedError",
    "PluginRegistry",
    "PluginVersionMismatchError",
    "SandboxUnavailableError",
    "get_plugin_settings",
    "validate_manifest",
]
