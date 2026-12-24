"""Plugin lifecycle: ``validate`` / ``install`` / ``enable`` / ``disable`` / ``update``
/ ``uninstall`` (CONTRACTS.md 1.8, 4.1).

Two rules are enforced here rather than in the API layer, because they are security
properties and not input validation:

* ``integrityHash`` is verified **at install and again at every enable** - a module
  swapped on disk after installation therefore cannot be activated;
* ``update`` accepts only a strictly higher semver, so a plugin cannot be silently
  downgraded to a vulnerable version.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.logging import get_logger
from app.plugin_host.audit import AuditEntry, AuditSink, FanoutAuditSink
from app.plugin_host.config import PluginHostSettings, get_plugin_settings
from app.plugin_host.errors import (
    IntegrityMismatchError,
    ManifestInvalidError,
    PluginConflictError,
    PluginHostError,
    PluginNotFoundError,
    PluginSchemaMismatchError,
    SandboxUnavailableError,
)
from app.plugin_host.executor import PluginExecutor
from app.plugin_host.js_runtime import verify_js_source
from app.plugin_host.manifest import Manifest, validate_manifest, verify_integrity
from app.plugin_host.metrics import PluginMetrics
from app.plugin_host.proxy import NetworkProxy
from app.plugin_host.semver import is_newer
from app.plugin_host.store import (
    STATUS_DEGRADED,
    STATUS_DISABLED,
    STATUS_ENABLED,
    STATUS_INSTALLED,
    PluginRecord,
    PluginStore,
    StoreAuditSink,
)

logger = get_logger("plugin_host.lifecycle")

#: Built-in source ids a plugin may not shadow (D-01: sources stay as they are).
DEFAULT_BUILTIN_IDS: tuple[str, ...] = ("mangadex", "localfolder")


@dataclass(slots=True)
class InstallRequest:
    """One ``POST /plugins/install`` payload."""

    manifest: bytes
    module: bytes
    module_name: str | None = None
    source: str = "manifest.json"


@dataclass
class PluginManager:
    """Owns installed plugins, their lifecycle and their executors."""

    settings: PluginHostSettings = field(default_factory=get_plugin_settings)
    store: PluginStore | None = None
    proxy: NetworkProxy | None = None
    metrics: PluginMetrics = field(default_factory=PluginMetrics)
    audit: AuditSink | None = None
    plugins_dir: Path | None = None
    builtin_ids: tuple[str, ...] = DEFAULT_BUILTIN_IDS
    executors: dict[str, PluginExecutor] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        """Wire the default store, proxy and audit fan-out."""
        from app.plugin_host.store import InMemoryPluginStore

        if self.store is None:
            self.store = InMemoryPluginStore()
        if self.proxy is None:
            self.proxy = NetworkProxy(self.settings, metrics=self.metrics, audit=self.audit)
        self._store_sink = StoreAuditSink(self.store)
        sinks: list[AuditSink] = [self._store_sink]
        if self.audit is not None and self.audit is not self.proxy.audit:
            sinks.append(self.audit)
        self.audit = FanoutAuditSink(*sinks)
        # One journal and one counter set for the whole host: the proxy is another
        # writer into them, so an injected proxy is re-pointed at the manager's sinks.
        self.proxy.audit = self.audit
        self.proxy.metrics = self.metrics

    # ------------------------------------------------------------------ paths
    @property
    def root(self) -> Path:
        """Directory that holds one sub-directory per installed plugin."""
        return self.plugins_dir or self.settings.plugins_path()

    def plugin_dir(self, plugin_id: str) -> Path:
        """Install directory of one plugin (guarded against traversal)."""
        if not plugin_id or "/" in plugin_id or "\\" in plugin_id or plugin_id in {".", ".."}:
            raise ManifestInvalidError(f"unsafe plugin id {plugin_id!r}")
        return self.root / plugin_id

    def _check_inside_root(self, path: Path) -> Path:
        """Resolve ``path`` and refuse anything outside the plugins root."""
        root = self.root.resolve()
        resolved = path.resolve()
        if root not in resolved.parents and resolved != root:
            raise ManifestInvalidError(
                f"refusing to touch {resolved}: outside the plugins directory {root}"
            )
        return resolved

    # -------------------------------------------------------------- lifecycle
    async def validate(
        self,
        manifest_bytes: bytes,
        module_bytes: bytes | None = None,
        *,
        source: str = "manifest.json",
    ) -> Manifest:
        """Validate a manifest (and optionally the module hash) without persisting."""
        manifest = validate_manifest(
            manifest_bytes,
            builtin_ids=self.builtin_ids,
            allow_unsigned=self.settings.allow_unsigned,
            source=source,
        )
        if module_bytes is not None and manifest.signed:
            verify_integrity(manifest, module_bytes)
        return manifest

    async def install(
        self,
        manifest_bytes: bytes,
        module_bytes: bytes,
        *,
        module_name: str | None = None,
        source: str = "manifest.json",
    ) -> PluginRecord:
        """Validate, verify and write a new plugin to disk.

        Raises:
            PluginVersionMismatchError: 409, unsupported ``apiVersion``.
            IntegrityMismatchError: 409, hash mismatch - nothing is written.
            PluginConflictError: 409, the id is already installed.
        """
        manifest = await self.validate(manifest_bytes, module_bytes, source=source)
        assert self.store is not None
        existing = await self.store.get_plugin(manifest.id)
        if existing is not None:
            raise PluginConflictError(
                f"plugin {manifest.id!r} is already installed "
                f"(version {existing.version}); use /plugins/{manifest.id}/update",
                plugin_id=manifest.id,
            )
        integrity = verify_integrity(manifest, module_bytes)

        directory = self.plugin_dir(manifest.id)
        module_path = self._write_module(directory, manifest, module_bytes, module_name)
        if manifest.runtime == "js":
            verify_js_source(module_bytes.decode("utf-8", errors="replace"),
                             plugin_id=manifest.id)

        record = PluginRecord(
            id=manifest.id,
            name=manifest.name,
            version=manifest.version,
            api_version=manifest.api_version,
            runtime=manifest.runtime,
            integrity_hash=integrity,
            module_path=str(module_path),
            manifest=manifest.to_dict(),
            allowed_domains=list(manifest.allowed_domains),
            permissions=list(manifest.permissions),
            author=manifest.author,
            description=manifest.description,
            source_url=manifest.source_url,
            enabled=False,
            builtin=False,
            status=STATUS_INSTALLED,
        )
        stored = await self.store.upsert_plugin(record)
        await self._journal(
            AuditEntry(
                plugin_id=manifest.id,
                ok=True,
                method="install",
                detail=f"installed version {manifest.version}",
                bytes_in=len(module_bytes),
                extra={"runtime": manifest.runtime, "domains": list(manifest.allowed_domains)},
            )
        )
        logger.info(
            "installed plugin %s %s (%s)", manifest.id, manifest.version, manifest.runtime
        )
        return stored

    async def enable(self, plugin_id: str) -> PluginRecord:
        """Enable a plugin after re-verifying its module hash.

        Raises:
            PluginNotFoundError: 404.
            IntegrityMismatchError: 409, the module on disk no longer matches.
        """
        record = await self.require(plugin_id)
        module_bytes = self._read_module(record)
        if record.integrity_hash:
            from app.plugin_host.manifest import compute_integrity_hash

            actual = compute_integrity_hash(module_bytes)
            if actual != record.integrity_hash:
                await self._journal(
                    AuditEntry(
                        plugin_id=plugin_id,
                        ok=False,
                        method="enable",
                        error_code="integrity_mismatch",
                        detail="module hash does not match the installed manifest",
                    )
                )
                raise IntegrityMismatchError(
                    f"integrity re-check failed for plugin {plugin_id!r}: "
                    f"manifest says {record.integrity_hash}, module hashes to {actual}",
                    plugin_id=plugin_id,
                )
        if record.runtime == "js":
            verify_js_source(
                module_bytes.decode("utf-8", errors="replace"), plugin_id=plugin_id
            )

        assert self.store is not None
        await self.store.update_state(
            plugin_id, enabled=True, status=STATUS_ENABLED, last_error=None
        )
        executor = self.executors.get(plugin_id)
        if executor is not None:
            executor.degraded = False
            executor.last_error = None
        await self._journal(
            AuditEntry(plugin_id=plugin_id, ok=True, method="enable",
                       detail=f"enabled version {record.version}")
        )
        # A health probe must never turn a successful enable into a failed request, and
        # it must never *degrade* the plugin either: a plugin that does not implement
        # ``health`` (or that traps once) is still a legitimate plugin, and degradation
        # is reserved for real calls. The probe outcome is recorded, not enforced.
        try:
            executor = await self.prepare_executor(plugin_id)
            healthy, code = await executor.probe_health()
        except PluginHostError as exc:
            healthy, code = False, exc.code
        if not healthy:
            logger.warning(
                "plugin %s failed its enable-time health check (%s)", plugin_id, code
            )
            assert self.store is not None
            await self.store.update_state(
                plugin_id,
                enabled=True,
                status=STATUS_ENABLED,
                last_error=f"health probe failed: {code}",
            )
        return await self.require(plugin_id)

    async def disable(self, plugin_id: str) -> PluginRecord:
        """Disable a plugin (idempotent)."""
        await self.require(plugin_id)
        assert self.store is not None
        await self.store.update_state(
            plugin_id, enabled=False, status=STATUS_DISABLED, last_error=None
        )
        await self._journal(
            AuditEntry(plugin_id=plugin_id, ok=True, method="disable", detail="disabled")
        )
        return await self.require(plugin_id)

    async def update(
        self,
        plugin_id: str,
        manifest_bytes: bytes,
        module_bytes: bytes,
        *,
        module_name: str | None = None,
        source: str = "manifest.json",
    ) -> PluginRecord:
        """Replace an installed plugin with a strictly newer version.

        Raises:
            PluginNotFoundError: 404.
            IntegrityMismatchError: 409, hash mismatch - nothing is replaced.
            PluginConflictError: 409, the id changed or the version is not higher.
        """
        record = await self.require(plugin_id)
        manifest = validate_manifest(
            manifest_bytes,
            builtin_ids=self.builtin_ids,
            allow_unsigned=self.settings.allow_unsigned,
            source=source,
        )
        if manifest.id != plugin_id:
            raise PluginConflictError(
                f"manifest id {manifest.id!r} does not match the installed plugin "
                f"{plugin_id!r}",
                plugin_id=plugin_id,
            )
        if not is_newer(manifest.version, record.version):
            raise PluginConflictError(
                f"update must be a higher semver: installed {record.version}, "
                f"offered {manifest.version}",
                plugin_id=plugin_id,
            )
        integrity = verify_integrity(manifest, module_bytes)
        directory = self.plugin_dir(plugin_id)
        module_path = self._write_module(directory, manifest, module_bytes, module_name)
        if manifest.runtime == "js":
            verify_js_source(
                module_bytes.decode("utf-8", errors="replace"), plugin_id=plugin_id
            )

        await self._discard_executor(plugin_id)
        record.version = manifest.version
        record.api_version = manifest.api_version
        record.runtime = manifest.runtime
        record.integrity_hash = integrity
        record.module_path = str(module_path)
        record.manifest = manifest.to_dict()
        record.allowed_domains = list(manifest.allowed_domains)
        record.permissions = list(manifest.permissions)
        record.name = manifest.name
        record.author = manifest.author
        record.description = manifest.description
        record.source_url = manifest.source_url
        if record.status == STATUS_DEGRADED:
            record.status = STATUS_ENABLED if record.enabled else STATUS_INSTALLED
            record.last_error = None
        assert self.store is not None
        stored = await self.store.upsert_plugin(record)
        await self._journal(
            AuditEntry(
                plugin_id=plugin_id,
                ok=True,
                method="update",
                detail=f"updated to {manifest.version}",
                bytes_in=len(module_bytes),
            )
        )
        logger.info("updated plugin %s to %s", plugin_id, manifest.version)
        return stored

    async def uninstall(self, plugin_id: str) -> None:
        """Remove a plugin: executor, files and database row."""
        record = await self.require(plugin_id)
        await self._discard_executor(plugin_id)
        directory = self.plugin_dir(plugin_id)
        try:
            resolved = self._check_inside_root(directory)
            if resolved.is_dir():
                shutil.rmtree(resolved)
        except OSError:  # pragma: no cover - filesystem problems
            logger.exception("could not remove plugin directory %s", directory)
        assert self.store is not None
        await self.store.delete_plugin(plugin_id)
        await self._journal(
            AuditEntry(
                plugin_id=plugin_id,
                ok=True,
                method="uninstall",
                detail=f"removed version {record.version}",
            )
        )
        logger.info("uninstalled plugin %s", plugin_id)

    # ----------------------------------------------------------------- queries
    async def require(self, plugin_id: str) -> PluginRecord:
        """Return a plugin record or raise ``404``."""
        assert self.store is not None
        record = await self.store.get_plugin(plugin_id)
        if record is None:
            raise PluginNotFoundError(f"Unknown plugin: {plugin_id}", plugin_id=plugin_id)
        return record

    async def list_records(self) -> list[PluginRecord]:
        """Every installed plugin."""
        assert self.store is not None
        return await self.store.list_plugins()

    async def enabled_records(self) -> list[PluginRecord]:
        """Enabled plugins that are not degraded."""
        return [
            record
            for record in await self.list_records()
            if record.enabled and record.status != STATUS_DEGRADED
        ]

    async def audit_entries(self, plugin_id: str, *, limit: int = 100) -> list[AuditEntry]:
        """Most recent audit rows for a plugin."""
        assert self.store is not None
        await self.flush_audit()
        return await self.store.list_audit(plugin_id, limit=limit)

    def executor(self, plugin_id: str) -> PluginExecutor:
        """The cached executor for a plugin (build it with :meth:`prepare_executor`)."""
        existing = self.executors.get(plugin_id)
        if existing is not None:
            return existing
        raise PluginNotFoundError(
            f"plugin {plugin_id!r} has no live executor", plugin_id=plugin_id
        )

    async def executor_async(self, plugin_id: str) -> PluginExecutor:
        """Await-friendly :meth:`executor` that loads the record first."""
        return self._make_executor(await self.require(plugin_id))

    async def set_config(
        self,
        plugin_id: str,
        values: dict[str, Any],
        *,
        secret_keys: set[str] | None = None,
    ) -> dict[str, Any]:
        """Write the ``plugin_configs`` rows for a plugin.

        Keys listed in ``secret_keys`` (or matching the secret key pattern) go to
        ``secrets`` and are never returned by :meth:`public_config`.
        """
        from app.plugin_host.audit import is_secret_key

        record = await self.require(plugin_id)
        assert self.store is not None
        declared = set(secret_keys or ())
        for key, value in values.items():
            is_secret = key in declared or is_secret_key(key)
            await self.store.set_config(plugin_id, key, value, is_secret=is_secret)
        executor = self.executors.get(plugin_id)
        if executor is not None:
            executor.config = {
                key: entry.value for key, entry in (await self.store.get_config(plugin_id)).items()
            }
        await self._journal(
            AuditEntry(
                plugin_id=record.id,
                ok=True,
                method="config",
                detail=f"updated {len(values)} config key(s)",
                extra={"keys": sorted(values)},
            )
        )
        return await self.public_config(plugin_id)

    async def public_config(self, plugin_id: str) -> dict[str, Any]:
        """Non-secret config of a plugin (what ``GET /plugins/{id}/config`` returns)."""
        await self.require(plugin_id)
        assert self.store is not None
        return await self.store.public_config(plugin_id)

    async def config_entries(self, plugin_id: str) -> dict[str, Any]:
        """Every config entry, secrets included, with their ``is_secret`` flag.

        The API layer uses this to report *which* keys are secret without exposing
        their values.
        """
        await self.require(plugin_id)
        assert self.store is not None
        return await self.store.get_config(plugin_id)

    async def check(self, plugin_id: str) -> dict[str, Any]:
        """Run a health check without letting a failure escape as a 5xx."""
        record = await self.require(plugin_id)
        try:
            result = await self._make_executor(record).health()
        except PluginHostError as exc:
            return {"id": plugin_id, "healthy": False, "error": exc.detail,
                    "code": exc.code, "status": record.status}
        return {"id": plugin_id, "healthy": True, "data": result, "status": record.status}

    # ---------------------------------------------------------------- internals
    def _make_executor(self, record: PluginRecord) -> PluginExecutor:
        """Build (and cache) the executor of one plugin."""
        existing = self.executors.get(record.id)
        if existing is not None:
            return existing
        assert self.store is not None and self.proxy is not None
        executor = PluginExecutor(
            record,
            settings=self.settings,
            proxy=self.proxy,
            store=self.store,
            audit=self.audit,
            metrics=self.metrics,
            config={},
            plugins_dir=self.root,
        )
        self.executors[record.id] = executor
        return executor

    async def prepare_executor(self, plugin_id: str) -> PluginExecutor:
        """Build the executor with the plugin's stored config loaded."""
        record = await self.require(plugin_id)
        executor = self._make_executor(record)
        executor.record = record
        assert self.store is not None
        executor.config = {
            key: entry.value
            for key, entry in (await self.store.get_config(plugin_id)).items()
        }
        return executor

    async def _discard_executor(self, plugin_id: str) -> None:
        """Close and forget the executor of a plugin."""
        executor = self.executors.pop(plugin_id, None)
        if executor is not None:
            await executor.aclose()

    def _write_module(
        self,
        directory: Path,
        manifest: Manifest,
        module_bytes: bytes,
        module_name: str | None,
    ) -> Path:
        """Write the manifest and module files for a plugin."""
        target_dir = self._check_inside_root(directory)
        target_dir.mkdir(parents=True, exist_ok=True)
        name = module_name or manifest.entry
        if "/" in name or "\\" in name or name.startswith("."):
            raise ManifestInvalidError(f"unsafe module file name {name!r}")
        module_path = target_dir / name
        module_path.write_bytes(module_bytes)
        (target_dir / "manifest.json").write_bytes(
            _manifest_bytes(manifest)
        )
        return module_path

    async def verify_on_disk(self, record: PluginRecord) -> str:
        """Re-verify the installed artifact against ``integrity_hash``.

        Called before a plugin is handed to the backend, so the hash is checked at
        install, at every enable **and** at every load: swapping the file on disk after
        installation never activates new code.

        Raises:
            IntegrityMismatchError: the file changed since it was installed.
            SandboxUnavailableError: the file is missing or unreadable.
        """
        module_bytes = self._read_module(record)
        from app.plugin_host.manifest import compute_integrity_hash

        actual = compute_integrity_hash(module_bytes)
        if record.integrity_hash and actual != record.integrity_hash:
            raise IntegrityMismatchError(
                f"plugin {record.id!r} module on disk no longer matches the installed "
                f"hash (expected {record.integrity_hash}, found {actual})",
                plugin_id=record.id,
            )
        return actual

    def _read_module(self, record: PluginRecord) -> bytes:
        """Read the installed module of a plugin (as ``enable`` needs it)."""
        path = Path(record.module_path)
        try:
            return path.read_bytes()
        except OSError as exc:
            raise SandboxUnavailableError(
                f"plugin {record.id!r} module {path} is unreadable: {exc}",
                plugin_id=record.id,
            ) from exc

    async def flush_audit(self) -> None:
        """Persist queued audit rows."""
        flush = getattr(self.audit, "flush", None)
        if flush is not None:
            await flush()
        sink = getattr(self, "_store_sink", None)
        if sink is not None and sink is not self.audit:
            await sink.flush()

    async def _journal(self, entry: AuditEntry) -> None:
        """Write a lifecycle audit row immediately."""
        assert self.store is not None
        try:
            await self.store.append_audit(entry)
        except PluginSchemaMismatchError:
            # A schema mismatch aborts the operation loudly: continuing would mean an
            # audit trail nobody can trust.
            raise
        except Exception:  # pragma: no cover - auditing must never break the API
            logger.exception("could not journal lifecycle event for %s", entry.plugin_id)

    async def aclose(self) -> None:
        """Release every executor and the HTTP client."""
        for plugin_id in list(self.executors):
            await self._discard_executor(plugin_id)
        if self.proxy is not None:
            await self.proxy.aclose()


def _manifest_bytes(manifest: Manifest) -> bytes:
    """Serialize a manifest back to disk as canonical JSON."""
    return json.dumps(manifest.to_dict(), indent=2, ensure_ascii=False).encode("utf-8")
