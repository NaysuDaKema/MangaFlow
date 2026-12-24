"""Synchronization core (D-08, ``docs/CONTRACTS.md`` sections 1.7 and 2.6).

The backend database is the canonical store; the envelope is the exchange format. This
module owns everything that is transport independent:

* the **closed** list of record kinds and the structural validation that makes secrets
  impossible to represent (invariants 1, 2 and 7 of section 8);
* the op-log (``sync_log``) that turns "what changed since revision N" into an indexed
  query, plus the ETag derived from the profile's highest revision;
* last-write-wins with a **skew window**: two devices writing the same ``(kind, key)``
  within ``MANGAFLOW_SYNC_SKEW_SECONDS`` produce ``conflict: true`` and *no* merge; the
  versions are journaled in ``sync_conflicts`` for ``POST /sync/resolve``.

Nothing here reads or writes the ``secrets`` table, and no function serializes it.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import (
    BadRequestError,
    NotFoundError,
    SyncConflictError,
    ValidationFailedError,
)
from app.core.logging import get_logger
from app.core.metrics import record_sync, sync_conflicts, sync_records
from app.core.timeutil import coerce_utc, iso_ms, utcnow, within_skew
from app.db.models_v2 import LocalUser, SyncConflict, SyncDevice, SyncLogEntry, SyncStateRow
from app.schemas.sync import (
    ENVELOPE_FORMAT,
    ENVELOPE_VERSION,
    FORBIDDEN_FIELD_PARTS,
    SYNC_KINDS,
    SyncEnvelope,
    SyncRecord,
)

logger = get_logger("sync")

#: Maximum number of records returned by one ``/sync/pull`` page.
PULL_PAGE_SIZE = 200

#: Record-level fields that are part of the envelope (never checked against the
#: forbidden-name rule; everything else in a record is).
STRUCTURAL_FIELDS: frozenset[str] = frozenset(
    {"kind", "key", "updated_at", "device_id", "deleted", "conflict", "data"}
)

#: Op values written to ``sync_log``.
OP_UPSERT = "upsert"
OP_DELETE = "delete"
OP_RESOLVE = "resolve"


# --------------------------------------------------------------------------- #
# Validation.
# --------------------------------------------------------------------------- #
def _forbidden_names(payload: Any, *, prefix: str = "") -> list[str]:
    """Recursively collect field names that may never appear in a sync payload."""
    hits: list[str] = []
    if isinstance(payload, Mapping):
        for key, value in payload.items():
            name = str(key)
            lowered = name.casefold()
            path = f"{prefix}.{name}" if prefix else name
            if any(part in lowered for part in FORBIDDEN_FIELD_PARTS):
                hits.append(path)
            hits.extend(_forbidden_names(value, prefix=path))
    elif isinstance(payload, list | tuple):
        for index, item in enumerate(payload):
            hits.extend(_forbidden_names(item, prefix=f"{prefix}[{index}]"))
    return hits


def validate_record_payload(raw: Mapping[str, Any]) -> None:
    """Validate one **raw** record mapping (raises ``422 validation_error``).

    Works on the raw JSON so a forbidden field cannot be hidden behind pydantic's
    "ignore unknown fields" behaviour.
    """
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in SYNC_KINDS:
        raise ValidationFailedError(
            f"Unsupported sync record kind {kind!r}; allowed: {', '.join(SYNC_KINDS)}"
        )
    if not isinstance(raw.get("key"), str) or not raw.get("key"):
        raise ValidationFailedError("Sync record requires a non-empty 'key'")
    device = raw.get("device_id")
    if not isinstance(device, str) or not device:
        raise ValidationFailedError("Sync record requires a non-empty 'device_id'")

    hits: list[str] = []
    for key, value in raw.items():
        name = str(key)
        if name in STRUCTURAL_FIELDS:
            continue
        if any(part in name.casefold() for part in FORBIDDEN_FIELD_PARTS):
            hits.append(name)
        hits.extend(_forbidden_names(value, prefix=name))
    hits.extend(_forbidden_names(raw.get("data") or {}, prefix="data"))
    if hits:
        raise ValidationFailedError(
            "Sync payload must not contain secrets: " + ", ".join(sorted(set(hits)))
        )


def validate_envelope_payload(raw: Mapping[str, Any]) -> None:
    """Validate a raw envelope before it is parsed into a model."""
    fmt = raw.get("format", ENVELOPE_FORMAT)
    if fmt != ENVELOPE_FORMAT:
        raise BadRequestError(f"Unsupported envelope format {fmt!r}")
    version = raw.get("version", ENVELOPE_VERSION)
    try:
        numeric = int(version)
    except (TypeError, ValueError) as exc:
        raise BadRequestError("Envelope version must be an integer") from exc
    if numeric > ENVELOPE_VERSION:
        raise BadRequestError(
            f"Envelope version {numeric} is newer than this backend supports "
            f"({ENVELOPE_VERSION})"
        )
    records = raw.get("records")
    if records is None:
        raise BadRequestError("Envelope requires a 'records' list")
    if not isinstance(records, list):
        raise BadRequestError("'records' must be a list")
    for item in records:
        if not isinstance(item, Mapping):
            raise BadRequestError("Every sync record must be an object")
        validate_record_payload(item)


def envelope_checksum(records: Sequence[SyncRecord | Mapping[str, Any]]) -> str:
    """``sha256:...`` over the canonical JSON of the records."""
    payload: list[dict[str, Any]] = []
    for record in records:
        if isinstance(record, SyncRecord):
            payload.append(record.model_dump())
        else:
            payload.append(dict(record))
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# Profiles, revisions, ETag.
# --------------------------------------------------------------------------- #
async def ensure_local_user(
    session: AsyncSession, profile_id: str, *, device_id: str | None = None, nickname: str | None = None
) -> LocalUser:
    """Mirror a v1 ``profiles`` row into ``users_local`` (v2 foreign keys)."""
    user = await session.get(LocalUser, profile_id)
    if user is not None:
        if nickname and not user.nickname:
            user.nickname = nickname
        return user
    user = LocalUser(
        id=profile_id,
        device_id=(device_id or f"profile:{profile_id}")[:64],
        nickname=nickname or "Reader",
        created_at=utcnow(),
        last_seen_at=utcnow(),
        settings={},
    )
    session.add(user)
    await session.flush()
    return user


def etag_for(profile_id: str, revision: int) -> str:
    """Strong ETag of one profile state."""
    digest = hashlib.sha1(profile_id.encode("utf-8")).hexdigest()[:8]
    return f'"{digest}-{revision}"'


def etag_matches(header_value: str | None, etag: str) -> bool:
    """Compare an ``If-None-Match``/``If-Match`` header with an ETag (weak-safe)."""
    if not header_value:
        return False
    for candidate in header_value.split(","):
        token = candidate.strip()
        if token.startswith("W/"):
            token = token[2:].strip()
        if token in {"*", etag}:
            return True
        if token.strip('"') == etag.strip('"'):
            return True
    return False


async def current_revision(session: AsyncSession, profile_id: str) -> int:
    """Highest revision of a profile's op-log (0 when it never synced)."""
    value = await session.scalar(
        select(func.max(SyncLogEntry.revision)).where(SyncLogEntry.profile_id == profile_id)
    )
    return int(value or 0)


