"""Plugin-host resource limits (``docs/CONTRACTS.md`` section 4.4 and 7).

The plugin host is configured through ``MANGAFLOW_PLUGIN_*`` variables. It deliberately
does **not** extend :class:`app.core.config.Settings` (owned by another component), so
that installing the plugin host cannot conflict with the core settings model.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

#: Hard ceiling for ``manifest.json`` (CONTRACTS.md 4.1).
MANIFEST_MAX_BYTES: int = 32 * 1024
#: Hard ceiling for one ``mf_call`` response (CONTRACTS.md 4.4).
CALL_MAX_BYTES: int = 4 * 1024 * 1024
#: ``apiVersion`` MAJOR supported by this host (D-16).
SUPPORTED_API_MAJOR: int = 1
#: Highest supported ``apiVersion`` MINOR (D-16).
SUPPORTED_API_MINOR: int = 0
#: The full supported ``apiVersion`` string.
SUPPORTED_API_VERSION: str = f"{SUPPORTED_API_MAJOR}.{SUPPORTED_API_MINOR}"


def _int_env(name: str, default: int, *, minimum: int, maximum: int) -> int:
    """Read a positive integer from the environment, clamped to a sane range."""
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def _bool_env(name: str, default: bool) -> bool:
    """Read a boolean from the environment (``1/true/yes/on`` are true)."""
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _str_env(name: str, default: str) -> str:
    """Read a string from the environment."""
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip()


@dataclass(frozen=True, slots=True)
class PluginHostSettings:
    """Effective limits for the WASM sandbox, proxy and lifecycle."""

    #: Where installed plugins live (``MANGAFLOW_PLUGINS_DIR``).
    plugins_dir: str = "./data/plugins"
    #: Linear-memory ceiling per instance, MiB (``MANGAFLOW_PLUGIN_MEMORY_MB``).
    memory_mb: int = 64
    #: CPU fuel per call (``MANGAFLOW_PLUGIN_FUEL``).
    fuel: int = 500_000_000
    #: Wall-clock budget per call, seconds (``MANGAFLOW_PLUGIN_TIMEOUT_SECONDS``).
    timeout_seconds: float = 10.0
    #: Network requests per minute per plugin (``MANGAFLOW_PLUGIN_RPM``).
    rpm: int = 60
    #: ``host.fetch`` response ceiling, bytes (``MANGAFLOW_PLUGIN_MAX_RESPONSE_BYTES``).
    max_response_bytes: int = 8 * 1024 * 1024
    #: ``mf_call`` response ceiling, bytes.
    max_call_bytes: int = CALL_MAX_BYTES
    #: Ready-made sandbox instances per plugin (``MANGAFLOW_PLUGIN_POOL_SIZE``).
    pool_size: int = 4
    #: Allow installing a plugin whose manifest has no ``integrityHash``.
    allow_unsigned: bool = False
    #: Path of the QuickJS-in-WASM runtime used by ``runtime: "js"`` plugins.
    quickjs_wasm: str = ""
    #: Optional proxy URL applied to every ``host.fetch`` call.
    proxy_url: str = ""
    #: Max redirect hops followed by ``host.fetch``.
    max_redirects: int = 5

    # ------------------------------------------------------------------ derived
    @property
    def memory_bytes(self) -> int:
        """Memory ceiling in bytes."""
        return self.memory_mb * 1024 * 1024

    @property
    def timeout_ms(self) -> int:
        """Wall-clock budget in milliseconds."""
        return int(self.timeout_seconds * 1000)

    def plugins_path(self, *, base: Path | None = None) -> Path:
        """Absolute plugin directory.

        Relative values resolve against ``base`` when given, otherwise against the
        ``backend/`` directory - the same rule the core settings use - so the plugin
        directory does not depend on the process working directory.
        """
        path = Path(self.plugins_dir).expanduser()
        if path.is_absolute():
            return path
        root = base
        if root is None:
            try:
                from app.core.config import BACKEND_DIR

                root = BACKEND_DIR
            except Exception:  # pragma: no cover - core config always present
                root = Path.cwd()
        return (root / path).resolve()

    @property
    def epoch_tick_ms(self) -> int:
        """How often the epoch watchdog ticks (a fraction of the call budget)."""
        return max(10, min(250, self.timeout_ms // 20))

    @classmethod
    def from_env(cls) -> PluginHostSettings:
        """Build settings from the ``MANGAFLOW_PLUGIN_*`` environment."""
        return cls(
            plugins_dir=_str_env("MANGAFLOW_PLUGINS_DIR", "./data/plugins"),
            memory_mb=_int_env("MANGAFLOW_PLUGIN_MEMORY_MB", 64, minimum=1, maximum=4096),
            fuel=_int_env("MANGAFLOW_PLUGIN_FUEL", 500_000_000, minimum=1_000, maximum=10**12),
            timeout_seconds=float(
                _int_env("MANGAFLOW_PLUGIN_TIMEOUT_SECONDS", 10, minimum=1, maximum=600)
            ),
            rpm=_int_env("MANGAFLOW_PLUGIN_RPM", 60, minimum=1, maximum=100_000),
            max_response_bytes=_int_env(
                "MANGAFLOW_PLUGIN_MAX_RESPONSE_BYTES",
                8 * 1024 * 1024,
                minimum=1024,
                maximum=512 * 1024 * 1024,
            ),
            max_call_bytes=_int_env(
                "MANGAFLOW_PLUGIN_MAX_CALL_BYTES", CALL_MAX_BYTES,
                minimum=1024, maximum=64 * 1024 * 1024,
            ),
            pool_size=_int_env("MANGAFLOW_PLUGIN_POOL_SIZE", 4, minimum=1, maximum=64),
            allow_unsigned=_bool_env("MANGAFLOW_PLUGIN_ALLOW_UNSIGNED", False),
            quickjs_wasm=_str_env("MANGAFLOW_PLUGIN_QUICKJS_WASM", ""),
            proxy_url=_str_env("MANGAFLOW_PLUGIN_PROXY_URL", ""),
            max_redirects=_int_env("MANGAFLOW_PLUGIN_MAX_REDIRECTS", 5, minimum=0, maximum=10),
        )


@lru_cache(maxsize=1)
def get_plugin_settings() -> PluginHostSettings:
    """Return the process-wide plugin-host settings (cached)."""
    return PluginHostSettings.from_env()


def reset_plugin_settings_cache() -> None:
    """Drop the cached settings (tests change the environment)."""
    get_plugin_settings.cache_clear()
