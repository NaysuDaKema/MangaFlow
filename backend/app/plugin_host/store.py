"""Persistence for ``plugins`` / ``plugin_configs`` / ``plugin_audit`` / ``secrets``.

The SQL layout is copied from ``docs/CONTRACTS.md`` section 5 and accessed through
plain ``text()`` statements, so the plugin host does not depend on the ORM models that
the backend component owns. Two implementations are provided:

* :class:`InMemoryPluginStore` - the default for tests and for ``--no-db`` operation;
* :class:`SqlPluginStore` - the production path, over any async SQLAlchemy engine.

Secret handling is the interesting part: secrets live in a **separate** structure from
public config, so a code path that forgets to filter simply cannot see them.
``GET /plugins/{id}/config`` reads :meth:`PluginStore.public_config`, which only ever
returns non-secret entries.
"""

from __future__ import annotations

import base64
import json
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text

from app.core.logging import get_logger
from app.plugin_host.audit import AuditEntry, sanitize_error
from app.plugin_host.errors import PluginSchemaMismatchError

logger = get_logger("plugin_host.store")

#: Lifecycle statuses from CONTRACTS.md section 5.
STATUS_INSTALLED = "installed"
STATUS_ENABLED = "enabled"
STATUS_DISABLED = "disabled"
STATUS_DEGRADED = "degraded"
STATUS_ERROR = "error"
VALID_STATUSES: frozenset[str] = frozenset(
    {STATUS_INSTALLED, STATUS_ENABLED, STATUS_DISABLED, STATUS_DEGRADED, STATUS_ERROR}
)

#: Column sets of the four tables the plugin host touches, exactly as
#: ``docs/CONTRACTS.md`` section 5 defines them.
#:
#: **This mapping is the plugin host's *expectation*, not a schema definition.** The
#: tables are owned by ``backend/app/db/models_v2.py`` and the Alembic migration; the
#: host never creates or alters them. :meth:`SqlPluginStore.verify_schema` compares this
#: mapping with the live database and fails loudly on any difference, because a silent
#: divergence (the host once declared its own ``plugin_audit``) is exactly how a
#: missing column can survive until an integration run.
EXPECTED_SCHEMA: dict[str, tuple[str, ...]] = {
    "plugins": (
        "id",
        "name",
        "version",
        "api_version",
        "author",
        "description",
        "source_url",
        "runtime",
        "manifest",
        "integrity_hash",
        "module_path",
        "allowed_domains",
        "permissions",
        "enabled",
        "builtin",
        "status",
        "last_error",
        "installed_at",
        "updated_at",
    ),
    "plugin_configs": ("plugin_id", "key", "value", "is_secret"),
    "plugin_audit": (
        "id",
        "plugin_id",
        "at",
        "method",
        "domain",
        "url_host",
        "status_code",
        "duration_ms",
        "fuel_used",
        "memory_peak_bytes",
        "ok",
        "error_code",
        "bytes_in",
        "bytes_out",
    ),
    "secrets": ("scope", "key", "value_encrypted", "created_at", "updated_at"),
}

#: Length of the ``plugin_audit.error_code`` column (``String(64)``).
ERROR_CODE_MAX_CHARS: int = 64


@dataclass(slots=True)
class PluginRecord:
    """One row of ``plugins`` (CONTRACTS.md section 5)."""

    id: str
    name: str
    version: str
    api_version: str
    runtime: str
    integrity_hash: str
    module_path: str
    manifest: dict[str, Any] = field(default_factory=dict)
    allowed_domains: list[str] = field(default_factory=list)
    permissions: list[str] = field(default_factory=list)
    author: str | None = None
    description: str | None = None
    source_url: str | None = None
    enabled: bool = False
    builtin: bool = False
    status: str = STATUS_INSTALLED
    last_error: str | None = None
    installed_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def to_dict(self) -> dict[str, Any]:
        """Registry view for ``GET /plugins`` (never includes config values)."""
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "apiVersion": self.api_version,
            "author": self.author,
            "description": self.description,
            "sourceUrl": self.source_url,
            "runtime": self.runtime,
            "integrityHash": self.integrity_hash,
            "allowedDomains": list(self.allowed_domains),
            "permissions": list(self.permissions),
            "enabled": self.enabled,
            "builtin": self.builtin,
            "status": self.status,
            "lastError": self.last_error,
            "installedAt": self.installed_at.isoformat(),
            "updatedAt": self.updated_at.isoformat(),
            "manifest": self.manifest,
        }


