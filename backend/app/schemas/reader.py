"""Reader-related schemas: per-series reader settings (contract section 2.7) and the
per-title glossary (D-04).

Both are "profile → title" objects: the per-series settings are keyed by the profile,
the glossary is shared per title (it feeds the translation worker).
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.schemas.common import ApiModel

#: ``mode`` of the reader; ``None`` inherits the global setting.
ReaderMode = Literal["paged", "webtoon"]

#: ``fit`` of the reader; ``None`` inherits the global setting.
ReaderFit = Literal["width", "height", "screen"]


class ReaderSettingsPerSeries(ApiModel):
    """``GET``/``PUT /library/settings/per-series/{title_id}`` response (section 2.7).

    Every field except ``title_id`` may be ``None``, which means "inherit the global
    reader setting".
    """

    title_id: str
    mode: ReaderMode | None = None
    fit: ReaderFit | None = None
    brightness: float | None = None
    rtl: bool | None = None
    preload_count: int | None = None
    updated_at: str | None = None


class ReaderSettingsUpdate(ApiModel):
    """``PUT`` body: a partial object, every field optional (section 2.7)."""

    mode: ReaderMode | None = None
    fit: ReaderFit | None = None
    brightness: float | None = None
    rtl: bool | None = None
    preload_count: int | None = None


class GlossaryEntry(ApiModel):
    """One glossary term pair (``glossaries`` table, D-04)."""

    source_term: str
    target_term: str
    case_sensitive: bool = False
    note: str | None = None
    updated_at: str | None = None


class GlossaryList(ApiModel):
    """``GET /titles/{title_id}/glossary`` response."""

    title_id: str
    items: list[GlossaryEntry] = Field(default_factory=list)
    updated_at: str | None = None


class GlossaryUpdate(ApiModel):
    """``PUT /titles/{title_id}/glossary`` body: the full replacement set."""

    items: list[GlossaryEntry] = Field(default_factory=list)
