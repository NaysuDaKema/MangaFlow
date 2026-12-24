"""ORM models.

Everything that belongs to a person is keyed by ``Profile.id``. Adapter payloads are
stored as JSON snapshots so the library keeps working when an upstream source is
offline (offline-first client, see ``docs/CLIENT_SPEC.md`` section 8).

The device id sent by clients is never stored in clear text: only a truncated
SHA-256 digest (``Profile.device_hash``) is persisted.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import JSON_TYPE, Base, TimestampMixin


class Profile(Base, TimestampMixin):
    """A local reader profile; anonymous single-user mode uses ``u_local``."""

    __tablename__ = "profiles"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    device_hash: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    nickname: Mapped[str | None] = mapped_column(String(120), nullable=True)


class Favorite(Base, TimestampMixin):
    """A title the profile added to favorites (with a snapshot for offline reads)."""

    __tablename__ = "favorites"
    __table_args__ = (
        UniqueConstraint("profile_id", "title_id", name="uq_favorite_profile_title"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[str] = mapped_column(
        ForeignKey("profiles.id", ondelete="CASCADE"), index=True
    )
    title_id: Mapped[str] = mapped_column(String(255), index=True)
    source_id: Mapped[str] = mapped_column(String(64), index=True)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict)


class HistoryEntry(Base, TimestampMixin):
    """Reading progress for one title (one row per profile/title pair)."""

    __tablename__ = "history"
    __table_args__ = (
        UniqueConstraint("profile_id", "title_id", name="uq_history_profile_title"),
        Index("ix_history_profile_updated", "profile_id", text("updated_at DESC")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[str] = mapped_column(
        ForeignKey("profiles.id", ondelete="CASCADE"), index=True
    )
    title_id: Mapped[str] = mapped_column(String(255), index=True)
    chapter_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    title_name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    cover_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    chapter_number: Mapped[float | None] = mapped_column(Float, nullable=True)
    page: Mapped[int] = mapped_column(Integer, default=0)
    pages_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    progress: Mapped[float | None] = mapped_column(Float, nullable=True)
    #: Truncated digest of the device that wrote the last progress (v2, D-08).
    device_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class Bookmark(Base, TimestampMixin):
    """A bookmarked chapter (with a ``Chapter`` snapshot)."""

    __tablename__ = "bookmarks"
    __table_args__ = (
        UniqueConstraint("profile_id", "chapter_id", name="uq_bookmark_profile_chapter"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[str] = mapped_column(
        ForeignKey("profiles.id", ondelete="CASCADE"), index=True
    )
    chapter_id: Mapped[str] = mapped_column(String(255), index=True)
    title_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict)
    #: Optional free-form note (v2).
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class Download(Base, TimestampMixin):
    """Server-side manifest of chapters the *client* stored offline."""

    __tablename__ = "downloads"
    __table_args__ = (
        UniqueConstraint("profile_id", "chapter_id", name="uq_download_profile_chapter"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[str] = mapped_column(
        ForeignKey("profiles.id", ondelete="CASCADE"), index=True
    )
    chapter_id: Mapped[str] = mapped_column(String(255), index=True)
    title_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    title_name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    chapter_number: Mapped[float | None] = mapped_column(Float, nullable=True)
    pages_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cached_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CachedTitle(Base, TimestampMixin):
    """Adapter payload cache for title detail / search results."""

    __tablename__ = "cached_titles"

    id: Mapped[str] = mapped_column(String(255), primary_key=True)  # global id
    source_id: Mapped[str] = mapped_column(String(64), index=True)
    native_id: Mapped[str] = mapped_column(String(255), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CachedChapter(Base, TimestampMixin):
    """Adapter payload cache for chapter metadata and page lists."""

    __tablename__ = "cached_chapters"

    id: Mapped[str] = mapped_column(String(255), primary_key=True)  # global id
    source_id: Mapped[str] = mapped_column(String(64), index=True)
    title_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TranslationCache(Base, TimestampMixin):
    """Metadata of one translated page; the PNG itself lives on disk."""

    __tablename__ = "translation_cache"
    __table_args__ = (Index("ix_translation_cache_title", "title_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    page_hash: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    source_lang: Mapped[str | None] = mapped_column(String(16), nullable=True)
    target_lang: Mapped[str | None] = mapped_column(String(16), nullable=True)
    engine: Mapped[str | None] = mapped_column(String(32), nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    blocks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    image_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    title_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    chapter_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    page_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hits: Mapped[int] = mapped_column(Integer, default=0)
    last_accessed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class SettingRow(Base, TimestampMixin):
    """Generic key/value JSON store (client settings mirror, cache counters)."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict)


class SourceConfig(Base, TimestampMixin):
    """Per-source persisted configuration and enabled flag."""

    __tablename__ = "source_configs"

    source_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    config: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict)


# The v2 tables live in their own module but share this ``Base``; importing it here
# makes ``Base.metadata`` complete for ``create_all`` and for Alembic autogenerate.
from app.db import models_v2  # noqa: E402,F401  (import at the end: registers mappers)