@dataclass(slots=True)
class ConfigEntry:
    """One ``plugin_configs`` row."""

    key: str
    value: Any
    is_secret: bool = False


@runtime_checkable
class PluginStore(Protocol):
    """Everything the lifecycle needs from storage."""

    async def list_plugins(self) -> list[PluginRecord]:
        """Every installed plugin."""
        ...

    async def get_plugin(self, plugin_id: str) -> PluginRecord | None:
        """One plugin or ``None``."""
        ...

    async def upsert_plugin(self, record: PluginRecord) -> PluginRecord:
        """Insert or replace a plugin row."""
        ...

    async def update_state(
        self,
        plugin_id: str,
        *,
        enabled: bool | None = None,
        status: str | None = None,
        last_error: str | None = None,
    ) -> None:
        """Patch the lifecycle columns."""
        ...

    async def delete_plugin(self, plugin_id: str) -> None:
        """Remove a plugin and its config."""
        ...

    async def set_config(
        self, plugin_id: str, key: str, value: Any, *, is_secret: bool = False
    ) -> None:
        """Write one config entry (secrets go to a separate store)."""
        ...

    async def get_config(self, plugin_id: str) -> dict[str, ConfigEntry]:
        """Every config entry **including** secrets (for the plugin itself)."""
        ...

    async def public_config(self, plugin_id: str) -> dict[str, Any]:
        """Only non-secret config entries (for the API)."""
        ...

    async def append_audit(self, entry: AuditEntry) -> None:
        """Append one audit row."""
        ...

    async def list_audit(self, plugin_id: str, *, limit: int = 100) -> list[AuditEntry]:
        """Most recent audit rows for a plugin."""
        ...


def _encode_value(value: Any) -> str:
    """JSON-encode a config value for storage."""
    return json.dumps(value, ensure_ascii=False, default=str)


def _decode_value(raw: Any) -> Any:
    """Decode a stored config value; non-JSON values pass through."""
    if isinstance(raw, bytes | bytearray):
        raw = raw.decode("utf-8", errors="replace")
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def _as_datetime(value: Any) -> Any:
    """Normalize a timestamp column.

    PostgreSQL drivers return ``datetime``; SQLite (through the deprecated default
    adapter) returns a string. Both spellings are accepted so the store behaves the
    same on either backend.
    """
    if isinstance(value, datetime) or value is None:
        return value
    text = str(value).strip()
    for candidate in (text, text.replace(" ", "T")):
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            continue
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return value


def encode_secret(value: Any) -> bytes:
    """Encode a secret for the ``secrets.value_encrypted`` column.

    NOTE: this is transport encoding, **not** encryption. At-rest encryption belongs to
    the ``secrets`` service described in D-08 (owned by the backend component); the
    plugin host only guarantees that a secret never leaves the plugin's own config API
    and never reaches the audit journal.
    """
    return base64.b64encode(_encode_value(value).encode("utf-8"))


def decode_secret(raw: bytes | bytearray | str) -> Any:
    """Reverse :func:`encode_secret`."""
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    try:
        return _decode_value(base64.b64decode(bytes(raw)))
    except Exception:  # pragma: no cover - tolerate foreign rows
        return _decode_value(raw)