async def state_counts(session: AsyncSession, profile_id: str) -> tuple[int, int]:
    """``(records, conflicts)`` currently in ``sync_state`` for a profile."""
    records = await session.scalar(
        select(func.count())
        .select_from(SyncStateRow)
        .where(SyncStateRow.profile_id == profile_id)
    )
    conflicts = await session.scalar(
        select(func.count())
        .select_from(SyncStateRow)
        .where(SyncStateRow.profile_id == profile_id, SyncStateRow.conflict.is_(True))
    )
    return int(records or 0), int(conflicts or 0)


async def _next_log(
    session: AsyncSession,
    profile_id: str,
    kind: str,
    key: str,
    device_id: str,
    op: str,
) -> int:
    """Append to ``sync_log`` and return the assigned revision."""
    entry = SyncLogEntry(
        profile_id=profile_id,
        kind=kind,
        key=key,
        device_id=device_id,
        op=op,
        at=utcnow(),
    )
    session.add(entry)
    await session.flush()
    return int(entry.revision)


# --------------------------------------------------------------------------- #
# Devices.
# --------------------------------------------------------------------------- #
async def touch_device(
    session: AsyncSession,
    profile_id: str,
    device_id: str,
    *,
    device_name: str | None = None,
    platform: str | None = None,
    revision: int | None = None,
) -> SyncDevice:
    """Register/refresh a device row."""
    row = await session.scalar(
        select(SyncDevice).where(
            SyncDevice.profile_id == profile_id, SyncDevice.id == device_id
        )
    )
    if row is None:
        row = SyncDevice(
            id=device_id,
            profile_id=profile_id,
            device_name=device_name,
            platform=platform,
            last_seen_at=utcnow(),
            last_revision=revision or 0,
        )
        session.add(row)
    else:
        row.device_name = device_name or row.device_name
        row.platform = platform or row.platform
        row.last_seen_at = utcnow()
        row.last_revision = max(row.last_revision or 0, revision or 0)
    await session.flush()
    return row


