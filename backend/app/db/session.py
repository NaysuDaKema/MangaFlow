"""Async engine, session factory and schema creation.

SQLite (``sqlite+aiosqlite``) is the default. PostgreSQL is supported by setting
``MANGAFLOW_DATABASE_URL=postgresql+asyncpg://user:pass@host/db``; ``asyncpg`` is an
optional dependency and is imported lazily so SQLite deployments do not need it.

Schema creation (D-09): :func:`init_db` runs ``alembic upgrade head`` when
``MANGAFLOW_ALEMBIC_AUTOUPGRADE`` is true (the default outside tests) and falls back
to ``Base.metadata.create_all`` otherwise. ``alembic stamp`` is used to adopt a
database that was created by the v1 ``create_all`` path before Alembic existed::

    python -m alembic upgrade head        # from backend/
    python -m alembic downgrade base
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import BACKEND_DIR, Settings, get_settings
from app.core.logging import get_logger

logger = get_logger("db")

#: Revision id of the v1 baseline migration in ``backend/alembic/versions``.
BASELINE_REVISION = "0001_v1_baseline"


def _ensure_driver(database_url: str) -> None:
    """Fail fast with a clear message when the URL needs an optional driver."""
    if database_url.startswith(("postgresql", "postgres")):
        try:
            import asyncpg  # noqa: F401
        except ModuleNotFoundError as exc:  # pragma: no cover - depends on extras
            raise RuntimeError(
                "MANGAFLOW_DATABASE_URL points at PostgreSQL but the optional "
                "'asyncpg' driver is not installed. Run 'pip install asyncpg' "
                "(or keep the default sqlite+aiosqlite URL)."
            ) from exc


def _prepare_sqlite_path(database_url: str) -> None:
    """Create the parent directory of a file-backed SQLite database."""
    if not database_url.startswith("sqlite"):
        return
    database = make_url(database_url).database
    if not database or database == ":memory:":
        return
    path = Path(database)
    if not path.is_absolute():
        path = (BACKEND_DIR / path).resolve()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:  # pragma: no cover - filesystem dependent
        logger.warning("could not create sqlite directory %s: %s", path.parent, exc)


def _register_sqlite_pragmas(engine: AsyncEngine) -> None:
    """Enable WAL journaling and foreign keys for SQLite connections."""

    @event.listens_for(engine.sync_engine, "connect")
    def _set_pragmas(dbapi_connection: object, _record: object) -> None:  # pragma: no cover
        cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA synchronous=NORMAL")
        finally:
            cursor.close()


def create_engine(settings: Settings | None = None) -> AsyncEngine:
    """Build the :class:`AsyncEngine` described by ``settings``."""
    settings = settings or get_settings()
    _ensure_driver(settings.database_url)
    _prepare_sqlite_path(settings.database_url)

    kwargs: dict[str, object] = {
        "echo": settings.db_echo,
        "pool_pre_ping": True,
        "future": True,
    }
    if settings.database_is_sqlite:
        # aiosqlite hands the connection to worker threads.
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
    else:
        kwargs["pool_size"] = min(10, settings.max_connections)
        kwargs["max_overflow"] = 5
        kwargs["pool_recycle"] = 1800

    engine = create_async_engine(settings.database_url, **kwargs)
    if settings.database_is_sqlite:
        _register_sqlite_pragmas(engine)
    logger.info("database engine created for %s", make_url(settings.database_url).drivername)
    return engine


@dataclass
class Database:
    """Async engine plus session factory, stored on ``app.state``."""

    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession] = field(init=False)

    def __post_init__(self) -> None:
        self.session_factory = async_sessionmaker(
            bind=self.engine,
            expire_on_commit=False,
            autoflush=False,
        )

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> Database:
        """Create a database holder from settings."""
        return cls(engine=create_engine(settings))

    async def create_all(self) -> None:
        """Create every table declared on :class:`~app.db.base.Base`."""
        # Import both model modules so every mapper is registered before create_all.
        from app.db import models, models_v2  # noqa: F401

        async with self.engine.begin() as connection:
            await connection.run_sync(models.Base.metadata.create_all)

    async def table_names(self) -> set[str]:
        """Names of the tables that exist in the connected database."""

        def _names(sync_connection: object) -> set[str]:
            return set(inspect(sync_connection).get_table_names())

        async with self.engine.connect() as connection:
            return await connection.run_sync(_names)

    async def ping(self) -> bool:
        """Run ``SELECT 1``; returns False instead of raising."""
        try:
            async with self.engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
        except Exception as exc:  # pragma: no cover - depends on live database
            logger.warning("database ping failed: %s", exc)
            return False
        return True

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Transactional session scope (commit on success, rollback on error)."""
        session = self.session_factory()
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()

    async def dispose(self) -> None:
        """Close all pooled connections."""
        await self.engine.dispose()


def alembic_config(database_url: str) -> object:
    """Build an Alembic ``Config`` pointing at ``backend/alembic`` (D-09)."""
    from alembic.config import Config

    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


async def run_alembic_upgrade(database: Database, settings: Settings) -> str:
    """Bring the schema to ``head`` with Alembic (D-09).

    Three cases are handled:

    * a database that already has ``alembic_version`` -> plain ``upgrade head``;
    * an **empty** database -> ``upgrade head`` from scratch;
    * a database created by the v1 ``create_all`` startup path, i.e. it has tables
      but no ``alembic_version`` -> it is stamped at the baseline revision first, so
      only the v2 revision is applied instead of re-creating existing tables.

    Returns a short status string; never raises for a missing Alembic install (the
    caller falls back to ``create_all``).
    """
    try:
        from alembic import command
    except ModuleNotFoundError:  # pragma: no cover - alembic is pinned in requirements
        logger.warning("alembic is not installed; falling back to metadata.create_all")
        return "skipped:alembic-missing"

    config = alembic_config(settings.database_url)
    existing = await database.table_names()
    stamped = False
    if existing and "alembic_version" not in existing:
        # Adopt a schema that was created before Alembic existed.
        await asyncio.to_thread(command.stamp, config, BASELINE_REVISION)
        stamped = True
        logger.info(
            "existing schema detected without alembic_version; stamped at %s",
            BASELINE_REVISION,
        )
    await asyncio.to_thread(command.upgrade, config, "head")
    logger.info("schema is at head (alembic%s)", ", stamped baseline" if stamped else "")
    return "ok:stamped+upgraded" if stamped else "ok:upgraded"


async def init_db(database: Database, settings: Settings | None = None) -> None:
    """Prepare the schema on startup.

    With ``MANGAFLOW_ALEMBIC_AUTOUPGRADE=true`` (the default outside tests) Alembic
    owns the schema; otherwise - and when Alembic is unavailable - the tables are
    created from the SQLAlchemy metadata, which keeps a single-node dev setup
    working with no extra step.
    """
    config = settings or get_settings()
    if config.alembic_autoupgrade and config.env != "test":
        status = await run_alembic_upgrade(database, config)
        if status.startswith("ok"):
            return
    await database.create_all()


_database: Database | None = None


def get_database(settings: Settings | None = None) -> Database:
    """Process-wide :class:`Database` singleton (lazily created)."""
    global _database
    if _database is None:
        _database = Database.from_settings(settings)
    return _database


def reset_database_singleton() -> None:
    """Drop the cached singleton (tests / settings changes)."""
    global _database
    _database = None
