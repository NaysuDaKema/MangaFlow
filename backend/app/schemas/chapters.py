"""Chapter and reader-page schemas."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import Field

from app.core.ids import encode_global_id
from app.schemas.common import ApiModel, iso_z
from app.services.images import proxy_url_for

if TYPE_CHECKING:  # pragma: no cover - typing only
    from app.sources.models import RawChapter, RawPage


class Page(ApiModel):
    """One reader page (image) of a chapter."""

    index: int
    url: str
    proxy_url: str | None = None
    width: int | None = None
    height: int | None = None
    translated: bool = False
    translation_url: str | None = None
    page_hash: str | None = None

    @classmethod
    def from_raw(
        cls,
        raw: RawPage,
        *,
        index: int | None = None,
        width: int | None = None,
        translation_hash: str | None = None,
    ) -> Page:
        """Convert an adapter page into the wire model.

        ``proxy_url`` keeps pointing at ``/api/v1/image`` for http(s) sources; the
        ``local_folder`` source publishes an already signed relative URL instead.
        """
        page_index = raw.index if index is None else index
        url = raw.url
        is_remote = url.startswith(("http://", "https://"))
        return cls(
            index=page_index,
            url=url,
            proxy_url=proxy_url_for(url) if is_remote else url,
            width=raw.width if raw.width is not None else width,
            height=raw.height,
            translated=bool(translation_hash),
            translation_url=f"/api/v1/translate/{translation_hash}" if translation_hash else None,
            page_hash=translation_hash,
        )


class Chapter(ApiModel):
    """Chapter metadata (``docs/API.md`` section 4)."""

    id: str
    title_id: str
    source_id: str
    number: float | None = None
    volume: int | None = None
    title: str | None = None
    language: str | None = None
    pages_count: int | None = None
    published_at: str | None = None
    uploader: str | None = None
    is_bookmarked: bool = False
    is_downloaded: bool = False
    read: bool = False
    progress: float | None = None

    @classmethod
    def from_raw(
        cls,
        raw: RawChapter,
        *,
        is_bookmarked: bool = False,
        is_downloaded: bool = False,
        read: bool = False,
        progress: float | None = None,
    ) -> Chapter:
        """Convert an adapter chapter into the wire model."""
        return cls(
            id=encode_global_id(raw.source_id, raw.native_id),
            title_id=encode_global_id(raw.source_id, raw.title_native_id),
            source_id=raw.source_id,
            number=raw.number,
            volume=raw.volume,
            title=raw.title,
            language=raw.language,
            pages_count=raw.pages_count,
            published_at=iso_z(raw.published_at),
            uploader=raw.uploader,
            is_bookmarked=is_bookmarked,
            is_downloaded=is_downloaded,
            read=read,
            progress=progress,
        )

    @classmethod
    def from_snapshot(cls, snapshot: dict[str, Any], **overrides: Any) -> Chapter:
        """Rebuild a chapter from a stored JSON snapshot (bookmarks/downloads)."""
        data: dict[str, Any] = {
            "id": snapshot.get("id"),
            "title_id": snapshot.get("title_id"),
            "source_id": snapshot.get("source_id"),
            "number": snapshot.get("number"),
            "volume": snapshot.get("volume"),
            "title": snapshot.get("title"),
            "language": snapshot.get("language"),
            "pages_count": snapshot.get("pages_count"),
            "published_at": snapshot.get("published_at"),
            "uploader": snapshot.get("uploader"),
        }
        data.update(overrides)
        return cls(**data)

    def to_snapshot(self) -> dict[str, Any]:
        """Serializable subset stored with a bookmark."""
        return self.model_dump()


class ChapterDetail(Chapter):
    """``GET /chapters/{chapter_id}``: chapter metadata plus its pages."""

    pages: list[Page] = Field(default_factory=list)


class ChapterPages(ApiModel):
    """``GET /pages`` response."""

    chapter_id: str
    pages: list[Page] = Field(default_factory=list)