# --------------------------------------------------------------------------- #
# Push (apply records).
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class ApplyOutcome:
    """Result of applying a batch of records."""

    applied: int = 0
    skipped: int = 0
    conflicts: int = 0
    conflict_keys: list[str] = field(default_factory=list)
    revision: int = 0
    issues: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """JSON-friendly summary."""
        return {
            "applied": self.applied,
            "skipped": self.skipped,
            "conflicts": self.conflicts,
            "conflict_keys": list(self.conflict_keys),
            "revision": self.revision,
            "issues": list(self.issues),
        }


def _record_to_state(record: SyncRecord, *, data: dict[str, Any]) -> dict[str, Any]:
    """Shared columns of a ``sync_state`` row."""
    return {
        "updated_at": coerce_utc(record.updated_at) or utcnow(),
        "device_id": record.device_id,
        "deleted": bool(record.deleted),
        "data": data,
    }


async def apply_records(
    session: AsyncSession,
    profile_id: str,
    records: Sequence[SyncRecord],
    *,
    settings: Settings,
    device_id: str | None = None,
    device_name: str | None = None,
    platform: str | None = None,
) -> ApplyOutcome:
    """Apply incoming records with skew-aware last-write-wins (D-08).

    * outside the skew window the newer ``updated_at`` wins (tie-break: larger
      ``device_id`` string);
    * inside the window, from a *different* device, both versions are kept in
      ``sync_conflicts``, the row is flagged ``conflict: true`` and nothing is applied.
    """
    await ensure_local_user(session, profile_id, device_id=device_id)
    outcome = ApplyOutcome()
    for record in records:
        row = await session.get(SyncStateRow, (profile_id, record.kind, record.key))
        incoming_ts = coerce_utc(record.updated_at) or utcnow()
        conflict = False
        if row is not None and row.device_id != record.device_id:
            conflict = within_skew(row.updated_at, incoming_ts, settings.sync_skew_seconds)
        if conflict and row is not None:
            row.conflict = True
            await _journal_conflict(
                session,
                profile_id,
                kind=record.kind,
                key=record.key,
                device_a=row.device_id,
                data_a=dict(row.data or {}),
                device_b=record.device_id,
                data_b=dict(record.data or {}),
            )
            outcome.conflicts += 1
            outcome.conflict_keys.append(f"{record.kind}:{record.key}")
            marker = await _next_log(
                session,
                profile_id,
                record.kind,
                record.key,
                record.device_id,
                OP_UPSERT,
            )
            row.revision = marker
            sync_conflicts.inc()
            continue

        if row is not None:
            stored_ts = coerce_utc(row.updated_at) or utcnow()
            newer = incoming_ts > stored_ts
            if incoming_ts == stored_ts:
                newer = record.device_id > row.device_id
            if not newer:
                outcome.skipped += 1
                outcome.issues.append(
                    {"kind": record.kind, "key": record.key, "reason": "stale"}
                )
                continue

        op = OP_DELETE if record.deleted else OP_UPSERT
        revision = await _next_log(
            session, profile_id, record.kind, record.key, record.device_id, op
        )
        values = _record_to_state(record, data=dict(record.data or {}))
        if row is None:
            session.add(
                SyncStateRow(
                    profile_id=profile_id,
                    kind=record.kind,
                    key=record.key,
                    revision=revision,
                    conflict=False,
                    **values,
                )
            )
        else:
            row.revision = revision
            row.conflict = False
            for column, value in values.items():
                setattr(row, column, value)
        outcome.applied += 1
        outcome.revision = max(outcome.revision, revision)

    if device_id:
        await touch_device(
            session,
            profile_id,
            device_id,
            device_name=device_name,
            platform=platform,
            revision=outcome.revision,
        )
    await session.flush()
    outcome.revision = max(outcome.revision, await current_revision(session, profile_id))
    record_sync("push", "conflict" if outcome.conflicts else "ok")
    await _refresh_gauge(session, profile_id)
    return outcome


