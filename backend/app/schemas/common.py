"""Shared schema building blocks: base model, pagination envelope, sources, genres."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


def iso_z(value: datetime | str | None) -> str | None:
    """Render a timestamp as ``2026-01-05T18:22:31Z`` (UTC, second precision).

    Naive datetimes coming back from SQLite are treated as UTC. Unparsable strings
    are passed through unchanged so adapters can supply their own ISO-8601 values.
    """
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return text
        value = parsed
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_iso() -> str:
    """Current UTC time in the contract's wire format."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class ApiModel(BaseModel):
    """Base model: unknown fields are ignored on input, output is snake_case."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class Page(ApiModel, Generic[T]):
    """Standard paginated envelope used by catalog, chapters and library."""

    items: list[T] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 24
    has_more: bool = False


def paginate(
    items: list[T],
    *,
    page: int = 1,
    page_size: int = 24,
    total: int | None = None,
    has_more: bool | None = None,
) -> Page[T]:
    """Build a pagination envelope from an already sliced ``items`` list."""
    computed_total = total if total is not None else len(items)
    if has_more is not None:
        computed_more = has_more
    elif total is not None:
        computed_more = page * page_size < computed_total
    else:
        computed_more = len(items) >= page_size
    return Page[T](
        items=items,
        total=computed_total,
        page=page,
        page_size=page_size,
        has_more=bool(computed_more),
    )


class Genre(ApiModel):
    """Genre chip: stable id plus English/Russian labels."""

    id: str
    name: str
    name_ru: str


class GenreList(ApiModel):
    """``GET /genres`` response."""

    items: list[Genre] = Field(default_factory=list)


class SourceInfo(ApiModel):
    """Public description of one source adapter (see ``docs/API.md`` section 2)."""

    id: str
    name: str
    version: str = "1.0.0"
    icon_url: str | None = None
    homepage: str | None = None
    languages: list[str] = Field(default_factory=list)
    content_types: list[str] = Field(default_factory=list)
    enabled: bool = True
    requires_config: bool = False
    config_schema: dict[str, Any] = Field(default_factory=dict)
    legal_note: str = ""
    healthy: bool | None = None


class SourceList(ApiModel):
    """``GET /sources`` response."""

    items: list[SourceInfo] = Field(default_factory=list)


class SourceReloadResponse(ApiModel):
    """``POST /sources/reload`` response."""

    loaded: int = 0
    items: list[SourceInfo] = Field(default_factory=list)


class SourceHealth(ApiModel):
    """``POST /sources/{source_id}/check`` response."""

    id: str
    healthy: bool
    latency_ms: int | None = None
    error: str | None = None


class EnableRequest(ApiModel):
    """``POST /sources/{source_id}/enable`` body."""

    enabled: bool = True


class OkResponse(ApiModel):
    """Generic ``{"ok": true}`` acknowledgement."""

    ok: bool = True


class ClearedResponse(ApiModel):
    """``{"cleared": n}`` acknowledgement for bulk deletions."""

    cleared: int = 0


class ErrorResponse(ApiModel):
    """FastAPI's error body (documented for OpenAPI completeness)."""

    detail: str


class TranslatorHealth(ApiModel):
    """Translation worker section of ``GET /health``."""

    configured: bool = False
    url: str = ""
    reachable: bool = False


class SandboxHealth(ApiModel):
    """Plugin sandbox section of ``GET /health`` (v2)."""

    available: bool = False
    runtime: str = "none"
    plugins_total: int = 0
    plugins_enabled: int = 0
    degraded: int = 0
    detail: str | None = None


class SchedulerHealth(ApiModel):
    """Update scheduler section of ``GET /health`` (v2)."""

    enabled: bool = False
    running: bool = False
    interval_minutes: int = 30
    jobs: int = 0
    next_run_at: str | None = None
    detail: str | None = None


class UpdateWorkerHealth(ApiModel):
    """Last update pass known to the backend (v2)."""

    last_job_id: str | None = None
    last_status: str | None = None
    last_run_at: str | None = None
    last_error: str | None = None
    known_titles: int = 0
    known_chapters: int = 0


class HealthResponse(ApiModel):
    """``GET /health`` response (``docs/API.md`` section 1)."""

    status: str = "ok"
    version: str = "1.0.0"
    api_version: int = 2
    uptime_s: float = 0.0
    database: str = "unknown"
    sources_total: int = 0
    sources_enabled: int = 0
    translator: TranslatorHealth = Field(default_factory=TranslatorHealth)
    sandbox: SandboxHealth = Field(default_factory=SandboxHealth)
    scheduler: SchedulerHealth = Field(default_factory=SchedulerHealth)
    update_worker: UpdateWorkerHealth = Field(default_factory=UpdateWorkerHealth)
    sync_enabled: bool = True
