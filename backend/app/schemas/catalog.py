"""Catalog schemas: title cards, title detail and paginated catalog pages."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field

from app.core.ids import encode_global_id
from app.schemas.chapters import Chapter
from app.schemas.common import ApiModel, Page, iso_z
from app.services.images import proxy_url_for
from app.services.metadata import (
    match_genre,
    normalize_genre_slug,
    normalize_language,
    normalize_status,
    normalize_type,
    unique_preserving_order,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from app.sources.models import RawTitle

COVER_PROXY_WIDTH = 512


def normalized_genres(values: list[str] | None) -> list[str]:
    """Map upstream genre/tag names onto dictionary slugs."""
    return unique_preserving_order(
        match_genre(value) or normalize_genre_slug(value) for value in values or []
    )


class TitleCard(ApiModel):
    """Catalog/list representation of a title."""

    id: str
    source_id: str
    source_name: str
    title: str
    alt_titles: list[str] = Field(default_factory=list)
    cover_url: str | None = None
    cover_proxy_url: str | None = None
    type: str = "manga"
    status: str = "unknown"
    year: int | None = None
    original_language: str | None = None
    rating: float | None = None
    genres: list[str] = Field(default_factory=list)
    chapters_count: int | None = None
    description: str | None = None
    is_favorite: bool = False
    translation_status: Literal["none", "partial", "full"] = "none"
    updated_at: str | None = None
    # --- v2 fields (docs/CONTRACTS.md section 2.1) -----------------------
    source_ids: list[str] = Field(default_factory=list)
    primary_source_id: str | None = None
    is_subscribed: bool = False
    unread_chapters: int = 0
    last_chapter_at: str | None = None
    dedup: dict[str, Any] | None = None

    @classmethod
    def from_raw(
        cls,
        raw: RawTitle,
        *,
        source_name: str | None = None,
        is_favorite: bool = False,
        translation_status: str = "none",
        cover_width: int = COVER_PROXY_WIDTH,
    ) -> TitleCard:
        """Convert an adapter title into a :class:`TitleCard`."""
        cover = raw.cover_url
        # Only http(s) covers go through the image proxy; local sources already
        # publish a signed, relative URL.
        remote_cover = bool(cover) and cover.startswith(("http://", "https://"))
        return cls(
            id=encode_global_id(raw.source_id, raw.native_id),
            source_id=raw.source_id,
            source_name=source_name or raw.source_id,
            primary_source_id=raw.source_id,
            source_ids=[raw.source_id],
            title=raw.title or raw.native_id,
            alt_titles=list(raw.alt_titles or []),
            cover_url=cover,
            cover_proxy_url=proxy_url_for(cover, cover_width) if remote_cover else cover,
            type=normalize_type(raw.type, raw.original_language),
            status=normalize_status(raw.status),
            year=raw.year,
            original_language=normalize_language(raw.original_language),
            rating=raw.rating,
            genres=normalized_genres(raw.genres),
            chapters_count=raw.chapters_count,
            description=raw.description,
            is_favorite=is_favorite,
            translation_status=(
                translation_status
                if translation_status in {"none", "partial", "full"}
                else "none"
            ),
            updated_at=iso_z(raw.updated_at),
        )


class TitleDetail(TitleCard):
    """``GET /titles/{title_id}``: card plus contributors, tags, chapters, related."""

    authors: list[str] = Field(default_factory=list)
    artists: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    source_url: str | None = None
    chapters: list[Chapter] = Field(default_factory=list)
    related: list[TitleCard] = Field(default_factory=list)

    @classmethod
    def from_raw(  # type: ignore[override]
        cls,
        raw: RawTitle,
        *,
        source_name: str | None = None,
        is_favorite: bool = False,
        translation_status: str = "none",
        chapters: list[Chapter] | None = None,
        related: list[dict[str, Any] | TitleCard] | None = None,
    ) -> TitleDetail:
        """Convert an adapter title (with chapters) into a :class:`TitleDetail`."""
        card = TitleCard.from_raw(
            raw,
            source_name=source_name,
            is_favorite=is_favorite,
            translation_status=translation_status,
        )
        related_cards: list[TitleCard] = []
        for item in related or []:
            related_cards.append(
                item if isinstance(item, TitleCard) else TitleCard(**item)
            )
        return cls(
            **card.model_dump(),
            authors=list(raw.authors or []),
            artists=list(raw.artists or []),
            tags=unique_preserving_order(raw.tags or []),
            source_url=raw.source_url,
            chapters=chapters or [],
            related=related_cards,
        )


class CatalogPage(Page[TitleCard]):
    """``GET /catalog`` response envelope."""
