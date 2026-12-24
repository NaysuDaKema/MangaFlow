"""Title detail, chapter listing, similar titles and the per-title glossary
(``docs/API.md`` section 4, ``docs/CONTRACTS.md`` sections 1.2/1.4)."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    ActiveProfileDep,
    ChapterFlags,
    PayloadCacheDep,
    RegistryDep,
    SessionDep,
    TranslationStoreDep,
    load_chapter_flags,
)
from app.api.v1.catalog import decorate_cards
from app.core.errors import AppError, BadRequestError, UpstreamError
from app.core.ids import decode_global_id, encode_global_id
from app.db.base import utcnow
from app.db.models import Favorite
from app.db.models_v2 import Glossary
from app.schemas.catalog import CatalogPage, TitleCard, TitleDetail
from app.schemas.chapters import Chapter
from app.schemas.common import Page, iso_z
from app.schemas.reader import GlossaryEntry, GlossaryList, GlossaryUpdate
from app.services.cache import AdapterPayloadCache
from app.services.title_view import enrich_cards, find_similar, row_to_raw
from app.sources.base import SourceAdapter
from app.sources.models import RawChapter, RawTitle
from app.sources.registry import (
    SourceRegistry,
    chapters_source,
    related_source,
    title_source,
)

logger = logging.getLogger("mangaflow.api.titles")

router = APIRouter(tags=["titles"])

#: Chapters embedded in ``GET /titles/{id}`` (the full list has its own endpoint).
CHAPTER_PREVIEW_LIMIT = 200


async def _load_title(
    registry: SourceRegistry,
    payload_cache: AdapterPayloadCache,
    title_id: str,
    source_id: str,
    native_id: str,
    *,
    refresh: bool,
) -> RawTitle:
    """Fetch a title, preferring the cache and falling back to stale data."""
    if not refresh:
        cached = await payload_cache.get_title(title_id, require_fresh=True)
        if cached is not None:
            return cached
    try:
        raw = await registry.execute(source_id, title_source, native_id)
    except UpstreamError as exc:
        stale = await payload_cache.get_title(title_id, require_fresh=False)
        if stale is None:
            raise
        logger.warning("serving cached title %s after upstream failure: %s", title_id, exc)
        return stale
    await payload_cache.save_title(
        title_id, source_id=source_id, native_id=native_id, raw=raw
    )
    return raw


async def _load_chapters(
    registry: SourceRegistry, source_id: str, native_id: str, *, page: int, page_size: int
) -> tuple[list[RawChapter], int | None, bool | None]:
    """Fetch a chapter page; a failure degrades to an empty preview list."""
    try:
        listing = await registry.execute(
            source_id, chapters_source, native_id, page=page, page_size=page_size
        )
    except AppError as exc:
        logger.warning("chapter listing failed for %s:%s: %s", source_id, native_id, exc)
        return [], None, None
    return listing.items, listing.total, listing.has_more


async def _load_related(
    registry: SourceRegistry, source_id: str, native_id: str
) -> list[RawTitle]:
    """Related titles are a nice-to-have: failures yield an empty list."""
    try:
        return await registry.execute(source_id, related_source, native_id)
    except AppError as exc:
        logger.debug("related titles unavailable for %s:%s: %s", source_id, native_id, exc)
        return []


def _chapter_models(raw_chapters: list[RawChapter], flags: ChapterFlags) -> list[Chapter]:
    """Convert adapter chapters with per-profile flags applied."""
    chapters: list[Chapter] = []
    for raw in raw_chapters:
        chapter_id = encode_global_id(raw.source_id, raw.native_id)
        chapters.append(
            Chapter.from_raw(
                raw,
                is_bookmarked=chapter_id in flags.bookmarked,
                is_downloaded=chapter_id in flags.downloaded,
                read=flags.is_read(chapter_id),
                progress=flags.progress,
            )
        )
    return chapters


@router.get("/titles/{title_id}", response_model=TitleDetail, summary="Title detail")
async def get_title(
    title_id: str,
    registry: RegistryDep,
    session: SessionDep,
    profile: ActiveProfileDep,
    store: TranslationStoreDep,
    payload_cache: PayloadCacheDep,
    refresh: Annotated[bool, Query(description="Bypass the cached payload")] = False,
) -> TitleDetail:
    """Return one title with authors, tags, a chapter preview and related titles."""
    source_id, native_id = decode_global_id(title_id)
    adapter: SourceAdapter = registry.resolve(source_id)
    raw = await _load_title(
        registry, payload_cache, title_id, source_id, native_id, refresh=refresh
    )
    raw_chapters, _total, _has_more = await _load_chapters(
        registry, source_id, native_id, page=1, page_size=CHAPTER_PREVIEW_LIMIT
    )
    related_raw = await _load_related(registry, source_id, native_id)
    flags = await load_chapter_flags(
        session,
        profile,
        title_id=title_id,
        chapter_ids=[encode_global_id(item.source_id, item.native_id) for item in raw_chapters],
    )
    favorite = await session.scalar(
        select(Favorite).where(
            Favorite.profile_id == profile.id, Favorite.title_id == title_id
        )
    )
    statuses = await store.status_for_titles([title_id])
    names = {item.id: item.name for item in registry.all()}
    related_cards = [
        TitleCard.from_raw(item, source_name=names.get(item.source_id, item.source_id))
        for item in related_raw
    ]
    detail = TitleDetail.from_raw(
        raw,
        source_name=adapter.name,
        is_favorite=favorite is not None,
        translation_status=statuses.get(title_id, "none"),
        chapters=_chapter_models(raw_chapters, flags),
        related=related_cards,
    )
    # v2 fields: source_ids/primary_source_id/dedup come from the canonical catalog.
    await enrich_cards(session, [detail], profile_id=profile.id)
    return detail


@router.get(
    "/titles/{title_id}/chapters",
    response_model=Page[Chapter],
    summary="Chapter list of a title",
)
async def list_chapters(
    title_id: str,
    registry: RegistryDep,
    session: SessionDep,
    profile: ActiveProfileDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=500)] = 100,
) -> Page[Chapter]:
    """Paginated chapter listing (ascending reading order, source-defined)."""
    source_id, native_id = decode_global_id(title_id)
    registry.resolve(source_id)
    raw_chapters, total, has_more = await _load_chapters(
        registry, source_id, native_id, page=page, page_size=page_size
    )
    flags = await load_chapter_flags(
        session,
        profile,
        title_id=title_id,
        chapter_ids=[encode_global_id(item.source_id, item.native_id) for item in raw_chapters],
    )
    chapters = _chapter_models(raw_chapters, flags)
    return Page[Chapter](
        items=chapters,
        total=total if total is not None else len(chapters),
        page=page,
        page_size=page_size,
        has_more=has_more if has_more is not None else len(chapters) >= page_size,
    )


@router.get(
    "/titles/{title_id}/similar",
    response_model=CatalogPage,
    summary="Similar titles",
)
async def similar_titles(
    title_id: str,
    session: SessionDep,
    profile: ActiveProfileDep,
    registry: RegistryDep,
    store: TranslationStoreDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 24,
) -> CatalogPage:
    """Titles similar by genres, type, year and rating (section 1.2).

    Similarity is computed over the canonical catalog (the merged title is used as the
    base). An unknown title, or one with no comparable metadata, yields an **empty
    page** - this endpoint never answers ``404``.
    """
    rows, total = await find_similar(
        session, title_id, page=page, page_size=page_size
    )
    cards = await decorate_cards(
        session, profile.id, store, registry, [row_to_raw(row) for row in rows]
    )
    return CatalogPage(
        items=cards,
        total=total,
        page=page,
        page_size=page_size,
        has_more=page * page_size < total,
    )


def _glossary_entry(row: Glossary) -> GlossaryEntry:
    """Serialise one glossary row."""
    return GlossaryEntry(
        source_term=row.source_term,
        target_term=row.target_term,
        case_sensitive=bool(row.case_sensitive),
        note=row.note,
        updated_at=iso_z(row.updated_at),
    )


async def _glossary_response(session: AsyncSession, title_id: str) -> GlossaryList:
    """Load a title's glossary (empty list when nothing is stored)."""
    rows = list(
        (
            await session.scalars(
                select(Glossary)
                .where(Glossary.title_id == title_id)
                .order_by(Glossary.source_term.asc())
            )
        ).all()
    )
    latest = max((row.updated_at for row in rows), default=None)
    return GlossaryList(
        title_id=title_id,
        items=[_glossary_entry(row) for row in rows],
        updated_at=iso_z(latest),
    )


