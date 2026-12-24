"""v2 schemas: subscriptions, the update feed and update jobs (section 1.6, 2.4-2.5)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from app.schemas.common import ApiModel, Page

#: Allowed ``notify_mode`` values (``docs/CONTRACTS.md`` section 2.5).
NotifyMode = Literal["all", "new_chapters", "muted"]

#: Default chapter filter of a fresh subscription.
DEFAULT_CHAPTERS_FILTER: dict[str, Any] = {
    "min_number": None,
    "language": None,
    "skip_fillers": False,
}


class ChaptersFilter(ApiModel):
    """``chapters_filter`` of a subscription (section 2.5)."""

    min_number: float | None = None
    language: str | None = None
    skip_fillers: bool = False


class SubscriptionModel(ApiModel):
    """One row of ``GET /subscriptions``."""

    title_id: str
    title_name: str | None = None
    cover_url: str | None = None
    created_at: str | None = None
    notify_mode: NotifyMode = "new_chapters"
    chapters_filter: dict[str, Any] = Field(default_factory=lambda: dict(DEFAULT_CHAPTERS_FILTER))
    last_notified_at: str | None = None
    unread_count: int = 0


class SubscriptionList(ApiModel):
    """``GET /subscriptions`` response."""

    items: list[SubscriptionModel] = Field(default_factory=list)


class SubscriptionCreate(ApiModel):
    """``POST /subscriptions`` body."""

    title_id: str
    notify_mode: NotifyMode = "new_chapters"
    chapters_filter: ChaptersFilter | None = None


class SubscriptionPatch(ApiModel):
    """``PATCH /subscriptions/{title_id}`` body (every field optional)."""

    notify_mode: NotifyMode | None = None
    chapters_filter: ChaptersFilter | None = None


class UpdateEntry(ApiModel):
    """``UpdateEntry`` (section 2.4) - one entry of the ``/updates`` feed."""

    id: str
    kind: Literal["chapter", "title"]
    title_id: str
    title_name: str | None = None
    cover_url: str | None = None
    chapter_id: str | None = None
    chapter_number: float | None = None
    chapter_title: str | None = None
    source_id: str | None = None
    detected_at: str | None = None
    notified: bool = False


class UpdateFeed(Page[UpdateEntry]):
    """``GET /updates`` response."""


class UpdateJobStatus(ApiModel):
    """``GET /updates/jobs/{job_id}`` response."""

    id: str
    status: Literal["queued", "running", "completed", "failed"]
    started_at: str | None = None
    finished_at: str | None = None
    sources_total: int | None = None
    sources_ok: int | None = None
    sources_failed: int | None = None
    new_titles: int | None = None
    new_chapters: int | None = None
    error: str | None = None
    triggered_by: str | None = None


class RefreshResponse(ApiModel):
    """``POST /updates/refresh`` response (asynchronous job handle)."""

    job_id: str
    status: str = "queued"
    detail: str | None = None


class AckRequest(ApiModel):
    """``POST /updates/ack`` body."""

    ids: list[str] = Field(default_factory=list)
    all: bool = False


class AckResponse(ApiModel):
    """``POST /updates/ack`` response."""

    acknowledged: int = 0
