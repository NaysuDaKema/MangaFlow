"""``SqlPluginStore`` against the **backend's own** schema (regression guard for F-7).

The F-7 defect survived the plugin-host unit tests because they provisioned the schema
from the store's own DDL: the host and the ORM each declared ``plugin_audit``, and only
the integration run (which uses the ORM/Alembic schema) noticed that the host inserted a
``detail`` column that does not exist.

These tests therefore build the schema from ``app.db.models``/``models_v2`` - the single
source of truth for the four tables - and additionally prove that a divergence is now
*impossible to miss*: :meth:`SqlPluginStore.verify_schema` compares the live schema with
:data:`EXPECTED_SCHEMA` and raises instead of quietly creating its own table.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from app.plugin_host.audit import AuditEntry
from app.plugin_host.errors import PluginSchemaMismatchError
from app.plugin_host.store import (
    ERROR_CODE_MAX_CHARS,
    EXPECTED_SCHEMA,
    STATUS_DEGRADED,
    STATUS_ENABLED,
    ConfigEntry,
    PluginRecord,
    SqlPluginStore,
)

pytest.importorskip("aiosqlite")
pytest.importorskip("sqlalchemy")

import app.db.models
import app.db.models_v2  # noqa: F401 - registers plugins/plugin_configs/audit/secrets
from app.db.base import Base
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


def record(plugin_id: str = "sql_plug", **overrides: Any) -> PluginRecord:
    """Build a plugin row for the tests."""
    payload: dict[str, Any] = {
        "id": plugin_id,
        "name": "SQL Plugin",
        "version": "1.2.3",
        "api_version": "1.0",
        "runtime": "wasm",
        "integrity_hash": "sha256:" + "d" * 64,
        "module_path": f"/plugins/{plugin_id}/module.wasm",
        "manifest": {"apiVersion": "1.0", "id": plugin_id, "permissions": ["net"]},
        "allowed_domains": ["example.org", "*.example.org"],
        "permissions": ["net", "cache"],
        "author": "Tester",
        "description": "row for the SQL tests",
        "source_url": "https://example.org",
    }
    payload.update(overrides)
    return PluginRecord(**payload)


@pytest.fixture()
async def engine(tmp_path: Path) -> Any:
    """An async SQLite engine (disposed after the test)."""
    created = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'plugins.db'}")
    try:
        yield created
    finally:
        await created.dispose()


async def orm_schema(engine: Any) -> None:
    """Create **the backend's** schema - exactly what ``init_db`` does in tests."""
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


@pytest.fixture()
async def store(engine: Any) -> SqlPluginStore:
    """A SQL store over a database created from the backend ORM metadata."""
    await orm_schema(engine)
    return SqlPluginStore(async_sessionmaker(engine, expire_on_commit=False), dialect="sqlite")


# --------------------------------------------------------- single source of truth
def test_expected_schema_matches_the_backend_orm_metadata() -> None:
    """The host's expectation and the ORM agree on all four tables.

    This is the guard that would have caught F-7 in the plugin-host suite: adding,
    renaming or removing a column in ``models_v2`` (or in the Alembic revision) breaks
    this test instead of an integration run.
    """
    metadata = Base.metadata.tables
    for table, expected in EXPECTED_SCHEMA.items():
        assert table in metadata, f"{table} is not part of the backend metadata"
        actual = [column.name for column in metadata[table].columns]
        assert sorted(actual) == sorted(expected), (
            f"{table}: ORM has {sorted(actual)}, the plugin host expects {sorted(expected)}"
        )


def test_contract_frozen_plugin_audit_has_no_detail_column() -> None:
    """CONTRACTS.md section 5 is frozen: ``plugin_audit`` has 14 columns, no ``detail``."""
    assert len(EXPECTED_SCHEMA["plugin_audit"]) == 14
    assert "detail" not in EXPECTED_SCHEMA["plugin_audit"]
    assert "error_code" in EXPECTED_SCHEMA["plugin_audit"]


# ------------------------------------------------------------- schema verification
async def test_verify_schema_accepts_the_backend_schema(store: SqlPluginStore) -> None:
    """The real backend schema passes verification."""
    inspected = await store.verify_schema()
    assert set(EXPECTED_SCHEMA) <= set(inspected)
    assert inspected["plugin_audit"] == set(EXPECTED_SCHEMA["plugin_audit"])


async def test_store_never_creates_tables(engine: Any) -> None:
    """An empty database is reported, not silently provisioned by the plugin host."""
    store = SqlPluginStore(async_sessionmaker(engine, expire_on_commit=False))
    with pytest.raises(PluginSchemaMismatchError) as info:
        await store.verify_schema()
    assert info.value.code == "plugin_schema_mismatch"
    assert "does not exist" in info.value.detail
    assert "alembic upgrade head" in info.value.detail
    inspected = await store.inspect_schema()
    assert inspected == {}, "verify_schema must not create anything"


