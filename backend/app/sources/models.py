"""Adapter-facing dataclasses.

These types are deliberately plain dataclasses (no pydantic, no SQLAlchemy) so a
plugin author needs nothing but the standard library to write a source. The API
layer converts them into the wire schemas in :mod:`app.schemas`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(slots=True)
class RawPage:
    """One page image. ``url`` may be http(s) or an already signed local URL."""

    index: int
    url: str
    width: int | None = None
    height: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """JSON-serializable representation (used by the adapter payload cache)."""
        return {
            "index": self.index,
            "url": self.url,
            "width": self.width,
            "height": self.height,
            "extra": self.extra,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RawPage:
        """Rebuild a page from :meth:`to_dict` output."""
        return cls(
            index=int(payload.get("index") or 0),
            url=str(payload.get("url") or ""),
            width=payload.get("width"),
            height=payload.get("height"),
            extra=dict(payload.get("extra") or {}),
        )


@dataclass(slots=True)
class RawChapter:
    """Chapter metadata as returned by an adapter."""

    source_id: str
    native_id: str
    title_native_id: str
    number: float | None = None
    volume: int | None = None
    title: str | None = None
    language: str | None = None
    pages_count: int | None = None
    published_at: datetime | str | None = None
    uploader: str | None = None
    external_url: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """JSON-serializable representation (used by the adapter payload cache)."""
        return {
            "source_id": self.source_id,
            "native_id": self.native_id,
            "title_native_id": self.title_native_id,
            "number": self.number,
            "volume": self.volume,
            "title": self.title,
            "language": self.language,
            "pages_count": self.pages_count,
            "published_at": self.published_at.isoformat()
            if isinstance(self.published_at, datetime)
            else self.published_at,
            "uploader": self.uploader,
            "external_url": self.external_url,
            "extra": self.extra,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RawChapter:
        """Rebuild a chapter from :meth:`to_dict` output."""
        return cls(
            source_id=str(payload.get("source_id") or ""),
            native_id=str(payload.get("native_id") or ""),
            title_native_id=str(payload.get("title_native_id") or ""),
            number=payload.get("number"),
            volume=payload.get("volume"),
            title=payload.get("title"),
            language=payload.get("language"),
            pages_count=payload.get("pages_count"),
            published_at=payload.get("published_at"),
            uploader=payload.get("uploader"),
            external_url=payload.get("external_url"),
            extra=dict(payload.get("extra") or {}),
        )


@dataclass(slots=True)
class RawTitle:
    """Title metadata as returned by an adapter.

    ``external_ids`` maps an upstream identifier space onto its id
    (``{"mangadex": "uuid", "mal": "12345", "anilist": "987"}``). ``docs/CONTRACTS.md``
    section 3 makes it part of the adapter contract because deterministic
    deduplication (D-07) is impossible without it; it is declared with a default so an
    existing adapter that does not provide it keeps working, and
    :func:`app.services.dedup.external_ids_from_raw` also looks inside ``extra`` for
    backwards compatibility.
    """

    source_id: str
    native_id: str
    title: str
    alt_titles: list[str] = field(default_factory=list)
    cover_url: str | None = None
    type: str | None = None
    status: str | None = None
    year: int | None = None
    original_language: str | None = None
    rating: float | None = None
    genres: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    chapters_count: int | None = None
    description: str | None = None
    authors: list[str] = field(default_factory=list)
    artists: list[str] = field(default_factory=list)
    source_url: str | None = None
    updated_at: datetime | str | None = None
    #: Upstream identifier spaces, e.g. ``{"mangadex": "…", "mal": "12345"}`` (v2).
    external_ids: dict[str, Any] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """JSON-serializable representation (used by the adapter payload cache)."""
        return {
            "source_id": self.source_id,
            "native_id": self.native_id,
            "title": self.title,
            "alt_titles": list(self.alt_titles),
            "cover_url": self.cover_url,
            "type": self.type,
            "status": self.status,
            "year": self.year,
            "original_language": self.original_language,
            "rating": self.rating,
            "genres": list(self.genres),
            "tags": list(self.tags),
            "chapters_count": self.chapters_count,
            "description": self.description,
            "authors": list(self.authors),
            "artists": list(self.artists),
            "source_url": self.source_url,
            "updated_at": self.updated_at.isoformat()
            if isinstance(self.updated_at, datetime)
            else self.updated_at,
            "external_ids": dict(self.external_ids or {}),
            "extra": self.extra,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RawTitle:
        """Rebuild a title from :meth:`to_dict` output."""
        return cls(
            source_id=str(payload.get("source_id") or ""),
            native_id=str(payload.get("native_id") or ""),
            title=str(payload.get("title") or ""),
            alt_titles=[str(item) for item in payload.get("alt_titles") or []],
            cover_url=payload.get("cover_url"),
            type=payload.get("type"),
            status=payload.get("status"),
            year=payload.get("year"),
            original_language=payload.get("original_language"),
            rating=payload.get("rating"),
            genres=[str(item) for item in payload.get("genres") or []],
            tags=[str(item) for item in payload.get("tags") or []],
            chapters_count=payload.get("chapters_count"),
            description=payload.get("description"),
            authors=[str(item) for item in payload.get("authors") or []],
            artists=[str(item) for item in payload.get("artists") or []],
            source_url=payload.get("source_url"),
            updated_at=payload.get("updated_at"),
            external_ids={
                str(key): value
                for key, value in (
                    payload.get("external_ids")
                    or (payload.get("extra") or {}).get("external_ids")
                    or {}
                ).items()
                if value not in ("", None)
            },
            extra=dict(payload.get("extra") or {}),
        )


@dataclass(slots=True)
class SearchQuery:
    """Normalized catalog query passed to adapters."""

    q: str | None = None
    genres: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    type: str | None = None
    status: str | None = None
    year_from: int | None = None
    year_to: int | None = None
    original_language: str | None = None
    languages: list[str] = field(default_factory=list)
    sort: str = "popular"
    page: int = 1
    page_size: int = 24


@dataclass(slots=True)
class SearchResult:
    """One page of adapter search results."""

    items: list[RawTitle] = field(default_factory=list)
    total: int | None = None
    page: int = 1
    page_size: int = 24
    has_more: bool | None = None


@dataclass(slots=True)
class ChapterList:
    """One page of adapter chapter listings."""

    items: list[RawChapter] = field(default_factory=list)
    total: int | None = None
    page: int = 1
    page_size: int = 100
    has_more: bool | None = None