async def _journal_conflict(
    session: AsyncSession,
    profile_id: str,
    *,
    kind: str,
    key: str,
    device_a: str,
    data_a: dict[str, Any],
    device_b: str,
    data_b: dict[str, Any],
) -> SyncConflict:
    """Record (or refresh) an open conflict for one key."""
    existing = await session.scalar(
        select(SyncConflict).where(
            SyncConflict.profile_id == profile_id,
            SyncConflict.kind == kind,
            SyncConflict.key == key,
            SyncConflict.resolved_at.is_(None),
        )
    )
    if existing is not None:
        existing.device_b = device_b
        existing.data_b = data_b
        existing.device_a = device_a
        existing.data_a = data_a
        return existing
    conflict = SyncConflict(
        id=f"scf_{uuid.uuid4().hex[:16]}",
        profile_id=profile_id,
        kind=kind,
        key=key,
        device_a=device_a,
        device_b=device_b,
        data_a=data_a,
        data_b=data_b,
        detected_at=utcnow(),
        resolution=None,
    )
    session.add(conflict)
    await session.flush()
    return conflict


async def _refresh_gauge(session: AsyncSession, profile_id: str) -> None:
    """Publish the number of stored records (best effort)."""
    records = await session.scalar(
        select(func.count())
        .select_from(SyncStateRow)
        .where(SyncStateRow.profile_id == profile_id)
    )
    sync_records.set(int(records or 0))


# --------------------------------------------------------------------------- #
# Pull / state / export.
# --------------------------------------------------------------------------- #
def row_to_record(row: SyncStateRow) -> SyncRecord:
    """Convert a ``sync_state`` row into a wire record."""
    return SyncRecord(
        kind=row.kind,
        key=row.key,
        updated_at=iso_ms(row.updated_at) or "",
        device_id=row.device_id,
        deleted=bool(row.deleted),
        conflict=bool(row.conflict),
        data=dict(row.data or {}),
    )


async def pull_changes(
    session: AsyncSession,
    profile_id: str,
    *,
    since: int = 0,
    limit: int = PULL_PAGE_SIZE,
) -> tuple[list[SyncRecord], bool]:
    """Records changed after ``since``, ordered by revision (``has_more`` flag)."""
    rows = list(
        (
            await session.scalars(
                select(SyncStateRow)
                .where(SyncStateRow.profile_id == profile_id, SyncStateRow.revision > since)
                .order_by(SyncStateRow.revision.asc())
                .limit(limit + 1)
            )
        ).all()
    )
    has_more = len(rows) > limit
    return [row_to_record(row) for row in rows[:limit]], has_more


