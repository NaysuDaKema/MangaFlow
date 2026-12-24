"""ORM models for the v2 schema (``docs/CONTRACTS.md`` section 5).

Everything added by v2 lives here so the v1 module keeps its original shape: the v1
tables (``profiles``, ``favorites``, ``cached_titles`` ...) stay untouched and the new
tables are created next to them. Both modules share :class:`app.db.base.Base`, so a
single ``metadata.create_all`` (or an Alembic revision) covers the whole schema.

Naming follows the contract verbatim - ``titles``, ``chapters``, ``known_titles``,
``known_chapters``, ``sync_state``, ``plugins`` ... - because the schema is part of
the frozen interface.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import JSON_TYPE, Base, utcnow

#: ``BIGSERIAL`` on PostgreSQL, ``INTEGER PRIMARY KEY`` (rowid) on SQLite.
BIGINT_PK = BigInteger().with_variant(Integer(), "sqlite")

#: ``NUMERIC`` that comes back as ``float`` (chapter numbers are compared and
#: rendered as numbers everywhere in the API).
NUMERIC_FLOAT = Numeric(12, 3, asdecimal=False)

#: ``timestamp with time zone`` (``TIMESTAMPTZ`` mirrors SQLite's ``DATETIME``).
TS = DateTime(timezone=True)


# --------------------------------------------------------------------------- #
# Catalog: canonical titles, chapters, page cache, per-source settings.
# --------------------------------------------------------------------------- #
class Title(Base):
    """Canonical title after deduplication (``titles``)."""

    __tablename__ = "titles"
    __table_args__ = (
        UniqueConstraint("primary_source_id", "native_id", name="uq_titles_source_native"),
        Index("ix_titles_title_lower", text("lower(title)")),
        Index("ix_titles_external_ids", "external_ids", postgresql_using="gin"),
    )

    id: Mapped[str] = mapped_column(String(255), primary_key=True)
    primary_source_id: Mapped[str] = mapped_column(String(64), nullable=False)
    native_id: Mapped[str] = mapped_column(String(255), nullable=False)
    external_ids: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    alt_titles: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list)
    cover_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    original_language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    genres: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list)
    tags: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list)
    authors: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list)
    artists: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list)
    chapters_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_merged: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(TS, nullable=False)
    updated_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)


class Chapter(Base):
    """Canonical chapter (``chapters``)."""

    __tablename__ = "chapters"
    __table_args__ = (
        UniqueConstraint("source_id", "native_id", name="uq_chapters_source_native"),
        Index("ix_chapters_title_number", "title_id", text("number DESC")),
    )

    id: Mapped[str] = mapped_column(String(255), primary_key=True)
    title_id: Mapped[str] = mapped_column(
        ForeignKey("titles.id", ondelete="CASCADE"), nullable=False
    )
    source_id: Mapped[str] = mapped_column(String(64), nullable=False)
    native_id: Mapped[str] = mapped_column(String(255), nullable=False)
    number: Mapped[float | None] = mapped_column(NUMERIC_FLOAT, nullable=True)
    volume: Mapped[int | None] = mapped_column(Integer, nullable=True)
    title: Mapped[str | None] = mapped_column(String(512), nullable=True)
    language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    pages_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    uploader: Mapped[str | None] = mapped_column(String(255), nullable=True)
    page_list: Mapped[list[Any]] = mapped_column(JSON_TYPE, default=list)
    fetched_at: Mapped[datetime] = mapped_column(TS, nullable=False)
    #: Set while this chapter is pointing at a merge target; used by ``unmerge``.
    merged_from_title_id: Mapped[str | None] = mapped_column(String(255), nullable=True)


class PageCache(Base):
    """Cached page list entry (``pages_cache``)."""

    __tablename__ = "pages_cache"

    chapter_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    page_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    image_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cached_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(TS, nullable=False)


class SourceSetting(Base):
    """Per-source runtime settings (``source_settings``)."""

    __tablename__ = "source_settings"

    source_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    config: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict)
    concurrency: Mapped[int | None] = mapped_column(Integer, default=2)
    request_delay_ms: Mapped[int | None] = mapped_column(Integer, default=300)
    healthy: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    degraded_until: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)


# --------------------------------------------------------------------------- #
# Profiles, library, subscriptions.
# --------------------------------------------------------------------------- #
class LocalUser(Base):
    """Local profile mirrored from ``profiles`` for the v2 foreign keys.

    ``device_id`` stores the same truncated digest as ``Profile.device_hash``: no
    clear-text device identifier is ever persisted (see ``app/api/deps.py``).
    """

    __tablename__ = "users_local"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    device_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    nickname: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    last_seen_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    settings: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict)


class ReaderSettings(Base):
    """Per-series reader settings (``reader_settings_per_series``, contract section 2.7).

    Every user-facing column is nullable on purpose: ``NULL`` means "inherit the global
    reader setting", so the client can override exactly one field.
    """

    __tablename__ = "reader_settings_per_series"

    profile_id: Mapped[str] = mapped_column(
        ForeignKey("users_local.id", ondelete="CASCADE"), primary_key=True
    )
    title_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    fit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    brightness: Mapped[float | None] = mapped_column(Float, nullable=True)
    rtl: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    preload_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)


class LibraryItem(Base):
    """Title kept "in the library" (``library``), distinct from favorites."""

    __tablename__ = "library"

    profile_id: Mapped[str] = mapped_column(
        ForeignKey("users_local.id", ondelete="CASCADE"), primary_key=True
    )
    title_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict)
    added_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class Subscription(Base):
    """Subscription of a profile to a title (``subscriptions``)."""

    __tablename__ = "subscriptions"

    profile_id: Mapped[str] = mapped_column(
        ForeignKey("users_local.id", ondelete="CASCADE"), primary_key=True
    )
    title_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    notify_mode: Mapped[str] = mapped_column(
        String(32), default="new_chapters", nullable=False
    )
    chapters_filter: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    last_notified_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)


class KnownTitle(Base):
    """Titles already seen upstream (``known_titles``) - the dedup/novelty log."""

    __tablename__ = "known_titles"
    __table_args__ = (Index("ix_known_titles_normalized_title", "normalized_title"),)

    source_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    native_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    external_ids: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict)
    normalized_title: Mapped[str] = mapped_column(String(512), nullable=False)
    title_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)


class KnownChapter(Base):
    """Chapters already seen upstream (``known_chapters``)."""

    __tablename__ = "known_chapters"
    __table_args__ = (
        Index("ix_known_chapters_title_first_seen", "title_id", text("first_seen_at DESC")),
    )

    source_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    native_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    title_id: Mapped[str] = mapped_column(String(255), nullable=False)
    number: Mapped[float | None] = mapped_column(NUMERIC_FLOAT, nullable=True)
    language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    is_new: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    #: Original title while this chapter points at a merge target (``unmerge``).
    merged_from_title_id: Mapped[str | None] = mapped_column(String(255), nullable=True)


class DedupCandidate(Base):
    """Fuzzy match waiting for a human decision (``dedup_candidates``)."""

    __tablename__ = "dedup_candidates"
    __table_args__ = (
        UniqueConstraint("left_title_id", "right_title_id", name="uq_dedup_candidate_pair"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    left_title_id: Mapped[str] = mapped_column(String(255), nullable=False)
    right_title_id: Mapped[str] = mapped_column(String(255), nullable=False)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    method: Mapped[str] = mapped_column(String(32), nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)


class TitleMerge(Base):
    """Merge journal; makes ``unmerge`` possible (D-07 reverse operation)."""

    __tablename__ = "title_merges"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    canonical_title_id: Mapped[str] = mapped_column(String(255), nullable=False)
    merged_title_ids: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    method: Mapped[str] = mapped_column(String(32), nullable=False)
    performed_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    reverted_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)


# --------------------------------------------------------------------------- #
# Update worker.
# --------------------------------------------------------------------------- #
class UpdateJob(Base):
    """One crawl pass (``update_jobs``)."""

    __tablename__ = "update_jobs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="queued", nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    sources_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sources_ok: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sources_failed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    new_titles: Mapped[int | None] = mapped_column(Integer, nullable=True)
    new_chapters: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    triggered_by: Mapped[str | None] = mapped_column(String(120), nullable=True)


class UpdateEvent(Base):
    """Entry of the ``/updates`` feed (``update_events``)."""

    __tablename__ = "update_events"
    __table_args__ = (
        Index("ix_update_events_profile_detected", "profile_id", text("detected_at DESC")),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    profile_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    title_id: Mapped[str] = mapped_column(String(255), nullable=False)
    chapter_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict)
    detected_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    notified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    acknowledged_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)


class JobLock(Base):
    """Distributed lock row (``job_locks``, D-10)."""

    __tablename__ = "job_locks"

    name: Mapped[str] = mapped_column(String(128), primary_key=True)
    owner: Mapped[str] = mapped_column(String(128), nullable=False)
    acquired_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(TS, nullable=False)


# --------------------------------------------------------------------------- #
# Synchronization.
# --------------------------------------------------------------------------- #
class SyncStateRow(Base):
    """Current value of one synced record (``sync_state``)."""

    __tablename__ = "sync_state"
    __table_args__ = (Index("ix_sync_state_profile_revision", "profile_id", "revision"),)

    profile_id: Mapped[str] = mapped_column(
        ForeignKey("users_local.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    revision: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TS, nullable=False)
    device_id: Mapped[str] = mapped_column(String(64), nullable=False)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    conflict: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict)


class SyncDevice(Base):
    """Device known to a profile (``sync_devices``)."""

    __tablename__ = "sync_devices"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    profile_id: Mapped[str] = mapped_column(String(64), nullable=False)
    device_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    platform: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_seen_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    last_revision: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)


class SyncConflict(Base):
    """Conflict journal for ``POST /sync/resolve`` (``sync_conflicts``)."""

    __tablename__ = "sync_conflicts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    profile_id: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    key: Mapped[str] = mapped_column(String(255), nullable=False)
    device_a: Mapped[str] = mapped_column(String(64), nullable=False)
    device_b: Mapped[str] = mapped_column(String(64), nullable=False)
    data_a: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict)
    data_b: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict)
    detected_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    resolution: Mapped[str | None] = mapped_column(String(32), nullable=True)


class SyncLogEntry(Base):
    """Append-only operation log that backs ETag/``If-None-Match`` (``sync_log``)."""

    __tablename__ = "sync_log"

    revision: Mapped[int] = mapped_column(
        BIGINT_PK, primary_key=True, autoincrement=True
    )
    profile_id: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    key: Mapped[str] = mapped_column(String(255), nullable=False)
    device_id: Mapped[str] = mapped_column(String(64), nullable=False)
    op: Mapped[str] = mapped_column(String(16), nullable=False)
    at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)


# --------------------------------------------------------------------------- #
# Plugins and secrets.
# --------------------------------------------------------------------------- #
class Plugin(Base):
    """Installed plugin (``plugins``)."""

    __tablename__ = "plugins"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    api_version: Mapped[str] = mapped_column(String(16), nullable=False)
    author: Mapped[str | None] = mapped_column(String(120), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    runtime: Mapped[str] = mapped_column(String(16), nullable=False)
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict)
    integrity_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    module_path: Mapped[str] = mapped_column(Text, nullable=False)
    allowed_domains: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list)
    permissions: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    builtin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="installed", nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    installed_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)


class PluginConfig(Base):
    """Non-secret plugin configuration values (``plugin_configs``)."""

    __tablename__ = "plugin_configs"

    plugin_id: Mapped[str] = mapped_column(
        ForeignKey("plugins.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON_TYPE, default=dict)
    is_secret: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class PluginAudit(Base):
    """Call/network journal of a plugin (``plugin_audit``)."""

    __tablename__ = "plugin_audit"
    __table_args__ = (Index("ix_plugin_audit_plugin_at", "plugin_id", text("at DESC")),)

    id: Mapped[int] = mapped_column(BIGINT_PK, primary_key=True, autoincrement=True)
    plugin_id: Mapped[str] = mapped_column(String(64), nullable=False)
    at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    method: Mapped[str | None] = mapped_column(String(32), nullable=True)
    domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    url_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fuel_used: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    memory_peak_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    ok: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    bytes_in: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bytes_out: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Secret(Base):
    """Encrypted secrets (``secrets``) - structurally never synchronized (D-08).

    The table has no relationship to ``sync_state`` and no serializer ever reads it;
    the invariant test ``test_secrets_never_serialized`` enforces that.
    """

    __tablename__ = "secrets"

    scope: Mapped[str] = mapped_column(String(128), primary_key=True)
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value_encrypted: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)


class TranslationRecord(Base):
    """Translation cache metadata, on-disk PNGs live in the cache dir."""

    __tablename__ = "translations_cache"
    __table_args__ = (Index("ix_translations_cache_title_chapter", "title_id", "chapter_id"),)

    page_hash: Mapped[str] = mapped_column(String(128), primary_key=True)
    page_url: Mapped[str] = mapped_column(Text, nullable=False)
    engine: Mapped[str] = mapped_column(String(32), nullable=False)
    source_lang: Mapped[str] = mapped_column(String(16), nullable=False)
    target_lang: Mapped[str] = mapped_column(String(16), nullable=False)
    render_mode: Mapped[str] = mapped_column(String(16), default="replace", nullable=False)
    title_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    chapter_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    blocks: Mapped[list[Any]] = mapped_column(JSON_TYPE, default=list)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    last_hit_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)


class Glossary(Base):
    """Per-title glossary (``glossaries``, D-04)."""

    __tablename__ = "glossaries"

    title_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    source_term: Mapped[str] = mapped_column(String(255), primary_key=True)
    target_term: Mapped[str] = mapped_column(String(255), nullable=False)
    case_sensitive: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)


#: Every table added by v2 (used by tests and the Alembic revision).
V2_TABLES: tuple[type[Base], ...] = (
    Title,
    Chapter,
    PageCache,
    SourceSetting,
    LocalUser,
    ReaderSettings,
    LibraryItem,
    Subscription,
    KnownTitle,
    KnownChapter,
    DedupCandidate,
    TitleMerge,
    UpdateJob,
    UpdateEvent,
    JobLock,
    SyncStateRow,
    SyncDevice,
    SyncConflict,
    SyncLogEntry,
    Plugin,
    PluginConfig,
    PluginAudit,
    Secret,
    TranslationRecord,
    Glossary,
)
