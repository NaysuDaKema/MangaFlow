"""``GET /home`` (``docs/API.md`` section 9)."""

from __future__ import annotations

import logging

from fastapi import APIRouter
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    ActiveProfileDep,
    RegistryDep,
    SessionDep,
    TranslationStoreDep,
)
from app.api.v1.catalog import decorate_cards, sort_titles
from app.db.models import HistoryEntry
from app.schemas.catalog import TitleCard
from app.schemas.common import ApiModel, Genre, iso_z
from app.schemas.library import HistoryEntry as HistoryEntrySchema
from app.services.cache import TranslationCacheStore
from app.services.metadata import list_genres
from app.sources.models import RawTitle, SearchQuery
from app.sources.registry import SourceRegistry, search_source

logger = logging.getLogger("mangaflow.api.home")

router = APIRouter(tags=["home"])

#: Items per home rail.
SECTION_LIMIT = 20
CONTINUE_LIMIT = 20


class HomeResponse(ApiModel):
    """Home feed: never ``null`` - sections that cannot be produced come back empty."""

    continue_reading: list[HistoryEntrySchema] = Field(default_factory=list)
    latest: list[TitleCard] = Field(default_factory=list)
    popular: list[TitleCard] = Field(default_factory=list)
    genres: list[Genre] = Field(default_factory=list)


async def _section(
    registry: SourceRegistry,
    session: AsyncSession,
    profile_id: str,
    store: TranslationCacheStore,
    *,
    sort: str,
    limit: int = SECTION_LIMIT,
) -> list[TitleCard]:
    """Best-effort title rail: source failures produce an empty list."""
    raws: list[RawTitle] = []
    for adapter in registry.enabled():
        try:
            result = await registry.execute(
                adapter.id,
                search_source,
                SearchQuery(sort=sort, page=1, page_size=limit),
            )
        except Exception as exc:
            logger.warning("home section %s failed on source %s: %s", sort, adapter.id, exc)
            continue
        raws.extend(result.items)
    raws = sort_titles(raws, sort)[:limit]
    return await decorate_cards(session, profile_id, store, registry, raws)


@router.get("/home", response_model=HomeResponse, summary="Home feed")
async def get_home(
    registry: RegistryDep,
    session: SessionDep,
    profile: ActiveProfileDep,
    store: TranslationStoreDep,
) -> HomeResponse:
    """Continue reading, new releases, popular titles and the genre dictionary."""
    rows = list(
        (
            await session.scalars(
                select(HistoryEntry)
                .where(HistoryEntry.profile_id == profile.id)
                .order_by(HistoryEntry.updated_at.desc())
                .limit(CONTINUE_LIMIT)
            )
        ).all()
    )
    continue_reading = [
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
    latest = await _section(registry, session, profile.id, store, sort="latest")
    popular = await _section(registry, session, profile.id, store, sort="popular")
    return HomeResponse(
        continue_reading=continue_reading,
        latest=latest,
        popular=popular,
        genres=list_genres(),
    )
