"""Standalone update worker: ``python -m app.worker`` (D-10).

Runs outside the API process so a busy backend does not compete with the crawl for the
event loop. It shares ``app.services.updates`` (therefore the same ``job_locks``,
metrics and dedup code), so several replicas - with or without the in-process
scheduler - never crawl the same source twice.

Examples::

    python -m app.worker                 # crawl now, then every interval
    python -m app.worker --once           # single pass, exit (cron friendly)
    python -m app.worker --paused         # stay up without crawling
    python -m app.worker --interval 10    # override the interval (minutes)
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import signal
from typing import Any

from sqlalchemy import select

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger
from app.db.models import SourceConfig
from app.db.session import Database, init_db
from app.services.plugins import build_plugin_runtime, register_enabled_plugins
from app.services.updates import run_update_pass
from app.sources.registry import SourceRegistry

logger = get_logger("worker.main")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Command line of the standalone worker."""
    parser = argparse.ArgumentParser(
        prog="python -m app.worker",
        description="MangaFlow update worker (sources crawl, deduplication, updates).",
    )
    parser.add_argument(
        "--once", action="store_true", help="run a single pass and exit"
    )
    parser.add_argument(
        "--paused",
        action="store_true",
        help="start the process but never trigger a crawl (useful for debugging)",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=None,
        help="override MANGAFLOW_UPDATE_INTERVAL_MINUTES",
    )
    parser.add_argument(
        "--sources",
        default=None,
        help="comma separated source ids to crawl (default: every enabled source)",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=None,
        help="pages per source (default: MANGAFLOW_UPDATE_MAX_PAGES)",
    )
    return parser.parse_args(argv)


async def build_registry(settings: Settings, database: Database) -> SourceRegistry:
    """Discover adapters and apply the persisted per-source configuration."""
    registry = SourceRegistry(settings=settings)
    await registry.discover()
    async with database.session() as session:
        rows = list((await session.scalars(select(SourceConfig))).all())
    for row in rows:
        registry.apply_persisted(
            row.source_id, enabled=row.enabled, config=dict(row.config or {})
        )
    return registry


async def run_forever(
    settings: Settings,
    *,
    once: bool,
    paused: bool,
    adapter_ids: list[str] | None,
    max_pages: int | None,
) -> int:
    """Entry point shared by every CLI mode."""
    database = Database.from_settings(settings)
    await init_db(database, settings)
    registry = await build_registry(settings, database)
    plugin_runtime = build_plugin_runtime(settings, database)
    async with database.session() as session:
        registered, runtime = await register_enabled_plugins(
            session, settings, registry, runtime=plugin_runtime
        )
    logger.info(
        "worker ready (env=%s, sources=%d, plugins=%d via %s, interval=%dm)",
        settings.env,
        len(registry.ids()),
        registered,
        runtime,
        settings.update_interval_minutes,
    )

    stop = asyncio.Event()

    def _request_stop(*_args: Any) -> None:
        logger.info("shutdown requested")
        stop.set()

    loop = asyncio.get_running_loop()
    for signal_name in ("SIGINT", "SIGTERM"):
        candidate = getattr(signal, signal_name, None)
        if candidate is None:  # pragma: no cover - Windows lacks SIGTERM handling
            continue
        with contextlib.suppress(NotImplementedError, ValueError):
            loop.add_signal_handler(candidate, _request_stop)

    try:
        if not paused:
            result = await run_update_pass(
                database=database,
                registry=registry,
                settings=settings,
                triggered_by="worker:startup",
                adapter_ids=adapter_ids,
                max_pages=max_pages,
            )
            logger.info("startup pass: %s", result.as_dict())
        if once or paused:
            return 0

        from app.worker.scheduler import start_scheduler, stop_scheduler

        handle = await start_scheduler(
            database=database, registry=registry, settings=settings
        )
        try:
            await stop.wait()
        finally:
            await stop_scheduler(handle)
        return 0
    finally:
        if plugin_runtime is not None:
            await plugin_runtime.aclose()
        await registry.aclose()
        await database.dispose()
        logger.info("worker stopped")


def main(argv: list[str] | None = None) -> int:
    """Synchronous CLI wrapper."""
    args = parse_args(argv)
    settings = get_settings()
    if args.interval:
        settings = settings.model_copy(update={"update_interval_minutes": args.interval})
    configure_logging(settings.log_level, settings.log_json)
    adapter_ids = (
        [item.strip() for item in args.sources.split(",") if item.strip()]
        if args.sources
        else None
    )
    return asyncio.run(
        run_forever(
            settings,
            once=args.once,
            paused=args.paused,
            adapter_ids=adapter_ids,
            max_pages=args.max_pages,
        )
    )


if __name__ == "__main__":  # pragma: no cover - process entry point
    raise SystemExit(main())
