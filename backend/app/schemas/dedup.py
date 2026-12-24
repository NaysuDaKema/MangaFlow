"""v2 schemas: deduplication and title merging (section 1.2, D-07)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from app.schemas.common import ApiModel

#: Allowed resolution actions for a fuzzy candidate.
CandidateResolution = Literal["accept", "reject"]


class DedupCandidateItem(ApiModel):
    """One entry of ``GET /dedup/candidates``."""

    id: str
    left_title_id: str
    right_title_id: str
    score: float
    method: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    status: str = "pending"
    created_at: str | None = None
    resolved_at: str | None = None


class DedupCandidateList(ApiModel):
    """``GET /dedup/candidates`` response."""

    items: list[DedupCandidateItem] = Field(default_factory=list)


class DedupResolveRequest(ApiModel):
    """``POST /dedup/candidates/{id}/resolve`` body."""

    action: CandidateResolution
    performed_by: str | None = None


class MergeRequest(ApiModel):
    """``POST /titles/{title_id}/merge`` body."""

    merge_with: str
    method: str = "manual"
    score: float | None = None
    performed_by: str | None = None


class MergeResponse(ApiModel):
    """Result of a (possibly automatic) merge."""

    merge_id: str
    canonical_title_id: str
    merged_title_ids: list[str] = Field(default_factory=list)
    method: str
    score: float | None = None
    reverted: bool = False


class UnmergeRequest(ApiModel):
    """``POST /titles/{title_id}/unmerge`` body (all fields optional)."""

    merge_id: str | None = None
    performed_by: str | None = None


class TitleSource(ApiModel):
    """One contributing source of a (possibly merged) title."""

    source_id: str
    source_ids: list[str] = Field(default_factory=list)
    native_id: str | None = None
    title: str | None = None
    cover_url: str | None = None
    year: int | None = None
    rating: float | None = None
    merged: bool = False


class TitleSourcesResponse(ApiModel):
    """``GET /titles/{title_id}/sources`` response."""

    title_id: str
    primary_source_id: str | None = None
    source_ids: list[str] = Field(default_factory=list)
    items: list[TitleSource] = Field(default_factory=list)
    dedup: dict[str, Any] = Field(default_factory=dict)