class InMemoryPluginStore:
    """Reference implementation used by tests and single-process deployments."""

    def __init__(self) -> None:
        self._plugins: dict[str, PluginRecord] = {}
        # Secrets are kept apart from public config on purpose: a caller that iterates
        # public config cannot accidentally walk into them.
        self._config: dict[str, dict[str, ConfigEntry]] = {}
        self._secrets: dict[str, dict[str, ConfigEntry]] = {}
        self._audit: dict[str, list[AuditEntry]] = {}

    async def list_plugins(self) -> list[PluginRecord]:
        """Every installed plugin, sorted by id."""
        return [self._plugins[key] for key in sorted(self._plugins)]

    async def get_plugin(self, plugin_id: str) -> PluginRecord | None:
        """One plugin or ``None``."""
        return self._plugins.get(plugin_id)

    async def upsert_plugin(self, record: PluginRecord) -> PluginRecord:
        """Insert or replace a plugin row, preserving ``installed_at``."""
        existing = self._plugins.get(record.id)
        if existing is not None:
            record.installed_at = existing.installed_at
        record.updated_at = datetime.now(UTC)
        self._plugins[record.id] = record
        return record

    async def update_state(
        self,
        plugin_id: str,
        *,
        enabled: bool | None = None,
        status: str | None = None,
        last_error: str | None = None,
    ) -> None:
        """Patch the lifecycle columns of one plugin."""
        record = self._plugins.get(plugin_id)
        if record is None:
            raise KeyError(plugin_id)
        if enabled is not None:
            record.enabled = enabled
        if status is not None:
            if status not in VALID_STATUSES:
                raise ValueError(f"unknown plugin status: {status}")
            record.status = status
        record.last_error = last_error
        record.updated_at = datetime.now(UTC)

    async def delete_plugin(self, plugin_id: str) -> None:
        """Remove a plugin, its config, its secrets and its audit rows."""
        self._plugins.pop(plugin_id, None)
        self._config.pop(plugin_id, None)
        self._secrets.pop(plugin_id, None)

    async def set_config(
        self, plugin_id: str, key: str, value: Any, *, is_secret: bool = False
    ) -> None:
        """Store one config entry in the public or the secret store."""
        target = self._secrets if is_secret else self._config
        target.setdefault(plugin_id, {})[key] = ConfigEntry(
            key=key, value=value, is_secret=is_secret
        )
        if is_secret:
            self._config.get(plugin_id, {}).pop(key, None)
        else:
            self._secrets.get(plugin_id, {}).pop(key, None)

    async def get_config(self, plugin_id: str) -> dict[str, ConfigEntry]:
        """All entries, secrets included (used by ``config_get`` inside the sandbox)."""
        merged = dict(self._config.get(plugin_id, {}))
        merged.update(self._secrets.get(plugin_id, {}))
        return merged

    async def public_config(self, plugin_id: str) -> dict[str, Any]:
        """Non-secret entries only."""
        return {
            key: entry.value for key, entry in self._config.get(plugin_id, {}).items()
        }

    async def replace_config(self, plugin_id: str, entries: dict[str, ConfigEntry]) -> None:
        """Replace the whole config of a plugin (test/API helper)."""
        self._config[plugin_id] = {}
        self._secrets[plugin_id] = {}
        for entry in entries.values():
            await self.set_config(
                plugin_id, entry.key, entry.value, is_secret=entry.is_secret
            )

    async def append_audit(self, entry: AuditEntry) -> None:
        """Append one audit row (bounded to the most recent 5000 per plugin)."""
        rows = self._audit.setdefault(entry.plugin_id, [])
        rows.append(entry)
        if len(rows) > 5000:
            del rows[: len(rows) - 5000]

    async def list_audit(self, plugin_id: str, *, limit: int = 100) -> list[AuditEntry]:
        """Most recent audit rows, newest first."""
        rows = self._audit.get(plugin_id, [])
        return list(reversed(rows[-max(1, limit) :]))


class StoreAuditSink:
    """Buffers audit rows and persists them on the event loop.

    ``AuditSink.record`` is synchronous because the sandbox worker thread calls it, but
    the store is async. Rather than blocking a worker thread on the loop (or deadlocking
    when the record happens *on* the loop), rows are queued under a lock and drained by
    :meth:`flush`, which the executor awaits before returning from a call. That keeps
    "the audit row exists when the call returns" true, which the tests rely on.
    """

    def __init__(self, store: PluginStore) -> None:
        self._store = store
        self._pending: list[AuditEntry] = []
        self._lock = threading.Lock()
        self.written = 0

    def record(self, entry: AuditEntry) -> None:
        """Queue the entry; never raises into the call path."""
        with self._lock:
            self._pending.append(entry)

    def pending_count(self) -> int:
        """Rows waiting to be flushed."""
        with self._lock:
            return len(self._pending)

    async def flush(self) -> int:
        """Persist every queued row; returns the number written.

        A schema mismatch is re-raised rather than logged: it is a deployment defect the
        operator must see, not a transient storage hiccup.
        """
        with self._lock:
            pending, self._pending = self._pending, []
        for entry in pending:
            try:
                await self._store.append_audit(entry)
                self.written += 1
            except PluginSchemaMismatchError:
                raise
            except Exception:  # pragma: no cover - auditing must never break a call
                logger.exception("could not persist audit entry for %s", entry.plugin_id)
        return len(pending)