async def test_verify_schema_detects_the_old_detail_column(store: SqlPluginStore, engine: Any) -> None:
    """The exact F-7 divergence is now a loud failure instead of a lost audit row."""
    async with engine.begin() as connection:
        await connection.execute(text("DROP TABLE plugin_audit"))
        await connection.execute(
            text(
                """
                CREATE TABLE plugin_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    plugin_id TEXT NOT NULL,
                    at TIMESTAMP NOT NULL,
                    method TEXT,
                    domain TEXT,
                    url_host TEXT,
                    status_code INTEGER,
                    duration_ms INTEGER,
                    fuel_used INTEGER,
                    memory_peak_bytes INTEGER,
                    ok BOOLEAN NOT NULL,
                    error_code TEXT,
                    bytes_in INTEGER,
                    bytes_out INTEGER,
                    detail TEXT
                )
                """
            )
        )
    fresh = SqlPluginStore(store._session_factory, dialect="sqlite")
    with pytest.raises(PluginSchemaMismatchError) as info:
        await fresh.verify_schema()
    assert "detail" in info.value.detail
    assert "absent from CONTRACTS.md section 5" in info.value.detail


async def test_first_use_fails_loudly_on_a_divergent_schema(engine: Any) -> None:
    """A store on a foreign schema refuses the first write with a clear code."""
    async with engine.begin() as connection:
        await connection.execute(
            text("CREATE TABLE plugins (id TEXT PRIMARY KEY, name TEXT)")
        )
    store = SqlPluginStore(async_sessionmaker(engine, expire_on_commit=False))
    with pytest.raises(PluginSchemaMismatchError) as info:
        await store.upsert_plugin(record())
    assert info.value.status_code == 500
    assert info.value.code == "plugin_schema_mismatch"


# ------------------------------------------------------------------- regression
async def test_append_audit_works_on_the_backend_schema(store: SqlPluginStore) -> None:
    """F-7 regression: a detail-carrying audit entry inserts into the ORM table.

    Before the fix this raised ``sqlite3.OperationalError: table plugin_audit has no
    column named detail`` on any real backend database.
    """
    await store.upsert_plugin(record())
    entry = AuditEntry(
        plugin_id="sql_plug",
        ok=False,
        at=datetime.now(UTC),
        method="search",
        domain="example.org",
        url_host="example.org",
        status_code=None,
        duration_ms=17,
        error_code=None,
        detail="plugin 'sql_plug' trapped: wasm unreachable",
    )
    await store.append_audit(entry)

    rows = await store.list_audit("sql_plug")
    assert len(rows) == 1
    stored = rows[0]
    # The text is preserved where the frozen schema allows it ...
    assert stored.error_code is not None
    assert "trapped" in stored.error_code
    assert len(stored.error_code) <= ERROR_CODE_MAX_CHARS
    # ... and ``detail`` is not a column, so it reads back as ``None``.
    assert stored.detail is None
    assert stored.duration_ms == 17
    assert stored.ok is False


async def test_append_audit_keeps_the_machine_code(store: SqlPluginStore) -> None:
    """A real error code wins over the free-text fallback."""
    await store.upsert_plugin(record())
    await store.append_audit(
        AuditEntry(
            plugin_id="sql_plug",
            ok=False,
            method="health",
            error_code="sandbox_unavailable",
            detail="the QuickJS runtime is not installed",
        )
    )
    rows = await store.list_audit("sql_plug")
    assert rows[0].error_code == "sandbox_unavailable"


async def test_append_audit_survives_a_lifecycle_detail(store: SqlPluginStore) -> None:
    """Lifecycle entries (no code, descriptive text) are stored without a detail column."""
    await store.upsert_plugin(record())
    await store.append_audit(
        AuditEntry(plugin_id="sql_plug", ok=True, method="install",
                   detail="installed version 1.2.3")
    )
    rows = await store.list_audit("sql_plug")
    assert rows[0].ok is True
    assert rows[0].error_code == "installed version 1.2.3"
    assert rows[0].detail is None


async def test_append_audit_without_detail_stores_no_text(store: SqlPluginStore) -> None:
    """A plain row leaves ``error_code`` empty."""
    await store.upsert_plugin(record())
    await store.append_audit(AuditEntry(plugin_id="sql_plug", ok=True, method="health",
                                        status_code=200, bytes_in=12))
    rows = await store.list_audit("sql_plug")
    assert rows[0].error_code is None
    assert rows[0].status_code == 200
    assert rows[0].bytes_in == 12


# ------------------------------------------------------------------------ CRUD
async def test_plugin_row_round_trips(store: SqlPluginStore) -> None:
    """Every column of ``plugins`` survives a write/read cycle."""
    original = record()
    await store.upsert_plugin(original)
    loaded = await store.get_plugin("sql_plug")
    assert loaded is not None
    assert loaded.name == "SQL Plugin"
    assert loaded.version == "1.2.3"
    assert loaded.api_version == "1.0"
    assert loaded.runtime == "wasm"
    assert loaded.integrity_hash == original.integrity_hash
    assert loaded.module_path == original.module_path
    assert loaded.allowed_domains == ["example.org", "*.example.org"]
    assert loaded.permissions == ["net", "cache"]
    assert loaded.manifest == original.manifest
    assert loaded.enabled is False
    assert loaded.status == "installed"


