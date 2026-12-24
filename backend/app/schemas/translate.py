"""Translation schemas (backend side of ``docs/API.md`` section 5)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.schemas.common import ApiModel


class TranslateRequest(ApiModel):
    """``POST /translate`` body."""

    page_url: str
    source_lang: str | None = None
    target_lang: str = "ru"
    engine: str | None = None
    force: bool = False
    title_id: str | None = None
    chapter_id: str | None = None
    page_index: int | None = None


class TranslateResponse(ApiModel):
    """``POST /translate`` result; the PNG itself is served from ``image_url``."""

    page_hash: str
    cached: bool = False
    engine: str | None = None
    source_lang: str | None = None
    target_lang: str | None = None
    blocks: int = 0
    image_url: str
    width: int | None = None
    height: int | None = None
    elapsed_ms: int = 0


class BatchPage(ApiModel):
    """One page entry of a batch translation request."""

    page_url: str
    page_index: int | None = None


class BatchRequest(ApiModel):
    """``POST /translate/batch`` body."""

    pages: list[BatchPage] = Field(default_factory=list)
    target_lang: str = "ru"
    engine: str | None = None
    force: bool = False
    source_lang: str | None = None
    title_id: str | None = None
    chapter_id: str | None = None


class BatchFailure(ApiModel):
    """A page that could not be translated inside a batch."""

    page_url: str
    page_index: int | None = None
    error: str


class BatchResponse(ApiModel):
    """``POST /translate/batch`` response (processed inline, ``completed``)."""

    job_id: str
    status: Literal["completed", "running"] = "completed"
    results: list[TranslateResponse] = Field(default_factory=list)
    failed: list[BatchFailure] = Field(default_factory=list)


class CacheStats(ApiModel):
    """``GET /translate/cache/stats`` response."""

    entries: int = 0
    bytes: int = 0
    hits: int = 0
    misses: int = 0
    hit_rate: float = 0.0


class CacheClearResponse(ApiModel):
    """``DELETE /translate/cache`` response."""

    cleared: int = 0
    bytes_freed: int = 0