async def build_envelope(
    session: AsyncSession, profile_id: str, device_id: str
) -> SyncEnvelope:
    """Full snapshot envelope of one profile (no secrets, closed kind list)."""
    await ensure_local_user(session, profile_id, device_id=device_id)
    rows = list(
        (
            await session.scalars(
                select(SyncStateRow)
                .where(SyncStateRow.profile_id == profile_id)
                .order_by(SyncStateRow.kind.asc(), SyncStateRow.key.asc())
            )
        ).all()
    )
    records = [row_to_record(row) for row in rows]
    revision = await current_revision(session, profile_id)
    return SyncEnvelope(
        format=ENVELOPE_FORMAT,
        version=ENVELOPE_VERSION,
        profile_id=profile_id,
        device_id=device_id,
        revision=revision,
        generated_at=iso_ms(utcnow()) or "",
        records=records,
        checksum=envelope_checksum(records),
    )


def envelope_to_bytes(envelope: SyncEnvelope) -> bytes:
    """Serialise an envelope deterministically (the exported artifact)."""
    payload = envelope.model_dump()
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")


# --------------------------------------------------------------------------- #
# Resolve.
# --------------------------------------------------------------------------- #
async def resolve_conflict(
    session: AsyncSession,
    profile_id: str,
    *,
    kind: str,
    key: str,
    winner_device_id: str | None,
    resolution: str = "manual",
    performed_by: str | None = None,
) -> tuple[SyncStateRow, SyncConflict | None]:
    """Resolve a flagged conflict.

    ``manual`` applies the winner's version (``winner_device_id`` is required);
    ``keep_both`` keeps the current value and only clears the flag - both versions stay
    available in ``sync_conflicts``.
    """
    if kind not in SYNC_KINDS:
        raise ValidationFailedError(f"Unsupported sync record kind {kind!r}")
    if resolution not in {"manual", "keep_both"}:
        raise ValidationFailedError(f"Unsupported resolution {resolution!r}")

    row = await session.get(SyncStateRow, (profile_id, kind, key))
    if row is None:
        raise NotFoundError(f"No synced record {kind}:{key} for this profile")
    conflict = await session.scalar(
        select(SyncConflict).where(
            SyncConflict.profile_id == profile_id,
            SyncConflict.kind == kind,
            SyncConflict.key == key,
            SyncConflict.resolved_at.is_(None),
        )
    )
    if conflict is None and not row.conflict:
        raise SyncConflictError(f"{kind}:{key} has no unresolved conflict")

    applied_device: str | None = None
    if resolution == "manual":
        if not winner_device_id:
            raise ValidationFailedError(
                "resolution 'manual' requires winner_device_id"
            )
        if conflict is not None:
            if winner_device_id == conflict.device_a:
                data = conflict.data_a
            elif winner_device_id == conflict.device_b:
                data = conflict.data_b
            else:
                raise ValidationFailedError(
                    "winner_device_id is not one of the conflicting devices"
                )
            row.data = dict(data or {})
        row.device_id = winner_device_id
        row.updated_at = utcnow()
        applied_device = winner_device_id
    row.conflict = False
    revision = await _next_log(
        session, profile_id, kind, key, applied_device or row.device_id, OP_RESOLVE
    )
    row.revision = revision
    if conflict is not None:
        conflict.resolved_at = utcnow()
        conflict.resolution = resolution
        if winner_device_id:
            conflict.device_a = winner_device_id
    await session.flush()
    record_sync("resolve", resolution)
    logger.info(
        "resolved sync conflict %s:%s (%s, winner=%s)",
        kind,
        key,
        resolution,
        winner_device_id,
    )
    return row, conflict


__all__ = [
    "OP_DELETE",
    "OP_RESOLVE",
    "OP_UPSERT",
    "PULL_PAGE_SIZE",
    "SYNC_KINDS",
    "ApplyOutcome",
    "apply_records",
    "build_envelope",
    "current_revision",
    "ensure_local_user",
    "envelope_checksum",
    "envelope_to_bytes",
    "etag_for",
    "etag_matches",
    "pull_changes",
    "resolve_conflict",
    "row_to_record",
    "state_counts",
    "touch_device",
    "validate_envelope_payload",
    "validate_record_payload",
]
