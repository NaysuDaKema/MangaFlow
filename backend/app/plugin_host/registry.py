"""Bridge from WASM/JS plugins to the :class:`SourceAdapter` contract (CONTRACTS.md 3).

``PluginRegistry.load_enabled()`` is the single entry point the backend uses: it turns
every enabled, non-degraded plugin into an ordinary adapter, so ``/catalog``,
``/titles`` and the update worker treat a sandboxed plugin exactly like a built-in
source. Two translations happen here:

* request direction - adapter arguments become the ABI ``{"method", "params"}`` JSON;
* response direction - the plugin's JSON becomes :class:`RawTitle` / :class:`RawChapter`
  / :class:`RawPage`, filling ``source_id`` and ``external_ids`` so deduplication (D-07)
  keeps working.

A plugin that cannot be loaded is skipped and journaled; ``load_enabled()`` never raises
because of a broken plugin (isolation invariant 6).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.core.logging import get_logger
from app.plugin_host.audit import AuditEntry, sanitize_error
from app.plugin_host.errors import PluginHostError
from app.plugin_host.executor import PluginExecutor
from app.plugin_host.lifecycle import PluginManager
from app.plugin_host.store import PluginRecord
from app.sources.base import SourceAdapter, SourceCapabilities
from app.sources.models import (
    ChapterList,
    RawChapter,
    RawPage,
    RawTitle,
    SearchQuery,
    SearchResult,
)

logger = get_logger("plugin_host.registry")

#: Methods the update worker relies on (CONTRACTS.md 3, "(v2)").
UPDATE_METHODS: tuple[str, ...] = ("latest", "newTitles")


@dataclass(slots=True)
class PluginTitle(RawTitle):
    """``RawTitle`` plus the ``external_ids`` that CONTRACTS.md section 3 requires.

    The v1 model in :mod:`app.sources.models` predates the contract's
    ``external_ids`` field, so the bridge carries it in a subclass - which keeps
    ``isinstance(item, RawTitle)`` true for every existing consumer - *and* mirrors it
    into ``extra`` so the adapter payload cache round-trips it.
    """

    external_ids: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serializable form, including ``external_ids``."""
        # ``super()`` is unusable here: ``@dataclass(slots=True)`` recreates the class,
        # so the implicit ``__class__`` cell points at the discarded one.
        payload = RawTitle.to_dict(self)
        payload["external_ids"] = dict(self.external_ids)
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> PluginTitle:
        """Rebuild a plugin title from :meth:`to_dict` output."""
        base = RawTitle.from_dict(payload)
        external = payload.get("external_ids") or base.extra.get("external_ids") or {}
        restored = cls(
            source_id=base.source_id,
            native_id=base.native_id,
            title=base.title,
            alt_titles=list(base.alt_titles),
            cover_url=base.cover_url,
            type=base.type,
            status=base.status,
            year=base.year,
            original_language=base.original_language,
            rating=base.rating,
            genres=list(base.genres),
            tags=list(base.tags),
            chapters_count=base.chapters_count,
            description=base.description,
            authors=list(base.authors),
            artists=list(base.artists),
            source_url=base.source_url,
            updated_at=base.updated_at,
            extra=dict(base.extra),
            external_ids={str(key): str(value) for key, value in external.items()},
        )
        return restored


def _as_list(value: Any) -> list[Any]:
    """Coerce a JSON value into a list (``None`` becomes empty)."""
    if value is None:
        return []
    if isinstance(value, list | tuple):
        return list(value)
    return [value]


def _as_str_list(value: Any) -> list[str]:
    """Coerce a JSON value into a list of non-empty strings."""
    return [str(item) for item in _as_list(value) if str(item).strip()]


