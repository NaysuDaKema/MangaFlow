"""Source adapters: the plugin layer.

Built-in adapters live in :mod:`app.sources.builtin`; user-supplied ones are dropped
into ``app/sources/plugins/`` and discovered dynamically by
:class:`app.sources.registry.SourceRegistry`.
"""

from __future__ import annotations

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

__all__ = [
    "ChapterList",
    "RawChapter",
    "RawPage",
    "RawTitle",
    "SearchQuery",
    "SearchResult",
    "SourceAdapter",
    "SourceCapabilities",
    "SourceRegistry",
]
