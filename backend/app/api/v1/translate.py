"""Translation endpoints (``docs/API.md`` section 5).

Graceful degradation: when the translation worker is unreachable or disabled, every
endpoint here raises ``503`` with a clear ``detail`` while the rest of the API keeps
serving requests.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Query, Response

from app.api.deps import SettingsDep, TranslationStoreDep, TranslatorDep
from app.core.config import Settings
from app.core.errors import AppError, BadRequestError, TranslationNotFoundError, UpstreamError
from app.schemas.translate import (
    BatchFailure,
    BatchPage,
    BatchRequest,
    BatchResponse,
    CacheClearResponse,
    CacheStats,
    TranslateRequest,
    TranslateResponse,
)
from app.services.cache import TranslationCacheStore
from app.services.images import validate_image_url
from app.services.translator_client import TranslatedPage

logger = logging.getLogger("mangaflow.api.translate")

router = APIRouter(tags=["translate"])


async def _validated_page_url(page_url: str, settings: Settings) -> str:
    """Only absolute http(s) pages can be translated by the worker."""
    candidate = (page_url or "").strip()
    if not candidate:
        raise BadRequestError("page_url must not be empty")
    if not candidate.startswith(("http://", "https://")):
        raise BadRequestError("page_url must be an absolute http(s) URL")
    await validate_image_url(candidate, settings)
    return candidate


async def _store_result(
    store: TranslationCacheStore,
    result: TranslatedPage,
    *,
    title_id: str | None = None,
    chapter_id: str | None = None,
    page_index: int | None = None,
) -> TranslateResponse:
    """Persist a worker result and build the API response."""
    if not result.page_hash:
        raise UpstreamError("Translation worker did not return a page_hash")
    already_cached = await store.read_image(result.page_hash) is not None
    cached = bool(result.cached or already_cached)
    if result.image_bytes or not already_cached:
        await store.save(
            page_hash=result.page_hash,
            image_bytes=result.image_bytes,
            source_lang=result.source_lang,
            target_lang=result.target_lang,
            engine=result.engine,
            width=result.width,
            height=result.height,
            blocks=len(result.blocks),
            title_id=title_id,
            chapter_id=chapter_id,
            page_index=page_index,
        )
    if cached:
        await store.record_hit()
    else:
        await store.record_miss()
    return TranslateResponse(
        page_hash=result.page_hash,
        cached=cached,
        engine=result.engine,
        source_lang=result.source_lang,
        target_lang=result.target_lang,
        blocks=len(result.blocks),
        image_url=f"/api/v1/translate/{result.page_hash}",
        width=result.width,
        height=result.height,
        elapsed_ms=result.elapsed_ms,
    )


@router.post("/translate", response_model=TranslateResponse, summary="Translate one page")
async def translate_page(
    payload: TranslateRequest,
    translator: TranslatorDep,
    store: TranslationStoreDep,
    settings: SettingsDep,
) -> TranslateResponse:
    """Translate one page and cache the rendered PNG server-side."""
    page_url = await _validated_page_url(payload.page_url, settings)
    result = await translator.translate_page(
        image_url=page_url,
        source_lang=payload.source_lang,
        target_lang=payload.target_lang or "ru",
        engine=payload.engine,
        render=True,
        force=payload.force,
    )
    return await _store_result(
        store,
        result,
        title_id=payload.title_id,
        chapter_id=payload.chapter_id,
        page_index=payload.page_index,
    )


@router.get("/translate/cache/stats", response_model=CacheStats, summary="Translation cache stats")
async def cache_stats(store: TranslationStoreDep) -> CacheStats:
    """Entries, bytes and hit/miss counters of the local translation cache."""
    return CacheStats(**await store.stats())


@router.delete(
    "/translate/cache", response_model=CacheClearResponse, summary="Evict translated pages"
)
async def clear_cache(
    store: TranslationStoreDep,
    older_than_days: Annotated[
        int, Query(ge=0, description="0 clears everything, 30 clears month-old pages")
    ] = 0,
) -> CacheClearResponse:
    """Delete cached translations older than ``older_than_days`` days."""
    cleared, freed = await store.clear_older_than(older_than_days)
    return CacheClearResponse(cleared=cleared, bytes_freed=freed)


@router.get("/translate/{page_hash}", summary="Fetch a translated page (PNG)")
async def get_translated_page(page_hash: str, store: TranslationStoreDep) -> Response:
    """Stream a cached translated page; ``404`` when unknown or evicted."""
    image = await store.read_image(page_hash)
    if image is None:
        raise TranslationNotFoundError(f"Unknown or evicted translation: {page_hash}")
    return Response(
        content=image,
        media_type="image/png",
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "ETag": f'"{page_hash}"',
        },
    )


@router.post("/translate/batch", response_model=BatchResponse, summary="Translate a batch of pages")
async def translate_batch(
    payload: BatchRequest,
    translator: TranslatorDep,
    store: TranslationStoreDep,
    settings: SettingsDep,
) -> BatchResponse:
    """Translate pages inline with bounded concurrency and report per-page failures.

    Worker calls run concurrently (``MANGAFLOW_TRANSLATOR_BATCH_CONCURRENCY``) while
    database writes stay sequential, because one ``AsyncSession`` is not safe for
    concurrent use.
    """
    job_id = uuid4().hex
    if not payload.pages:
        return BatchResponse(job_id=job_id, status="completed", results=[], failed=[])

    validated: list[BatchPage] = []
    for item in payload.pages:
        await _validated_page_url(item.page_url, settings)
        validated.append(item)

    semaphore = asyncio.Semaphore(max(1, int(settings.translator_batch_concurrency)))

    async def run(item: BatchPage) -> TranslatedPage | BatchFailure:
        async with semaphore:
            try:
                return await translator.translate_page(
                    image_url=item.page_url.strip(),
                    source_lang=payload.source_lang,
                    target_lang=payload.target_lang or "ru",
                    engine=payload.engine,
                    render=True,
                    force=payload.force,
                )
            except AppError as exc:
                return BatchFailure(
                    page_url=item.page_url, page_index=item.page_index, error=exc.detail
                )

    outcomes = await asyncio.gather(*(run(item) for item in validated))
    results: list[TranslateResponse] = []
    failed: list[BatchFailure] = []
    for item, outcome in zip(validated, outcomes, strict=False):
        if isinstance(outcome, BatchFailure):
            failed.append(outcome)
            continue
        try:
            results.append(
                await _store_result(
                    store,
                    outcome,
                    title_id=payload.title_id,
                    chapter_id=payload.chapter_id,
                    page_index=item.page_index,
                )
            )
        except AppError as exc:
            failed.append(
                BatchFailure(page_url=item.page_url, page_index=item.page_index, error=exc.detail)
            )
    logger.info("batch %s finished: %d ok, %d failed", job_id, len(results), len(failed))
    return BatchResponse(
        job_id=job_id, status="completed", results=results, failed=failed
    )
