"""Source plugin endpoints (``docs/API.md`` section 2)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import RegistryDep, SessionDep
from app.db.models import SourceConfig
from app.schemas.common import (
    EnableRequest,
    SourceHealth,
    SourceInfo,
    SourceList,
    SourceReloadResponse,
)

router = APIRouter(tags=["sources"])


async def _upsert_source_config(
    session: AsyncSession,
    source_id: str,
    *,
    enabled: bool | None = None,
    config: dict[str, Any] | None = None,
) -> None:
    """Persist the enabled flag and/or configuration object of one source."""
    row = await session.get(SourceConfig, source_id)
    if row is None:
        row = SourceConfig(
            source_id=source_id,
            enabled=True if enabled is None else enabled,
            config=dict(config or {}),
        )
        session.add(row)
    else:
        if enabled is not None:
            row.enabled = enabled
        if config is not None:
            row.config = dict(config)
    await session.flush()


@router.get("/sources", response_model=SourceList, summary="List source adapters")
async def list_sources(registry: RegistryDep) -> SourceList:
    """Every discovered adapter (built-in and plugin) with its legal note."""
    return SourceList(items=registry.infos())


@router.post(
    "/sources/reload",
    response_model=SourceReloadResponse,
    summary="Hot-reload the plugins directory",
)
async def reload_sources(registry: RegistryDep, session: SessionDep) -> SourceReloadResponse:
    """Re-import built-ins and ``plugins/``; broken plugins are skipped, not fatal."""
    await registry.reload()
    rows = list((await session.scalars(select(SourceConfig))).all())
    for row in rows:
        registry.apply_persisted(
            row.source_id, enabled=row.enabled, config=dict(row.config or {})
        )
    items = registry.infos()
    return SourceReloadResponse(loaded=len(items), items=items)


@router.post(
    "/sources/{source_id}/config",
    response_model=SourceInfo,
    summary="Configure a source",
)
async def configure_source(
    source_id: str,
    registry: RegistryDep,
    session: SessionDep,
    body: dict[str, Any] | None = Body(default=None),
) -> SourceInfo:
    """Store the adapter's own configuration object (body may be ``{}``)."""
    payload = dict(body or {})
    adapter = registry.configure(source_id, payload)
    await _upsert_source_config(session, source_id, config=payload)
    return registry.info(adapter)


@router.post(
    "/sources/{source_id}/check",
    response_model=SourceHealth,
    summary="Health-check a source",
)
async def check_source(source_id: str, registry: RegistryDep) -> SourceHealth:
    """Run the adapter's liveness probe (works even when the source is disabled)."""
    return await registry.check(source_id)


@router.post(
    "/sources/{source_id}/enable",
    response_model=SourceInfo,
    summary="Enable or disable a source",
)
async def enable_source(
    source_id: str,
    payload: EnableRequest,
    registry: RegistryDep,
    session: SessionDep,
) -> SourceInfo:
    """Toggle a source and persist the choice across restarts and reloads."""
    adapter = registry.enable(source_id, payload.enabled)
    await _upsert_source_config(session, source_id, enabled=payload.enabled)
    return registry.info(adapter)
