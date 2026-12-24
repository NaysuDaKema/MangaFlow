"""Chapter detail and page list (``docs/API.md`` section 4)."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import (
    ActiveProfileDep,
    PayloadCacheDep,
    RegistryDep,
    SessionDep,
    TranslationStoreDep,
    load_chapter_flags,
)
from app.core.errors import AppError, UpstreamError
from app.core.ids import decode_global_id, encode_global_id
from app.schemas.chapters import Chapter, ChapterDetail, ChapterPages, Page
from app.services.cache import AdapterPayloadCache
from app.sources.models import RawChapter, RawPage
from app.sources.registry import SourceRegistry, chapter_source, pages_source

logger = logging.getLogger("mangaflow.api.chapters")

router = APIRouter(tags=["chapters"])


async def _load_chapter(
    registry: SourceRegistry,
    payload_cache: AdapterPayloadCache,
    chapter_id: str,
    source_id: str,
    native_id: str,
    *,
    refresh: bool,
) -> RawChapter:
    """Chapter metadata from cache, upstream, or stale cache as a fallback."""
    if not refresh:
        cached = await payload_cache.get_chapter(chapter_id, require_fresh=True)
        if cached is not None:
            return cached
    try:
        raw = await registry.execute(source_id, chapter_source, native_id)
    except UpstreamError as exc:
        stale = await payload_cache.get_chapter(chapter_id, require_fresh=False)
        if stale is None:
            raise
        logger.warning("serving cached chapter %s after upstream failure: %s", chapter_id, exc)
        return stale
    title_id = (
        encode_global_id(raw.source_id, raw.title_native_id) if raw.title_native_id else None
    )
    await payload_cache.save_chapter(
        chapter_id, source_id=source_id, title_id=title_id, raw=raw
    )
    return raw


async def _load_pages(
    registry: SourceRegistry,
    payload_cache: AdapterPayloadCache,
    chapter_id: str,
    source_id: str,
    native_id: str,
    raw_chapter: RawChapter,
    *,
    refresh: bool,
) -> list[RawPage]:
    """Page list from cache, upstream, or stale cache as a fallback."""
    if not refresh:
        cached = await payload_cache.get_pages(chapter_id, require_fresh=False)
        if cached:
            return cached
    try:
        pages = await registry.execute(source_id, pages_source, native_id)
    except AppError as exc:
        stale = await payload_cache.get_pages(chapter_id, require_fresh=False)
        if stale:
            logger.warning("serving cached pages for %s: %s", chapter_id, exc)
            return stale
        raise
    title_id = (
        encode_global_id(raw_chapter.source_id, raw_chapter.title_native_id)
        if raw_chapter.title_native_id
        else None
    )
    await payload_cache.save_chapter(
        chapter_id,
        source_id=source_id,
        title_id=title_id,
        raw=raw_chapter,
        pages=pages,
    )
    return pages


def _page_models(
    raw_pages: list[RawPage], translation_hashes: dict[int, str] | None = None
) -> list[Page]:
    """Convert adapter pages, attaching cached translation hashes."""
    hashes = translation_hashes or {}
    return [
        Page.from_raw(raw, index=index, translation_hash=hashes.get(index))
        for index, raw in enumerate(raw_pages)
    ]


@router.get(
    "/chapters/{chapter_id}",
    response_model=ChapterDetail,
    summary="Chapter detail with pages",
)
async def get_chapter(
    chapter_id: str,
    registry: RegistryDep,
    session: SessionDep,
    profile: ActiveProfileDep,
    store: TranslationStoreDep,
    payload_cache: PayloadCacheDep,
    refresh: Annotated[bool, Query(description="Bypass cached chapter/pages")] = False,
) -> ChapterDetail:
    """Return chapter metadata plus its page list (reader entry point)."""
    source_id, native_id = decode_global_id(chapter_id)
    registry.resolve(source_id)
    raw_chapter = await _load_chapter(
        registry, payload_cache, chapter_id, source_id, native_id, refresh=refresh
    )
    raw_pages = await _load_pages(
        registry, payload_cache, chapter_id, source_id, native_id, raw_chapter, refresh=refresh
    )
    title_id = (
        encode_global_id(raw_chapter.source_id, raw_chapter.title_native_id)
        if raw_chapter.title_native_id
        else None
    )
    flags = await load_chapter_flags(
        session, profile, title_id=title_id, chapter_ids=[chapter_id]
    )
    hashes = await store.pages_for_chapter(chapter_id)
    base = Chapter.from_raw(
        raw_chapter,
        is_bookmarked=chapter_id in flags.bookmarked,
        is_downloaded=chapter_id in flags.downloaded,
        read=flags.is_read(chapter_id),
        progress=flags.progress,
    )
    return ChapterDetail(**base.model_dump(), pages=_page_models(raw_pages, hashes))


@router.get("/pages", response_model=ChapterPages, summary="Page list of a chapter")
async def get_pages(
    registry: RegistryDep,
    payload_cache: PayloadCacheDep,
    chapter_id: Annotated[str, Query(description="Global chapter id")],
    refresh: Annotated[bool, Query(description="Bypass the cached page list")] = False,
) -> ChapterPages:
    """Page images with proxy URLs, translation state and ``page_hash`` values."""
    source_id, native_id = decode_global_id(chapter_id)
    registry.resolve(source_id)
    raw_chapter = await _load_chapter(
        registry, payload_cache, chapter_id, source_id, native_id, refresh=refresh
    )
    raw_pages = await _load_pages(
        registry, payload_cache, chapter_id, source_id, native_id, raw_chapter, refresh=refresh
    )
    return ChapterPages(chapter_id=chapter_id, pages=_page_models(raw_pages))