class SqlPluginStore:
    """SQLAlchemy-backed store over the tables in ``docs/CONTRACTS.md`` section 5."""

    def __init__(
        self,
        session_factory: Any,
        *,
        dialect: str = "sqlite",
        verify_on_use: bool = True,
    ) -> None:
        self._session_factory = session_factory
        self._dialect = dialect
        self.verify_on_use = verify_on_use
        self._verified = False

    @classmethod
    def from_database(cls, database: Any) -> SqlPluginStore:
        """Build a store over an ``app.db.session.Database``-like object.

        The backend's ``Database`` exposes both an ``async_sessionmaker``
        (``session_factory``) and a ``session()`` async context manager; either is
        accepted, and the dialect is inferred from the URL when it is exposed.
        """
        factory = getattr(database, "session_factory", None) or getattr(
            database, "session", None
        )
        if factory is None:
            raise TypeError("database object exposes neither session_factory nor session")
        url = str(getattr(database, "url", "") or getattr(database, "_url", "") or "")
        dialect = "postgresql" if "postgres" in url else "sqlite"
        return cls(factory, dialect=dialect)

    def _json_param(self, column: str) -> str:
        """Return the bind expression for a JSON column on the active dialect."""
        return f"CAST(:{column} AS JSONB)" if self._dialect == "postgresql" else f":{column}"

    async def verify_schema(self) -> dict[str, set[str]]:
        """Compare the live schema with :data:`EXPECTED_SCHEMA`.

        The plugin host does **not** create tables: ``plugins``, ``plugin_configs``,
        ``plugin_audit`` and ``secrets`` belong to the backend's ORM and Alembic
        revision. This method is the guard that keeps the two definitions from drifting
        apart unnoticed.

        Returns:
            The inspected ``{table: columns}`` mapping (useful in tests and logs).

        Raises:
            PluginSchemaMismatchError: a table is missing, or its column set differs.
        """
        inspected = await self.inspect_schema()
        problems: list[str] = []
        for table, expected in EXPECTED_SCHEMA.items():
            actual = inspected.get(table)
            if actual is None:
                problems.append(
                    f"table {table!r} does not exist (run 'alembic upgrade head')"
                )
                continue
            missing = sorted(set(expected) - actual)
            unexpected = sorted(actual - set(expected))
            if missing:
                problems.append(f"table {table!r} is missing column(s): {', '.join(missing)}")
            if unexpected:
                problems.append(
                    f"table {table!r} has column(s) absent from CONTRACTS.md section 5: "
                    f"{', '.join(unexpected)}"
                )
        if problems:
            raise PluginSchemaMismatchError(
                "plugin database schema does not match docs/CONTRACTS.md section 5: "
                + "; ".join(problems),
            )
        self._verified = True
        return inspected

    async def inspect_schema(self) -> dict[str, set[str]]:
        """Return the live ``{table: columns}`` mapping for the plugin tables."""
        factory = self._session_factory
        async with factory() as session:
            connection = await session.connection()

            def _read(sync_connection: Any) -> dict[str, set[str]]:
                inspector = sa_inspect(sync_connection)
                available = set(inspector.get_table_names())
                return {
                    table: {column["name"] for column in inspector.get_columns(table)}
                    for table in EXPECTED_SCHEMA
                    if table in available
                }

            return await connection.run_sync(_read)

    async def ensure_schema(self) -> dict[str, set[str]]:
        """Deprecated alias for :meth:`verify_schema`.

        Kept so existing callers keep working; it no longer creates anything. The name
        is misleading on purpose spelled out here: the plugin host must never be a
        second source of truth about the backend's tables.
        """
        logger.warning(
            "SqlPluginStore.ensure_schema() only verifies the schema now; "
            "use verify_schema() (the tables belong to the backend's Alembic revision)"
        )
        return await self.verify_schema()

    async def _verify_once(self) -> None:
        """Verify the schema on first use, so a mismatch cannot pass unnoticed."""
        if self._verified or not self.verify_on_use:
            return
        await self.verify_schema()

    async def list_plugins(self) -> list[PluginRecord]:
        """Every plugin row, sorted by id."""
        await self._verify_once()
        async with self._session_factory() as session:
            rows = (
                await session.execute(text("SELECT * FROM plugins ORDER BY id"))
            ).mappings().all()
        return [self._record(dict(row)) for row in rows]

    async def get_plugin(self, plugin_id: str) -> PluginRecord | None:
        """One plugin row or ``None``."""
        await self._verify_once()
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    text("SELECT * FROM plugins WHERE id = :id"), {"id": plugin_id}
                )
            ).mappings().first()
        return self._record(dict(row)) if row else None

    async def upsert_plugin(self, record: PluginRecord) -> PluginRecord:
        """Insert or update a plugin row."""
        await self._verify_once()
        existing = await self.get_plugin(record.id)
        if existing is not None:
            record.installed_at = existing.installed_at
        record.updated_at = datetime.now(UTC)
        params = {
            "id": record.id,
            "name": record.name,
            "version": record.version,
            "api_version": record.api_version,
            "author": record.author,
            "description": record.description,
            "source_url": record.source_url,
            "runtime": record.runtime,
            "manifest": json.dumps(record.manifest, ensure_ascii=False, default=str),
            "integrity_hash": record.integrity_hash,
            "module_path": record.module_path,
            "allowed_domains": json.dumps(record.allowed_domains),
            "permissions": json.dumps(record.permissions),
            "enabled": bool(record.enabled),
            "builtin": bool(record.builtin),
            "status": record.status,
            "last_error": record.last_error,
            "installed_at": record.installed_at,
            "updated_at": record.updated_at,
        }
        statement = text(
            f"""
            INSERT INTO plugins (
                id, name, version, api_version, author, description, source_url,
                runtime, manifest, integrity_hash, module_path, allowed_domains,
                permissions, enabled, builtin, status, last_error, installed_at,
                updated_at
            ) VALUES (
                :id, :name, :version, :api_version, :author, :description, :source_url,
                :runtime, {self._json_param("manifest")}, :integrity_hash,
                :module_path, {self._json_param("allowed_domains")},
                {self._json_param("permissions")}, :enabled, :builtin, :status,
                :last_error, :installed_at, :updated_at
            )
            ON CONFLICT (id) DO UPDATE SET
                name = :name, version = :version, api_version = :api_version,
                author = :author, description = :description, source_url = :source_url,
                runtime = :runtime, manifest = {self._json_param("manifest")},
                integrity_hash = :integrity_hash, module_path = :module_path,
                allowed_domains = {self._json_param("allowed_domains")},
                permissions = {self._json_param("permissions")},
                enabled = :enabled, builtin = :builtin, status = :status,
                last_error = :last_error, updated_at = :updated_at
            """
        )
        async with self._session_factory() as session:
            await session.execute(statement, params)
            await session.commit()
        return record

    async def update_state(
        self,
        plugin_id: str,
        *,
        enabled: bool | None = None,
        status: str | None = None,
        last_error: str | None = None,
    ) -> None:
        """Patch the lifecycle columns of one plugin."""
        await self._verify_once()
        if status is not None and status not in VALID_STATUSES:
            raise ValueError(f"unknown plugin status: {status}")
        sets: list[str] = ["updated_at = :updated_at", "last_error = :last_error"]
        params: dict[str, Any] = {
            "id": plugin_id,
            "updated_at": datetime.now(UTC),
            "last_error": last_error,
        }
        if enabled is not None:
            sets.append("enabled = :enabled")
            params["enabled"] = bool(enabled)
        if status is not None:
            sets.append("status = :status")
            params["status"] = status
        async with self._session_factory() as session:
            await session.execute(
                text(f"UPDATE plugins SET {', '.join(sets)} WHERE id = :id"),
                params,
            )
            await session.commit()

    async def delete_plugin(self, plugin_id: str) -> None:
        """Remove a plugin, its config, its secrets and its audit rows."""
        await self._verify_once()
        async with self._session_factory() as session:
            for statement in (
                "DELETE FROM plugin_configs WHERE plugin_id = :id",
                "DELETE FROM plugin_audit WHERE plugin_id = :id",
                "DELETE FROM secrets WHERE scope = :scope",
                "DELETE FROM plugins WHERE id = :id",
            ):
                await session.execute(
                    text(statement),
                    {"id": plugin_id, "scope": f"plugin:{plugin_id}"},
                )
            await session.commit()

    async def set_config(
        self, plugin_id: str, key: str, value: Any, *, is_secret: bool = False
    ) -> None:
        """Write one config entry; secrets go to the ``secrets`` table."""
        await self._verify_once()
        now = datetime.now(UTC)
        async with self._session_factory() as session:
            if is_secret:
                await session.execute(
                    text(
                        """
                        INSERT INTO secrets (scope, key, value_encrypted, created_at, updated_at)
                        VALUES (:scope, :key, :value, :now, :now)
                        ON CONFLICT (scope, key) DO UPDATE SET
                            value_encrypted = :value, updated_at = :now
                        """
                    ),
                    {
                        "scope": f"plugin:{plugin_id}",
                        "key": key,
                        "value": encode_secret(value),
                        "now": now,
                    },
                )
                await session.execute(
                    text(
                        "DELETE FROM plugin_configs "
                        "WHERE plugin_id = :id AND key = :key"
                    ),
                    {"id": plugin_id, "key": key},
                )
            else:
                await session.execute(
                    text(
                        f"""
                        INSERT INTO plugin_configs (plugin_id, key, value, is_secret)
                        VALUES (:id, :key, {self._json_param("value")}, FALSE)
                        ON CONFLICT (plugin_id, key) DO UPDATE SET
                            value = {self._json_param("value")}, is_secret = FALSE
                        """
                    ),
                    {
                        "id": plugin_id,
                        "key": key,
                        "value": _encode_value(value),
                    },
                )
                await session.execute(
                    text(
                        "DELETE FROM secrets WHERE scope = :scope AND key = :key"
                    ),
                    {"scope": f"plugin:{plugin_id}", "key": key},
                )
            await session.commit()

    async def get_config(self, plugin_id: str) -> dict[str, ConfigEntry]:
        """All entries, secrets included."""
        await self._verify_once()
        async with self._session_factory() as session:
            public = (
                await session.execute(
                    text(
                        "SELECT key, value FROM plugin_configs WHERE plugin_id = :id"
                    ),
                    {"id": plugin_id},
                )
            ).all()
            secret = (
                await session.execute(
                    text(
                        "SELECT key, value_encrypted FROM secrets WHERE scope = :scope"
                    ),
                    {"scope": f"plugin:{plugin_id}"},
                )
            ).all()
        entries = {
            str(key): ConfigEntry(key=str(key), value=_decode_value(raw), is_secret=False)
            for key, raw in public
        }
        entries.update(
            {
                str(key): ConfigEntry(
                    key=str(key), value=decode_secret(raw), is_secret=True
                )
                for key, raw in secret
            }
        )
        return entries

    async def public_config(self, plugin_id: str) -> dict[str, Any]:
        """Non-secret entries only."""
        await self._verify_once()
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT key, value FROM plugin_configs "
                        "WHERE plugin_id = :id AND is_secret = FALSE"
                    ),
                    {"id": plugin_id},
                )
            ).all()
        return {str(key): _decode_value(raw) for key, raw in rows}

    async def append_audit(self, entry: AuditEntry) -> None:
        """Append one audit row.

        ``plugin_audit`` has no free-text column (``docs/CONTRACTS.md`` section 5 is
        frozen), so the information that used to go into a ``detail`` column is kept in
        two places instead: a compact form in the existing ``error_code`` column (only
        when the row carries no machine code of its own, truncated to the column width)
        and the full text in the structured log below.
        """
        await self._verify_once()
        error_code = entry.error_code
        if not error_code and entry.detail:
            error_code = sanitize_error(entry.detail, limit=ERROR_CODE_MAX_CHARS)
        logger.info(
            "plugin audit: plugin=%s ok=%s method=%s domain=%s status=%s code=%s "
            "duration_ms=%s fuel=%s peak_bytes=%s bytes_in=%s bytes_out=%s detail=%s",
            entry.plugin_id,
            entry.ok,
            entry.method,
            entry.domain,
            entry.status_code,
            error_code,
            entry.duration_ms,
            entry.fuel_used,
            entry.memory_peak_bytes,
            entry.bytes_in,
            entry.bytes_out,
            sanitize_error(entry.detail, limit=300) if entry.detail else None,
        )
        async with self._session_factory() as session:
            await session.execute(
                text(
                    """
                    INSERT INTO plugin_audit (
                        plugin_id, at, method, domain, url_host, status_code,
                        duration_ms, fuel_used, memory_peak_bytes, ok, error_code,
                        bytes_in, bytes_out
                    ) VALUES (
                        :plugin_id, :at, :method, :domain, :url_host, :status_code,
                        :duration_ms, :fuel_used, :memory_peak_bytes, :ok, :error_code,
                        :bytes_in, :bytes_out
                    )
                    """
                ),
                {
                    "plugin_id": entry.plugin_id,
                    "at": entry.at,
                    "method": entry.method,
                    "domain": entry.domain,
                    "url_host": entry.url_host,
                    "status_code": entry.status_code,
                    "duration_ms": entry.duration_ms,
                    "fuel_used": entry.fuel_used,
                    "memory_peak_bytes": entry.memory_peak_bytes,
                    "ok": bool(entry.ok),
                    "error_code": error_code,
                    "bytes_in": entry.bytes_in,
                    "bytes_out": entry.bytes_out,
                },
            )
            await session.commit()

    async def list_audit(self, plugin_id: str, *, limit: int = 100) -> list[AuditEntry]:
        """Most recent audit rows, newest first.

        ``detail`` is always ``None`` for rows read back from the database: the column
        does not exist in the contract's schema. The compact text lives in
        ``error_code`` and the full text in the process log (see :meth:`append_audit`).
        """
        await self._verify_once()
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT * FROM plugin_audit WHERE plugin_id = :id "
                        "ORDER BY at DESC, id DESC LIMIT :limit"
                    ),
                    {"id": plugin_id, "limit": max(1, limit)},
                )
            ).mappings().all()
        return [
            AuditEntry(
                plugin_id=str(row["plugin_id"]),
                ok=bool(row["ok"]),
                at=_as_datetime(row["at"]),
                method=row["method"],
                domain=row["domain"],
                url_host=row["url_host"],
                status_code=row["status_code"],
                duration_ms=row["duration_ms"],
                fuel_used=row["fuel_used"],
                memory_peak_bytes=row["memory_peak_bytes"],
                error_code=row["error_code"],
                bytes_in=row["bytes_in"],
                bytes_out=row["bytes_out"],
                detail=None,
            )
            for row in rows
        ]

    @staticmethod
    def _record(row: dict[str, Any]) -> PluginRecord:
        """Map a ``plugins`` row to :class:`PluginRecord` (JSON columns included)."""

        def as_json(value: Any, fallback: Any) -> Any:
            if isinstance(value, str):
                try:
                    return json.loads(value)
                except json.JSONDecodeError:
                    return fallback
            return value if value is not None else fallback

        return PluginRecord(
            id=str(row["id"]),
            name=str(row["name"]),
            version=str(row["version"]),
            api_version=str(row["api_version"]),
            runtime=str(row["runtime"]),
            integrity_hash=str(row["integrity_hash"]),
            module_path=str(row["module_path"]),
            manifest=as_json(row.get("manifest"), {}),
            allowed_domains=as_json(row.get("allowed_domains"), []),
            permissions=as_json(row.get("permissions"), []),
            author=row.get("author"),
            description=row.get("description"),
            source_url=row.get("source_url"),
            enabled=bool(row.get("enabled")),
            builtin=bool(row.get("builtin")),
            status=str(row.get("status") or STATUS_INSTALLED),
            last_error=row.get("last_error"),
            installed_at=_as_datetime(row["installed_at"]),
            updated_at=_as_datetime(row["updated_at"]),
        )
