"""Update worker: crawl sources, keep ``known_*`` fresh, emit ``update_events`` (§6).

Design constraints from ``docs/CONTRACTS.md`` section 6 and D-10:

* one pass is guarded by a row in ``job_locks`` so several replicas never crawl twice;
* "new" means *absent from* ``known_titles``/``known_chapters`` - never a date
  comparison - therefore a repeated pass creates no duplicates and a skipped pass does
  not lose novelties;
* a failing source is backed off (D-11), marked ``degraded`` and **does not stop** the
  remaining sources;
* a source that does not implement ``latest``/``newTitles`` is skipped silently, not
  marked broken;
* pass counters are persisted in ``update_jobs`` and exported as metrics.

The module is deliberately scheduler-agnostic: :func:`run_update_pass` is called by
APScheduler, by ``python -m app.worker`` and by ``POST /updates/refresh``.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import socket
import time
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.core.ids import encode_global_id
from app.core.logging import get_logger
from app.core.metrics import (
    record_new_items,
    record_source_call,
    record_source_error,
    record_update_run,
    update_events_created,
    worker_last_success,
)
from app.core.timeutil import coerce_utc, utcnow
from app.db.models_v2 import (
    JobLock,
    KnownChapter,
    KnownTitle,
    SourceSetting,
    Subscription,
    UpdateEvent,
    UpdateJob,
)
from app.db.session import Database
from app.services.dedup import upsert_title
from app.services.source_net import (
    CODE_CLOUDFLARE,
    CODE_NOT_IMPLEMENTED,
    DomainGovernor,
    classify_error,
    host_of,
)
from app.sources.base import SourceAdapter
from app.sources.models import RawChapter, RawTitle
from app.sources.registry import SourceRegistry

logger = get_logger("updates")

#: Name of the global crawl lock in ``job_locks``.
UPDATE_LOCK_NAME = "updates"

#: Page size we ask adapters for (adapters may return fewer items).
CRAWL_PAGE_SIZE = 50


def worker_identity() -> str:
    """Stable identity of this process for ``job_locks.owner``."""
    return f"{socket.gethostname()}:{os.getpid()}"


# --------------------------------------------------------------------------- #
# Distributed lock (D-10).
# --------------------------------------------------------------------------- #
async def acquire_lock(
    session: AsyncSession, name: str, owner: str, ttl_seconds: int
) -> bool:
    """Try to take ``name``; ``False`` when another owner holds a live lock."""
    now = utcnow()
    existing = await session.get(JobLock, name)
    if existing is not None:
        expires = coerce_utc(existing.expires_at)
        if existing.owner != owner and expires is not None and expires > now:
            return False
        existing.owner = owner
        existing.acquired_at = now
        existing.expires_at = now + timedelta(seconds=max(1, ttl_seconds))
        await session.flush()
        return True
    session.add(
        JobLock(
            name=name,
            owner=owner,
            acquired_at=now,
            expires_at=now + timedelta(seconds=max(1, ttl_seconds)),
        )
    )
    try:
        await session.flush()
    except IntegrityError:
        # Another process inserted the row between our SELECT and INSERT.
        await session.rollback()
        return False
    return True


async def release_lock(session: AsyncSession, name: str, owner: str) -> bool:
    """Release ``name`` when this owner still holds it."""
    lock = await session.get(JobLock, name)
    if lock is None or lock.owner != owner:
        return False
    await session.delete(lock)
    await session.flush()
    return True


async def lock_holder(session: AsyncSession, name: str) -> str | None:
    """Owner of a live lock (``None`` when free or expired)."""
    lock = await session.get(JobLock, name)
    if lock is None:
        return None
    expires = coerce_utc(lock.expires_at)
    if expires is None or expires <= utcnow():
        return None
    return lock.owner


# --------------------------------------------------------------------------- #
# Results.
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class SourceOutcome:
    """Per-source counters of one pass."""

    source_id: str
    ok: bool = True
    skipped: bool = False
    error: str | None = None
    code: str | None = None
    new_titles: int = 0
    new_chapters: int = 0
    events: int = 0


@dataclass(slots=True)
class UpdateResult:
    """Outcome of one crawl pass."""

    job_id: str
    status: str
    sources_total: int = 0
    sources_ok: int = 0
    sources_failed: int = 0
    skipped_sources: list[str] = field(default_factory=list)
    new_titles: int = 0
    new_chapters: int = 0
    events: int = 0
    duration_s: float = 0.0
    error: str | None = None
    skipped_reason: str | None = None
    outcomes: list[SourceOutcome] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """JSON-friendly summary (also used by the API layer)."""
        return {
            "job_id": self.job_id,
            "status": self.status,
            "sources_total": self.sources_total,
            "sources_ok": self.sources_ok,
            "sources_failed": self.sources_failed,
            "new_titles": self.new_titles,
            "new_chapters": self.new_chapters,
            "events": self.events,
            "duration_s": round(self.duration_s, 3),
            "error": self.error,
            "skipped_reason": self.skipped_reason,
            "skipped_sources": list(self.skipped_sources),
        }


def new_job_id() -> str:
    """Fresh ``update_jobs`` id."""
    return f"upd_{uuid.uuid4().hex[:16]}"


# --------------------------------------------------------------------------- #
# Adapter support probes.
# --------------------------------------------------------------------------- #
def supports_latest(adapter: SourceAdapter) -> bool:
    """True when the adapter implements ``latest()``/``new_titles()``."""
    latest = getattr(adapter, "latest", None)
    fresh = getattr(adapter, "new_titles", None)
    return callable(latest) or callable(fresh)


def _chapter_number(chapter: RawChapter) -> float | None:
    """Chapter number as a float (``None`` when unknown)."""
    if chapter.number is None:
        return None
    try:
        return float(chapter.number)
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return None


def content_hash(chapter: RawChapter, pages: list[str] | None = None) -> str:
    """``sha256(number + language + first 3 page urls)`` (section 6.2d)."""
    payload = "|".join(
        [
            "" if chapter.number is None else str(chapter.number),
            chapter.language or "",
            *[str(url) for url in (pages or [])[:3]],
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# Pass.
# --------------------------------------------------------------------------- #
async def _create_job(
    session: AsyncSession, *, triggered_by: str, status: str = "queued"
) -> UpdateJob:
    """Insert a fresh ``update_jobs`` row."""
    job = UpdateJob(id=new_job_id(), status=status, triggered_by=triggered_by)
    session.add(job)
    await session.flush()
    return job


async def create_job(database: Database, *, triggered_by: str = "manual") -> str:
    """Create a queued job in its own transaction and return its id."""
    async with database.session() as session:
        job = await _create_job(session, triggered_by=triggered_by)
        return job.id


class _JobNotVisibleError(RuntimeError):
    """The ``update_jobs`` row exists but its transaction has not committed yet."""


async def _begin_pass(
    *,
    database: Database,
    settings: Settings,
    job_id: str | None,
    triggered_by: str,
    owner: str,
    attempts: int = 6,
) -> tuple[str, bool, str | None]:
    """Take the crawl lock and mark the job ``running``.

    Returns ``(job_id, proceed, skip_reason)``. The retry loop exists because SQLite has
    exactly one writer: a job row created by the enqueuing request (or a second replica)
    may still be inside its own transaction. Retrying with a small backoff is both
    cheaper and more portable than holding a second write transaction open here.
    """
    for attempt in range(max(1, attempts)):
        try:
            async with database.session() as session:
                job = await session.get(UpdateJob, job_id) if job_id else None
                if job is None and job_id:
                    raise _JobNotVisibleError(job_id)
                if job is None:
                    job = await _create_job(session, triggered_by=triggered_by)
                    job_id = job.id
                if not await acquire_lock(
                    session, UPDATE_LOCK_NAME, owner, settings.update_lock_ttl_seconds
                ):
                    holder = await lock_holder(session, UPDATE_LOCK_NAME)
                    job.status = "completed"
                    job.finished_at = utcnow()
                    job.error = f"skipped: another update pass is running ({holder})"
                    return job.id, False, "locked"
                job.status = "running"
                job.started_at = utcnow()
                job.error = None
                return job.id, True, None
        except (OperationalError, IntegrityError, _JobNotVisibleError) as exc:
            logger.debug(
                "update pass bootstrap retry %d (%s: %s)",
                attempt + 1,
                type(exc).__name__,
                exc,
            )
            await asyncio.sleep(0.05 * (attempt + 1))
    return job_id or "", False, "database busy"


async def run_update_pass(
    *,
    database: Database,
    registry: SourceRegistry,
    settings: Settings,
    triggered_by: str = "manual",
    job_id: str | None = None,
    adapter_ids: list[str] | None = None,
    owner: str | None = None,
    max_pages: int | None = None,
) -> UpdateResult:
    """Run exactly one crawl pass (see the module docstring)."""
    started = time.perf_counter()
    owner = owner or worker_identity()
    pages = max(1, max_pages or settings.update_max_pages)
    result = UpdateResult(job_id=job_id or "", status="queued")

    job_id, proceed, skip_reason = await _begin_pass(
        database=database,
        settings=settings,
        job_id=job_id,
        triggered_by=triggered_by,
        owner=owner,
    )
    result.job_id = job_id
    if not proceed:
        result.status = "skipped"
        result.skipped_reason = skip_reason
        logger.info("update pass skipped: %s", skip_reason)
        return result

    governor = DomainGovernor(
        concurrency=settings.update_concurrency,
        delay_ms=settings.source_request_delay_ms,
        backoff_max_seconds=settings.source_backoff_max_seconds,
        cookie_jar_enabled=settings.cf_cookie_jar_enabled,
    )

    adapters = _select_adapters(registry, adapter_ids)
    result.sources_total = len(adapters)
    subscriptions = await _load_subscriptions(database)

    try:
        for adapter in adapters:
            outcome = await _crawl_adapter(
                database=database,
                adapter=adapter,
                settings=settings,
                governor=governor,
                pages=pages,
                subscriptions=subscriptions,
            )
            result.outcomes.append(outcome)
            result.new_titles += outcome.new_titles
            result.new_chapters += outcome.new_chapters
            result.events += outcome.events
            if outcome.ok:
                result.sources_ok += 1
            else:
                result.sources_failed += 1
            record_new_items(
                adapter.id, titles=outcome.new_titles, chapters=outcome.new_chapters
            )
    except Exception as exc:  # pragma: no cover - defensive: a pass must never crash
        result.error = f"{type(exc).__name__}: {exc}"
        logger.exception("update pass %s crashed", result.job_id)

    result.duration_s = time.perf_counter() - started
    result.status = "failed" if result.error else "completed"
    if result.sources_total and result.sources_ok == 0 and not result.error:
        result.status = "failed"
        result.error = "all sources failed"

    async with database.session() as session:
        job = await session.get(UpdateJob, result.job_id)
        if job is not None:
            job.status = result.status
            job.finished_at = utcnow()
            job.sources_total = result.sources_total
            job.sources_ok = result.sources_ok
            job.sources_failed = result.sources_failed
            job.new_titles = result.new_titles
            job.new_chapters = result.new_chapters
            job.error = result.error
        await release_lock(session, UPDATE_LOCK_NAME, owner)

    record_update_run(result.status, result.duration_s)
    if result.status == "completed":
        worker_last_success.set(time.time())
    logger.info(
        "update pass %s finished: status=%s sources=%d/%d new_titles=%d new_chapters=%d "
        "events=%d in %.2fs",
        result.job_id,
        result.status,
        result.sources_ok,
        result.sources_total,
        result.new_titles,
        result.new_chapters,
        result.events,
        result.duration_s,
    )
    return result


def _select_adapters(
    registry: SourceRegistry, adapter_ids: list[str] | None
) -> list[SourceAdapter]:
    """Enabled adapters that can actually report novelties."""
    if adapter_ids:
        chosen = [registry.get(source_id) for source_id in adapter_ids]
    else:
        chosen = registry.enabled()
    return [adapter for adapter in chosen if supports_latest(adapter)]


async def _load_subscriptions(database: Database) -> dict[str, list[Subscription]]:
    """All subscriptions, grouped by title id (read once per pass)."""
    async with database.session() as session:
        rows = list((await session.scalars(select(Subscription))).all())
    grouped: dict[str, list[Subscription]] = {}
    for row in rows:
        grouped.setdefault(row.title_id, []).append(row)
    return grouped


async def _crawl_adapter(
    *,
    database: Database,
    adapter: SourceAdapter,
    settings: Settings,
    governor: DomainGovernor,
    pages: int,
    subscriptions: dict[str, list[Subscription]],
) -> SourceOutcome:
    """Crawl one adapter; exceptions never escape (D-11 isolation)."""
    outcome = SourceOutcome(source_id=adapter.id)
    host = host_of(getattr(adapter, "homepage", None) or "")
    remaining = governor.pause_remaining(host) if host else 0.0
    if remaining > 0:
        outcome.skipped = True
        outcome.ok = True
        outcome.code = CODE_CLOUDFLARE
        outcome.error = f"domain {host} is paused for {int(remaining)}s"
        logger.info("source %s skipped: %s", adapter.id, outcome.error)
        return outcome

    async with database.session() as session:
        setting = await session.get(SourceSetting, adapter.id)
        if setting is not None and not setting.enabled:
            outcome.skipped = True
            outcome.ok = True
            outcome.error = "disabled in source_settings"
            return outcome

    try:
        for page in range(1, pages + 1):
            fresh = await _call(adapter, "new_titles", page, governor, host=host)
            if fresh is None:
                break
            await _ingest_titles(
                database=database,
                adapter=adapter,
                settings=settings,
                titles=fresh,
                subscriptions=subscriptions,
                outcome=outcome,
            )
            if len(fresh) < CRAWL_PAGE_SIZE:
                break
        for page in range(1, pages + 1):
            updated = await _call(adapter, "latest", page, governor, host=host)
            if updated is None:
                break
            await _ingest_titles(
                database=database,
                adapter=adapter,
                settings=settings,
                titles=updated,
                subscriptions=subscriptions,
                outcome=outcome,
            )
            if len(updated) < CRAWL_PAGE_SIZE:
                break
    except NotImplementedError:
        outcome.skipped = True
        outcome.error = "adapter does not implement latest/newTitles"
        outcome.code = CODE_NOT_IMPLEMENTED
        logger.debug("source %s does not support crawling", adapter.id)
        return outcome
    except Exception as exc:
        code = classify_error(exc)
        outcome.ok = False
        outcome.code = code
        outcome.error = f"{type(exc).__name__}: {exc}"
        record_source_error(adapter.id, code)
        record_source_call(adapter.id, ok=False)
        delay = governor.record_failure(host, code=code)
        await _mark_source(
            database,
            adapter.id,
            healthy=False,
            error=outcome.error,
            degraded_until=governor.degraded_until(host),
        )
        logger.warning(
            "source %s failed (%s: %s), continuing with the other sources; backoff %.1fs",
            adapter.id,
            code,
            exc,
            delay,
        )
        logger.debug("source %s failure traceback", adapter.id, exc_info=True)
        return outcome

    record_source_call(adapter.id, ok=True)
    governor.record_success(host)
    await _mark_source(database, adapter.id, healthy=True, error=None, degraded_until=None)
    return outcome


async def _call(
    adapter: SourceAdapter,
    method: str,
    page: int,
    governor: DomainGovernor,
    *,
    host: str,
) -> list[RawTitle] | None:
    """Call ``latest``/``new_titles`` honouring the per-domain limiter."""
    func = getattr(adapter, method, None)
    if not callable(func):
        raise NotImplementedError(f"{adapter.id}.{method} is not implemented")
    async with governor.limit(host or adapter.id):
        try:
            items = await func(page)
        except NotImplementedError:
            raise
    return list(items or [])


async def _ingest_titles(
    *,
    database: Database,
    adapter: SourceAdapter,
    settings: Settings,
    titles: list[RawTitle],
    subscriptions: dict[str, list[Subscription]],
    outcome: SourceOutcome,
) -> None:
    """Upsert titles, dedup them and record chapter/event novelties."""
    if not titles:
        return
    async with database.session() as session:
        for raw in titles:
            raw.source_id = raw.source_id or adapter.id
            result = await upsert_title(
                session, raw, settings=settings, performed_by=f"update:{adapter.id}"
            )
            if result.created:
                outcome.new_titles += 1
            title_id = result.title.id
            subscribers = subscriptions.get(title_id) or subscriptions.get(
                encode_global_id(raw.source_id, raw.native_id), []
            )
            if subscribers:
                chapters = await _ingest_chapters(
                    session, adapter, raw, title_id, settings=settings
                )
                for chapter in chapters:
                    if not chapter.is_new:
                        continue
                    outcome.new_chapters += 1
                    chapter_global_id = encode_global_id(
                        chapter.row.source_id, chapter.row.native_id
                    )
                    for subscription in subscribers:
                        if subscription.notify_mode == "muted":
                            continue
                        if not _matches_filter(chapter.row, subscription):
                            continue
                        session.add(
                            UpdateEvent(
                                id=f"uev_{uuid.uuid4().hex[:16]}",
                                profile_id=subscription.profile_id,
                                kind="chapter",
                                title_id=title_id,
                                chapter_id=chapter_global_id,
                                payload={
                                    "title_name": raw.title,
                                    "cover_url": raw.cover_url,
                                    "chapter_number": chapter.row.number,
                                    "chapter_title": chapter.raw.title,
                                    "source_id": chapter.row.source_id,
                                },
                                detected_at=utcnow(),
                                notified=False,
                            )
                        )
                        outcome.events += 1
                        update_events_created.inc()
            elif result.created:
                session.add(
                    UpdateEvent(
                        id=f"uev_{uuid.uuid4().hex[:16]}",
                        profile_id=None,
                        kind="title",
                        title_id=title_id,
                        chapter_id=None,
                        payload={
                            "title_name": raw.title,
                            "cover_url": raw.cover_url,
                            "source_id": raw.source_id,
                        },
                        detected_at=utcnow(),
                        notified=False,
                    )
                )
                outcome.events += 1
                update_events_created.inc()


def _matches_filter(chapter: Any, subscription: Subscription) -> bool:
    """Apply ``chapters_filter`` of a subscription to one chapter."""
    filters = subscription.chapters_filter or {}
    minimum = filters.get("min_number")
    if minimum is not None:
        try:
            if chapter.number is None or float(chapter.number) < float(minimum):
                return False
        except (TypeError, ValueError):  # pragma: no cover - defensive
            return False
    language = filters.get("language")
    return not (
        language and (chapter.language or "").casefold() != str(language).casefold()
    )


@dataclass(slots=True)
class ChapterIngest:
    """One chapter upserted into ``known_chapters`` (with its adapter payload)."""

    row: KnownChapter
    raw: RawChapter
    is_new: bool


async def _ingest_chapters(
    session: AsyncSession,
    adapter: SourceAdapter,
    raw: RawTitle,
    title_id: str,
    *,
    settings: Settings,
) -> list[ChapterIngest]:
    """Upsert ``known_chapters`` for one title; returns the ingested chapters."""
    from app.db.models_v2 import Chapter  # local import keeps the module import light

    listing = await adapter.get_chapters(raw.native_id, page=1, page_size=200)
    results: list[ChapterIngest] = []
    for item in listing.items:
        global_id = encode_global_id(item.source_id or adapter.id, item.native_id)
        pages: list[str] = []
        known = await session.get(KnownChapter, (item.source_id or adapter.id, item.native_id))
        is_new = known is None
        if is_new:
            try:
                page_items = await adapter.get_pages(item.native_id)
                pages = [page.url for page in page_items]
            except (AppError, NotImplementedError) as exc:
                logger.debug("pages unavailable for %s: %s", global_id, exc)
        digest = content_hash(item, pages)
        now = utcnow()
        if known is None:
            known = KnownChapter(
                source_id=item.source_id or adapter.id,
                native_id=item.native_id,
                title_id=title_id,
                number=_chapter_number(item),
                language=item.language,
                content_hash=digest,
                first_seen_at=now,
                is_new=True,
            )
            session.add(known)
            if await session.get(Chapter, global_id) is None:
                session.add(
                    Chapter(
                        id=global_id,
                        title_id=title_id,
                        source_id=item.source_id or adapter.id,
                        native_id=item.native_id,
                        number=_chapter_number(item),
                        volume=item.volume,
                        title=item.title,
                        language=item.language,
                        pages_count=item.pages_count,
                        published_at=coerce_utc(item.published_at),
                        uploader=item.uploader,
                        page_list=list(pages),
                        fetched_at=now,
                    )
                )
        else:
            # ``first_seen_at`` and ``is_new`` are never rewritten (section 6).
            number = _chapter_number(item)
            known.number = known.number if number is None else number
            known.language = item.language or known.language
            known.content_hash = digest or known.content_hash
            known.title_id = title_id
        results.append(ChapterIngest(row=known, raw=item, is_new=is_new))
    await session.flush()
    return results


async def _mark_source(
    database: Database,
    source_id: str,
    *,
    healthy: bool,
    error: str | None,
    degraded_until: Any,
) -> None:
    """Update ``source_settings`` health bookkeeping for a source."""
    async with database.session() as session:
        setting = await session.get(SourceSetting, source_id)
        if setting is None:
            setting = SourceSetting(
                source_id=source_id,
                enabled=True,
                config={},
                updated_at=utcnow(),
            )
            session.add(setting)
        setting.healthy = healthy
        setting.last_error = error
        setting.last_checked_at = utcnow()
        setting.degraded_until = degraded_until
        setting.updated_at = utcnow()


# --------------------------------------------------------------------------- #
# Read-side helpers used by the API.
# --------------------------------------------------------------------------- #
async def job_snapshot(session: AsyncSession, job_id: str) -> UpdateJob | None:
    """Load one ``update_jobs`` row."""
    return await session.get(UpdateJob, job_id)


async def latest_job(session: AsyncSession) -> UpdateJob | None:
    """Most recent ``update_jobs`` row (``None`` when the worker never ran)."""
    return await session.scalar(
        select(UpdateJob).order_by(UpdateJob.started_at.desc().nullslast()).limit(1)
    )


async def knowledge_counts(session: AsyncSession) -> tuple[int, int]:
    """``(known_titles, known_chapters)`` row counts."""
    titles = await session.scalar(select(func.count()).select_from(KnownTitle)) or 0
    chapters = await session.scalar(select(func.count()).select_from(KnownChapter)) or 0
    return int(titles), int(chapters)


async def run_pass_in_background(
    *,
    database: Database,
    registry: SourceRegistry,
    settings: Settings,
    triggered_by: str,
    job_id: str | None = None,
) -> asyncio.Task[UpdateResult]:
    """Schedule a pass as an asyncio task (``POST /updates/refresh``)."""
    return asyncio.create_task(
        run_update_pass(
            database=database,
            registry=registry,
            settings=settings,
            triggered_by=triggered_by,
            job_id=job_id,
        )
    )
