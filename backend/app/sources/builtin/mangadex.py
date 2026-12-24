"""MangaDex adapter (https://api.mangadex.org).

This is the official public API, used exactly as documented by upstream. MangaFlow
ships no content of its own; the client only proxies what the public API already
serves, and the adapter keeps a conservative 4 requests/second ceiling as requested
by the MangaDex API guidelines.

Legal note shown in the UI: see :attr:`MangaDexAdapter.legal_note`.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from app.core.config import Settings
from app.core.errors import AppError, NotFoundError, UpstreamError
from app.core.logging import get_logger
from app.services.metadata import (
    coerce_float,
    coerce_year,
    match_genre,
    normalize_genre_slug,
    normalize_language,
    normalize_status,
    normalize_type,
    parse_chapter_number,
    unique_preserving_order,
)
from app.sources.base import SourceAdapter, SourceCapabilities
from app.sources.models import (
    ChapterList,
    RawChapter,
    RawPage,
    RawTitle,
    SearchQuery,
    SearchResult,
)

logger = get_logger("sources.mangadex")

#: MangaDex asks for at most ~5 requests/second; stay below it.
MIN_REQUEST_INTERVAL = 0.25
DEFAULT_CONTENT_RATINGS = ("safe", "suggestive", "erotica")
MAX_RELATED = 6


def _to_int(value: Any) -> int | None:
    """Best-effort integer conversion (``None`` when not numeric)."""
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


class MangaDexAdapter(SourceAdapter):
    """Adapter over the public MangaDex JSON API (no authentication required)."""

    id = "mangadex"
    name = "MangaDex"
    version = "1.0.0"
    icon_url = None
    homepage = "https://mangadex.org"
    languages = ("ja", "ko", "zh", "en")
    content_types = ("manga", "manhwa", "manhua")
    capabilities = SourceCapabilities(
        search=True,
        browse=True,
        chapters=True,
        pages=True,
        genres=True,
        requires_network=True,
    )
    requires_config = False
    legal_note = (
        "Official public MangaDex API (api.mangadex.org). MangaFlow ships no content "
        "and is not affiliated with MangaDex; respect the upstream terms of service "
        "and rate limits."
    )
    config_schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "translated_languages": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Preferred chapter languages, e.g. ['en', 'ru'].",
            },
            "content_rating": {
                "type": "array",
                "items": {
                    "type": "string",
                    "enum": ["safe", "suggestive", "erotica", "pornographic"],
                },
                "description": "Content ratings to include (default: all but pornographic).",
            },
            "data_saver": {
                "type": "boolean",
                "description": "Use MangaDex data-saver (smaller) page images.",
            },
        },
        "additionalProperties": False,
    }

    API_BASE = "https://api.mangadex.org"
    UPLOADS_BASE = "https://uploads.mangadex.org"
    SITE_BASE = "https://mangadex.org"

    def __init__(
        self,
        config: dict[str, Any] | None = None,
        settings: Settings | None = None,
    ) -> None:
        super().__init__(config, settings)
        self._client: httpx.AsyncClient | None = None
        self._throttle_lock = asyncio.Lock()
        self._last_request = 0.0
        self._tag_cache: dict[str, str] | None = None

    # ----------------------------------------------------------------- config
    @property
    def _content_ratings(self) -> list[str]:
        values = self.config.get("content_rating")
        if isinstance(values, list) and values:
            return [str(item) for item in values if item]
        return list(DEFAULT_CONTENT_RATINGS)

    @property
    def _translated_languages(self) -> list[str]:
        values = self.config.get("translated_languages")
        if isinstance(values, list):
            return [lang for lang in (normalize_language(item) for item in values) if lang]
        return []

    @property
    def _data_saver(self) -> bool:
        return bool(self.config.get("data_saver", False))

    # --------------------------------------------------------------- plumbing
    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.API_BASE,
                timeout=self.settings.http_timeout,
                headers={
                    "User-Agent": self.settings.user_agent,
                    "Accept": "application/json",
                },
                follow_redirects=True,
            )
        return self._client

    async def aclose(self) -> None:
        """Close the HTTP client."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _throttle(self) -> None:
        """Keep the request rate under the upstream guideline."""
        async with self._throttle_lock:
            wait = MIN_REQUEST_INTERVAL - (time.monotonic() - self._last_request)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_request = time.monotonic()

    async def _request_json(
        self, path: str, *, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """GET ``path`` and return the decoded JSON object."""
        client = self._get_client()
        await self._throttle()
        try:
            response = await client.get(path, params=params)
        except httpx.HTTPError as exc:
            raise UpstreamError(
                f"MangaDex request failed: {type(exc).__name__}"
            ) from exc
        if response.status_code == 404:
            raise NotFoundError("Not found on MangaDex")
        if response.status_code == 429:
            raise UpstreamError("MangaDex rate limit reached (HTTP 429)")
        if response.status_code >= 400:
            raise UpstreamError(f"MangaDex returned HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise UpstreamError("MangaDex returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise UpstreamError("MangaDex returned an unexpected payload")
        return payload

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _localized(mapping: Any) -> str | None:
        """Pick ``en`` -> ``ru`` -> first value from a MangaDex localized map."""
        if not isinstance(mapping, dict) or not mapping:
            return None
        for key in ("en", "ru"):
            value = mapping.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        for value in mapping.values():
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    @staticmethod
    def _russian_title(attrs: dict[str, Any]) -> str | None:
        """Русское название тайтла, если оно есть в данных MangaDex.

        Язык указывается ЯВНО (``ru``), а не «любая кириллица»: в поле ``uk``
        лежат украинские варианты («Бярсерк» вместо «Берсерк», «Людина-бензопила»
        вместо «Человек-бензопила»), и показывать их русскому читателю нельзя.

        Ищем сначала в ``title`` (там бывает ключ ``ru``), затем в ``altTitles``
        — это список словарей вида ``[{"ru": "Поднятие уровня в одиночку"}, …]``.
        """
        title_map = attrs.get("title")
        if isinstance(title_map, dict):
            value = title_map.get("ru")
            if isinstance(value, str) and value.strip():
                return value.strip()
        for item in attrs.get("altTitles") or []:
            if not isinstance(item, dict):
                continue
            value = item.get("ru")
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    @staticmethod
    def _relationship_id(data: dict[str, Any], rel_type: str) -> str | None:
        """Id of one relationship entry (``manga``, ``cover_art``, ...)."""
        for rel in data.get("relationships") or []:
            if isinstance(rel, dict) and rel.get("type") == rel_type:
                value = rel.get("id")
                return str(value) if value else None
        return None

    async def _tag_map(self) -> dict[str, str]:
        """Map genre/tag slugs onto MangaDex tag UUIDs (cached per adapter)."""
        if self._tag_cache is not None:
            return self._tag_cache
        payload = await self._request_json("/manga/tag")
        mapping: dict[str, str] = {}
        for item in payload.get("data") or []:
            if not isinstance(item, dict):
                continue
            tag_id = item.get("id")
            names = ((item.get("attributes") or {}).get("name")) or {}
            if not tag_id or not isinstance(names, dict):
                continue
            label = names.get("en") or next(
                (value for value in names.values() if isinstance(value, str)), None
            )
            if not label:
                continue
            slug = normalize_genre_slug(label)
            mapping[slug] = str(tag_id)
            matched = match_genre(label)
            if matched:
                mapping[matched] = str(tag_id)
        self._tag_cache = mapping
        logger.debug("cached %d MangaDex tags", len(mapping))
        return mapping

    async def _resolve_tags(self, values: list[str]) -> list[str]:
        """Translate slug inputs into MangaDex tag ids, ignoring unknown ones."""
        if not values:
            return []
        mapping = await self._tag_map()
        resolved: list[str] = []
        for value in values:
            tag_id = mapping.get(normalize_genre_slug(value)) or mapping.get(value)
            if tag_id and tag_id not in resolved:
                resolved.append(tag_id)
        return resolved

    def _raw_title(self, data: dict[str, Any]) -> RawTitle:
        """Convert one MangaDex manga object into a :class:`RawTitle`."""
        attrs = data.get("attributes") or {}
        native_id = str(data.get("id") or "")
        cover_file = None
        for rel in data.get("relationships") or []:
            if isinstance(rel, dict) and rel.get("type") == "cover_art":
                cover_file = (rel.get("attributes") or {}).get("fileName")
                break
        authors: list[str] = []
        artists: list[str] = []
        for rel in data.get("relationships") or []:
            if not isinstance(rel, dict):
                continue
            name = (rel.get("attributes") or {}).get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            if rel.get("type") == "author":
                authors.append(name.strip())
            elif rel.get("type") == "artist":
                artists.append(name.strip())

        genres: list[str] = []
        tags: list[str] = []
        for tag in attrs.get("tags") or []:
            if not isinstance(tag, dict):
                continue
            tag_attrs = tag.get("attributes") or {}
            names = tag_attrs.get("name") or {}
            label = names.get("en") if isinstance(names, dict) else None
            if not label:
                continue
            if tag_attrs.get("group") == "genre":
                genres.append(match_genre(label) or normalize_genre_slug(label))
            else:
                tags.append(label)

        alt_titles = [
            str(value)
            for item in attrs.get("altTitles") or []
            if isinstance(item, dict)
            for value in item.values()
            if isinstance(value, str) and value.strip()
        ]
        original_language = normalize_language(attrs.get("originalLanguage"))

        # Русское название предпочитаем как основное: интерфейс приложения
        # русскоязычный, а MangaDex хранит пользовательские переводы названий
        # в altTitles. Оригинал при этом НЕ теряем — он уезжает в alt_titles,
        # поэтому поиск по английскому/ромадзи продолжает работать.
        primary_title = self._localized(attrs.get("title")) or native_id
        russian_title = self._russian_title(attrs)
        if russian_title and russian_title != primary_title:
            alt_titles = [primary_title, *alt_titles]
            primary_title = russian_title

        return RawTitle(
            source_id=self.id,
            native_id=native_id,
            title=primary_title,
            alt_titles=unique_preserving_order(alt_titles),
            cover_url=(
                f"{self.UPLOADS_BASE}/covers/{native_id}/{cover_file}.512.jpg"
                if cover_file
                else None
            ),
            type=normalize_type(None, original_language),
            status=normalize_status(attrs.get("status")),
            year=coerce_year(attrs.get("year")),
            original_language=original_language,
            genres=unique_preserving_order(genres),
            tags=unique_preserving_order(tags),
            description=self._localized(attrs.get("description")),
            authors=unique_preserving_order(authors),
            artists=unique_preserving_order(artists),
            source_url=f"{self.SITE_BASE}/title/{native_id}",
            updated_at=attrs.get("updatedAt") or attrs.get("createdAt"),
            extra={"last_chapter": attrs.get("lastChapter")},
        )

    def _raw_chapter(self, data: dict[str, Any], title_native_id: str | None) -> RawChapter:
        """Convert one MangaDex chapter object into a :class:`RawChapter`."""
        attrs = data.get("attributes") or {}
        native_id = str(data.get("id") or "")
        uploader = None
        for rel in data.get("relationships") or []:
            if isinstance(rel, dict) and rel.get("type") == "scanlation_group":
                name = (rel.get("attributes") or {}).get("name")
                uploader = str(name) if name else None
                break
        return RawChapter(
            source_id=self.id,
            native_id=native_id,
            title_native_id=str(
                title_native_id or self._relationship_id(data, "manga") or ""
            ),
            number=parse_chapter_number(attrs.get("chapter")),
            volume=_to_int(attrs.get("volume")),
            title=(attrs.get("title") or None),
            language=normalize_language(attrs.get("translatedLanguage")),
            pages_count=_to_int(attrs.get("pages")),
            published_at=attrs.get("publishAt") or attrs.get("readableAt"),
            uploader=uploader,
            external_url=attrs.get("externalUrl"),
        )

    @staticmethod
    def _order_param(sort: str) -> dict[str, str]:
        """MangaDex ``order[...]`` parameter for a contract sort key."""
        mapping = {
            "popular": {"order[followedCount]": "desc"},
            "latest": {"order[latestUploadedChapter]": "desc"},
            "rating": {"order[rating]": "desc"},
            "title": {"order[title]": "asc"},
            "chapters": {"order[followedCount]": "desc"},
        }
        return dict(mapping.get(sort, mapping["popular"]))

    # --------------------------------------------------------------- contract
    async def health(self) -> None:
        """Ping the API (``GET /ping``)."""
        client = self._get_client()
        await self._throttle()
        response = await client.get(
            "/ping", timeout=min(self.settings.http_timeout, 5.0)
        )
        if response.status_code >= 400:
            raise UpstreamError(f"MangaDex ping returned HTTP {response.status_code}")

    async def search(self, query: SearchQuery) -> SearchResult:
        """Search the MangaDex catalog with the contract's filters."""
        limit = max(1, min(100, query.page_size))
        offset = max(0, (max(1, query.page) - 1) * limit)
        params: dict[str, Any] = {
            "limit": limit,
            "offset": offset,
            "includes[]": ["cover_art", "author", "artist"],
            "contentRating[]": self._content_ratings,
            **self._order_param(query.sort),
        }
        if query.q:
            params["title"] = query.q
        if query.status and query.status != "unknown":
            params["status[]"] = ["cancelled" if query.status == "dropped" else query.status]
        if query.original_language:
            params["originalLanguage[]"] = [query.original_language]
        elif query.type:
            language_hint = {"manhwa": "ko", "manhua": "zh", "manga": "ja"}.get(query.type)
            if language_hint:
                params["originalLanguage[]"] = [language_hint]
        if query.languages:
            params["availableTranslatedLanguage[]"] = [
                lang for lang in (normalize_language(item) for item in query.languages) if lang
            ]
        elif self._translated_languages:
            params["availableTranslatedLanguage[]"] = self._translated_languages
        tag_ids = await self._resolve_tags([*query.genres, *query.tags])
        if tag_ids:
            params["includedTags[]"] = tag_ids
            params["includedTagsMode"] = "AND"

        payload = await self._request_json("/manga", params=params)
        items = [
            self._raw_title(item)
            for item in payload.get("data") or []
            if isinstance(item, dict)
        ]
        if query.year_from or query.year_to:
            items = [
                item
                for item in items
                if (query.year_from is None or (item.year or 0) >= query.year_from)
                and (query.year_to is None or (item.year or 9999) <= query.year_to)
            ]
        if query.sort == "chapters":
            items.sort(
                key=lambda item: (
                    item.chapters_count is not None,
                    item.chapters_count or 0,
                ),
                reverse=True,
            )
        total = _to_int(payload.get("total")) or len(items)
        return SearchResult(
            items=items,
            total=total,
            page=max(1, query.page),
            page_size=limit,
            has_more=offset + len(items) < total,
        )

    async def get_title(self, native_id: str) -> RawTitle:
        """Fetch one title plus best-effort rating and chapter count."""
        payload = await self._request_json(
            f"/manga/{native_id}",
            params={"includes[]": ["cover_art", "author", "artist"]},
        )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise NotFoundError(f"MangaDex title '{native_id}' was not found")
        raw = self._raw_title(data)
        try:
            statistics = await self._request_json(f"/statistics/manga/{native_id}")
            entry = (statistics.get("statistics") or {}).get(native_id) or {}
            raw.rating = coerce_float((entry.get("rating") or {}).get("average"))
        except AppError as exc:
            logger.debug("statistics unavailable for %s: %s", native_id, exc)
        try:
            raw.chapters_count = await self._chapter_count(native_id)
        except AppError as exc:
            logger.debug("aggregate unavailable for %s: %s", native_id, exc)
        return raw

    async def _chapter_count(self, native_id: str) -> int | None:
        """Total chapter count from the aggregate endpoint."""
        languages = self._translated_languages or ["en"]
        payload = await self._request_json(
            f"/manga/{native_id}/aggregate",
            params={"translatedLanguage[]": languages},
        )
        volumes = payload.get("volumes")
        if not isinstance(volumes, dict):
            return None
        total = 0
        seen = False
        for volume in volumes.values():
            count = _to_int((volume or {}).get("count"))
            if count is not None:
                total += count
                seen = True
        return total if seen else None

    async def get_chapters(
        self,
        title_native_id: str,
        *,
        page: int = 1,
        page_size: int = 100,
        languages: list[str] | None = None,
    ) -> ChapterList:
        """List chapters from the MangaDex feed (external chapters are skipped)."""
        limit = max(1, min(500, page_size))
        offset = max(0, (max(1, page) - 1) * limit)
        candidates = languages or self._translated_languages
        requested = [
            lang for lang in (normalize_language(item) for item in candidates) if lang
        ]
        params: dict[str, Any] = {
            "limit": limit,
            "offset": offset,
            "order[chapter]": "asc",
            "includes[]": ["scanlation_group"],
            "contentRating[]": self._content_ratings,
        }
        if requested:
            params["translatedLanguage[]"] = requested
        payload = await self._request_json(f"/manga/{title_native_id}/feed", params=params)
        items: list[RawChapter] = []
        for item in payload.get("data") or []:
            if not isinstance(item, dict):
                continue
            attrs = item.get("attributes") or {}
            if attrs.get("externalUrl"):
                continue
            items.append(self._raw_chapter(item, title_native_id))
        total = _to_int(payload.get("total"))
        return ChapterList(
            items=items,
            total=total,
            page=max(1, page),
            page_size=limit,
            has_more=(offset + len(items) < total) if total is not None else None,
        )

    async def get_chapter(self, chapter_native_id: str) -> RawChapter:
        """Fetch one chapter's metadata."""
        payload = await self._request_json(
            f"/chapter/{chapter_native_id}", params={"includes[]": ["scanlation_group"]}
        )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise NotFoundError(f"MangaDex chapter '{chapter_native_id}' was not found")
        return self._raw_chapter(data, self._relationship_id(data, "manga"))

    async def get_pages(self, chapter_native_id: str) -> list[RawPage]:
        """Resolve page URLs through the MangaDex@Home server endpoint."""
        payload = await self._request_json(f"/at-home/server/{chapter_native_id}")
        base_url = payload.get("baseUrl")
        chapter = payload.get("chapter") or {}
        chapter_hash = chapter.get("hash")
        segment = "data-saver" if self._data_saver else "data"
        files = chapter.get("dataSaver" if self._data_saver else "data") or []
        if not base_url or not chapter_hash or not files:
            raise NotFoundError(
                f"Chapter '{chapter_native_id}' has no readable pages on MangaDex"
            )
        return [
            RawPage(index=index, url=f"{base_url}/{segment}/{chapter_hash}/{name}")
            for index, name in enumerate(files)
        ]

    async def get_related(self, title_native_id: str) -> list[RawTitle]:
        """Best-effort related titles (never fails the detail request)."""
        try:
            payload = await self._request_json(f"/manga/{title_native_id}/relation")
            related_ids: list[str] = []
            inline: list[RawTitle] = []
            for item in payload.get("data") or []:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                if isinstance(item.get("attributes"), dict) and item.get("attributes"):
                    inline.append(self._raw_title(item))
                else:
                    related_ids.append(str(item["id"]))
            if related_ids:
                extra = await self._request_json(
                    "/manga",
                    params={
                        "ids[]": related_ids[:MAX_RELATED],
                        "limit": MAX_RELATED,
                        "includes[]": ["cover_art"],
                    },
                )
                inline.extend(
                    self._raw_title(item)
                    for item in extra.get("data") or []
                    if isinstance(item, dict)
                )
            return inline[:MAX_RELATED]
        except AppError as exc:
            logger.debug("related titles unavailable for %s: %s", title_native_id, exc)
            return []


SOURCES = [MangaDexAdapter]