async def test_upsert_updates_and_keeps_installed_at(store: SqlPluginStore) -> None:
    """A second upsert updates the row and preserves ``installed_at``."""
    original = record()
    stored = await store.upsert_plugin(original)
    installed_at = stored.installed_at
    original.version = "2.0.0"
    await store.upsert_plugin(original)
    loaded = await store.get_plugin("sql_plug")
    assert loaded is not None
    assert loaded.version == "2.0.0"
    assert abs((loaded.installed_at - installed_at).total_seconds()) < 1


async def test_update_state_and_list(store: SqlPluginStore) -> None:
    """Lifecycle columns are patchable, and listing is ordered by id."""
    await store.upsert_plugin(record("b_plug"))
    await store.upsert_plugin(record("a_plug"))
    await store.update_state("a_plug", enabled=True, status=STATUS_ENABLED, last_error=None)
    rows = await store.list_plugins()
    assert [row.id for row in rows] == ["a_plug", "b_plug"]
    assert rows[0].enabled is True
    assert rows[0].status == STATUS_ENABLED

    await store.update_state("a_plug", status=STATUS_DEGRADED, last_error="boom")
    degraded = await store.get_plugin("a_plug")
    assert degraded is not None
    assert degraded.status == STATUS_DEGRADED
    assert degraded.last_error == "boom"


async def test_update_state_rejects_unknown_status(store: SqlPluginStore) -> None:
    """Only the statuses from CONTRACTS.md section 5 are accepted."""
    await store.upsert_plugin(record())
    with pytest.raises(ValueError):
        await store.update_state("sql_plug", status="melted")


async def test_config_secrets_are_stored_apart(store: SqlPluginStore) -> None:
    """``is_secret=true`` goes to ``secrets``; public config never sees it."""
    await store.upsert_plugin(record())
    await store.set_config("sql_plug", "greeting", "hi")
    await store.set_config("sql_plug", "api_token", "top-secret", is_secret=True)

    assert await store.public_config("sql_plug") == {"greeting": "hi"}
    everything = await store.get_config("sql_plug")
    assert everything["greeting"] == ConfigEntry("greeting", "hi", False)
    assert everything["api_token"].is_secret is True
    assert everything["api_token"].value == "top-secret"


async def test_config_switch_between_secret_and_public(store: SqlPluginStore) -> None:
    """A key re-written as public leaves ``secrets`` and vice versa."""
    await store.upsert_plugin(record())
    await store.set_config("sql_plug", "token", "v1", is_secret=True)
    await store.set_config("sql_plug", "token", "v2", is_secret=False)
    assert await store.public_config("sql_plug") == {"token": "v2"}
    assert (await store.get_config("sql_plug"))["token"].is_secret is False

    await store.set_config("sql_plug", "token", "v3", is_secret=True)
    assert await store.public_config("sql_plug") == {}
    assert (await store.get_config("sql_plug"))["token"].value == "v3"


async def test_json_values_round_trip(store: SqlPluginStore) -> None:
    """Non-string config values keep their JSON type."""
    await store.upsert_plugin(record())
    await store.set_config("sql_plug", "page_size", 25)
    await store.set_config("sql_plug", "flags", {"a": [1, 2]})
    assert await store.public_config("sql_plug") == {"page_size": 25, "flags": {"a": [1, 2]}}


async def test_delete_removes_everything(store: SqlPluginStore) -> None:
    """``delete_plugin`` clears the plugin, its config, its secrets and its audit."""
    await store.upsert_plugin(record())
    await store.set_config("sql_plug", "greeting", "hi")
    await store.set_config("sql_plug", "api_token", "secret", is_secret=True)
    await store.append_audit(AuditEntry(plugin_id="sql_plug", ok=True, method="health"))

    await store.delete_plugin("sql_plug")
    assert await store.get_plugin("sql_plug") is None
    assert await store.get_config("sql_plug") == {}
    assert await store.list_audit("sql_plug") == []


async def test_unknown_plugin_reads_are_empty(store: SqlPluginStore) -> None:
    """Reads on an unknown id return empty results instead of raising."""
    assert await store.get_plugin("nope") is None
    assert await store.get_config("nope") == {}
    assert await store.public_config("nope") == {}
    assert await store.list_audit("nope") == []
    assert await store.list_plugins() == []


async def test_audit_limit_is_honoured(store: SqlPluginStore) -> None:
    """``list_audit`` returns at most ``limit`` rows, newest first."""
    await store.upsert_plugin(record())
    for index in range(10):
        await store.append_audit(
            AuditEntry(plugin_id="sql_plug", ok=True, method=f"m{index}")
        )
    rows = await store.list_audit("sql_plug", limit=3)
    assert len(rows) == 3
    assert [row.method for row in rows] == ["m9", "m8", "m7"]
