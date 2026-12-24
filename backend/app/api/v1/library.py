"""Library endpoints: favorites, history, bookmarks, downloads and the per-series
reader settings (``docs/API.md`` section 8, ``docs/CONTRACTS.md`` section 2.7)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Query
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    ActiveProfileDep,
    RegistryDep,
    SessionDep,
    TranslationStoreDep,
    load_chapter_flags,
)
from app.core.errors import AppError
from app.core.ids import decode_global_id
from app.db.base import utcnow
from app.db.models import Bookmark, Download, Favorite, HistoryEntry
from app.db.models_v2 import ReaderSettings
from app.schemas.catalog import CatalogPage, TitleCard
from app.schemas.chapters import Chapter
from app.schemas.common import ClearedResponse, OkResponse, iso_z
from app.schemas.library import (
    BookmarkList,
    BookmarkToggleResponse,
    ChapterIdRequest,
    DownloadItem,
    DownloadList,
    DownloadRequest,
    FavoriteToggleResponse,
    HistoryPage,
    ProgressRequest,
    TitleIdRequest,
)
from app.schemas.library import (
    HistoryEntry as HistoryEntrySchema,
)
from app.schemas.reader import ReaderSettingsPerSeries, ReaderSettingsUpdate
from app.services.sync import ensure_local_user
from app.sources.registry import chapter_source, title_source

logger = logging.getLogger("mangaflow.api.library")

router = APIRouter(tags=["library"])

#: Client spec section 8: local history is capped, keep the mirror consistent.
HISTORY_LIMIT = 500


def _title_card_from_snapshot(snapshot: dict[str, object], *, is_favorite: bool) -> TitleCard:
    """Rebuild a :class:`TitleCard` from a stored snapshot."""
    data = dict(snapshot or {})
    data["is_favorite"] = is_favorite
    return TitleCard(**data)  # type: ignore[arg-type]


def _compute_progress(page: int, pages_count: int | None) -> float | None:
    """Fraction read, or ``None`` when the page count is unknown."""
    if not pages_count or pages_count <= 0:
        return None
    return round(min(1.0, max(0.0, page / pages_count)), 4)


async def _trim_history(session: AsyncSession, profile_id: str) -> None:
    """Keep only the newest ``HISTORY_LIMIT`` history rows of a profile."""
    stale_ids = (
        await session.scalars(
            select(HistoryEntry.id)
            .where(HistoryEntry.profile_id == profile_id)
            .order_by(HistoryEntry.updated_at.desc())
            .offset(HISTORY_LIMIT)
        )
    ).all()
    if stale_ids:
        await session.execute(
            delete(HistoryEntry).where(HistoryEntry.id.in_(list(stale_ids)))
        )


# --------------------------------------------------------------------- favorites
@router.get("/library/favorites", response_model=CatalogPage, summary="Favorites")
async def list_favorites(
    session: SessionDep,
    profile: ActiveProfileDep,
    store: TranslationStoreDep,
    page: int = Query(1, ge=1),
    page_size: int = Query(24, ge=1, le=100),
) -> CatalogPage:
    """Paginated favorites, newest first, served from stored snapshots."""
    total = int(
        await session.scalar(
            select(func.count())
            .select_from(Favorite)
            .where(Favorite.profile_id == profile.id)
        )
        or 0
    )
    rows = list(
        (
            await session.scalars(
                select(Favorite)
                .where(Favorite.profile_id == profile.id)
                .order_by(Favorite.updated_at.desc())
                .limit(page_size)
                .offset((page - 1) * page_size)
            )
        ).all()
    )
    statuses = await store.status_for_titles([row.title_id for row in rows])
    items: list[TitleCard] = []
    for row in rows:
        card = _title_card_from_snapshot(row.snapshot or {}, is_favorite=True)
        card.translation_status = statuses.get(  # type: ignore[assignment]
            row.title_id, card.translation_status
        )
        items.append(card)
    return CatalogPage(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        has_more=page * page_size < total,
    )


@router.post(
    "/library/favorites", response_model=FavoriteToggleResponse, summary="Add a favorite"
)
async def add_favorite(
    payload: TitleIdRequest,
    registry: RegistryDep,
    session: SessionDep,
    profile: ActiveProfileDep,
) -> FavoriteToggleResponse:
    """Fetch the title once and store a snapshot for offline reads."""
    title_id = payload.title_id.strip()
    source_id, native_id = decode_global_id(title_id)
    existing = await session.scalar(
        select(Favorite).where(
            Favorite.profile_id == profile.id, Favorite.title_id == title_id
        )
    )
    if existing is None:
        adapter = registry.resolve(source_id)
        raw = await registry.execute(source_id, title_source, native_id)
        card = TitleCard.from_raw(raw, source_name=adapter.name, is_favorite=True)
        session.add(
            Favorite(
                profile_id=profile.id,
                title_id=title_id,
                source_id=source_id,
                snapshot=card.model_dump(),
            )
        )
        await session.flush()
    return FavoriteToggleResponse(ok=True, is_favorite=True)


@router.delete(
    "/library/favorites/{title_id}",
    response_model=FavoriteToggleResponse,
    summary="Remove a favorite",
)
async def remove_favorite(
    title_id: str, session: SessionDep, profile: ActiveProfileDep
) -> FavoriteToggleResponse:
    """Idempotent removal."""
    await session.execute(
        delete(Favorite).where(
            Favorite.profile_id == profile.id, Favorite.title_id == title_id
        )
    )
    return FavoriteToggleResponse(ok=True, is_favorite=False)


# ----------------------------------------------------------------------- history
@router.get("/library/history", response_model=HistoryPage, summary="Reading history")
async def list_history(
    session: SessionDep,
    profile: ActiveProfileDep,
    page: int = Query(1, ge=1),
    page_size: int = Query(24, ge=1, le=100),
) -> HistoryPage:
    """History entries, newest first."""
    total = int(
        await session.scalar(
            select(func.count())
            .select_from(HistoryEntry)
            .where(HistoryEntry.profile_id == profile.id)
        )
        or 0
    )
    rows = list(
        (
            await session.scalars(
                select(HistoryEntry)
                .where(HistoryEntry.profile_id == profile.id)
                .order_by(HistoryEntry.updated_at.desc())
                .limit(page_size)
                .offset((page - 1) * page_size)
            )
        ).all()
    )
    items = [
        HistoryEntrySchema(
            title_id=row.title_id,
            chapter_id=row.chapter_id,
            title_name=row.title_name,
            cover_url=row.cover_url,
            chapter_number=row.chapter_number,
            page=row.page,
            pages_count=row.pages_count,
            progress=row.progress,
            updated_at=iso_z(row.updated_at),
        )
        for row in rows
    ]
    return HistoryPage(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        has_more=page * page_size < total,
    )


@router.post("/library/progress", response_model=OkResponse, summary="Save reading progress")
async def save_progress(
    payload: ProgressRequest,
    registry: RegistryDep,
    session: SessionDep,
    profile: ActiveProfileDep,
) -> OkResponse:
    """Upsert progress for a title (the client debounces this call)."""
    title_id = payload.title_id.strip()
    source_id, native_id = decode_global_id(title_id)
    row = await session.scalar(
        select(HistoryEntry).where(
            HistoryEntry.profile_id == profile.id, HistoryEntry.title_id == title_id
        )
    )
    if row is None:
        row = HistoryEntry(profile_id=profile.id, title_id=title_id, page=0)
        session.add(row)
    if payload.chapter_id:
        row.chapter_id = payload.chapter_id
    row.page = max(0, int(payload.page or 0))
    if payload.pages_count is not None:
        row.pages_count = max(0, int(payload.pages_count))
    row.progress = _compute_progress(row.page, row.pages_count)
    if not row.title_name or not row.cover_url:
        try:
            raw = await registry.execute(source_id, title_source, native_id)
            row.title_name = row.title_name or raw.title
            row.cover_url = row.cover_url or raw.cover_url
        except AppError as exc:
            logger.debug("could not enrich history entry %s: %s", title_id, exc)
    await session.flush()
    await _trim_history(session, profile.id)
    return OkResponse(ok=True)


@router.delete("/library/history/{title_id}", response_model=OkResponse, summary="Delete one entry")
async def delete_history_entry(
    title_id: str, session: SessionDep, profile: ActiveProfileDep
) -> OkResponse:
    """Remove one title from history."""
    await session.execute(
        delete(HistoryEntry).where(
            HistoryEntry.profile_id == profile.id, HistoryEntry.title_id == title_id
        )
    )
    return OkResponse(ok=True)


@router.delete("/library/history", response_model=ClearedResponse, summary="Clear history")
async def clear_history(
    session: SessionDep, profile: ActiveProfileDep
) -> ClearedResponse:
    """Remove every history entry of this profile."""
    result = await session.execute(
        delete(HistoryEntry).where(HistoryEntry.profile_id == profile.id)
    )
    return ClearedResponse(cleared=int(result.rowcount or 0))


# --------------------------------------------------------------------- bookmarks
@router.get("/library/bookmarks", response_model=BookmarkList, summary="Bookmarked chapters")
async def list_bookmarks(
    session: SessionDep, profile: ActiveProfileDep
) -> BookmarkList:
    """Bookmarked chapters, newest first, from stored snapshots."""
    rows = list(
        (
            await session.scalars(
                select(Bookmark)
                .where(Bookmark.profile_id == profile.id)
                .order_by(Bookmark.updated_at.desc())
            )
        ).all()
    )
    flags = await load_chapter_flags(
        session,
        profile,
        title_id=None,
        chapter_ids=[row.chapter_id for row in rows],
    )
    items: list[Chapter] = []
    for row in rows:
        if not (row.snapshot or {}).get("id"):
            continue
        items.append(
            Chapter.from_snapshot(
                row.snapshot,
                is_bookmarked=True,
                is_downloaded=row.chapter_id in flags.downloaded,
            )
        )
    return BookmarkList(items=items)


@router.post(
    "/library/bookmarks", response_model=BookmarkToggleResponse, summary="Bookmark a chapter"
)
async def add_bookmark(
    payload: ChapterIdRequest,
    registry: RegistryDep,
    session: SessionDep,
    profile: ActiveProfileDep,
) -> BookmarkToggleResponse:
    """Fetch the chapter once and store a snapshot."""
    chapter_id = payload.chapter_id.strip()
    source_id, native_id = decode_global_id(chapter_id)
    existing = await session.scalar(
        select(Bookmark).where(
            Bookmark.profile_id == profile.id, Bookmark.chapter_id == chapter_id
        )
    )
    if existing is None:
        raw = await registry.execute(source_id, chapter_source, native_id)
        chapter = Chapter.from_raw(raw, is_bookmarked=True)
        session.add(
            Bookmark(
                profile_id=profile.id,
                chapter_id=chapter_id,
                title_id=chapter.title_id,
                snapshot=chapter.model_dump(),
            )
        )
        await session.flush()
    return BookmarkToggleResponse(ok=True, is_bookmarked=True)


@router.delete(
    "/library/bookmarks/{chapter_id}",
    response_model=BookmarkToggleResponse,
    summary="Remove a bookmark",
)
async def remove_bookmark(
    chapter_id: str, session: SessionDep, profile: ActiveProfileDep
) -> BookmarkToggleResponse:
    """Idempotent removal."""
    await session.execute(
        delete(Bookmark).where(
            Bookmark.profile_id == profile.id, Bookmark.chapter_id == chapter_id
        )
    )
    return BookmarkToggleResponse(ok=True, is_bookmarked=False)


# --------------------------------------------------------------------- downloads
@router.get("/library/downloads", response_model=DownloadList, summary="Offline chapters")
async def list_downloads(session: SessionDep, profile: ActiveProfileDep) -> DownloadList:
    """Manifest of chapters the client reported as stored offline."""
    rows = list(
        (
            await session.scalars(
                select(Download)
                .where(Download.profile_id == profile.id)
                .order_by(Download.cached_at.desc())
            )
        ).all()
    )
    return DownloadList(
        items=[
            DownloadItem(
                chapter_id=row.chapter_id,
                title_id=row.title_id,
                title_name=row.title_name,
                chapter_number=row.chapter_number,
                pages_count=row.pages_count,
                cached_at=iso_z(row.cached_at),
            )
            for row in rows
        ]
    )


@router.post("/library/downloads", response_model=OkResponse, summary="Record an offline chapter")
async def add_download(
    payload: DownloadRequest, session: SessionDep, profile: ActiveProfileDep
) -> OkResponse:
    """Upsert one offline chapter entry."""
    chapter_id = payload.chapter_id.strip()
    decode_global_id(chapter_id)
    row = await session.scalar(
        select(Download).where(
            Download.profile_id == profile.id, Download.chapter_id == chapter_id
        )
    )
    if row is None:
        row = Download(profile_id=profile.id, chapter_id=chapter_id, cached_at=utcnow())
        session.add(row)
    row.title_id = payload.title_id or row.title_id
    row.title_name = payload.title_name or row.title_name
    row.chapter_number = (
        payload.chapter_number if payload.chapter_number is not None else row.chapter_number
    )
    row.pages_count = payload.pages_count if payload.pages_count is not None else row.pages_count
    row.cached_at = utcnow()
    await session.flush()
    return OkResponse(ok=True)


@router.delete(
    "/library/downloads/{chapter_id}",
    response_model=OkResponse,
    summary="Forget an offline chapter",
)
async def remove_download(
    chapter_id: str, session: SessionDep, profile: ActiveProfileDep
) -> OkResponse:
    """Remove one offline chapter entry."""
    await session.execute(
        delete(Download).where(
            Download.profile_id == profile.id, Download.chapter_id == chapter_id
        )
    )
    return OkResponse(ok=True)


def _reader_settings_model(title_id: str, row: ReaderSettings | None) -> ReaderSettingsPerSeries:
    """Serialise per-series settings; a missing row means "inherit everything"."""
    if row is None:
        return ReaderSettingsPerSeries(title_id=title_id)
    return ReaderSettingsPerSeries(
        title_id=row.title_id,
        mode=row.mode,  # type: ignore[arg-type]
        fit=row.fit,  # type: ignore[arg-type]
        brightness=row.brightness,
        rtl=row.rtl,
        preload_count=row.preload_count,
        updated_at=iso_z(row.updated_at),
    )


@router.get(
    "/library/settings/per-series/{title_id}",
    response_model=ReaderSettingsPerSeries,
    summary="Reader settings of one title",
)
async def get_per_series_settings(
    title_id: str, session: SessionDep, profile: ActiveProfileDep
) -> ReaderSettingsPerSeries:
    """Per-series reader settings.

    Contract 2.7: a title without saved settings answers with every field ``null``
    (inheriting the global setting) - never ``404``.
    """
    # The profile must exist in ``users_local`` before the row can reference it.
    await ensure_local_user(session, profile.id, device_id=profile.device_hash)
    row = await session.get(ReaderSettings, (profile.id, title_id))
    return _reader_settings_model(title_id, row)


@router.put(
    "/library/settings/per-series/{title_id}",
    response_model=ReaderSettingsPerSeries,
    summary="Save reader settings for one title",
)
async def put_per_series_settings(
    title_id: str,
    payload: ReaderSettingsUpdate,
    session: SessionDep,
    profile: ActiveProfileDep,
) -> ReaderSettingsPerSeries:
    """Store a partial per-series override; omitted fields stay ``null`` (inherit)."""
    await ensure_local_user(session, profile.id, device_id=profile.device_hash)
    row = await session.get(ReaderSettings, (profile.id, title_id))
    if row is None:
        row = ReaderSettings(profile_id=profile.id, title_id=title_id)
        session.add(row)
    # An explicit ``null`` in the body also means "inherit", so the value is copied
    # verbatim - the reader falls back to the global setting for it.
    row.mode = payload.mode
    row.fit = payload.fit
    row.brightness = payload.brightness
    row.rtl = payload.rtl
    row.preload_count = payload.preload_count
    row.updated_at = utcnow()
    await session.flush()
    logger.info("per-series reader settings saved for %s", title_id)
    return _reader_settings_model(title_id, row)