def _as_int(value: Any) -> int | None:
    """Coerce a JSON value into an int, or ``None``."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> float | None:
    """Coerce a JSON value into a float, or ``None``."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_datetime(value: Any) -> datetime | str | None:
    """Keep ISO strings as-is and parse datetimes when possible."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text


def title_from_payload(payload: dict[str, Any], source_id: str) -> PluginTitle:
    """Convert one plugin title object into :class:`PluginTitle`."""
    extra: dict[str, Any] = {}
    external_ids = payload.get("external_ids") or payload.get("externalIds")
    resolved_external: dict[str, str] = {}
    if isinstance(external_ids, dict):
        resolved_external = {str(k): str(v) for k, v in external_ids.items()}
        extra["external_ids"] = dict(resolved_external)
    for key in ("id", "native_id", "url", "cover", "thumbnail"):
        if key in payload and key not in {"id", "native_id"}:
            extra[key] = payload[key]
    native_id = str(payload.get("native_id") or payload.get("id") or "")
    return PluginTitle(
        source_id=source_id,
        native_id=native_id,
        title=str(payload.get("title") or native_id),
        alt_titles=_as_str_list(payload.get("alt_titles") or payload.get("altTitles")),
        cover_url=payload.get("cover_url") or payload.get("coverUrl"),
        type=payload.get("type") or payload.get("content_type") or payload.get("contentType"),
        status=payload.get("status"),
        year=_as_int(payload.get("year")),
        original_language=payload.get("original_language")
        or payload.get("originalLanguage"),
        rating=_as_float(payload.get("rating")),
        genres=_as_str_list(payload.get("genres")),
        tags=_as_str_list(payload.get("tags")),
        chapters_count=_as_int(
            payload.get("chapters_count") or payload.get("chaptersCount")
        ),
        description=payload.get("description"),
        authors=_as_str_list(payload.get("authors")),
        artists=_as_str_list(payload.get("artists")),
        source_url=payload.get("source_url") or payload.get("sourceUrl"),
        updated_at=_as_datetime(payload.get("updated_at") or payload.get("updatedAt")),
        extra=extra,
        external_ids=resolved_external,
    )


def chapter_from_payload(
    payload: dict[str, Any], source_id: str, fallback_title_id: str = ""
) -> RawChapter:
    """Convert one plugin chapter object into :class:`RawChapter`."""
    native_id = str(payload.get("native_id") or payload.get("id") or "")
    title_id = str(
        payload.get("title_native_id")
        or payload.get("title_id")
        or payload.get("titleId")
        or fallback_title_id
    )
    extra: dict[str, Any] = {}
    if "external_ids" in payload and isinstance(payload["external_ids"], dict):
        extra["external_ids"] = {
            str(k): str(v) for k, v in payload["external_ids"].items()
        }
    if payload.get("url"):
        extra["url"] = payload["url"]
    return RawChapter(
        source_id=source_id,
        native_id=native_id,
        title_native_id=title_id,
        number=_as_float(payload.get("number")),
        volume=_as_int(payload.get("volume")),
        title=payload.get("title"),
        language=payload.get("language"),
        pages_count=_as_int(payload.get("pages_count") or payload.get("pagesCount")),
        published_at=_as_datetime(
            payload.get("published_at") or payload.get("publishedAt")
        ),
        uploader=payload.get("uploader"),
        external_url=payload.get("external_url") or payload.get("externalUrl"),
        extra=extra,
    )


def page_from_payload(payload: Any, index: int = 0) -> RawPage:
    """Convert one plugin page object (or bare URL) into :class:`RawPage`."""
    if isinstance(payload, str):
        return RawPage(index=index, url=payload)
    if not isinstance(payload, dict):
        return RawPage(index=index, url=str(payload))
    extra: dict[str, Any] = {}
    for key in ("extra", "headers"):
        if isinstance(payload.get(key), dict):
            extra.update(payload[key])
    return RawPage(
        index=_as_int(payload.get("index")) if payload.get("index") is not None else index,
        url=str(payload.get("url") or ""),
        width=_as_int(payload.get("width")),
        height=_as_int(payload.get("height")),
        extra=extra,
    )


def _items(payload: dict[str, Any]) -> list[Any]:
    """Extract the item list from a plugin result object."""
    for key in ("items", "results", "data", "titles", "chapters", "pages"):
        value = payload.get(key)
        if isinstance(value, list):
            return value
    return []


class SandboxSourceAdapter(SourceAdapter):
    """Presents one sandboxed plugin as a normal source adapter.

    Metadata comes from the installed record, behaviour from ``mf_call``.
    """

    #: Class-level defaults (overridden per instance from the plugin record).
    id = ""
    name = ""
    version = "0.0.0"
    languages: tuple[str, ...] = ()
    content_types: tuple[str, ...] = ("manga", "manhwa", "manhua")
    legal_note = ""
    capabilities = SourceCapabilities(search=True, browse=True, chapters=True, pages=True)
    config_schema: dict[str, Any] = {}
    requires_config = False

    def __init__(
        self,
        record: PluginRecord,
        executor: PluginExecutor,
        *,
        settings: Any | None = None,
    ) -> None:
        super().__init__(config=None, settings=settings)
        self.record = record
        self.executor = executor
        manifest = record.manifest or {}
        # Instance attributes shadow the class-level metadata above.
        self.id = record.id
        self.name = record.name
        self.version = record.version
        self.api_version = record.api_version
        self.languages = tuple(manifest.get("languages") or ())
        self.content_types = tuple(
            manifest.get("contentTypes") or ("manga", "manhwa", "manhua")
        )
        self.legal_note = str(manifest.get("legalNote") or "")
        self.config_schema = dict(manifest.get("configSchema") or {})
        self.requires_config = bool(self.config_schema)
        self.homepage = record.source_url
        self.builtin = False
        self.plugin_runtime = record.runtime
        self.allowed_domains = tuple(record.allowed_domains)

    # ------------------------------------------------------------- internals
    async def _invoke(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Call the plugin and always return an object."""
        data = await self.executor.call(method, params)
        return data if isinstance(data, dict) else {"value": data}

    # -------------------------------------------------------------- contract
    async def search(self, query: SearchQuery | str | None = None, filters: dict[str, Any] | None = None) -> SearchResult:
        """``search(query, filters)`` (CONTRACTS.md 3) / ``search(SearchQuery)``."""
        params = self._search_params(query, filters)
        payload = await self._invoke("search", params)
        items = [
            title_from_payload(item, self.id)
            for item in _items(payload)
            if isinstance(item, dict)
        ]
        return SearchResult(
            items=items,
            total=_as_int(payload.get("total")),
            page=_as_int(payload.get("page")) or params["page"],
            page_size=_as_int(payload.get("page_size") or payload.get("pageSize"))
            or params["page_size"],
            has_more=payload.get("has_more") if payload.get("has_more") is not None else payload.get("hasMore"),
        )

    @staticmethod
    def _search_params(
        query: SearchQuery | str | None, filters: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Normalize both accepted call shapes into ABI parameters."""
        if isinstance(query, SearchQuery):
            params: dict[str, Any] = {
                "query": query.q or "",
                "filters": {
                    "genres": list(query.genres),
                    "tags": list(query.tags),
                    "type": query.type,
                    "status": query.status,
                    "year_from": query.year_from,
                    "year_to": query.year_to,
                    "original_language": query.original_language,
                    "sort": query.sort,
                },
                "page": query.page,
                "page_size": query.page_size,
            }
        else:
            params = {
                "query": query or "",
                "filters": dict(filters or {}),
                "page": int((filters or {}).get("page") or 1),
                "page_size": int((filters or {}).get("page_size") or 24),
            }
        return params

    async def get_title(self, native_id: str) -> RawTitle:
        """Fetch one title by its upstream id."""
        payload = await self._invoke("getTitle", {"id": native_id})
        item = payload.get("title") if isinstance(payload.get("title"), dict) else payload
        return title_from_payload(item, self.id)

    async def get_chapters(
        self,
        title_native_id: str,
        *,
        page: int = 1,
        page_size: int = 100,
        languages: list[str] | None = None,
    ) -> ChapterList:
        """List chapters of one title (paginated)."""
        payload = await self._invoke(
            "getChapters",
            {
                "titleId": title_native_id,
                "page": page,
                "pageSize": page_size,
                "languages": list(languages or []),
            },
        )
        items = [
            chapter_from_payload(item, self.id, title_native_id)
            for item in _items(payload)
            if isinstance(item, dict)
        ]
        return ChapterList(
            items=items,
            total=_as_int(payload.get("total")),
            page=_as_int(payload.get("page")) or page,
            page_size=_as_int(payload.get("page_size") or payload.get("pageSize"))
            or page_size,
            has_more=payload.get("has_more") if payload.get("has_more") is not None else payload.get("hasMore"),
        )

    async def get_pages(self, chapter_native_id: str) -> list[RawPage]:
        """List the page images of one chapter."""
        payload = await self._invoke("getPages", {"chapterId": chapter_native_id})
        raw_items = _items(payload)
        return [page_from_payload(item, index) for index, item in enumerate(raw_items)]

    async def get_related(self, title_native_id: str) -> list[RawTitle]:
        """Related titles, when the plugin exposes ``getRelated``."""
        try:
            payload = await self._invoke("getRelated", {"titleId": title_native_id})
        except PluginHostError:
            return []
        return [
            title_from_payload(item, self.id)
            for item in _items(payload)
            if isinstance(item, dict)
        ]

    async def latest(self, page: int = 1) -> list[RawTitle]:
        """Recently updated titles (update worker, CONTRACTS.md 3)."""
        payload = await self._invoke("latest", {"page": page})
        return [
            title_from_payload(item, self.id)
            for item in _items(payload)
            if isinstance(item, dict)
        ]

    async def new_titles(self, page: int = 1) -> list[RawTitle]:
        """Recently added titles (update worker, CONTRACTS.md 3)."""
        payload = await self._invoke("newTitles", {"page": page})
        return [
            title_from_payload(item, self.id)
            for item in _items(payload)
            if isinstance(item, dict)
        ]

    async def health(self) -> None:
        """Cheap liveness probe; raises when the plugin fails it."""
        result = await self.executor.health()
        if isinstance(result, dict) and result.get("ok") is False:
            raise PluginHostError(
                f"plugin {self.id!r} reported unhealthy: {result.get('error')}",
                plugin_id=self.id,
            )

    async def aclose(self) -> None:
        """Release the plugin's sandbox instances."""
        await self.executor.aclose()


@dataclass
class PluginRegistry:
    """Loads enabled plugins as adapters (the backend-facing entry point)."""

    manager: PluginManager
    app_settings: Any | None = None

    def __post_init__(self) -> None:
        """Start with no adapters loaded."""
        self._adapters: dict[str, SandboxSourceAdapter] = {}

    async def load_enabled(self) -> list[SourceAdapter]:
        """Return an adapter per enabled, non-degraded plugin.

        A plugin that fails to load (missing module, ABI violation, missing QuickJS
        runtime) is logged, journaled as an audit error and **skipped** - the caller
        receives the adapters that do work, and the backend keeps serving.
        """
        adapters: list[SandboxSourceAdapter] = []
        for record in await self.manager.list_records():
            if not record.enabled:
                continue
            if record.status == "degraded":
                logger.warning("plugin %s is degraded; not loading it", record.id)
                continue
            try:
                # Re-verify the artifact before it goes live: a module swapped on disk
                # after installation must never be loaded.
                await self.manager.verify_on_disk(record)
                executor = await self.manager.prepare_executor(record.id)
                adapter = SandboxSourceAdapter(
                    record, executor, settings=self.app_settings
                )
                # An explicit probe keeps a broken module out of the live registry.
                executor.ensure_ready()
            except PluginHostError as exc:
                logger.error(
                    "plugin %s could not be loaded (%s) and was skipped: %s",
                    record.id,
                    exc.code,
                    exc.detail,
                )
                await self._journal_load_failure(record, exc)
                continue
            except Exception as exc:  # pragma: no cover - defensive
                logger.exception("unexpected failure loading plugin %s", record.id)
                await self._journal_load_failure(record, exc)
                continue
            adapters.append(adapter)
        self._adapters = {adapter.id: adapter for adapter in adapters}
        logger.info("loaded %d plugin adapter(s)", len(adapters))
        return list(adapters)

    async def _journal_load_failure(
        self, record: PluginRecord, exc: BaseException
    ) -> None:
        """Record a load failure without degrading the plugin permanently."""
        assert self.manager.store is not None
        await self.manager.store.append_audit(
            AuditEntry(
                plugin_id=record.id,
                ok=False,
                method="load",
                error_code=getattr(exc, "code", "load_failed"),
                detail=sanitize_error(getattr(exc, "detail", None) or str(exc)),
            )
        )

    async def reload(self) -> list[SourceAdapter]:
        """Close loaded adapters and load them again."""
        await self.aclose()
        return await self.load_enabled()

    def adapters(self) -> list[SourceAdapter]:
        """Adapters loaded by the last :meth:`load_enabled`."""
        return [self._adapters[key] for key in sorted(self._adapters)]

    def get(self, plugin_id: str) -> SandboxSourceAdapter | None:
        """One loaded adapter by plugin id."""
        return self._adapters.get(plugin_id)

    async def register_into(self, registry: Any) -> int:
        """Add every loaded adapter to a :class:`app.sources.registry.SourceRegistry`.

        Returns the number of adapters registered. Used by the application factory so
        plugins appear in ``GET /sources`` next to the built-in sources.
        """
        adapters = self.adapters() or await self.load_enabled()
        for adapter in adapters:
            registry.register(adapter, builtin=False)
        return len(adapters)

    async def aclose(self) -> None:
        """Close every loaded adapter."""
        for adapter in self.adapters():
            try:
                await adapter.aclose()
            except Exception:  # pragma: no cover - defensive
                logger.debug("closing plugin adapter %s failed", adapter.id)
        self._adapters = {}
