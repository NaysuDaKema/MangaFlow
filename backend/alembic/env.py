"""Alembic environment (D-09).

* the URL comes from ``MANGAFLOW_DATABASE_URL`` (via :class:`app.core.config.Settings`)
  unless the caller already set ``sqlalchemy.url`` (that is what
  :func:`app.db.session.run_alembic_upgrade` does);
* the engine is **async** (``sqlite+aiosqlite`` / ``postgresql+asyncpg``), matching the
  application; ``alembic upgrade`` therefore runs in a worker thread when it is invoked
  from the running app;
* ``MANGAFLOW_ALEMBIC_SCOPE=v1`` limits ``autogenerate`` to the v1 baseline tables, which
  is how the two revisions of this project were produced: ``0001_v1_baseline`` from an
  empty database, then ``0002_v2_tables`` from there.
"""

from __future__ import annotations

import asyncio
import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings  # noqa: E402
from app.db import models, models_v2  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.db.session import _prepare_sqlite_path  # noqa: E402

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

#: ``v1`` keeps only the v1 tables in the metadata (used to author the baseline).
SCOPE = os.environ.get("MANGAFLOW_ALEMBIC_SCOPE", "all").strip().casefold()
if SCOPE == "v1":
    for model in models_v2.V2_TABLES:
        Base.metadata.remove(model.__table__)

target_metadata = Base.metadata


def _database_url() -> str:
    """URL for this run: caller override, environment, else the settings default."""
    configured = config.get_main_option("sqlalchemy.url")
    settings = get_settings()
    if configured and configured != "sqlite+aiosqlite:///./data/mangaflow.db":
        return configured
    return settings.database_url


def run_migrations_offline() -> None:
    """Emit SQL to stdout instead of touching a database."""
    url = _database_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        render_as_batch=url.startswith("sqlite"),
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    """Configure the context and run the migrations on ``connection``."""
    url = str(connection.engine.url)
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
        render_as_batch=url.startswith("sqlite"),
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Create the async engine and run the migrations inside it."""
    url = _database_url()
    _prepare_sqlite_path(url)
    configuration = config.get_section(config.config_ini_section, {}) or {}
    configuration["sqlalchemy.url"] = url
    connectable = async_engine_from_config(
        configuration, prefix="sqlalchemy.", poolclass=pool.NullPool
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    """Entry point used by the Alembic CLI."""
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

# ``models`` is imported for its side effect: it registers the v1 mappers (and pulls in
# the v2 module) so ``Base.metadata`` is complete for autogenerate.
_ = models
