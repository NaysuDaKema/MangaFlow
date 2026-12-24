"""Declarative base and shared column mixins."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

#: ``JSON`` on SQLite/MySQL, ``JSONB`` on PostgreSQL.
JSON_TYPE = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> datetime:
    """Timezone-aware UTC timestamp used for all persisted datetimes."""
    return datetime.now(UTC)


class Base(DeclarativeBase):
    """Declarative base for every MangaFlow table."""

    type_annotation_map = {
        dict[str, Any]: JSON_TYPE,
        list[str]: JSON_TYPE,
    }


class TimestampMixin:
    """Adds ``created_at`` / ``updated_at`` (UTC) columns."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )
