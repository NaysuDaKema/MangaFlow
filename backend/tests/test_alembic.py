"""Alembic checks (D-09).

The migration chain must produce **exactly** the schema the ORM declares, and it must
survive ``upgrade head`` from an empty database followed by ``downgrade base``. Both
directions are verified against ``Base.metadata.create_all``, which is the schema the
application uses in tests and in a single-node dev setup.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from app.db import models, models_v2  # noqa: F401 - register every mapper
from app.db.base import Base
from app.db.session import BASELINE_REVISION, alembic_config, create_engine
from sqlalchemy import create_engine as sa_create_engine
from sqlalchemy import inspect
from sqlalchemy import text as sa_text
from sqlalchemy.engine import make_url

EXPECTED_V2_TABLES = {
    "titles",
    "chapters",
    "pages_cache",
    "source_settings",
    "users_local",
    "reader_settings_per_series",
    "library",
    "subscriptions",
    "known_titles",
    "known_chapters",
    "dedup_candidates",
    "title_merges",
    "update_jobs",
    "update_events",
    "job_locks",
    "sync_state",
    "sync_devices",
    "sync_conflicts",
    "sync_log",
    "plugins",
    "plugin_configs",
    "plugin_audit",
    "secrets",
    "translations_cache",
    "glossaries",
}

EXPECTED_CONTRACT_COLUMNS = {
    "titles": {
        "id",
        "primary_source_id",
        "native_id",
        "external_ids",
        "title",
        "alt_titles",
        "cover_url",
        "description",
        "content_type",
        "status",
        "year",
        "original_language",
        "rating",
        "genres",
        "tags",
        "authors",
        "artists",
        "chapters_count",
        "source_url",
        "is_merged",
        "fetched_at",
        "updated_at",
    },
    "chapters": {
        "id",
        "title_id",
        "source_id",
        "native_id",
        "number",
        "volume",
        "title",
        "language",
        "pages_count",
        "published_at",
        "uploader",
        "page_list",
        "fetched_at",
    },
    "reader_settings_per_series": {
        "profile_id",
        "title_id",
        "mode",
        "fit",
        "brightness",
        "rtl",
        "preload_count",
        "updated_at",
    },
    "known_titles": {
        "source_id",
        "native_id",
        "external_ids",
        "normalized_title",
        "title_id",
        "first_seen_at",
        "last_seen_at",
    },
    "known_chapters": {
        "source_id",
        "native_id",
        "title_id",
        "number",
        "language",
        "content_hash",
        "first_seen_at",
        "is_new",
    },
    "sync_state": {
        "profile_id",
        "kind",
        "key",
        "revision",
        "updated_at",
        "device_id",
        "deleted",
        "conflict",
        "data",
    },
    "sync_log": {"revision", "profile_id", "kind", "key", "device_id", "op", "at"},
    "update_events": {
        "id",
        "profile_id",
        "kind",
        "title_id",
        "chapter_id",
        "payload",
        "detected_at",
        "notified",
        "acknowledged_at",
    },
    "secrets": {"scope", "key", "value_encrypted", "created_at", "updated_at"},
    "plugins": {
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
    },
}

#: Indexes the contract names explicitly (plus every index the ORM declares).
EXPECTED_INDEXES = {
    "ix_titles_external_ids",
    "ix_chapters_title_number",
    "ix_known_titles_normalized_title",
    "ix_known_chapters_title_first_seen",
    "ix_history_profile_updated",
    "ix_update_events_profile_detected",
    "ix_plugin_audit_plugin_at",
    "ix_sync_state_profile_revision",
    "ix_translations_cache_title_chapter",
}

#: Expression/partial indexes: SQLite reflection cannot see them, so they are checked
#: against ``sqlite_master.sql`` instead.
EXPECTED_EXPRESSION_INDEXES = {
    "ix_titles_title_lower": "lower(title)",
    "ix_chapters_title_number": "number DESC",
    "ix_known_chapters_title_first_seen": "first_seen_at DESC",
    "ix_update_events_profile_detected": "detected_at DESC",
    "ix_plugin_audit_plugin_at": "at DESC",
    "ix_history_profile_updated": "updated_at DESC",
}


def _url(tmp_path: Path) -> str:
    return f"sqlite+aiosqlite:///{(tmp_path / 'alembic.db').as_posix()}"


def _sync_engine(url: str) -> object:
    """A synchronous SQLAlchemy engine over the same SQLite file."""
    return sa_create_engine(f"sqlite:///{make_url(url).database}")


def _snapshot(url: str) -> dict[str, dict[str, set[str]]]:
    """``{table: {"columns": {...}, "indexes": {...}}}`` of a SQLite database."""
    engine = _sync_engine(url)
    try:
        with engine.connect() as connection:
            inspector = inspect(connection)
            snapshot: dict[str, dict[str, set[str]]] = {}
            for table in inspector.get_table_names():
                snapshot[table] = {
                    "columns": {column["name"] for column in inspector.get_columns(table)},
                    "indexes": {
                        index["name"]
                        for index in inspector.get_indexes(table)
                        if index["name"]
                    },
                }
            return snapshot
    finally:
        engine.dispose()


def _created_by_orm(url: str) -> dict[str, dict[str, set[str]]]:
    """Schema produced by ``Base.metadata.create_all`` in a scratch database."""
    import asyncio

    from app.core.config import Settings
    from app.db.session import Database

    async def _build() -> None:
        database = Database(engine=create_engine(Settings(database_url=url)))
        await database.create_all()
        await database.dispose()

    asyncio.run(_build())
    return _snapshot(url)


def _index_definitions(url: str) -> dict[str, str]:
    """``{index name: CREATE INDEX statement}`` for every non-implicit index."""
    engine = _sync_engine(url)
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                sa_text(
                    "SELECT name, sql FROM sqlite_master "
                    "WHERE type = 'index' AND sql IS NOT NULL"
                )
            ).all()
            return {str(name): str(sql) for name, sql in rows}
    finally:
        engine.dispose()


def test_upgrade_head_matches_orm_schema(tmp_path: Path) -> None:
    """``alembic upgrade head`` produces the same tables/columns/indexes as the ORM."""
    url = _url(tmp_path)
    command.upgrade(alembic_config(url), "head")
    migrated = _snapshot(url)
    orm = _created_by_orm(f"sqlite+aiosqlite:///{(tmp_path / 'orm.db').as_posix()}")

    assert set(migrated) == set(orm) - {"alembic_version"} | {"alembic_version"}
    for table, expected in orm.items():
        assert table in migrated, f"migration is missing table {table}"
        assert migrated[table]["columns"] == expected["columns"], f"columns differ: {table}"
        assert migrated[table]["indexes"] == expected["indexes"], f"indexes differ: {table}"


def test_contract_tables_and_columns_present(tmp_path: Path) -> None:
    """Every table/column of ``docs/CONTRACTS.md`` section 5 exists after the upgrade."""
    url = _url(tmp_path)
    command.upgrade(alembic_config(url), "head")
    schema = _snapshot(url)

    for table in EXPECTED_V2_TABLES:
        assert table in schema, f"missing table from section 5: {table}"
    for table, columns in EXPECTED_CONTRACT_COLUMNS.items():
        assert columns <= schema[table]["columns"], f"missing columns in {table}"

    all_indexes = {name for entry in schema.values() for name in entry["indexes"]}
    assert all_indexes >= EXPECTED_INDEXES, EXPECTED_INDEXES - all_indexes

    definitions = _index_definitions(url)
    for name, needle in EXPECTED_EXPRESSION_INDEXES.items():
        assert name in definitions, f"missing expression index: {name}"
        assert needle.casefold().replace(" ", "") in definitions[name].casefold().replace(
            " ", ""
        ), f"{name} does not use {needle}: {definitions[name]}"


def test_downgrade_base_removes_every_table(tmp_path: Path) -> None:
    """``upgrade head`` then ``downgrade base`` empties the schema (invariant: reversible)."""
    url = _url(tmp_path)
    config = alembic_config(url)
    command.upgrade(config, "head")
    assert "titles" in _snapshot(url)
    command.downgrade(config, "base")
    remaining = set(_snapshot(url))
    assert remaining <= {"alembic_version"}, remaining


def test_baseline_revision_is_the_first_one(tmp_path: Path) -> None:
    """The v1 baseline is the root revision; v2 tables arrive in the second one."""
    url = _url(tmp_path)
    config = alembic_config(url)
    command.upgrade(config, BASELINE_REVISION)
    baseline = _snapshot(url)
    assert "profiles" in baseline
    assert "titles" not in baseline
    command.upgrade(config, "head")
    assert "titles" in _snapshot(url)


def test_models_declare_every_v2_table() -> None:
    """The ORM metadata contains all section-5 tables (guards against a lost mapper)."""
    declared = set(Base.metadata.tables)
    assert declared >= EXPECTED_V2_TABLES, EXPECTED_V2_TABLES - declared
    assert {model.__table__.name for model in models_v2.V2_TABLES} == EXPECTED_V2_TABLES


def test_v1_database_without_alembic_version_is_adopted(tmp_path: Path) -> None:
    """A schema created before Alembic existed is stamped, then upgraded (D-09).

    This is the documented upgrade path for a v1 deployment: the tables already exist,
    so ``upgrade head`` would fail - instead the database is stamped at the baseline
    revision and only the v2 revision is applied.
    """
    import asyncio

    from app.core.config import Settings
    from app.db.session import Database, create_engine, run_alembic_upgrade

    url = _url(tmp_path)
    config = alembic_config(url)
    command.upgrade(config, BASELINE_REVISION)
    # Simulate a v1 database: tables exist, no Alembic bookkeeping.
    engine = _sync_engine(url)
    with engine.begin() as connection:
        connection.execute(sa_text("DROP TABLE alembic_version"))
    engine.dispose()
    baseline = _snapshot(url)
    assert "profiles" in baseline and "alembic_version" not in baseline
    assert "titles" not in baseline

    settings = Settings(database_url=url)

    async def _upgrade() -> str:
        database = Database(engine=create_engine(settings))
        try:
            return await run_alembic_upgrade(database, settings)
        finally:
            await database.dispose()

    status = asyncio.run(_upgrade())
    assert status == "ok:stamped+upgraded", status
    migrated = _snapshot(url)
    assert "titles" in migrated
    assert migrated["profiles"]["columns"] == baseline["profiles"]["columns"]
    # The revision is now recorded, so the next startup is a plain upgrade.
    assert "alembic_version" in migrated

@pytest.mark.parametrize("table", sorted(EXPECTED_V2_TABLES))
def test_v2_table_has_primary_key(table: str) -> None:
    """Every v2 table has a primary key (SQLite would silently allow rowid tables)."""
    assert Base.metadata.tables[table].primary_key.columns, f"{table} has no PK"
