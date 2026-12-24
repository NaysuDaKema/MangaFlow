"""APScheduler wiring for the update worker (D-10).

The scheduler is intentionally thin: it owns *when* a pass runs, never *what* it does.
Everything real lives in :mod:`app.services.updates`, which is also what
``python -m app.worker`` and ``POST /updates/refresh`` call - replacing APScheduler with
an external scheduler therefore changes nothing in the business logic (D-10).

Three triggers (section 6):

* ``interval`` - every ``MANGAFLOW_UPDATE_INTERVAL_MINUTES`` (default 30);
* a single delayed ``date`` job at process start, so a fresh start does not hammer the
  sources instantly and several replicas do not start in lockstep;
* ``POST /updates/refresh`` - handled by the API through
  :func:`app.services.updates.run_pass_in_background`.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from app.core.config import Settings
from app.core.logging import get_logger
from app.core.metrics import scheduler_jobs
from app.core.timeutil import utcnow
from app.db.session import Database
from app.services.updates import run_update_pass
from app.sources.registry import SourceRegistry

logger = get_logger("worker")

#: Job ids used with APScheduler.
INTERVAL_JOB_ID = "mangaflow:updates:interval"
STARTUP_JOB_ID = "mangaflow:updates:startup"


@dataclass
class UpdateScheduler:
    """Handle for the scheduler stored on ``app.state``."""

    scheduler: Any | None = None
    settings: Settings | None = None
    started: bool = False
    detail: str | None = None
    runs: int = 0
    last_result: dict[str, Any] | None = field(default=None)

    @property
    def running(self) -> bool:
        """True when APScheduler is up."""
        return bool(self.scheduler is not None and getattr(self.scheduler, "running", False))

    def jobs(self) -> int:
        """Number of scheduled jobs."""
        if self.scheduler is None:
            return 0
        try:
            return len(self.scheduler.get_jobs())
        except Exception:  # pragma: no cover - scheduler already shut down
            return 0

    def next_run_at(self) -> str | None:
        """ISO timestamp of the next interval run (``None`` when unknown)."""
        if self.scheduler is None:
            return None
        try:
            job = self.scheduler.get_job(INTERVAL_JOB_ID)
        except Exception:  # pragma: no cover - scheduler already shut down
            return None
        moment = getattr(job, "next_run_time", None)
        return moment.isoformat() if moment is not None else None

    def snapshot(self) -> dict[str, Any]:
        """Health section of ``GET /health``."""
        return {
            "enabled": bool(self.settings.update_enabled) if self.settings else False,
            "running": self.running,
            "interval_minutes": self.settings.update_interval_minutes if self.settings else 0,
            "jobs": self.jobs(),
            "next_run_at": self.next_run_at(),
            "detail": self.detail,
        }


def _startup_delay(settings: Settings) -> int:
    """Randomised startup delay so replicas do not crawl simultaneously."""
    window = max(1, min(settings.update_jitter_seconds, 600))
    rng = random.Random(settings.update_interval_minutes * 1000 + window)
    return int(window * (0.25 + rng.random() * 0.75))


def build_scheduler(
    *,
    database: Database,
    registry: SourceRegistry,
    settings: Settings,
) -> UpdateScheduler:
    """Create the APScheduler instance (not started yet)."""
    handle = UpdateScheduler(settings=settings)
    if not settings.update_enabled:
        handle.detail = "MANGAFLOW_UPDATE_ENABLED=false"
        return handle
    try:
        from apscheduler.schedulers.asyncio import AsyncIOScheduler
        from apscheduler.triggers.date import DateTrigger
        from apscheduler.triggers.interval import IntervalTrigger
    except ModuleNotFoundError:  # pragma: no cover - apscheduler is pinned
        handle.detail = "apscheduler is not installed"
        logger.warning("APScheduler is missing; the update worker stays idle")
        return handle

    async def _pass(triggered_by: str) -> None:
        """Run one pass and remember its summary for ``/health``."""
        handle.runs += 1
        try:
            result = await run_update_pass(
                database=database,
                registry=registry,
                settings=settings,
                triggered_by=triggered_by,
            )
            handle.last_result = result.as_dict()
        except Exception as exc:  # pragma: no cover - a pass must never kill the scheduler
            handle.last_result = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}
            logger.exception("scheduled update pass failed")

    scheduler = AsyncIOScheduler(
        timezone="UTC",
        job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 300},
    )
    scheduler.add_job(
        _pass,
        trigger=IntervalTrigger(
            minutes=max(1, settings.update_interval_minutes),
            jitter=max(0, settings.update_jitter_seconds),
        ),
        id=INTERVAL_JOB_ID,
        name="poll sources",
        args=["scheduler"],
        replace_existing=True,
    )
    delay = _startup_delay(settings)
    scheduler.add_job(
        _pass,
        trigger=DateTrigger(run_date=utcnow() + timedelta(seconds=delay)),
        id=STARTUP_JOB_ID,
        name="startup crawl",
        args=["startup"],
        replace_existing=True,
    )
    handle.scheduler = scheduler
    handle.detail = f"startup crawl in {delay}s; interval {settings.update_interval_minutes}m"
    return handle


async def start_scheduler(
    *,
    database: Database,
    registry: SourceRegistry,
    settings: Settings,
) -> UpdateScheduler:
    """Build and start the scheduler (no-op when updates are disabled)."""
    handle = build_scheduler(database=database, registry=registry, settings=settings)
    if handle.scheduler is None:
        return handle
    try:
        handle.scheduler.start()
        handle.started = True
        scheduler_jobs.set(handle.jobs())
        logger.info(
            "update scheduler started (interval=%dm, jobs=%d)",
            settings.update_interval_minutes,
            handle.jobs(),
        )
    except Exception as exc:  # pragma: no cover - depends on the running loop
        handle.detail = f"failed to start: {type(exc).__name__}: {exc}"
        logger.warning("could not start the update scheduler: %s", exc)
    return handle


async def stop_scheduler(handle: UpdateScheduler | None) -> None:
    """Shut the scheduler down (idempotent)."""
    if handle is None or handle.scheduler is None:
        return
    try:
        handle.scheduler.shutdown(wait=False)
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("scheduler shutdown raised: %s", exc)
    finally:
        handle.started = False
        scheduler_jobs.set(0)
