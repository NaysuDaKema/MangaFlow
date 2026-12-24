"""Application factory: ``create_app()`` / module-level ``app`` for uvicorn.

Wires the settings, logging, database, source registry, caches, middleware and
routers together. Everything request-scoped is stored on ``app.state`` and reached
through the dependencies in :mod:`app.api.deps`.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import select

from app.api.v1.meta import router as meta_router
from app.api.v1.metrics import router as metrics_router
from app.api.v1.router import api_router
from app.core.config import Settings, get_settings
from app.core.errors import install_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.metrics import set_build_info
from app.core.middleware import ApiVersionMiddleware, MetricsMiddleware, app_resolver
from app.core.ratelimit import RateLimiter, RateLimitMiddleware
from app.db.models import SourceConfig
from app.db.session import Database, init_db
from app.services.cache import build_disk_caches
from app.services.plugins import build_plugin_runtime, register_enabled_plugins
from app.services.translator_client import TranslatorClient
from app.sources.registry import SourceRegistry
from app.worker.scheduler import start_scheduler, stop_scheduler

try:  # orjson is pinned in requirements.txt; fall back so imports never break
    import orjson  # noqa: F401
    from fastapi.responses import ORJSONResponse as DefaultResponse
except ModuleNotFoundError:  # pragma: no cover - orjson missing
    DefaultResponse = JSONResponse  # type: ignore[misc,assignment]


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the FastAPI application.

    Args:
        settings: optional settings override (tests); defaults to the cached
            process settings from :func:`app.core.config.get_settings`.
    """
    config = settings or get_settings()
    configure_logging(config.log_level, config.log_json)
    logger = get_logger("main")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        """Start the database, source registry, caches and HTTP clients."""
        config.cache_path.mkdir(parents=True, exist_ok=True)
        database = Database.from_settings(config)
        await init_db(database)

        # One plugin sandbox for the whole process: the /plugins* endpoints reuse this
        # manager (``app.state.plugin_manager``) and the plugin sources are registered
        # from the very same registry. The store is the SQL one, so a plugin installed
        # over HTTP is still there after a restart (QA gap F-2).
        plugin_runtime_obj = build_plugin_runtime(config, database)
        if plugin_runtime_obj is not None:
            app.state.plugin_manager = plugin_runtime_obj.manager
            app.state.plugin_registry = plugin_runtime_obj.registry
        app.state.plugin_runtime_obj = plugin_runtime_obj

        registry = SourceRegistry(settings=config)
        await registry.discover()
        async with database.session() as session:
            rows = list((await session.scalars(select(SourceConfig))).all())
        for row in rows:
            registry.apply_persisted(
                row.source_id, enabled=row.enabled, config=dict(row.config or {})
            )
        # v2: register adapters of enabled plugins (sandbox registry or v1 fallback).
        async with database.session() as session:
            plugin_count, plugin_runtime = await register_enabled_plugins(
                session, config, registry, runtime=plugin_runtime_obj
            )
        translator = TranslatorClient(config)
        http_client = httpx.AsyncClient(
            timeout=config.http_timeout,
            headers={"User-Agent": config.user_agent},
            limits=httpx.Limits(
                max_connections=config.max_connections, max_keepalive_connections=8
            ),
        )
        image_cache, translation_cache = build_disk_caches(config)

        app.state.settings = config
        app.state.database = database
        app.state.registry = registry
        app.state.translator = translator
        app.state.http_client = http_client
        app.state.image_cache = image_cache
        app.state.translation_cache = translation_cache
        app.state.started_at = time.monotonic()
        app.state.update_tasks = set()

        scheduler = await start_scheduler(
            database=database, registry=registry, settings=config
        )
        app.state.scheduler = scheduler
        app.state.plugin_runtime = plugin_runtime

        if config.secret_key == "change-me-in-production":
            logger.warning(
                "MANGAFLOW_SECRET_KEY is still the default value; set it before "
                "exposing this backend to a network"
            )
        if config.metrics_require_token and not config.metrics_token_value:
            logger.warning(
                "MANGAFLOW_HOST=%s is not loopback but MANGAFLOW_METRICS_TOKEN is "
                "empty: GET /metrics will refuse requests (D-14)",
                config.host,
            )
        set_build_info(config.version, str(config.api_version))
        logger.info(
            "MangaFlow %s ready (env=%s, sources=%d, plugins=%d via %s, db=%s)",
            config.version,
            config.env,
            len(registry.ids()),
            plugin_count,
            plugin_runtime,
            config.database_url.split("://", 1)[0],
        )
        try:
            yield
        finally:
            await stop_scheduler(scheduler)
            pending = list(getattr(app.state, "update_tasks", set()) or [])
            for task in pending:
                task.cancel()
            if plugin_runtime_obj is not None:
                await plugin_runtime_obj.aclose()
            await registry.aclose()
            await translator.aclose()
            await http_client.aclose()
            await database.dispose()
            logger.info("MangaFlow stopped")

    app = FastAPI(
        title=f"{config.app_name} API",
        description=(
            "Self-hosted manga/manhwa/manhua aggregator backend. "
            "Ships no catalog: sources are adapters, built-in or user supplied."
        ),
        version=config.version,
        docs_url="/docs" if config.docs_enabled else None,
        redoc_url="/redoc" if config.docs_enabled else None,
        openapi_url="/openapi.json" if config.docs_enabled else None,
        default_response_class=DefaultResponse,
        lifespan=lifespan,
    )

    app.add_middleware(
        MetricsMiddleware, resolver=app_resolver(lambda: app.routes)
    )
    app.add_middleware(ApiVersionMiddleware, settings=config)
    # Added first, so CORS ends up outermost and also decorates 429 responses.
    app.add_middleware(
        RateLimitMiddleware,
        limiter=RateLimiter(
            rate_per_second=config.rate_per_second,
            burst=config.effective_burst,
            sweep_interval=config.rate_limit_sweep_seconds,
            idle_seconds=config.rate_limit_idle_seconds,
            max_buckets=config.rate_limit_max_buckets,
        ),
        enabled=config.rate_limit_enabled,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.cors_origin_list,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["ETag", "Retry-After", "X-Cache"],
    )
    install_exception_handlers(app)

    app.include_router(api_router, prefix="/api/v1")
    # Unversioned alias so container/uptime probes can hit GET /health directly.
    app.include_router(meta_router)
    # Prometheus scrapers conventionally hit /metrics at the root as well.
    app.include_router(metrics_router)

    @app.get("/", include_in_schema=False)
    async def root() -> dict[str, str]:
        """Tiny landing payload for humans poking the port."""
        return {
            "name": config.app_name,
            "version": config.version,
            "api": "/api/v1",
            "docs": "/docs" if config.docs_enabled else "disabled",
        }

    return app


app = create_app()
