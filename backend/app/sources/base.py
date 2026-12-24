"""Source adapter contract.

A source is any class that subclasses :class:`SourceAdapter`, sets a non-empty
``id`` and implements the methods matching its :class:`SourceCapabilities`.
"""

from __future__ import annotations

from abc import ABC
from dataclasses import dataclass, field
from typing import Any, ClassVar

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.schemas.common import SourceInfo
from app.sources.models import (
    ChapterList,
    RawChapter,
    RawPage,
    RawTitle,
    SearchQuery,
    SearchResult,
)

logger = get_logger("sources")


@dataclass(frozen=True, slots=True)
class SourceCapabilities:
    """What an adapter can do; the API refuses unsupported operations."""

    search: bool = True
    browse: bool = True
    chapters: bool = True
    pages: bool = True
    genres: bool = False
    requires_network: bool = True


class SourceAdapter(ABC):  # noqa: B024 - the contract is enforced per call, not at import
    """Base class for every source adapter (built-in or plugin).

    Class attributes describe the source; instance state holds its configuration.
    Adapters must be cheap to construct: no network or filesystem access in
    ``__init__`` (a broken plugin would otherwise break startup).
    """

    id: ClassVar[str] = ""
    name: ClassVar[str] = ""
    version: ClassVar[str] = "1.0.0"
    icon_url: ClassVar[str | None] = None
    homepage: ClassVar[str | None] = None
    languages: ClassVar[tuple[str, ...]] = ()
    content_types: ClassVar[tuple[str, ...]] = ("manga", "manhwa", "manhua")
    legal_note: ClassVar[str] = ""
    capabilities: ClassVar[SourceCapabilities] = SourceCapabilities()
    config_schema: ClassVar[dict[str, Any]] = {}
    requires_config: ClassVar[bool] = False

    def __init__(
        self,
        config: dict[str, Any] | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings: Settings = settings or get_settings()
        self.config: dict[str, Any] = {}
        self.enabled: bool = True
        self.configure(config or {})

    # ------------------------------------------------------------- lifecycle
    def configure(self, config: dict[str, Any]) -> None:
        """Apply the adapter's own configuration object (may be empty)."""
        self.config = dict(config or {})

    def is_configured(self) -> bool:
        """True when the adapter has everything it needs to answer requests."""
        return not self.requires_config or bool(self.config)

    def config_status(self) -> tuple[bool, str | None]:
        """``(is_ready, message)``; message explains a 409 when not ready."""
        if not self.is_configured():
            return False, f"Source '{self.id}' requires configuration"
        return True, None

    async def aclose(self) -> None:
        """Release any held resources (HTTP clients, file handles)."""
        return None

    # --------------------------------------------------------------- health
    async def health(self) -> None:
        """Cheap liveness probe; raise to report an unhealthy source."""
        return None

    # -------------------------------------------------------------- contract
    async def search(self, query: SearchQuery) -> SearchResult:
        """Search/browse the catalog. Required when ``capabilities.search``."""
        raise NotImplementedError(f"{type(self).__name__}.search is not implemented")

    async def get_title(self, native_id: str) -> RawTitle:
        """Fetch one title by its upstream id."""
        raise NotImplementedError(f"{type(self).__name__}.get_title is not implemented")

    async def get_chapters(
        self,
        title_native_id: str,
        *,
        page: int = 1,
        page_size: int = 100,
        languages: list[str] | None = None,
    ) -> ChapterList:
        """List the chapters of one title (paginated)."""
        raise NotImplementedError(f"{type(self).__name__}.get_chapters is not implemented")

    async def get_chapter(self, chapter_native_id: str) -> RawChapter:
        """Fetch one chapter's metadata."""
        raise NotImplementedError(f"{type(self).__name__}.get_chapter is not implemented")

    async def get_pages(self, chapter_native_id: str) -> list[RawPage]:
        """List the page images of one chapter."""
        raise NotImplementedError(f"{type(self).__name__}.get_pages is not implemented")

    async def get_related(self, title_native_id: str) -> list[RawTitle]:
        """Optional: related titles for the detail screen (default: none)."""
        return []

    # --------------------------------------------------------------- helpers
    def to_info(
        self, *, enabled: bool | None = None, healthy: bool | None = None
    ) -> SourceInfo:
        """Describe this adapter for ``GET /sources``."""
        return SourceInfo(
            id=self.id,
            name=self.name or self.id,
            version=self.version,
            icon_url=self.icon_url,
            homepage=self.homepage,
            languages=list(self.languages),
            content_types=list(self.content_types),
            enabled=self.enabled if enabled is None else enabled,
            requires_config=self.requires_config,
            config_schema=dict(self.config_schema),
            legal_note=self.legal_note,
            healthy=healthy,
        )

    def describe(self) -> dict[str, Any]:
        """Log-friendly summary (never includes config values)."""
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "requires_config": self.requires_config,
        }

    def __repr__(self) -> str:  # pragma: no cover - debugging helper
        return f"<{type(self).__name__} id={self.id!r} enabled={self.enabled}>"


@dataclass(slots=True)
class AdapterSpec:
    """Description of a discovered adapter (source id -> module that provided it)."""

    source_id: str
    module: str
    origin: str
    builtin: bool = False
    tags: list[str] = field(default_factory=list)