@router.get(
    "/titles/{title_id}/glossary",
    response_model=GlossaryList,
    summary="Title glossary",
)
async def get_glossary(title_id: str, session: SessionDep) -> GlossaryList:
    """Term pairs the translator must keep verbatim for this title (D-04)."""
    return await _glossary_response(session, title_id)


@router.put(
    "/titles/{title_id}/glossary",
    response_model=GlossaryList,
    summary="Replace the title glossary",
)
async def put_glossary(
    title_id: str, payload: GlossaryUpdate, session: SessionDep
) -> GlossaryList:
    """Replace the whole glossary of a title (idempotent, atomic).

    Duplicate or empty ``source_term`` values are rejected with ``422`` so a client
    cannot silently lose an entry to the primary key.
    """
    seen: set[str] = set()
    for entry in payload.items:
        term = entry.source_term.strip()
        if not term or not entry.target_term.strip():
            raise BadRequestError("Glossary entries need a source_term and a target_term")
        if term in seen:
            raise BadRequestError(f"Duplicate glossary term: {term}")
        seen.add(term)
    await session.execute(delete(Glossary).where(Glossary.title_id == title_id))
    now = utcnow()
    for entry in payload.items:
        session.add(
            Glossary(
                title_id=title_id,
                source_term=entry.source_term.strip(),
                target_term=entry.target_term.strip(),
                case_sensitive=bool(entry.case_sensitive),
                note=entry.note,
                updated_at=now,
            )
        )
    await session.flush()
    logger.info("glossary of %s replaced (%d entr(y|ies))", title_id, len(payload.items))
    return await _glossary_response(session, title_id)
