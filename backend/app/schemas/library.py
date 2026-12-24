"""Library request/response schemas (favorites, history, bookmarks, downloads)."""

from __future__ import annotations

from pydantic import Field

from app.schemas.chapters import Chapter
from app.schemas.common import ApiModel, Page
from app.schemas.common import ClearedResponse as ClearedResponse  # re-export (v1 import path)


class HistoryEntry(ApiModel):
    """One reading-history row (``docs/API.md`` section 8)."""

    title_id: str
    chapter_id: str | None = None
    title_name: str | None = None
    cover_url: str | None = None
    chapter_number: float | None = None
    page: int = 0
    pages_count: int | None = None
    progress: float | None = None
    updated_at: str | None = None


class HistoryPage(Page[HistoryEntry]):
    """``GET /library/history`` response."""


class TitleIdRequest(ApiModel):
    """``POST /library/favorites`` body."""

    title_id: str


class FavoriteToggleResponse(ApiModel):
    """Favorites add/remove acknowledgement."""

    ok: bool = True
    is_favorite: bool = True


class ProgressRequest(ApiModel):
    """``POST /library/progress`` body."""

    title_id: str
    chapter_id: str | None = None
    page: int = 0
    pages_count: int | None = None


class ChapterIdRequest(ApiModel):
    """``POST /library/bookmarks`` body."""

    chapter_id: str


class BookmarkToggleResponse(ApiModel):
    """Bookmarks add/remove acknowledgement."""

    ok: bool = True
    is_bookmarked: bool = True


class BookmarkList(ApiModel):
    """``GET /library/bookmarks`` response."""

    items: list[Chapter] = Field(default_factory=list)


class DownloadItem(ApiModel):
    """One offline chapter recorded by the client."""

    chapter_id: str
    title_id: str | None = None
    title_name: str | None = None
    chapter_number: float | None = None
    pages_count: int | None = None
    cached_at: str | None = None


class DownloadRequest(ApiModel):
    """``POST /library/downloads`` body."""

    chapter_id: str
    title_id: str | None = None
    title_name: str | None = None
    chapter_number: float | None = None
    pages_count: int | None = None


class DownloadList(ApiModel):
    """``GET /library/downloads`` response."""

    items: list[DownloadItem] = Field(default_factory=list)
