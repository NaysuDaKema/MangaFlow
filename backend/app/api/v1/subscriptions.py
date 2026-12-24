"""Subscriptions and the update feed (``docs/CONTRACTS.md`` section 1.6).

* ``/subscriptions`` CRUD with ``notify_mode`` and ``chapters_filter``;
* ``/updates`` - the feed built from ``update_events``;
* ``/updates/refresh`` - an asynchronous crawl (``update_jobs`` row + background task);
* ``/updates/jobs/{job_id}`` - progress of that crawl;
* ``/updates/ack`` - mark entries as delivered.

The endpoints own no crawling logic: they call :mod:`app.services.updates`.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import ActiveProfileDep, DatabaseDep, RegistryDep, SessionDep, SettingsDep
from app.core.errors import ConflictError, NotFoundError
from app.core.logging import get_logger
from app.core.timeutil import iso_ms, utcnow
from app.db.models_v2 import Subscription as SubscriptionRow
from app.db.models_v2 import Title, UpdateEvent, UpdateJob
from app.schemas.common import OkResponse
from app.schemas.updates import (
    AckRequest,
    AckResponse,
    ChaptersFilter,
    RefreshResponse,
    SubscriptionCreate,
    SubscriptionList,
    SubscriptionModel,
    SubscriptionPatch,
    UpdateEntry,
    UpdateFeed,
    UpdateJobStatus,
)
from app.services.sync import ensure_local_user
from app.services.updates import new_job_id, run_pass_in_background

logger = get_logger("api.updates")

router = APIRouter(tags=["updates"])

MAX_PAGE_SIZE = 100


def _filter_payload(filters: ChaptersFilter | None) -> dict[str, object]:
    """Normalise a ``chapters_filter`` body into the stored JSON object."""
    source = filters or ChaptersFilter()
    return {
        "min_number": source.min_number,
        "language": source.language,
        "skip_fillers": bool(source.skip_fillers),
    }


async def _title_meta(session: AsyncSession, title_id: str) -> tuple[str | None, str | None]:
    """``(title_name, cover_url)`` for a title id, from the canonical catalog."""
    row = await session.get(Title, title_id)
    if row is None:
        return None, None
    return row.title, row.cover_url


async def _unread_counts(session: AsyncSession, profile_id: str) -> dict[str, int]:
    """Unacknowledged chapter events per title for one profile."""
    rows = await session.execute(
        select(UpdateEvent.title_id, func.count())
        .where(
            UpdateEvent.profile_id == profile_id,
            UpdateEvent.acknowledged_at.is_(None),
        )
        .group_by(UpdateEvent.title_id)
    )
    return {title_id: int(count) for title_id, count in rows.all()}


async def _to_model(
    session: AsyncSession, row: SubscriptionRow, unread: int
) -> SubscriptionModel:
    """Serialise a subscription row (section 2.5)."""
    name, cover = await _title_meta(session, row.title_id)
    return SubscriptionModel(
        title_id=row.title_id,
        title_name=name,
        cover_url=cover,
        created_at=iso_ms(row.created_at),
        notify_mode=row.notify_mode,  # type: ignore[arg-type]
        chapters_filter=dict(row.chapters_filter or {}),
        last_notified_at=iso_ms(row.last_notified_at),
        unread_count=unread,
    )


@router.get("/subscriptions", response_model=SubscriptionList, summary="List subscriptions")
async def list_subscriptions(
    session: SessionDep, profile: ActiveProfileDep
) -> SubscriptionList:
    """Every title the profile follows."""
    await ensure_local_user(session, profile.id, device_id=profile.device_hash)
    rows = list(
        (
            await session.scalars(
                select(SubscriptionRow)
                .where(SubscriptionRow.profile_id == profile.id)
                .order_by(SubscriptionRow.created_at.desc())
            )
        ).all()
    )
    unread = await _unread_counts(session, profile.id)
    return SubscriptionList(
        items=[await _to_model(session, row, unread.get(row.title_id, 0)) for row in rows]
    )


@router.post(
    "/subscriptions",
    response_model=SubscriptionModel,
    status_code=status.HTTP_201_CREATED,
    summary="Subscribe to a title",
)
async def create_subscription(
    payload: SubscriptionCreate, session: SessionDep, profile: ActiveProfileDep
) -> SubscriptionModel:
    """Follow a title; re-subscribing just updates the settings."""
    if not payload.title_id:
        raise NotFoundError("title_id must not be empty")
    await ensure_local_user(session, profile.id, device_id=profile.device_hash)
    row = await session.get(SubscriptionRow, (profile.id, payload.title_id))
    if row is None:
        row = SubscriptionRow(
            profile_id=profile.id,
            title_id=payload.title_id,
            notify_mode=payload.notify_mode,
            chapters_filter=_filter_payload(payload.chapters_filter),
            created_at=utcnow(),
        )
        session.add(row)
    else:
        row.notify_mode = payload.notify_mode
        if payload.chapters_filter is not None:
            row.chapters_filter = _filter_payload(payload.chapters_filter)
    await session.flush()
    logger.info("profile %s subscribed to %s", profile.id, payload.title_id)
    unread = await _unread_counts(session, profile.id)
    return await _to_model(session, row, unread.get(row.title_id, 0))


@router.patch(
    "/subscriptions/{title_id}",
    response_model=SubscriptionModel,
    summary="Update subscription settings",
)
async def patch_subscription(
    title_id: str,
    payload: SubscriptionPatch,
    session: SessionDep,
    profile: ActiveProfileDep,
) -> SubscriptionModel:
    """Change ``notify_mode`` and/or the chapter filter of one subscription."""
    await ensure_local_user(session, profile.id, device_id=profile.device_hash)
    row = await session.get(SubscriptionRow, (profile.id, title_id))
    if row is None:
        raise NotFoundError(f"Not subscribed to {title_id}")
    if payload.notify_mode is not None:
        row.notify_mode = payload.notify_mode
    if payload.chapters_filter is not None:
        row.chapters_filter = _filter_payload(payload.chapters_filter)
    await session.flush()
    unread = await _unread_counts(session, profile.id)
    return await _to_model(session, row, unread.get(row.title_id, 0))


@router.delete(
    "/subscriptions/{title_id}", response_model=OkResponse, summary="Unsubscribe"
)
async def delete_subscription(
    title_id: str, session: SessionDep, profile: ActiveProfileDep
) -> OkResponse:
    """Stop following a title."""
    row = await session.get(SubscriptionRow, (profile.id, title_id))
    if row is not None:
        await session.delete(row)
        await session.flush()
    return OkResponse(ok=True)


@router.get("/updates", response_model=UpdateFeed, summary="Update feed")
async def list_updates(
    session: SessionDep,
    profile: ActiveProfileDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 24,
    kind: Annotated[str | None, Query(description="chapter|title")] = None,
    unread_only: Annotated[bool, Query(description="Only unacknowledged entries")] = False,
) -> UpdateFeed:
    """New chapters of subscribed titles plus newly seen titles (section 2.4)."""
    condition = or_(
        UpdateEvent.profile_id == profile.id, UpdateEvent.profile_id.is_(None)
    )
    if kind in {"chapter", "title"}:
        condition = condition & (UpdateEvent.kind == kind)
    if unread_only:
        condition = condition & UpdateEvent.acknowledged_at.is_(None)

    total = int(
        await session.scalar(
            select(func.count()).select_from(UpdateEvent).where(condition)
        )
        or 0
    )
    rows = list(
        (
            await session.scalars(
                select(UpdateEvent)
                .where(condition)
                .order_by(UpdateEvent.detected_at.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).all()
    )
    items: list[UpdateEntry] = []
    for row in rows:
        payload = dict(row.payload or {})
        items.append(
            UpdateEntry(
                id=row.id,
                kind="chapter" if row.kind == "chapter" else "title",
                title_id=row.title_id,
                title_name=payload.get("title_name"),
                cover_url=payload.get("cover_url"),
                chapter_id=row.chapter_id,
                chapter_number=payload.get("chapter_number"),
                chapter_title=payload.get("chapter_title"),
                source_id=payload.get("source_id"),
                detected_at=iso_ms(row.detected_at),
                notified=bool(row.notified),
            )
        )
    return UpdateFeed(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        has_more=page * page_size < total,
    )


@router.post(
    "/updates/refresh",
    response_model=RefreshResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Trigger a source crawl",
)
async def refresh_updates(
    request: Request,
    session: SessionDep,
    database: DatabaseDep,
    registry: RegistryDep,
    settings: SettingsDep,
    profile: ActiveProfileDep,
) -> RefreshResponse:
    """Start a crawl in the background and return its ``update_jobs`` id."""
    if not settings.update_enabled:
        raise ConflictError("The update worker is disabled (MANGAFLOW_UPDATE_ENABLED)")
    # The job row is created in the *request* session on purpose: opening a second write
    # transaction while this one is open deadlocks SQLite (single writer). The worker
    # waits for the commit before it touches the row.
    triggered_by = f"api:{profile.id}"
    job = UpdateJob(id=new_job_id(), status="queued", triggered_by=triggered_by)
    session.add(job)
    await session.flush()
    job_id = job.id
    task = await run_pass_in_background(
        database=database,
        registry=registry,
        settings=settings,
        triggered_by=triggered_by,
        job_id=job_id,
    )
    # Keep a strong reference so the task is not garbage collected mid-flight.
    tasks = getattr(request.app.state, "update_tasks", None)
    if tasks is None:
        tasks = set()
        request.app.state.update_tasks = tasks
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return RefreshResponse(job_id=job_id, status="queued")


@router.get(
    "/updates/jobs/{job_id}", response_model=UpdateJobStatus, summary="Crawl job status"
)
async def update_job(job_id: str, session: SessionDep) -> UpdateJobStatus:
    """Status and counters of one ``update_jobs`` row."""
    row = await session.get(UpdateJob, job_id)
    if row is None:
        raise NotFoundError(f"Unknown update job: {job_id}")
    return UpdateJobStatus(
        id=row.id,
        status=row.status,  # type: ignore[arg-type]
        started_at=iso_ms(row.started_at),
        finished_at=iso_ms(row.finished_at),
        sources_total=row.sources_total,
        sources_ok=row.sources_ok,
        sources_failed=row.sources_failed,
        new_titles=row.new_titles,
        new_chapters=row.new_chapters,
        error=row.error,
        triggered_by=row.triggered_by,
    )


@router.post("/updates/ack", response_model=AckResponse, summary="Acknowledge updates")
async def ack_updates(
    payload: AckRequest, session: SessionDep, profile: ActiveProfileDep
) -> AckResponse:
    """Mark feed entries as delivered (``ids`` or ``all``)."""
    condition = or_(
        UpdateEvent.profile_id == profile.id, UpdateEvent.profile_id.is_(None)
    )
    if not payload.all:
        if not payload.ids:
            return AckResponse(acknowledged=0)
        condition = condition & UpdateEvent.id.in_(payload.ids)
    rows = list((await session.scalars(select(UpdateEvent).where(condition))).all())
    now = utcnow()
    for row in rows:
        row.acknowledged_at = now
        row.notified = True
    await session.flush()
    logger.info("profile %s acknowledged %d update(s)", profile.id, len(rows))
    return AckResponse(acknowledged=len(rows))
