"""v2 schemas: synchronization, OPDS and the sync envelope (section 1.7, 2.6, D-08)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from app.schemas.common import ApiModel

#: Closed list of synchronizable record kinds (D-08). Anything else is rejected.
SYNC_KINDS: tuple[str, ...] = (
    "progress",
    "bookmark",
    "read_state",
    "library",
    "favorite",
    "reader_settings",
    "source_list",
    "subscription",
    "glossary",
)

#: Substrings that make a field name structurally forbidden inside ``data`` (D-08).
FORBIDDEN_FIELD_PARTS: tuple[str, ...] = ("token", "secret", "password", "cookie", "key")

#: Envelope version understood by this backend.
ENVELOPE_VERSION = 1
ENVELOPE_FORMAT = "mangaflow.sync"

SyncTransport = Literal["http", "folder", "git", "opds"]
SyncResolution = Literal["manual", "keep_both"]


class SyncRecord(ApiModel):
    """One record of a sync envelope (section 2.6)."""

    kind: str
    key: str
    updated_at: str
    device_id: str
    deleted: bool = False
    conflict: bool = False
    data: dict[str, Any] = Field(default_factory=dict)


class SyncEnvelope(ApiModel):
    """The sync envelope exchanged by every transport."""

    format: str = ENVELOPE_FORMAT
    version: int = ENVELOPE_VERSION
    profile_id: str
    device_id: str
    revision: int = 0
    generated_at: str
    records: list[SyncRecord] = Field(default_factory=list)
    checksum: str | None = None


class SyncEnvelopeIn(ApiModel):
    """Incoming envelope (``/sync/push``, ``/sync/import``)."""

    format: str = ENVELOPE_FORMAT
    version: int = ENVELOPE_VERSION
    profile_id: str | None = None
    device_id: str
    revision: int = 0
    generated_at: str | None = None
    records: list[SyncRecord] = Field(default_factory=list)
    checksum: str | None = None


class SyncStateResponse(ApiModel):
    """``GET /sync/state`` response (``ETag`` header carries the revision)."""

    profile_id: str
    device_id: str | None = None
    revision: int
    etag: str
    updated_at: str | None = None
    records: int = 0
    conflicts: int = 0
    kinds: list[str] = Field(default_factory=list)


class SyncPushResponse(ApiModel):
    """``POST /sync/push`` response."""

    revision: int
    etag: str
    applied: int = 0
    conflicts: int = 0
    skipped: int = 0
    conflict_keys: list[str] = Field(default_factory=list)


class SyncPullResponse(ApiModel):
    """``GET /sync/pull`` response (``304`` when ``If-None-Match`` matches)."""

    revision: int
    etag: str
    since: int = 0
    records: list[SyncRecord] = Field(default_factory=list)
    has_more: bool = False


class SyncResolveRequest(ApiModel):
    """``POST /sync/resolve`` body (section 2.6)."""

    kind: str
    key: str
    winner_device_id: str | None = None
    resolution: SyncResolution = "manual"
    performed_by: str | None = None


class SyncResolveResponse(ApiModel):
    """``POST /sync/resolve`` response."""

    ok: bool = True
    kind: str
    key: str
    resolution: str
    revision: int
    applied_device_id: str | None = None


class SyncDeviceModel(ApiModel):
    """One row of ``GET /sync/devices``."""

    id: str
    device_name: str | None = None
    platform: str | None = None
    last_seen_at: str | None = None
    last_revision: int = 0
    current: bool = False


class SyncDeviceList(ApiModel):
    """``GET /sync/devices`` response."""

    items: list[SyncDeviceModel] = Field(default_factory=list)


class SyncTransportRequest(ApiModel):
    """``POST /sync/export`` body."""

    transport: SyncTransport = "folder"
    target: str | None = None
    device_name: str | None = None
    platform: str | None = None


class SyncTransportResponse(ApiModel):
    """``POST /sync/export`` response."""

    ok: bool = True
    transport: str
    location: str | None = None
    revision: int = 0
    records: int = 0
    detail: str | None = None


class SyncImportRequest(ApiModel):
    """``POST /sync/import`` body (either inline or by transport location)."""

    transport: SyncTransport = "folder"
    source: str | None = None
    envelope: SyncEnvelopeIn | None = None
    #: Raw OPDS 2.0 document (only meaningful with ``transport="opds"``).
    document: dict[str, Any] | None = None
    device_id: str | None = None


class SyncImportResponse(ApiModel):
    """``POST /sync/import`` response."""

    ok: bool = True
    transport: str
    revision: int = 0
    applied: int = 0
    conflicts: int = 0
    skipped: int = 0
    detail: str | None = None


class OpdsLink(ApiModel):
    """A hypermedia link used by both OPDS flavours."""

    rel: str
    href: str
    type: str | None = None


class OpdsEntry(ApiModel):
    """One publication of the OPDS catalog."""

    id: str
    title: str
    updated: str | None = None
    authors: list[str] = Field(default_factory=list)
    language: str | None = None
    cover_url: str | None = None
    description: str | None = None
    links: list[OpdsLink] = Field(default_factory=list)


class OpdsFeed(ApiModel):
    """OPDS 2.0 (JSON) catalog page."""

    metadata: dict[str, Any] = Field(default_factory=dict)
    links: list[OpdsLink] = Field(default_factory=list)
    publications: list[OpdsEntry] = Field(default_factory=list)
    next: str | None = None
