"""OPDS endpoints (``docs/CONTRACTS.md`` section 1.7) - **catalog only**.

``GET /opds`` (OPDS 2.0 JSON), ``GET /opds/1.2`` (Atom XML) and ``GET /opds/search``
publish the canonical catalog to a reader. Per D-08 OPDS is explicitly *not* a progress
synchronization mechanism: no endpoint here reads or writes ``sync_state``, and the Atom
feed never contains reading progress, bookmarks or conflicts.
"""

from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, Query, Response

from app.api.deps import SessionDep, SettingsDep
from app.core.errors import ConflictError
from app.services.opds import (
    OPDS_ATOM_TYPE,
    OPDS_JSON_TYPE,
    build_catalog,
    render_atom,
)

router = APIRouter(tags=["opds"])

MAX_PAGE_SIZE = 100
BASE_URL = "/api/v1"


def _ensure_enabled(settings: SettingsDep) -> None:
    """``MANGAFLOW_OPDS_ENABLED=false`` turns the catalog off."""
    if not settings.opds_enabled:
        raise ConflictError("OPDS is disabled (MANGAFLOW_OPDS_ENABLED)")


@router.get("/opds", summary="OPDS 2.0 catalog (JSON)")
async def opds_catalog(
    session: SessionDep,
    settings: SettingsDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
) -> Response:
    """OPDS 2.0 feed of the catalog (never of the reading state)."""
    _ensure_enabled(settings)
    feed = await build_catalog(session, page=page, page_size=page_size, base_url=BASE_URL)
    return Response(
        content=json.dumps(feed.model_dump(), ensure_ascii=False),
        media_type=OPDS_JSON_TYPE,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/opds/1.2", summary="OPDS 1.2 catalog (Atom XML)")
async def opds_atom(
    session: SessionDep,
    settings: SettingsDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
) -> Response:
    """OPDS 1.2 (Atom) feed of the same catalog."""
    _ensure_enabled(settings)
    feed = await build_catalog(session, page=page, page_size=page_size, base_url=BASE_URL)
    return Response(content=render_atom(feed, base_url=BASE_URL), media_type=OPDS_ATOM_TYPE)


@router.get("/opds/search", summary="OPDS search")
async def opds_search(
    session: SessionDep,
    settings: SettingsDep,
    q: Annotated[str, Query(description="Search terms")] = "",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
) -> Response:
    """Search the catalog and answer with an OPDS 2.0 feed."""
    _ensure_enabled(settings)
    feed = await build_catalog(
        session, query=q or None, page=page, page_size=page_size, base_url=BASE_URL
    )
    return Response(
        content=json.dumps(feed.model_dump(), ensure_ascii=False),
        media_type=OPDS_JSON_TYPE,
        headers={"Cache-Control": "no-store"},
    )
