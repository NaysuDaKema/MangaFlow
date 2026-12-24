"""``GET /health`` (``docs/API.md`` section 1, extended in v2).

v2 adds four sections, exactly as the brief asks: the plugin **sandbox**, the update
**scheduler**, the **database** and the **translation worker**. ``/health`` never fails
because a dependency is down: it reports ``degraded`` and keeps answering, which is what
a self-hosted deployment needs from a liveness probe.
"""

from __future__ import annotations

import time

from fastapi import APIRouter, Request
from sqlalchemy import func, select

from app.api.deps import DatabaseDep, RegistryDep, SettingsDep, TranslatorDep
from app.core.timeutil import iso_ms
from app.db.models_v2 import Plugin, UpdateJob
from app.schemas.common import (
    HealthResponse,
    SandboxHealth,
    SchedulerHealth,
    TranslatorHealth,
    UpdateWorkerHealth,
)
from app.services.updates import knowledge_counts

router = APIRouter(tags=["meta"])


async def _plugin_counts(database: DatabaseDep) -> tuple[int, int, int]:
    """``(total, enabled, degraded)`` plugin rows."""
    async with database.session() as session:
        total = int(await session.scalar(select(func.count()).select_from(Plugin)) or 0)
        enabled = int(
            await session.scalar(
                select(func.count()).select_from(Plugin).where(Plugin.enabled.is_(True))
            )
            or 0
        )
        degraded = int(
            await session.scalar(
                select(func.count())
                .select_from(Plugin)
                .where(Plugin.status.in_(["degraded", "error"]))
            )
            or 0
        )
    return total, enabled, degraded


async def _update_worker_health(database: DatabaseDep) -> UpdateWorkerHealth:
    """Last crawl result plus the size of the dedup knowledge base."""
    async with database.session() as session:
        job = await session.scalar(
            select(UpdateJob).order_by(UpdateJob.started_at.desc().nullslast()).limit(1)
        )
        known_titles, known_chapters = await knowledge_counts(session)
    if job is None:
        return UpdateWorkerHealth(known_titles=known_titles, known_chapters=known_chapters)
    return UpdateWorkerHealth(
        last_job_id=job.id,
        last_status=job.status,
        last_run_at=iso_ms(job.started_at),
        last_error=job.error,
        known_titles=known_titles,
        known_chapters=known_chapters,
    )


@router.get("/health", response_model=HealthResponse, summary="Health and readiness")
async def health(
    request: Request,
    settings: SettingsDep,
    database: DatabaseDep,
    registry: RegistryDep,
    translator: TranslatorDep,
) -> HealthResponse:
    """Report process uptime, database reachability and every dependency's health."""
    started_at = getattr(request.app.state, "started_at", None)
    uptime = time.monotonic() - started_at if isinstance(started_at, float) else 0.0
    database_ok = await database.ping()
    translator_health = TranslatorHealth(
        configured=bool(settings.translator_enabled),
        url=settings.translator_url,
        reachable=False,
    )
    if settings.translator_enabled:
        translator_health.reachable = await translator.reachable()

    total, enabled, degraded = await _plugin_counts(database)
    runtime = str(getattr(request.app.state, "plugin_runtime", "none") or "none")
    sandbox = SandboxHealth(
        available=runtime in {"wasm", "python-fallback"},
        runtime=runtime,
        plugins_total=total,
        plugins_enabled=enabled,
        degraded=degraded,
        detail=(
            "WASM sandbox registry is active"
            if runtime == "wasm"
            else (
                "sandbox not installed; Python plugins (v1) are loaded instead"
                if runtime == "python-fallback"
                else "no plugin runtime available"
            )
        ),
    )

    handle = getattr(request.app.state, "scheduler", None)
    if handle is not None:
        scheduler = SchedulerHealth(**handle.snapshot())
    else:
        scheduler = SchedulerHealth(
            enabled=bool(settings.update_enabled),
            running=False,
            interval_minutes=settings.update_interval_minutes,
            detail="scheduler is not attached to this process",
        )

    worker = await _update_worker_health(database)
    if not database_ok or (handle is not None and settings.update_enabled and not handle.running):
        status = "degraded"
    else:
        status = "ok"
    total_sources, enabled_sources = registry.counts()
    return HealthResponse(
        status=status,
        version=settings.version,
        api_version=settings.api_version,
        uptime_s=round(max(0.0, uptime), 3),
        database="ok" if database_ok else "error",
        sources_total=total_sources,
        sources_enabled=enabled_sources,
        translator=translator_health,
        sandbox=sandbox,
        scheduler=scheduler,
        update_worker=worker,
        sync_enabled=bool(settings.sync_enabled),
    )
