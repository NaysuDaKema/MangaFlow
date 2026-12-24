"""Shared pytest fixtures.

``app`` builds a fresh application (temporary SQLite file, temporary cache dir,
temporary plugins dir) and runs its lifespan; ``client`` is an ``httpx`` async client
bound to that app through ``ASGITransport``. Network sources are disabled and a
deterministic :class:`FakeSource` is registered instead, so the suite is fully
offline.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# Environment must be in place before ``app.core.config`` is imported anywhere.
os.environ["MANGAFLOW_ENV"] = "test"
# D-14: a loopback bind serves GET /metrics openly; a token is required otherwise.
os.environ["MANGAFLOW_HOST"] = "127.0.0.1"
os.environ["MANGAFLOW_SECRET_KEY"] = "test-secret-key"
os.environ["MANGAFLOW_RATE_LIMIT_ENABLED"] = "false"
os.environ["MANGAFLOW_TRANSLATOR_ENABLED"] = "true"
os.environ["MANGAFLOW_SOURCES"] = "mangadex,localfolder"
os.environ["MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS"] = "false"
os.environ["MANGAFLOW_LOG_LEVEL"] = "WARNING"

from app.core.config import Settings, get_settings
from app.core.errors import NotFoundError
from app.sources.base import SourceAdapter, SourceCapabilities
from app.sources.models import (
    ChapterList,
    RawChapter,
    RawPage,
    RawTitle,
    SearchQuery,
    SearchResult,
)
from app.sources.registry import SourceRegistry


class FakeSource(SourceAdapter):
    """Deterministic in-memory source used by every API test."""

    id = "fake"
    name = "Fake source"
    version = "1.0.0"
    homepage = "https://example.invalid"
    languages = ("ja", "ko", "zh")
    content_types = ("manga", "manhwa", "manhua")
    legal_note = "Test fixture; no network access."
    capabilities = SourceCapabilities(
        search=True, browse=True, chapters=True, pages=True, genres=False
    )

    TITLES: tuple[dict[str, Any], ...] = (
        {
            "native_id": "t1",
            "title": "Alpha",
            "alt_titles": ["Альфа"],
            "type": "manga",
            "status": "ongoing",
            "year": 2020,
            "original_language": "ja",
            "genres": ["action", "drama"],
            "tags": ["magic"],
            "rating": 8.5,
            "updated_at": "2026-01-05T18:22:31Z",
        },
        {
            "native_id": "t2",
            "title": "Beta",
            "alt_titles": [],
            "type": "manhwa",
            "status": "completed",
            "year": 2019,
            "original_language": "ko",
            "genres": ["romance"],
            "tags": [],
            "rating": 7.0,
            "updated_at": "2026-01-04T10:00:00Z",
        },
        {
            "native_id": "t3",
            "title": "Gamma",
            "alt_titles": ["Гамма"],
            "type": "manhua",
            "status": "hiatus",
            "year": 2021,
            "original_language": "zh",
            "genres": ["fantasy", "action"],
            "tags": ["isekai"],
            "rating": 9.1,
            "updated_at": "2026-01-06T08:30:00Z",
        },
    )

    CHAPTERS: dict[str, tuple[dict[str, Any], ...]] = {
        "t1": (
            {"native_id": "t1-c1", "number": 1.0, "volume": 1, "pages": 2},
            {"native_id": "t1-c2", "number": 2.5, "volume": 1, "pages": 3},
            {"native_id": "t1-c3", "number": 10.0, "volume": 2, "pages": 1},
        ),
        "t2": ({"native_id": "t2-c1", "number": 1.0, "volume": 1, "pages": 2},),
        "t3": ({"native_id": "t3-c1", "number": 1.0, "volume": None, "pages": 2},),
    }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.calls = 0

    def _raw_title(self, entry: dict[str, Any]) -> RawTitle:
        return RawTitle(
            source_id=self.id,
            native_id=str(entry["native_id"]),
            title=str(entry["title"]),
            alt_titles=list(entry["alt_titles"]),
            cover_url=f"https://cdn.example.invalid/{entry['native_id']}/cover.jpg",
            type=str(entry["type"]),
            status=str(entry["status"]),
            year=int(entry["year"]),
            original_language=str(entry["original_language"]),
            rating=float(entry["rating"]),
            genres=list(entry["genres"]),
            tags=list(entry["tags"]),
            chapters_count=len(self.CHAPTERS[str(entry["native_id"])]),
            description=f"{entry['title']} description",
            authors=["Author"],
            artists=["Artist"],
            source_url=f"https://example.invalid/title/{entry['native_id']}",
            updated_at=str(entry["updated_at"]),
        )

    def _raw_chapter(self, title_id: str, entry: dict[str, Any]) -> RawChapter:
        return RawChapter(
            source_id=self.id,
            native_id=str(entry["native_id"]),
            title_native_id=title_id,
            number=entry["number"],
            volume=entry["volume"],
            title=f"Chapter {entry['number']}",
            language="en",
            pages_count=int(entry["pages"]),
            published_at="2025-11-02T10:00:00Z",
            uploader="fake-group",
        )

    def _find_title(self, native_id: str) -> dict[str, Any]:
        for entry in self.TITLES:
            if entry["native_id"] == native_id:
                return entry
        raise NotFoundError(f"fake title {native_id!r} not found")

    async def health(self) -> None:
        """Always healthy."""
        return None

    async def search(self, query: SearchQuery) -> SearchResult:
        """Filter, sort and paginate the fixture titles."""
        self.calls += 1
        entries = list(self.TITLES)
        if query.q:
            needle = query.q.casefold()
            entries = [item for item in entries if needle in str(item["title"]).casefold()]
        if query.genres or query.tags:
            wanted = [*(query.genres or []), *(query.tags or [])]
            entries = [
                item
                for item in entries
                if all(
                    value in list(item["genres"]) + list(item["tags"]) for value in wanted
                )
            ]
        if query.type:
            entries = [item for item in entries if item["type"] == query.type]
        if query.status:
            entries = [item for item in entries if item["status"] == query.status]
        if query.year_from is not None:
            entries = [item for item in entries if int(item["year"]) >= query.year_from]
        if query.year_to is not None:
            entries = [item for item in entries if int(item["year"]) <= query.year_to]
        if query.original_language:
            entries = [
                item
                for item in entries
                if item["original_language"] == query.original_language
            ]
        if query.sort == "title":
            entries.sort(key=lambda item: str(item["title"]))
        elif query.sort == "rating":
            entries.sort(key=lambda item: float(item["rating"]), reverse=True)
        elif query.sort == "chapters":
            entries.sort(
                key=lambda item: len(self.CHAPTERS[str(item["native_id"])]), reverse=True
            )
        elif query.sort == "latest":
            entries.sort(key=lambda item: str(item["updated_at"]), reverse=True)

        total = len(entries)
        start = (max(1, query.page) - 1) * query.page_size
        window = entries[start : start + query.page_size]
        return SearchResult(
            items=[self._raw_title(item) for item in window],
            total=total,
            page=max(1, query.page),
            page_size=query.page_size,
            has_more=start + len(window) < total,
        )

    async def get_title(self, native_id: str) -> RawTitle:
        """Return one fixture title."""
        return self._raw_title(self._find_title(native_id))

    async def get_chapters(
        self,
        title_native_id: str,
        *,
        page: int = 1,
        page_size: int = 100,
        languages: list[str] | None = None,
    ) -> ChapterList:
        """Return the fixture chapters of one title."""
        self._find_title(title_native_id)
        entries = list(self.CHAPTERS.get(title_native_id, ()))
        total = len(entries)
        start = (max(1, page) - 1) * page_size
        window = entries[start : start + page_size]
        return ChapterList(
            items=[self._raw_chapter(title_native_id, item) for item in window],
            total=total,
            page=max(1, page),
            page_size=page_size,
            has_more=start + len(window) < total,
        )

    async def get_chapter(self, chapter_native_id: str) -> RawChapter:
        """Return one fixture chapter."""
        for title_id, entries in self.CHAPTERS.items():
            for entry in entries:
                if entry["native_id"] == chapter_native_id:
                    return self._raw_chapter(title_id, entry)
        raise NotFoundError(f"fake chapter {chapter_native_id!r} not found")

    async def get_pages(self, chapter_native_id: str) -> list[RawPage]:
        """Return two pages per fixture chapter."""
        chapter = await self.get_chapter(chapter_native_id)
        count = chapter.pages_count or 2
        return [
            RawPage(
                index=index,
                url=f"https://cdn.example.invalid/{chapter_native_id}/{index + 1}.png",
                width=800,
                height=1200,
            )
            for index in range(count)
        ]

    async def get_related(self, title_native_id: str) -> list[RawTitle]:
        """Return one related fixture title."""
        return [
            self._raw_title(entry)
            for entry in self.TITLES
            if entry["native_id"] != title_native_id
        ][:1]


@pytest_asyncio.fixture
async def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A started application with an isolated database, cache and plugin dir."""
    monkeypatch.setenv(
        "MANGAFLOW_DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'test.db').as_posix()}"
    )
    monkeypatch.setenv("MANGAFLOW_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("MANGAFLOW_PLUGINS_DIR", str(tmp_path / "plugins"))
    get_settings.cache_clear()

    from app.main import create_app

    application = create_app(Settings())
    async with application.router.lifespan_context(application):
        registry: SourceRegistry = application.state.registry
        source = FakeSource(settings=application.state.settings)
        registry.register(source, builtin=True)
        for adapter in registry.all():
            if adapter.id != source.id:
                adapter.enabled = False
        application.state.fake_source = source
        yield application
    get_settings.cache_clear()


@pytest_asyncio.fixture
async def client(app: Any) -> Any:
    """Async HTTP client speaking to the app through ASGITransport."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test/api/v1") as http:
        yield http
