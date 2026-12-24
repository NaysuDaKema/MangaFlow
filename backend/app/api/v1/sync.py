"""Synchronization API (``docs/CONTRACTS.md`` section 1.7, D-08).

* ``GET /sync/state`` - snapshot + strong ``ETag``;
* ``POST /sync/push`` - apply records, ``If-Match`` precondition;
* ``GET /sync/pull`` - incremental pull, ``304`` when ``If-None-Match`` matches;
* ``POST /sync/resolve`` - manual conflict resolution;
* ``GET /sync/devices`` - devices of the profile;
* ``POST /sync/export`` / ``POST /sync/import`` - envelope over ``folder``/``git``;
* OPDS lives in :mod:`app.api.v1.opds` and stays catalog-only.

``secrets`` is never read here: the closed kind list plus the structural validation in
:mod:`app.services.sync` make it unrepresentable (invariants 1, 2 and 7).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Header, Query, Request, Response, status
from sqlalchemy import select

from app.api.deps import ActiveProfileDep, SessionDep, SettingsDep
from app.core.errors import BadRequestError, SyncConflictError
from app.core.logging import get_logger
from app.core.metrics import record_sync
from app.core.timeutil import iso_ms, utcnow
from app.db.models_v2 import SyncDevice, SyncStateRow
from app.schemas.sync import (
    SyncDeviceList,
    SyncDeviceModel,
    SyncEnvelopeIn,
    SyncImportRequest,
    SyncImportResponse,
    SyncPullResponse,
    SyncPushResponse,
    SyncResolveRequest,
    SyncResolveResponse,
    SyncStateResponse,
    SyncTransportRequest,
    SyncTransportResponse,
)
from app.services import sync as sync_service
from app.services.opds import import_catalog
from app.services.sync_transports import build_transport, enabled_transports

logger = get_logger("api.sync")

router = APIRouter(tags=["sync"])

#: Default page size of ``/sync/pull``.
PULL_PAGE_SIZE = 200


def _device_id(header_value: str | None) -> str:
    """Device id of this request: explicit header, else a stable placeholder."""
    if header_value and header_value.strip():
        return header_value.strip()[:64]
    return "unknown-device"


def _envelope_from_payload(payload: dict[str, Any]) -> SyncEnvelopeIn:
    """Validate the raw payload and parse it (keeps the ``validation_error`` code).

    ``checksum`` is **not** verified: contract 2.6 freezes it as informational (the
    envelope may come from another device or client version, and a mismatch must never
    block an import). Importers that want to check it can recompute
    :func:`app.services.sync.envelope_checksum` themselves.
    """
    sync_service.validate_envelope_payload(payload)
    return SyncEnvelopeIn.model_validate(payload)


@router.get("/sync/state", response_model=SyncStateResponse, summary="Sync state")
async def sync_state(
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
    profile: ActiveProfileDep,
    x_device_id: Annotated[str | None, Header(include_in_schema=False)] = None,
) -> SyncStateResponse:
    """Snapshot metadata plus the ``ETag`` clients must send back on push."""
    if not settings.sync_enabled:
        raise SyncConflictError("Synchronization is disabled (MANGAFLOW_SYNC_ENABLED)")
    device_id = _device_id(x_device_id)
    await sync_service.ensure_local_user(session, profile.id, device_id=device_id)
    revision = await sync_service.current_revision(session, profile.id)
    records, conflicts = await sync_service.state_counts(session, profile.id)
    etag = sync_service.etag_for(profile.id, revision)
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = "no-store"
    await sync_service.touch_device(session, profile.id, device_id)
    kinds = list(
        (
            await session.scalars(
                select(SyncStateRow.kind)
                .where(SyncStateRow.profile_id == profile.id)
                .distinct()
            )
        ).all()
    )
    record_sync("state", "ok")
    return SyncStateResponse(
        profile_id=profile.id,
        device_id=device_id,
        revision=revision,
        etag=etag,
        updated_at=iso_ms(utcnow()),
        records=records,
        conflicts=conflicts,
        kinds=sorted(str(item) for item in kinds),
    )


@router.post("/sync/push", response_model=SyncPushResponse, summary="Push records")
async def sync_push(
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
    profile: ActiveProfileDep,
    payload: Annotated[dict[str, Any], Body()],
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    x_device_id: Annotated[str | None, Header(include_in_schema=False)] = None,
    x_device_name: Annotated[str | None, Header(include_in_schema=False)] = None,
    x_device_platform: Annotated[str | None, Header(include_in_schema=False)] = None,
) -> SyncPushResponse:
    """Apply an envelope; ``If-Match`` must equal the current ETag when supplied."""
    if not settings.sync_enabled:
        raise SyncConflictError("Synchronization is disabled")
    envelope = _envelope_from_payload(payload)
    await sync_service.ensure_local_user(
        session, profile.id, device_id=x_device_id or envelope.device_id
    )
    revision = await sync_service.current_revision(session, profile.id)
    etag = sync_service.etag_for(profile.id, revision)
    if if_match and not sync_service.etag_matches(if_match, etag):
        record_sync("push", "precondition_failed")
        raise SyncConflictError(
            f"If-Match {if_match!r} does not match the current state ({etag}). "
            "Pull first and retry."
        )
    outcome = await sync_service.apply_records(
        session,
        profile.id,
        envelope.records,
        settings=settings,
        device_id=x_device_id or envelope.device_id,
        device_name=x_device_name,
        platform=x_device_platform,
    )
    new_revision = max(outcome.revision, await sync_service.current_revision(session, profile.id))
    new_etag = sync_service.etag_for(profile.id, new_revision)
    response.headers["ETag"] = new_etag
    return SyncPushResponse(
        revision=new_revision,
        etag=new_etag,
        applied=outcome.applied,
        conflicts=outcome.conflicts,
        skipped=outcome.skipped,
        conflict_keys=outcome.conflict_keys,
    )


@router.get("/sync/pull", response_model=SyncPullResponse, summary="Pull changes")
async def sync_pull(
    request: Request,
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
    profile: ActiveProfileDep,
    since: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = PULL_PAGE_SIZE,
    if_none_match: Annotated[str | None, Header(alias="If-None-Match")] = None,
    x_device_id: Annotated[str | None, Header(include_in_schema=False)] = None,
) -> Any:
    """Records changed after ``since``; ``304`` when the ETag still matches."""
    if not settings.sync_enabled:
        raise SyncConflictError("Synchronization is disabled")
    revision = await sync_service.current_revision(session, profile.id)
    etag = sync_service.etag_for(profile.id, revision)
    response.headers["ETag"] = etag
    if sync_service.etag_matches(if_none_match, etag):
        record_sync("pull", "not_modified")
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers={"ETag": etag})
    records, has_more = await sync_service.pull_changes(
        session, profile.id, since=since, limit=limit
    )
    device_id = _device_id(x_device_id)
    await sync_service.touch_device(session, profile.id, device_id, revision=revision)
    record_sync("pull", "ok")
    return SyncPullResponse(
        revision=revision,
        etag=etag,
        since=since,
        records=records,
        has_more=has_more,
    )


@router.post("/sync/resolve", response_model=SyncResolveResponse, summary="Resolve conflict")
async def sync_resolve(
    payload: SyncResolveRequest,
    session: SessionDep,
    settings: SettingsDep,
    profile: ActiveProfileDep,
) -> SyncResolveResponse:
    """Apply a manual decision to a conflicting ``(kind, key)``."""
    if not settings.sync_enabled:
        raise SyncConflictError("Synchronization is disabled")
    await sync_service.ensure_local_user(session, profile.id)
    row, _conflict = await sync_service.resolve_conflict(
        session,
        profile.id,
        kind=payload.kind,
        key=payload.key,
        winner_device_id=payload.winner_device_id,
        resolution=payload.resolution,
        performed_by=payload.performed_by,
    )
    revision = await sync_service.current_revision(session, profile.id)
    return SyncResolveResponse(
        ok=True,
        kind=row.kind,
        key=row.key,
        resolution=payload.resolution,
        revision=revision,
        applied_device_id=row.device_id,
    )


@router.get("/sync/devices", response_model=SyncDeviceList, summary="Known devices")
async def sync_devices(
    session: SessionDep,
    profile: ActiveProfileDep,
    x_device_id: Annotated[str | None, Header(include_in_schema=False)] = None,
) -> SyncDeviceList:
    """Devices that ever synced this profile, with their last revision."""
    rows = list(
        (
            await session.scalars(
                select(SyncDevice)
                .where(SyncDevice.profile_id == profile.id)
                .order_by(SyncDevice.last_seen_at.desc())
            )
        ).all()
    )
    return SyncDeviceList(
        items=[
            SyncDeviceModel(
                id=row.id,
                device_name=row.device_name,
                platform=row.platform,
                last_seen_at=iso_ms(row.last_seen_at),
                last_revision=int(row.last_revision or 0),
                current=bool(x_device_id) and row.id == x_device_id,
            )
            for row in rows
        ]
    )


@router.post("/sync/export", response_model=SyncTransportResponse, summary="Export envelope")
async def sync_export(
    payload: SyncTransportRequest,
    session: SessionDep,
    settings: SettingsDep,
    profile: ActiveProfileDep,
    x_device_id: Annotated[str | None, Header(include_in_schema=False)] = None,
) -> SyncTransportResponse:
    """Write the current envelope with the chosen transport."""
    if payload.transport not in enabled_transports(settings):
        raise BadRequestError(
            f"Transport {payload.transport!r} is not enabled "
            f"(MANGAFLOW_SYNC_TRANSPORTS={settings.sync_transports})"
        )
    transport = build_transport(payload.transport, settings)
    device_id = _device_id(x_device_id)
    envelope = await sync_service.build_envelope(session, profile.id, device_id)
    if payload.transport == "http":
        record_sync("export", "http")
        return SyncTransportResponse(
            ok=True,
            transport="http",
            location="/api/v1/sync/state",
            revision=envelope.revision,
            records=len(envelope.records),
            detail=(
                "The HTTP transport is this API: use /sync/state, /sync/push and "
                "/sync/pull with ETag."
            ),
        )
    if payload.transport == "opds":
        record_sync("export", "opds")
        return SyncTransportResponse(
            ok=True,
            transport="opds",
            location="/api/v1/opds",
            revision=envelope.revision,
            records=len(envelope.records),
            detail=(
                "OPDS exports the catalog only; reading progress is never part of it "
                "(D-08)."
            ),
        )
    location = await transport.write(envelope, payload.target)
    if payload.device_name or payload.platform:
        await sync_service.touch_device(
            session,
            profile.id,
            device_id,
            device_name=payload.device_name,
            platform=payload.platform,
        )
    record_sync("export", payload.transport)
    return SyncTransportResponse(
        ok=True,
        transport=payload.transport,
        location=str(location),
        revision=envelope.revision,
        records=len(envelope.records),
        detail=f"envelope written with the {payload.transport} transport",
    )


@router.post("/sync/import", response_model=SyncImportResponse, summary="Import envelope")
async def sync_import(
    payload: SyncImportRequest,
    session: SessionDep,
    settings: SettingsDep,
    profile: ActiveProfileDep,
    x_device_id: Annotated[str | None, Header(include_in_schema=False)] = None,
) -> SyncImportResponse:
    """Read an envelope (inline or from a transport) and apply it."""
    if not settings.sync_enabled:
        raise SyncConflictError("Synchronization is disabled")
    device_id = _device_id(x_device_id)
    if payload.transport == "opds":
        document = payload.document
        if document is None and payload.envelope is not None:
            document = payload.envelope.model_dump()
        if document is None and payload.source:
            transport = build_transport("folder", settings)
            document = await transport.read(payload.source)
        if document is None:
            raise BadRequestError(
                "OPDS import needs either an inline 'envelope' or a 'source' path"
            )
        imported = await import_catalog(session, document, settings=settings)
        revision = await sync_service.current_revision(session, profile.id)
        record_sync("import", "opds")
        return SyncImportResponse(
            ok=True,
            transport="opds",
            revision=revision,
            applied=imported,
            detail="catalog imported; OPDS does not carry reading progress",
        )

    if payload.envelope is not None:
        raw = payload.envelope.model_dump()
    else:
        transport = build_transport(payload.transport, settings)
        raw = await transport.read(payload.source)
    envelope = _envelope_from_payload(raw)
    outcome = await sync_service.apply_records(
        session,
        profile.id,
        envelope.records,
        settings=settings,
        device_id=payload.device_id or envelope.device_id or device_id,
    )
    revision = max(outcome.revision, await sync_service.current_revision(session, profile.id))
    record_sync("import", payload.transport)
    return SyncImportResponse(
        ok=True,
        transport=payload.transport,
        revision=revision,
        applied=outcome.applied,
        conflicts=outcome.conflicts,
        skipped=outcome.skipped,
        detail=(
            f"imported {outcome.applied} record(s) from the {payload.transport} transport"
        ),
    )
