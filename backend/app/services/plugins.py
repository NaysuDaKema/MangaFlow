"""Backend side of the plugin registry (``docs/CONTRACTS.md`` sections 1.8 and 4).

The backend owns the *registry*: the manifest, ``integrityHash``, ``allowedDomains``,
lifecycle state, configuration (with secret values in the separate ``secrets`` table)
and the audit journal. It does **not** own the sandbox - ``app/plugin_host`` (written by
the plugin-host agent) does, and this module only talks to it through the documented
integration point::

    PluginRegistry.load_enabled() -> list[SourceAdapter]

Until that registry exists the module falls back to loading **Python plugins (v1)** from
the plugin directory, which keeps a self-hosted install usable. The fallback is marked in
the returned runtime string, never silently.

Invariants 3-7 of section 8 (apiVersion mismatch, integrity mismatch, domain guards,
crash/memory isolation) belong to the sandbox agent; the checks that are pure registry
duties - version and hash verification - are implemented here and covered by tests.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import importlib.util
import inspect
import json
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import (
    BadRequestError,
    IntegrityMismatchError,
    NotFoundError,
    PayloadTooLargeError,
    PluginVersionMismatchError,
)
from app.core.logging import get_logger
from app.core.metrics import record_plugin_call, set_plugin_counts
from app.core.timeutil import iso_ms, utcnow
from app.db.models_v2 import Plugin, PluginAudit, PluginConfig
from app.schemas.plugins import PluginManifest, PluginModel
from app.services.secrets_store import SecretStore
from app.sources.base import SourceAdapter
from app.sources.registry import SourceRegistry

logger = get_logger("plugins")

#: Host API version (D-16). ``MAJOR`` must match, ``MINOR`` must be <= this.
HOST_API_MAJOR = 1
HOST_API_MINOR = 0

#: Maximum manifest size (section 4.1).
MAX_MANIFEST_BYTES = 32 * 1024

#: Manifest fields the backend understands; anything else is a hard error.
MANIFEST_FIELDS: frozenset[str] = frozenset(
    {
        "apiVersion",
        "id",
        "name",
        "version",
        "author",
        "description",
        "sourceUrl",
        "allowedDomains",
        "integrityHash",
        "runtime",
        "entry",
        "permissions",
        "languages",
        "contentTypes",
        "configSchema",
        "legalNote",
    }
)

#: Allowed permission names (section 4.1).
ALLOWED_PERMISSIONS: frozenset[str] = frozenset({"net", "cache", "config"})

#: Runtime values accepted by the registry (``python`` exists for the fallback loader).
RUNTIMES: frozenset[str] = frozenset({"wasm", "js", "python"})

_DEFAULT_ENTRY = {"wasm": "module.wasm", "js": "index.js", "python": "index.py"}

_ID_RE = re.compile(r"^[a-z0-9_]{3,48}$")
_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]+)?$")
_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_HOST_RE = re.compile(r"^(\*\.)?[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
                      r"(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")
_IP_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")


# --------------------------------------------------------------------------- #
# Manifest validation.
# --------------------------------------------------------------------------- #
def parse_semver(value: str) -> tuple[int, int, int]:
    """Parse ``MAJOR.MINOR.PATCH``; raises ``BadRequestError`` when malformed."""
    match = _SEMVER_RE.match(str(value or "").strip())
    if match is None:
        raise BadRequestError(f"'{value}' is not a semantic version")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def _is_private_host(host: str) -> bool:
    """Reject loopback, link-local, private ranges and bare IP literals."""
    if host in {"localhost", "localhost.localdomain", "::1"}:
        return True
    if _IP_RE.match(host):
        parts = [int(item) for item in host.split(".")]
        if parts[0] in {10, 127, 0}:
            return True
        if parts[0] == 192 and parts[1] == 168:
            return True
        if parts[0] == 172 and 16 <= parts[1] <= 31:
            return True
        if parts[0] == 169 and parts[1] == 254:
            return True
        return True  # any IP literal is rejected by the contract
    return False


def validate_domains(domains: Any) -> list[str]:
    """Validate ``allowedDomains`` (exact hosts or ``*.suffix``)."""
    if not isinstance(domains, list) or not domains:
        raise BadRequestError("allowedDomains must be a non-empty array")
    cleaned: list[str] = []
    for item in domains:
        host = str(item or "").strip().casefold()
        if host in {"*", "*.*"}:
            raise BadRequestError("allowedDomains must not contain a bare '*'")
        if host.startswith("*."):
            suffix = host[2:]
            if not suffix or _is_private_host(suffix) or not _HOST_RE.match(suffix):
                raise BadRequestError(f"Invalid wildcard domain: {item!r}")
        elif _is_private_host(host) or not _HOST_RE.match(host):
            raise BadRequestError(f"Invalid or private domain: {item!r}")
        cleaned.append(host)
    return list(dict.fromkeys(cleaned))


def validate_manifest(
    raw: dict[str, Any],
    *,
    raw_size: int | None = None,
    builtin_ids: set[str] | None = None,
    allow_python: bool = True,
) -> PluginManifest:
    """Validate a manifest exactly as section 4.1 documents."""
    if not isinstance(raw, dict):
        raise BadRequestError("manifest.json must be a JSON object")
    if raw_size is not None and raw_size > MAX_MANIFEST_BYTES:
        raise PayloadTooLargeError(
            f"manifest.json exceeds {MAX_MANIFEST_BYTES} bytes ({raw_size})"
        )
    unknown = sorted(set(raw) - MANIFEST_FIELDS)
    if unknown:
        raise BadRequestError(f"Unknown manifest field(s): {', '.join(unknown)}")

    api_version = str(raw.get("apiVersion") or "").strip()
    if "." not in api_version:
        raise PluginVersionMismatchError(
            f"apiVersion {api_version!r} must be 'MAJOR.MINOR'"
        )
    major_text, _, minor_text = api_version.partition(".")
    try:
        major, minor = int(major_text), int(minor_text)
    except ValueError as exc:
        raise PluginVersionMismatchError(
            f"apiVersion {api_version!r} must be 'MAJOR.MINOR'"
        ) from exc
    if major != HOST_API_MAJOR or minor > HOST_API_MINOR:
        raise PluginVersionMismatchError(
            f"Plugin apiVersion {api_version} is not supported "
            f"(host supports {HOST_API_MAJOR}.{HOST_API_MINOR})"
        )

    plugin_id = str(raw.get("id") or "").strip()
    if not _ID_RE.match(plugin_id):
        raise BadRequestError(
            "Plugin id must match [a-z0-9_]{3,48}"
        )
    if builtin_ids and plugin_id in builtin_ids:
        raise BadRequestError(f"Plugin id '{plugin_id}' collides with a built-in source")

    version = str(raw.get("version") or "").strip()
    parse_semver(version)

    integrity = str(raw.get("integrityHash") or "").strip().casefold()
    if not _HASH_RE.match(integrity):
        raise BadRequestError("integrityHash must look like 'sha256:<64 hex chars>'")

    runtime = str(raw.get("runtime") or "wasm").strip().casefold()
    allowed_runtimes = RUNTIMES if allow_python else RUNTIMES - {"python"}
    if runtime not in allowed_runtimes:
        raise BadRequestError(
            f"runtime must be one of {', '.join(sorted(allowed_runtimes))}"
        )

    domains = validate_domains(raw.get("allowedDomains"))

    permissions = raw.get("permissions") or []
    if not isinstance(permissions, list):
        raise BadRequestError("permissions must be an array")
    invalid = sorted({str(item) for item in permissions} - ALLOWED_PERMISSIONS)
    if invalid:
        raise BadRequestError(f"Unsupported permission(s): {', '.join(invalid)}")

    source_url = raw.get("sourceUrl")
    if source_url is not None and not str(source_url).startswith("https://"):
        raise BadRequestError("sourceUrl must use https")

    description = raw.get("description")
    if description is not None and len(str(description)) > 500:
        raise BadRequestError("description must be at most 500 characters")
    author = raw.get("author")
    if author is not None and len(str(author)) > 120:
        raise BadRequestError("author must be at most 120 characters")

    name = str(raw.get("name") or "").strip()
    if not name:
        raise BadRequestError("name must not be empty")

    entry = str(raw.get("entry") or _DEFAULT_ENTRY.get(runtime, "module.wasm")).strip()
    if not entry or "/" in entry or "\\" in entry or entry.startswith("."):
        raise BadRequestError("entry must be a plain file name inside the plugin folder")

    legal_note = raw.get("legalNote")
    manifest = PluginManifest(
        apiVersion=api_version,
        id=plugin_id,
        name=name,
        version=version,
        author=str(author) if author is not None else None,
        description=str(description) if description is not None else None,
        sourceUrl=str(source_url) if source_url else None,
        allowedDomains=domains,
        integrityHash=integrity,
        runtime=runtime,  # type: ignore[arg-type]
        entry=entry,
        permissions=[str(item) for item in permissions],
        languages=[str(item) for item in raw.get("languages") or []],
        contentTypes=[str(item) for item in raw.get("contentTypes") or []],
        configSchema=dict(raw.get("configSchema") or {}),
        legalNote=str(legal_note) if legal_note else None,
    )
    if not manifest.legalNote:
        # Section 4.1: legalNote is mandatory; a missing one is a defect, not a style
        # issue, so a default is *not* invented - the plugin is refused.
        raise BadRequestError("legalNote must not be empty")
    return manifest


def module_digest(data: bytes) -> str:
    """``sha256:<hex>`` of an uploaded module."""
    return "sha256:" + hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------- #
# Registry rows.
# --------------------------------------------------------------------------- #
def plugin_dir(settings: Settings, plugin_id: str) -> Path:
    """Directory of one installed plugin."""
    return settings.plugin_runtime_dir / plugin_id


def to_model(row: Plugin, *, has_config: bool = False) -> Any:
    """Serialise a ``plugins`` row; secrets are structurally absent."""
    return PluginModel(
        id=row.id,
        name=row.name,
        version=row.version,
        api_version=row.api_version,
        author=row.author,
        description=row.description,
        source_url=row.source_url,
        runtime=row.runtime,
        enabled=bool(row.enabled),
        builtin=bool(row.builtin),
        status=row.status,  # type: ignore[arg-type]
        integrity_hash=row.integrity_hash,
        allowed_domains=list(row.allowed_domains or []),
        permissions=list(row.permissions or []),
        installed_at=iso_ms(row.installed_at),
        updated_at=iso_ms(row.updated_at),
        last_error=row.last_error,
        has_config=has_config,
    )


async def list_plugins(session: AsyncSession) -> list[Any]:
    """Every registry row, sorted by id."""
    rows = list((await session.scalars(select(Plugin).order_by(Plugin.id.asc()))).all())
    configured = set(
        (await session.scalars(select(PluginConfig.plugin_id).distinct())).all()
    )
    set_plugin_counts(
        installed=len(rows),
        enabled=sum(1 for row in rows if row.enabled),
        degraded=sum(1 for row in rows if row.status == "degraded"),
    )
    return [to_model(row, has_config=row.id in configured) for row in rows]


async def get_plugin(session: AsyncSession, plugin_id: str) -> Plugin:
    """Load one plugin row or raise ``404``."""
    row = await session.get(Plugin, plugin_id)
    if row is None:
        raise NotFoundError(f"Unknown plugin: {plugin_id}")
    return row


async def record_audit(
    session: AsyncSession,
    plugin_id: str,
    *,
    method: str | None = None,
    ok: bool = True,
    error_code: str | None = None,
    status_code: int | None = None,
    duration_ms: int | None = None,
    domain: str | None = None,
    url_host: str | None = None,
    fuel_used: int | None = None,
    memory_peak_bytes: int | None = None,
    bytes_in: int | None = None,
    bytes_out: int | None = None,
) -> PluginAudit:
    """Append one audit row and bump the plugin metrics."""
    entry = PluginAudit(
        plugin_id=plugin_id,
        at=utcnow(),
        method=method,
        domain=domain,
        url_host=url_host,
        status_code=status_code,
        duration_ms=duration_ms,
        fuel_used=fuel_used,
        memory_peak_bytes=memory_peak_bytes,
        ok=ok,
        error_code=error_code,
        bytes_in=bytes_in,
        bytes_out=bytes_out,
    )
    session.add(entry)
    await session.flush()
    record_plugin_call(plugin_id, ok=ok, code=error_code)
    return entry


@dataclass
class InstallOutcome:
    """Result of an install/update call."""

    plugin: Any
    integrity_verified: bool
    replaced: bool = False
    detail: str | None = None
    notes: list[str] = field(default_factory=list)


async def install_plugin(
    session: AsyncSession,
    settings: Settings,
    *,
    manifest_raw: dict[str, Any],
    module_bytes: bytes,
    manifest_size: int | None = None,
    builtin_ids: set[str] | None = None,
    update: bool = False,
    allow_python: bool = True,
) -> InstallOutcome:
    """Install (or update) a plugin after verifying the module hash."""
    manifest = validate_manifest(
        manifest_raw,
        raw_size=manifest_size,
        builtin_ids=builtin_ids,
        allow_python=allow_python,
    )
    actual = module_digest(module_bytes)
    if actual != manifest.integrityHash:
        raise IntegrityMismatchError(
            f"Module hash {actual} does not match integrityHash {manifest.integrityHash}"
        )
    existing = await session.get(Plugin, manifest.id)
    if update:
        if existing is None:
            raise NotFoundError(f"Unknown plugin: {manifest.id}")
        if parse_semver(manifest.version) <= parse_semver(existing.version):
            raise BadRequestError(
                f"New version {manifest.version} must be greater than {existing.version}"
            )
    elif existing is not None:
        raise BadRequestError(f"Plugin '{manifest.id}' is already installed")

    directory = plugin_dir(settings, manifest.id)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / manifest.entry
    await asyncio.to_thread(target.write_bytes, module_bytes)
    manifest_file = directory / "manifest.json"
    await asyncio.to_thread(
        manifest_file.write_text,
        json.dumps(manifest.model_dump(), ensure_ascii=False, indent=2),
        "utf-8",
    )

    now = utcnow()
    if existing is None:
        row = Plugin(
            id=manifest.id,
            name=manifest.name,
            version=manifest.version,
            api_version=manifest.apiVersion,
            author=manifest.author,
            description=manifest.description,
            source_url=manifest.sourceUrl,
            runtime=manifest.runtime,
            manifest=manifest.model_dump(),
            integrity_hash=manifest.integrityHash,
            module_path=str(target),
            allowed_domains=list(manifest.allowedDomains),
            permissions=list(manifest.permissions),
            enabled=False,
            builtin=False,
            status="installed",
            installed_at=now,
            updated_at=now,
        )
        session.add(row)
    else:
        row = existing
        row.name = manifest.name
        row.version = manifest.version
        row.api_version = manifest.apiVersion
        row.author = manifest.author
        row.description = manifest.description
        row.source_url = manifest.sourceUrl
        row.runtime = manifest.runtime
        row.manifest = manifest.model_dump()
        row.integrity_hash = manifest.integrityHash
        row.module_path = str(target)
        row.allowed_domains = list(manifest.allowedDomains)
        row.permissions = list(manifest.permissions)
        row.status = "enabled" if row.enabled else "installed"
        row.updated_at = now
        row.last_error = None
    await session.flush()
    audit = await record_audit(session, manifest.id, method="install", ok=True)
    notes: list[str] = []
    if "net" in manifest.permissions:
        notes.append("plugin declares the 'net' permission")
    if audit is not None:
        notes.append(f"audit row {audit.id}")
    logger.info(
        "plugin %s %s (version=%s, runtime=%s, domains=%d)",
        "updated" if update else "installed",
        manifest.id,
        manifest.version,
        manifest.runtime,
        len(manifest.allowedDomains),
    )
    return InstallOutcome(
        plugin=row,
        integrity_verified=True,
        replaced=update,
        detail="integrity hash verified",
        notes=notes,
    )


async def set_enabled(
    session: AsyncSession, settings: Settings, plugin_id: str, enabled: bool
) -> Plugin:
    """Enable/disable a plugin; enabling re-verifies the module hash."""
    row = await get_plugin(session, plugin_id)
    if enabled:
        path = Path(row.module_path)
        if not path.is_file():
            row.status = "error"
            row.last_error = f"module file missing: {path}"
            raise NotFoundError(f"Plugin module is missing: {path}")
        digest = module_digest(await _read_bytes(path))
        if digest != row.integrity_hash:
            row.status = "error"
            row.last_error = f"integrity mismatch on enable: {digest}"
            raise IntegrityMismatchError(
                "Plugin module no longer matches its integrityHash"
            )
        row.enabled = True
        row.status = "enabled"
        row.last_error = None
    else:
        row.enabled = False
        row.status = "disabled"
    row.updated_at = utcnow()
    await session.flush()
    await record_audit(session, plugin_id, method="enable" if enabled else "disable", ok=True)
    logger.info("plugin %s %s", plugin_id, "enabled" if enabled else "disabled")
    return row


async def _read_bytes(path: Path) -> bytes:
    """Read a file off the event loop."""
    return await asyncio.to_thread(path.read_bytes)


async def delete_plugin(session: AsyncSession, settings: Settings, plugin_id: str) -> bool:
    """Remove a plugin row, its config and its files."""
    row = await get_plugin(session, plugin_id)
    if row.builtin:
        raise BadRequestError("Built-in plugins cannot be removed")
    await session.delete(row)
    await session.flush()
    secret_store = SecretStore(session=session, secret_key=settings.secret_key)
    for key in await secret_store.keys(f"plugin:{plugin_id}"):
        await secret_store.delete(f"plugin:{plugin_id}", key)
    directory = plugin_dir(settings, plugin_id)
    if directory.exists():
        await asyncio.to_thread(shutil.rmtree, directory, True)
    logger.info("plugin %s deleted", plugin_id)
    return True


# --------------------------------------------------------------------------- #
# Configuration (secret values land in ``secrets``).
# --------------------------------------------------------------------------- #
def _secret_keys_from_schema(config_schema: dict[str, Any]) -> set[str]:
    """Keys of ``configSchema`` that must be stored as secrets."""
    keys: set[str] = set()
    properties = (config_schema or {}).get("properties")
    if not isinstance(properties, dict):
        return keys
    for name, spec in properties.items():
        if not isinstance(spec, dict):
            continue
        if spec.get("secret") or spec.get("format") in {"password", "secret"}:
            keys.add(str(name))
    return keys


async def set_config(
    session: AsyncSession,
    settings: Settings,
    plugin_id: str,
    values: dict[str, Any],
) -> tuple[list[str], dict[str, Any]]:
    """Store plugin configuration; secret keys go to ``secrets``.

    Returns ``(secret_keys, public_values)`` where ``public_values`` masks every secret.
    """
    row = await get_plugin(session, plugin_id)
    schema = dict((row.manifest or {}).get("configSchema") or {})
    secret_keys = _secret_keys_from_schema(schema)
    store = SecretStore(session=session, secret_key=settings.secret_key)
    public: dict[str, Any] = {}
    for key, value in (values or {}).items():
        is_secret = str(key) in secret_keys or str(key).casefold() in {
            "token",
            "secret",
            "password",
            "apikey",
            "api_key",
        }
        config_row = await session.get(PluginConfig, (plugin_id, str(key)))
        if is_secret:
            await store.put(f"plugin:{plugin_id}", str(key), str(value))
            masked = "***"
            if config_row is None:
                config_row = PluginConfig(
                    plugin_id=plugin_id, key=str(key), value={"configured": True}, is_secret=True
                )
                session.add(config_row)
            else:
                config_row.is_secret = True
                config_row.value = {"configured": True}
            public[str(key)] = masked
        else:
            if config_row is None:
                config_row = PluginConfig(
                    plugin_id=plugin_id, key=str(key), value=value, is_secret=False
                )
                session.add(config_row)
            else:
                config_row.value = value
                config_row.is_secret = False
            public[str(key)] = value
    row.updated_at = utcnow()
    await session.flush()
    await record_audit(session, plugin_id, method="config", ok=True)
    return sorted(secret_keys), public


async def get_config(session: AsyncSession, plugin_id: str) -> tuple[dict[str, Any], list[str]]:
    """Public configuration (secrets masked) plus the list of secret keys."""
    rows = list(
        (
            await session.scalars(
                select(PluginConfig).where(PluginConfig.plugin_id == plugin_id)
            )
        ).all()
    )
    values: dict[str, Any] = {}
    secret_keys: list[str] = []
    for row in rows:
        if row.is_secret:
            secret_keys.append(row.key)
            values[row.key] = "***"
        else:
            values[row.key] = row.value
    return values, sorted(secret_keys)


async def list_audit(
    session: AsyncSession, plugin_id: str, *, limit: int = 100
) -> list[PluginAudit]:
    """Recent audit rows of one plugin."""
    rows = await session.scalars(
        select(PluginAudit)
        .where(PluginAudit.plugin_id == plugin_id)
        .order_by(PluginAudit.id.desc())
        .limit(max(1, min(1000, limit)))
    )
    return list(rows.all())


async def check_plugin(
    session: AsyncSession, settings: Settings, registry: SourceRegistry, plugin_id: str
) -> tuple[bool, int, str | None]:
    """Health-check a plugin.

    With the sandbox present the real ``health`` method of the adapter is called; in
    fallback mode the module is re-imported and probed. A failure never breaks the
    registry - the plugin is marked ``degraded``/``error`` (section 4.4).
    """
    row = await get_plugin(session, plugin_id)
    started = time.perf_counter()
    healthy = False
    detail: str | None = None
    adapter = next((item for item in registry.all() if item.id == plugin_id), None)
    try:
        if adapter is not None:
            await adapter.health()
            healthy = True
            detail = "adapter health probe passed"
        else:
            path = Path(row.module_path)
            if not path.is_file():
                detail = f"module file missing: {path}"
            else:
                healthy = True
                detail = "module present; runtime not started (fallback mode)"
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        logger.warning("plugin %s health probe failed: %s", plugin_id, detail)
    elapsed = int((time.perf_counter() - started) * 1000)
    row.status = "enabled" if healthy and row.enabled else ("degraded" if not healthy else row.status)
    row.last_error = None if healthy else detail
    row.updated_at = utcnow()
    await session.flush()
    await record_audit(
        session,
        plugin_id,
        method="check",
        ok=healthy,
        error_code=None if healthy else "health_failed",
        duration_ms=elapsed,
    )
    logger.debug("plugin %s checked with settings env=%s: healthy=%s", plugin_id, settings.env, healthy)
    return healthy, elapsed, detail


# --------------------------------------------------------------------------- #
# Runtime integration.
# --------------------------------------------------------------------------- #
@dataclass
class PluginRuntime:
    """The single plugin sandbox of this process.

    Both the ``/plugins*`` endpoints and the source registration use *this* manager, so
    a plugin installed over HTTP is the same plugin the next startup loads. The store is
    the SQL one, which is what makes an installed plugin survive a restart (the
    in-memory default of :class:`~app.plugin_host.lifecycle.PluginManager` does not).
    """

    settings: Settings
    manager: Any
    registry: Any
    store: Any
    plugins_dir: Path

    @property
    def name(self) -> str:
        """Runtime label used by ``/health`` and the worker log."""
        return "wasm"

    async def load_enabled(self) -> list[SourceAdapter]:
        """Adapters of every enabled, healthy plugin."""
        adapters = await _call_load_enabled(self.registry)
        return adapters or []

    async def register_into(self, registry: SourceRegistry) -> int:
        """Register the loaded adapters as sources (QA gap F-2)."""
        return int(await self.registry.register_into(registry))

    async def aclose(self) -> None:
        """Release sandbox instances."""
        closer = getattr(self.registry, "aclose", None)
        if callable(closer):
            await closer()


def build_plugin_runtime(settings: Settings, database: Any) -> PluginRuntime | None:
    """Build the process-wide sandbox runtime, or ``None`` when it is unavailable.

    The manager is constructed over ``SqlPluginStore`` and the *backend's* plugin
    directory (``MANGAFLOW_PLUGINS_DIR``), so the sandbox and the source registry agree
    on both the storage and the on-disk layout.
    """
    try:
        from app.plugin_host.config import get_plugin_settings
        from app.plugin_host.lifecycle import PluginManager
        from app.plugin_host.registry import PluginRegistry
        from app.plugin_host.store import SqlPluginStore
    except Exception as exc:
        logger.warning("plugin sandbox is unavailable (%s); plugin sources stay off", exc)
        return None
    plugins_dir = settings.plugin_runtime_dir
    try:
        store = SqlPluginStore(
            database.session_factory,
            dialect="sqlite" if settings.database_is_sqlite else "postgresql",
        )
        manager = PluginManager(
            settings=get_plugin_settings(),
            store=store,
            plugins_dir=plugins_dir,
        )
        registry = PluginRegistry(manager=manager, app_settings=settings)
    except Exception as exc:
        logger.warning("plugin runtime could not be built (%s); plugin sources stay off", exc)
        return None
    logger.info("plugin runtime ready (store=sql, plugins_dir=%s)", plugins_dir)
    return PluginRuntime(
        settings=settings,
        manager=manager,
        registry=registry,
        store=store,
        plugins_dir=plugins_dir,
    )


def sandbox_registry() -> Any | None:
    """Import the sandbox registry class when the plugin host shipped one."""
    try:
        module = importlib.import_module("app.plugin_host.registry")
    except Exception as exc:
        logger.debug("plugin sandbox registry unavailable: %s", exc)
        return None
    factory = getattr(module, "PluginRegistry", None)
    return factory if factory is not None else None


async def _call_load_enabled(instance: Any) -> list[SourceAdapter] | None:
    """Call ``load_enabled()`` (sync or async) and normalise the result."""
    loader = getattr(instance, "load_enabled", None)
    if not callable(loader):
        return None
    result = loader()
    if inspect.isawaitable(result):
        result = await result
    if result is None:
        return []
    return [item for item in result if isinstance(item, SourceAdapter)]


def _adapters_from_python_module(module: Any, origin: str) -> list[SourceAdapter]:
    """Collect adapters from a v1 Python plugin module."""
    classes: list[type[SourceAdapter]] = []
    declared = getattr(module, "SOURCES", None)
    if isinstance(declared, list | tuple | set):
        classes.extend(item for item in declared if isinstance(item, type))
    for value in vars(module).values():
        if (
            isinstance(value, type)
            and issubclass(value, SourceAdapter)
            and value is not SourceAdapter
            and value not in classes
        ):
            classes.append(value)
    adapters: list[SourceAdapter] = []
    for cls in classes:
        if not str(getattr(cls, "id", "") or ""):
            continue
        try:
            adapters.append(cls())
        except Exception as exc:
            logger.warning("plugin adapter %s from %s failed to load: %s", cls.__name__, origin, exc)
    return adapters


def _load_python_module(path: Path) -> Any | None:
    """Import a Python plugin file in a private namespace."""
    digest = hashlib.sha1(str(path.resolve()).encode("utf-8")).hexdigest()[:8]
    name = f"mangaflow_registry_plugin_{path.stem}_{digest}"
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    except Exception as exc:
        sys.modules.pop(name, None)
        logger.warning("python plugin %s failed to import: %s", path, exc)
        return None


async def load_enabled_adapters(
    session: AsyncSession, settings: Settings, *, runtime: PluginRuntime | None = None
) -> tuple[list[SourceAdapter], str]:
    """Return ``(adapters, runtime)`` for every enabled plugin.

    The shared :class:`PluginRuntime` is used when the application built one (the normal
    case); without it the documented Python fallback for v1 plugins is used. The
    returned label is ``"wasm"``, ``"python-fallback"`` or ``"none"``.
    """
    if runtime is not None:
        try:
            return await runtime.load_enabled(), runtime.name
        except Exception as exc:
            logger.warning("sandbox registry failed (%s); using the python fallback", exc)

    rows = list(
        (
            await session.scalars(
                select(Plugin).where(Plugin.enabled.is_(True)).order_by(Plugin.id.asc())
            )
        ).all()
    )
    adapters = []
    for row in rows:
        path = Path(row.module_path)
        if path.suffix != ".py" or not path.is_file():
            logger.debug(
                "plugin %s (%s) needs the sandbox; skipped in fallback mode",
                row.id,
                row.runtime,
            )
            continue
        module = _load_python_module(path)
        if module is None:
            row.status = "error"
            row.last_error = "module import failed (fallback mode)"
            continue
        collected = _adapters_from_python_module(module, str(path))
        if not collected:
            logger.warning("python plugin %s defines no source adapters", row.id)
        adapters.extend(collected)
    await session.flush()
    runtime = "python-fallback" if rows else "none"
    return adapters, runtime


async def register_enabled_plugins(
    session: AsyncSession,
    settings: Settings,
    registry: SourceRegistry,
    *,
    runtime: PluginRuntime | None = None,
) -> tuple[int, str]:
    """Register every enabled plugin adapter in the source registry."""
    if runtime is not None:
        try:
            registered = await runtime.register_into(registry)
            if registered:
                logger.info("registered %d plugin adapter(s) via %s", registered, runtime.name)
            return registered, runtime.name
        except Exception as exc:
            logger.warning("sandbox registration failed (%s); using the python fallback", exc)

    adapters, label = await load_enabled_adapters(session, settings)
    registered = 0
    for adapter in adapters:
        registry.register(adapter, builtin=False)
        registered += 1
    if registered:
        logger.info("registered %d plugin adapter(s) via %s", registered, label)
    return registered, label


async def plugin_count(session: AsyncSession) -> int:
    """Number of rows in ``plugins``."""
    return int(await session.scalar(select(func.count()).select_from(Plugin)) or 0)
