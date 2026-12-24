"""``GET /catalog`` and ``GET /genres`` (``docs/API.md`` section 3)."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import ActiveProfileDep, RegistryDep, SessionDep, TranslationStoreDep
from app.core.errors import BadRequestError, UpstreamError
from app.core.ids import encode_global_id
from app.db.models import Favorite
from app.schemas.catalog import CatalogPage, TitleCard
from app.schemas.common import GenreList
from app.services.cache import TranslationCacheStore
from app.services.metadata import (
    CONTENT_TYPES,
    SORTS,
    STATUSES,
    list_genres,
    normalize_language,
    parse_csv,
)
from app.services.title_view import enrich_cards
from app.sources.models import RawTitle, SearchQuery
from app.sources.registry import SourceRegistry, search_source

logger = logging.getLogger("mangaflow.api.catalog")

router = APIRouter(tags=["catalog"])


def sort_titles(titles: list[RawTitle], sort: str) -> list[RawTitle]:
    """Sort merged multi-source results (single-source order is upstream's job)."""
    if sort == "title":
        titles.sort(key=lambda item: item.title.casefold())
    elif sort == "rating":
        titles.sort(key=lambda item: item.rating if item.rating is not None else -1.0, reverse=True)
    elif sort == "chapters":
        titles.sort(
            key=lambda item: item.chapters_count if item.chapters_count is not None else -1,
            reverse=True,
        )
    elif sort == "latest":
        titles.sort(key=lambda item: str(item.updated_at or ""), reverse=True)
    # "popular" keeps the upstream (followers/relevance) order.
    return titles


def _validate(
    sort: str,
    content_type: str | None,
    status: str | None,
    year_from: int | None,
    year_to: int | None,
) -> None:
    """Reject values outside the contract's enums with a ``400``."""
    if sort not in SORTS:
        raise BadRequestError(f"Unknown sort '{sort}'. Allowed: {', '.join(SORTS)}")
    if content_type and content_type not in CONTENT_TYPES:
        raise BadRequestError(
            f"Unknown type '{content_type}'. Allowed: {', '.join(CONTENT_TYPES)}"
        )
    if status and status not in STATUSES:
        raise BadRequestError(f"Unknown status '{status}'. Allowed: {', '.join(STATUSES)}")
    if year_from and year_to and year_from > year_to:
        raise BadRequestError("year_from must be lower than or equal to year_to")


@router.get("/catalog", response_model=CatalogPage, summary="Search and browse the catalog")
async def get_catalog(
    registry: RegistryDep,
    session: SessionDep,
    profile: ActiveProfileDep,
    store: TranslationStoreDep,
    q: Annotated[str | None, Query(max_length=200, description="Free text search")] = None,
    source: Annotated[str | None, Query(description="Restrict to one source id")] = None,
    genres: Annotated[str | None, Query(description="CSV genre ids, AND semantics")] = None,
    tags: Annotated[str | None, Query(description="CSV tag ids, AND semantics")] = None,
    content_type: Annotated[
        str | None, Query(alias="type", description="manga | manhwa | manhua")
    ] = None,
    status: Annotated[
        str | None, Query(description="ongoing | completed | hiatus | dropped | unknown")
    ] = None,
    year_from: Annotated[int | None, Query(ge=1900, le=2200)] = None,
    year_to: Annotated[int | None, Query(ge=1900, le=2200)] = None,
    original_language: Annotated[str | None, Query(description="ja, ko, zh, en, ...")] = None,
    sort: Annotated[
        str, Query(description="popular | latest | rating | title | chapters")
    ] = "popular",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 24,
) -> CatalogPage:
    """Query every enabled source (or one), merge, sort and paginate.

    With a single source the upstream pagination is passed through; with several
    sources each is asked for ``page * page_size`` items, the results are merged and
    the contract's page window is sliced locally (``total`` is the sum of upstream
    totals and therefore an upper bound).
    """
    _validate(sort, content_type, status, year_from, year_to)
    query = SearchQuery(
        q=q,
        genres=parse_csv(genres),
        tags=parse_csv(tags),
        type=content_type,
        status=status,
        year_from=year_from,
        year_to=year_to,
        original_language=normalize_language(original_language),
        sort=sort,
        page=page,
        page_size=page_size,
    )
    targets = [registry.resolve(source)] if source else registry.enabled()
    if not targets:
        return CatalogPage(items=[], total=0, page=page, page_size=page_size, has_more=False)

    multi = len(targets) > 1
    if multi:
        source_query = replace(
            query, page=1, page_size=min(100, max(page_size, page * page_size))
        )
    else:
        source_query = query
    results = await asyncio.gather(
        *(registry.execute(adapter.id, search_source, source_query) for adapter in targets),
        return_exceptions=True,
    )
    if len(targets) == 1 and isinstance(results[0], BaseException):
        raise results[0]

    raws: list[RawTitle] = []
    total = 0
    failed = 0
    for adapter, outcome in zip(targets, results, strict=False):
        if isinstance(outcome, BaseException):
            failed += 1
            logger.warning("catalog query failed on source %s: %s", adapter.id, outcome)
            continue
        raws.extend(outcome.items)
        total += outcome.total if outcome.total is not None else len(outcome.items)
    if failed and failed == len(targets):
        raise UpstreamError("Every enabled source failed to answer the catalog query")

    if multi:
        raws = sort_titles(raws, sort)
        start = (page - 1) * page_size
        window = raws[start : start + page_size]
        has_more = start + len(window) < len(raws)
        if not has_more:
            # Upstream totals are not comparable; expose what we actually merged.
            total = max(total, len(raws))
    else:
        outcome = results[0]
        assert not isinstance(outcome, BaseException)  # narrowed above
        window = outcome.items
        total = outcome.total if outcome.total is not None else len(window)
        has_more = outcome.has_more if outcome.has_more is not None else len(window) >= page_size

    cards = await decorate_cards(session, profile.id, store, registry, window)
    return CatalogPage(
        items=cards,
        total=total,
        page=page,
        page_size=page_size,
        has_more=bool(has_more),
    )


async def decorate_cards(
    session: AsyncSession,
    profile_id: str,
    store: TranslationCacheStore,
    registry: SourceRegistry,
    raws: list[RawTitle],
) -> list[TitleCard]:
    """Decorate adapter titles with favorites and translation coverage."""
    if not raws:
        return []
    pairs = [(raw, encode_global_id(raw.source_id, raw.native_id)) for raw in raws]
    ids = [card_id for _, card_id in pairs]
    favorite_ids = set(
        (
            await session.scalars(
                select(Favorite.title_id).where(
                    Favorite.profile_id == profile_id, Favorite.title_id.in_(ids)
                )
            )
        ).all()
    )
    statuses = await store.status_for_titles(ids)
    names = {adapter.id: adapter.name for adapter in registry.all()}
    cards = [
        TitleCard.from_raw(
            raw,
            source_name=names.get(raw.source_id, raw.source_id),
            is_favorite=card_id in favorite_ids,
            translation_status=statuses.get(card_id, "none"),
        )
        for raw, card_id in pairs
    ]
    # v2 fields (source_ids, is_subscribed, unread_chapters, dedup) come from the
    # canonical catalog and the merge journal; enrichment is a no-op for uncrawled ids.
    return await enrich_cards(session, cards, profile_id=profile_id)


@router.get("/genres", response_model=GenreList, summary="Genre dictionary")
async def get_genres() -> GenreList:
    """The shipped genre dictionary with Russian and English labels."""
    return GenreList(items=list_genres())
