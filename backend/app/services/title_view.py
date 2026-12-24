"""Read-side helpers over the canonical catalog (sections 1.2, 2.1).

``TitleCard`` gained ``source_ids``, ``primary_source_id``, ``dedup``, ``is_subscribed``,
``unread_chapters`` and ``last_chapter_at`` in v2. They are derived from the canonical
``titles`` table, the merge journal and ``update_events``, so they are computed here
rather than in the adapter layer (which knows nothing about merges or subscriptions).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutil import iso_seconds
from app.db.models_v2 import KnownChapter, Subscription, Title, TitleMerge, UpdateEvent
from app.schemas.dedup import TitleSource, TitleSourcesResponse
from app.sources.models import RawTitle


async def resolve_canonical(session: AsyncSession, title_id: str) -> str:
    """Follow the merge journal to the canonical id (``title_id`` when standalone)."""
    row = await session.get(Title, title_id)
    if row is None or not row.is_merged:
        return title_id
    # ``merged_title_ids`` is a JSON list; scan the active journals for this id.
    rows = list(
        (
            await session.scalars(
                select(TitleMerge)
                .where(TitleMerge.reverted_at.is_(None))
                .order_by(TitleMerge.created_at.desc())
                .limit(200)
            )
        ).all()
    )
    for candidate in rows:
        if title_id in list(candidate.merged_title_ids or []):
            return candidate.canonical_title_id
    return title_id


async def merged_family(session: AsyncSession, title_id: str) -> list[Title]:
    """Canonical title plus every absorbed row (empty when the id is unknown)."""
    canonical_id = await resolve_canonical(session, title_id)
    canonical = await session.get(Title, canonical_id)
    if canonical is None:
        return []
    journals = list(
        (
            await session.scalars(
                select(TitleMerge)
                .where(
                    TitleMerge.canonical_title_id == canonical_id,
                    TitleMerge.reverted_at.is_(None),
                )
                .order_by(TitleMerge.created_at.asc())
            )
        ).all()
    )
    ids: list[str] = []
    for journal in journals:
        ids.extend(str(item) for item in (journal.merged_title_ids or []))
    family = [canonical]
    if ids:
        rows = list((await session.scalars(select(Title).where(Title.id.in_(ids)))).all())
        family.extend(rows)
    return family


async def title_sources(session: AsyncSession, title_id: str) -> TitleSourcesResponse:
    """``GET /titles/{title_id}/sources`` - where a (merged) title came from."""
    family = await merged_family(session, title_id)
    if not family:
        from app.core.errors import NotFoundError

        raise NotFoundError(f"Unknown title: {title_id}")
    canonical = family[0]
    items: list[TitleSource] = []
    seen: list[str] = []
    for row in family:
        source_id = row.primary_source_id
        if source_id not in seen:
            seen.append(source_id)
        items.append(
            TitleSource(
                source_id=source_id,
                source_ids=[source_id],
                native_id=row.native_id,
                title=row.title,
                cover_url=row.cover_url,
                year=row.year,
                rating=row.rating,
                merged=row.id != canonical.id,
            )
        )
    journals = list(
        (
            await session.scalars(
                select(TitleMerge)
                .where(
                    TitleMerge.canonical_title_id == canonical.id,
                    TitleMerge.reverted_at.is_(None),
                )
                .order_by(TitleMerge.created_at.desc())
            )
        ).all()
    )
    dedup: dict[str, Any] = {}
    if journals:
        latest = journals[0]
        dedup = {
            "score": latest.score,
            "method": latest.method,
            "merged_at": iso_seconds(latest.created_at),
            "merge_id": latest.id,
        }
    return TitleSourcesResponse(
        title_id=canonical.id,
        primary_source_id=canonical.primary_source_id,
        source_ids=seen,
        items=items,
        dedup=dedup,
    )


async def enrich_cards(
    session: AsyncSession, cards: list[Any], *, profile_id: str | None
) -> list[Any]:
    """Fill the v2 fields of ``TitleCard``/``TitleDetail`` instances in place.

    Missing catalog entries are left with their defaults, so enrichment never breaks a
    response when the dedup tables are empty (fresh install).
    """
    ids = [card.id for card in cards]
    if not ids:
        return cards
    rows = {
        row.id: row
        for row in (await session.scalars(select(Title).where(Title.id.in_(ids)))).all()
    }
    subscribed: set[str] = set()
    unread: dict[str, int] = {}
    last_chapter: dict[str, datetime] = {}
    if profile_id:
        subscribed = set(
            (
                await session.scalars(
                    select(Subscription.title_id).where(
                        Subscription.profile_id == profile_id,
                        Subscription.title_id.in_(ids),
                    )
                )
            ).all()
        )
        events = await session.execute(
            select(UpdateEvent.title_id, func.count())
            .where(
                UpdateEvent.profile_id == profile_id,
                UpdateEvent.title_id.in_(ids),
                UpdateEvent.acknowledged_at.is_(None),
            )
            .group_by(UpdateEvent.title_id)
        )
        unread = {str(title_id): int(count) for title_id, count in events.all()}
    chapter_rows = await session.execute(
        select(KnownChapter.title_id, func.max(KnownChapter.first_seen_at))
        .where(KnownChapter.title_id.in_(ids))
        .group_by(KnownChapter.title_id)
    )
    last_chapter = {str(title_id): moment for title_id, moment in chapter_rows.all()}

    merge_rows = list(
        (
            await session.scalars(
                select(TitleMerge).where(
                    TitleMerge.canonical_title_id.in_(ids),
                    TitleMerge.reverted_at.is_(None),
                )
            )
        ).all()
    )
    for card in cards:
        row = rows.get(card.id)
        if row is not None:
            card.primary_source_id = row.primary_source_id
            sources = [row.primary_source_id]
            for journal in merge_rows:
                if journal.canonical_title_id != card.id:
                    continue
                if card.dedup is None:
                    card.dedup = {
                        "score": journal.score,
                        "method": journal.method,
                        "merged_at": iso_seconds(journal.created_at),
                        "merge_id": journal.id,
                    }
                for merged_id in journal.merged_title_ids or []:
                    merged_row = rows.get(str(merged_id))
                    if merged_row is not None and merged_row.primary_source_id not in sources:
                        sources.append(merged_row.primary_source_id)
            card.source_ids = sources
        card.is_subscribed = card.id in subscribed
        card.unread_chapters = unread.get(card.id, 0)
        moment = last_chapter.get(card.id)
        card.last_chapter_at = iso_seconds(moment) if moment is not None else None
    return cards


def row_to_raw(row: Title) -> RawTitle:
    """Convert a canonical ``titles`` row back into the adapter dataclass.

    The API layer decorates ``RawTitle`` objects (favorites, translation coverage, v2
    fields), so catalog data that already lives in the database is converted here
    instead of duplicating the decoration logic.
    """
    return RawTitle(
        source_id=row.primary_source_id,
        native_id=row.native_id,
        title=row.title,
        alt_titles=list(row.alt_titles or []),
        cover_url=row.cover_url,
        type=row.content_type,
        status=row.status,
        year=row.year,
        original_language=row.original_language,
        rating=row.rating,
        genres=list(row.genres or []),
        tags=list(row.tags or []),
        chapters_count=row.chapters_count,
        description=row.description,
        authors=list(row.authors or []),
        artists=list(row.artists or []),
        source_url=row.source_url,
        updated_at=row.updated_at,
        extra={"external_ids": dict(row.external_ids or {})},
    )


def similar_score(base: Title, other: Title) -> float:
    """Similarity of two catalog rows: genres, type, year and rating (section 1.2).

    Genres dominate (0.6); type (0.2), year (0.1) and rating (0.1) refine the order.
    Missing metadata on either side scores neutral for that component, so a row with
    no genres can still be found by type/year.
    """
    base_genres = {str(item).casefold() for item in (base.genres or [])}
    other_genres = {str(item).casefold() for item in (other.genres or [])}
    if base_genres and other_genres:
        genre_score = len(base_genres & other_genres) / len(base_genres | other_genres)
    else:
        genre_score = 0.0
    type_score = (
        1.0
        if base.content_type and other.content_type and base.content_type == other.content_type
        else 0.0
    )
    if base.year is not None and other.year is not None:
        year_score = max(0.0, 1.0 - abs(base.year - other.year) / 5.0)
    else:
        year_score = 0.0
    if base.rating is not None and other.rating is not None:
        rating_score = max(0.0, 1.0 - abs(base.rating - other.rating) / 5.0)
    else:
        rating_score = 0.0
    return round(
        0.6 * genre_score + 0.2 * type_score + 0.1 * year_score + 0.1 * rating_score, 6
    )


async def find_similar(
    session: AsyncSession,
    title_id: str,
    *,
    page: int = 1,
    page_size: int = 24,
    candidate_limit: int = 300,
) -> tuple[list[Title], int]:
    """Titles similar to ``title_id`` plus the total number of matches.

    Returns ``([], 0)`` when the title is unknown or has no comparable metadata - the
    endpoint answers with an empty page rather than a ``404`` (section 1.2).
    """
    canonical_id = await resolve_canonical(session, title_id)
    base = await session.get(Title, canonical_id)
    if base is None:
        return [], 0
    conditions = []
    if base.content_type:
        conditions.append(Title.content_type == base.content_type)
    if base.year is not None:
        conditions.append(Title.year.between(base.year - 2, base.year + 2))
    for genre in [str(item) for item in (base.genres or [])][:5]:
        conditions.append(cast(Title.genres, String).like(f'%"{genre}"%'))
    if not conditions:
        return [], 0
    rows = list(
        (
            await session.scalars(
                select(Title)
                .where(
                    Title.id != base.id,
                    Title.is_merged.is_(False),
                    or_(*conditions),
                )
                .limit(candidate_limit)
            )
        ).all()
    )
    scored = sorted(
        ((similar_score(base, row), row) for row in rows),
        key=lambda item: (-item[0], item[1].updated_at or item[1].fetched_at),
    )
    matches = [row for score, row in scored if score > 0]
    start = (max(1, page) - 1) * page_size
    return matches[start : start + page_size], len(matches)
