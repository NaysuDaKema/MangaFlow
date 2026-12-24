"""Deduplication endpoints (``docs/CONTRACTS.md`` section 1.2, D-07).

* ``GET /dedup/candidates`` - the fuzzy review queue;
* ``POST /dedup/candidates/{id}/resolve`` - ``accept`` / ``reject``;
* ``POST /titles/{title_id}/merge`` - manual merge;
* ``POST /titles/{title_id}/unmerge`` - the inverse operation;
* ``GET /titles/{title_id}/sources`` - which sources a (merged) title came from.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import select

from app.api.deps import SessionDep
from app.core.errors import BadRequestError, NotFoundError
from app.core.logging import get_logger
from app.core.metrics import dedup_unmerges
from app.core.timeutil import iso_ms
from app.db.models_v2 import DedupCandidate, Title
from app.schemas.dedup import (
    DedupCandidateItem,
    DedupCandidateList,
    DedupResolveRequest,
    MergeRequest,
    MergeResponse,
    TitleSourcesResponse,
    UnmergeRequest,
)
from app.services.dedup import merge_titles, resolve_candidate
from app.services.title_view import title_sources

logger = get_logger("api.dedup")

router = APIRouter(tags=["dedup"])


def _candidate_model(row: DedupCandidate) -> DedupCandidateItem:
    """Serialise a candidate row."""
    return DedupCandidateItem(
        id=row.id,
        left_title_id=row.left_title_id,
        right_title_id=row.right_title_id,
        score=row.score,
        method=row.method,
        evidence=dict(row.evidence or {}),
        status=row.status,
        created_at=iso_ms(row.created_at),
        resolved_at=iso_ms(row.resolved_at),
    )


@router.get("/dedup/candidates", response_model=DedupCandidateList, summary="Dedup queue")
async def list_candidates(
    session: SessionDep,
    status_filter: Annotated[
        str, Query(alias="status", description="pending|accepted|rejected|all")
    ] = "pending",
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> DedupCandidateList:
    """Fuzzy matches waiting for a human decision, best score first."""
    statement = select(DedupCandidate)
    if status_filter != "all":
        statement = statement.where(DedupCandidate.status == status_filter)
    rows = list(
        (
            await session.scalars(
                statement.order_by(DedupCandidate.score.desc()).limit(limit)
            )
        ).all()
    )
    return DedupCandidateList(items=[_candidate_model(row) for row in rows])


@router.post(
    "/dedup/candidates/{candidate_id}/resolve",
    response_model=DedupCandidateItem,
    summary="Resolve a dedup candidate",
)
async def resolve_dedup_candidate(
    candidate_id: str,
    payload: DedupResolveRequest,
    session: SessionDep,
) -> DedupCandidateItem:
    """``accept`` merges the pair, ``reject`` keeps them apart."""
    row = await session.get(DedupCandidate, candidate_id)
    if row is None:
        raise NotFoundError(f"Unknown dedup candidate: {candidate_id}")
    if row.status != "pending":
        raise BadRequestError(f"Candidate {candidate_id} is already {row.status}")
    await resolve_candidate(
        session,
        row,
        action=payload.action,
        performed_by=payload.performed_by or "user",
    )
    return _candidate_model(row)


@router.post(
    "/titles/{title_id}/merge", response_model=MergeResponse, summary="Merge titles manually"
)
async def merge_title(
    title_id: str,
    payload: MergeRequest,
    session: SessionDep,
) -> MergeResponse:
    """Merge ``merge_with`` into ``title_id`` (journaled, reversible)."""
    canonical = await session.get(Title, title_id)
    if canonical is None:
        raise NotFoundError(f"Unknown title: {title_id}")
    other = await session.get(Title, payload.merge_with)
    if other is None:
        raise NotFoundError(f"Unknown title: {payload.merge_with}")
    if canonical.id == other.id:
        raise BadRequestError("A title cannot be merged into itself")
    journal = await merge_titles(
        session,
        canonical,
        other,
        method=payload.method or "manual",
        score=payload.score,
        performed_by=payload.performed_by or "user",
    )
    return MergeResponse(
        merge_id=journal.id,
        canonical_title_id=canonical.id,
        merged_title_ids=list(journal.merged_title_ids or []),
        method=journal.method,
        score=journal.score,
    )


@router.post(
    "/titles/{title_id}/unmerge", response_model=MergeResponse, summary="Undo a merge"
)
async def unmerge_title(
    title_id: str,
    session: SessionDep,
    payload: UnmergeRequest | None = None,
) -> MergeResponse:
    """Replay the merge journal and restore the pre-merge state (D-07)."""
    from app.services.dedup import unmerge_titles

    body = payload or UnmergeRequest()
    journal = await unmerge_titles(
        session,
        title_id,
        merge_id=body.merge_id,
        performed_by=body.performed_by or "user",
    )
    if journal is None:
        raise NotFoundError(f"No active merge found for title: {title_id}")
    dedup_unmerges.inc()
    return MergeResponse(
        merge_id=journal.id,
        canonical_title_id=journal.canonical_title_id,
        merged_title_ids=list(journal.merged_title_ids or []),
        method=journal.method,
        score=journal.score,
        reverted=True,
    )


@router.get(
    "/titles/{title_id}/sources",
    response_model=TitleSourcesResponse,
    summary="Contributing sources of a title",
)
async def get_title_sources(title_id: str, session: SessionDep) -> TitleSourcesResponse:
    """Sources a title was assembled from after deduplication."""
    return await title_sources(session, title_id)
