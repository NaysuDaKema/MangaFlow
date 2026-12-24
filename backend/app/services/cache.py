"""Disk cache (images, translated pages) and the DB-backed translation cache.

``DiskCache`` stores blobs under ``MANGAFLOW_CACHE_DIR`` using SHA-256 keys sharded
two levels deep, with TTL expiry and LRU eviction once ``MANGAFLOW_CACHE_MAX_BYTES``
is exceeded. ``TranslationCacheStore`` keeps the searchable metadata in the database
(stats, per-title coverage, eviction by age) while the PNG itself lives on disk.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.db.base import utcnow
from app.db.models import CachedChapter, CachedTitle, SettingRow, TranslationCache
from app.services.images import (
    content_type_for_extension,
    extension_for_content_type,
)
from app.sources.models import RawChapter, RawPage, RawTitle

logger = get_logger("cache")

TRANSLATION_STATS_KEY = "translate_cache_stats"
#: Cached pages above this count mark a title as fully translated (heuristic).
FULL_TRANSLATION_PAGES = 30


def cache_key(*parts: object) -> str:
    """Stable SHA-256 key for a logical cache entry."""
    digest = hashlib.sha256()
    for part in parts:
        digest.update(str(part).encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()


@dataclass(frozen=True)
class DiskCacheStats:
    """Aggregate numbers for one disk cache root."""

    entries: int
    bytes: int
    oldest: float | None


class DiskCache:
    """Filesystem cache with TTL and LRU eviction."""

    def __init__(
        self,
        root: Path,
        *,
        ttl_seconds: int = 86400,
        max_bytes: int = 2 * 1024 * 1024 * 1024,
        subdir: str = "",
    ) -> None:
        self.root = Path(root) / subdir if subdir else Path(root)
        self.ttl_seconds = max(0, int(ttl_seconds))
        self.max_bytes = max(0, int(max_bytes))
        self.root.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------- internals
    def _shard(self, key: str) -> Path:
        return self.root / key[:2] / key[2:4]

    def _matches(self, key: str) -> list[Path]:
        shard = self._shard(key)
        if not shard.is_dir():
            return []
        return sorted(shard.glob(f"{key}.*"))

    def path_for(self, key: str, extension: str = ".bin") -> Path:
        """Absolute path an entry with ``key`` would occupy."""
        return self._shard(key) / f"{key}{extension}"

    # ------------------------------------------------------------------- api
    def find(self, key: str) -> Path | None:
        """Return the cached file for ``key`` (respecting TTL), else ``None``."""
        for candidate in self._matches(key):
            try:
                stat = candidate.stat()
            except OSError:  # pragma: no cover - racing eviction
                continue
            if self.ttl_seconds and time.time() - stat.st_mtime > self.ttl_seconds:
                with contextlib.suppress(OSError):  # pragma: no cover - racing eviction
                    candidate.unlink()
                return None
            return candidate
        return None

    def exists(self, key: str) -> bool:
        """True when a live entry with ``key`` is cached."""
        return self.find(key) is not None

    def read(self, key: str) -> bytes | None:
        """Read a cached blob (``None`` on miss)."""
        path = self.find(key)
        if path is None:
            return None
        try:
            return path.read_bytes()
        except OSError as exc:  # pragma: no cover - filesystem dependent
            logger.warning("cache read failed for %s: %s", key[:12], exc)
            return None

    async def put_bytes(
        self, key: str, payload: bytes, *, extension: str = ".bin"
    ) -> Path:
        """Atomically write ``payload`` under ``key`` and evict if oversized."""
        path = self.path_for(key, extension)
        await asyncio.to_thread(self._write_atomic, path, payload)
        await asyncio.to_thread(self._evict_if_needed)
        return path

    @staticmethod
    def _write_atomic(path: Path, payload: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        temporary.write_bytes(payload)
        os.replace(temporary, path)

    def touch(self, key: str) -> None:
        """Update the mtime so LRU treats an entry as recently used."""
        path = self.find(key)
        if path is None:
            return
        with contextlib.suppress(OSError):  # pragma: no cover - best effort
            os.utime(path, None)

    def delete(self, key: str) -> int:
        """Delete every file for ``key``; returns freed bytes."""
        freed = 0
        for path in self._matches(key):
            try:
                freed += path.stat().st_size
                path.unlink()
            except OSError:  # pragma: no cover
                continue
        return freed

    def clear(self, older_than_days: float = 0) -> tuple[int, int]:
        """Delete entries older than ``older_than_days`` (0 = everything).

        Returns:
            ``(removed_entries, freed_bytes)``.
        """
        cutoff = time.time() - older_than_days * 86400 if older_than_days > 0 else None
        removed = 0
        freed = 0
        for path in self._iter_files():
            try:
                stat = path.stat()
            except OSError:  # pragma: no cover
                continue
            if cutoff is not None and stat.st_mtime >= cutoff:
                continue
            try:
                path.unlink()
            except OSError:  # pragma: no cover
                continue
            removed += 1
            freed += stat.st_size
        self._prune_empty_dirs()
        return removed, freed

    def stats(self) -> DiskCacheStats:
        """Count entries and bytes currently stored."""
        entries = 0
        total = 0
        oldest: float | None = None
        for path in self._iter_files():
            try:
                stat = path.stat()
            except OSError:  # pragma: no cover
                continue
            entries += 1
            total += stat.st_size
            oldest = stat.st_mtime if oldest is None else min(oldest, stat.st_mtime)
        return DiskCacheStats(entries=entries, bytes=total, oldest=oldest)

    def _iter_files(self) -> Iterable[Path]:
        if not self.root.is_dir():
            return []
        return (
            path
            for path in self.root.rglob("*")
            if path.is_file() and not path.name.endswith(".tmp")
        )

    def _prune_empty_dirs(self) -> None:
        for path in sorted(self.root.rglob("*"), reverse=True):
            if path.is_dir():
                try:
                    next(path.iterdir())
                except StopIteration:
                    with contextlib.suppress(OSError):  # pragma: no cover - best effort
                        path.rmdir()
                except OSError:  # pragma: no cover
                    pass

    def _evict_if_needed(self) -> int:
        """Drop least recently used entries until the size budget is met."""
        if self.max_bytes <= 0:
            return 0
        files: list[tuple[float, int, Path]] = []
        total = 0
        for path in self._iter_files():
            try:
                stat = path.stat()
            except OSError:  # pragma: no cover
                continue
            files.append((stat.st_mtime, stat.st_size, path))
            total += stat.st_size
        if total <= self.max_bytes:
            return 0
        files.sort(key=lambda item: item[0])
        freed = 0
        for _, size, path in files:
            if total - freed <= self.max_bytes:
                break
            try:
                path.unlink()
                freed += size
            except OSError:  # pragma: no cover
                continue
        if freed:
            logger.info("disk cache evicted %d bytes (limit %d)", freed, self.max_bytes)
        self._prune_empty_dirs()
        return freed


@dataclass(frozen=True)
class CachedPage:
    """A stored translated page (metadata + optional payload)."""

    page_hash: str
    content_type: str
    size_bytes: int
    source_lang: str | None
    target_lang: str | None
    engine: str | None
    width: int | None
    height: int | None
    blocks: int | None

    @classmethod
    def from_row(cls, row: TranslationCache) -> CachedPage:
        """Build a plain object from an ORM row."""
        extension = Path(row.image_path or "").suffix or ".png"
        return cls(
            page_hash=row.page_hash,
            content_type=content_type_for_extension(extension),
            size_bytes=row.size_bytes or 0,
            source_lang=row.source_lang,
            target_lang=row.target_lang,
            engine=row.engine,
            width=row.width,
            height=row.height,
            blocks=row.blocks,
        )


class TranslationCacheStore:
    """Database index over translated pages plus their on-disk PNG payloads."""

    def __init__(
        self,
        session: AsyncSession,
        disk: DiskCache,
        *,
        counters_key: str = TRANSLATION_STATS_KEY,
    ) -> None:
        self.session = session
        self.disk = disk
        self.counters_key = counters_key

    # ------------------------------------------------------------ counters
    async def _counters(self) -> dict[str, int]:
        row = await self.session.get(SettingRow, self.counters_key)
        value = (row.value or {}) if row else {}
        return {
            "hits": int(value.get("hits", 0) or 0),
            "misses": int(value.get("misses", 0) or 0),
        }

    async def _bump(self, field: str) -> None:
        row = await self.session.get(SettingRow, self.counters_key)
        if row is None:
            row = SettingRow(key=self.counters_key, value={"hits": 0, "misses": 0})
            self.session.add(row)
        value = dict(row.value or {})
        value[field] = int(value.get(field, 0) or 0) + 1
        row.value = value
        await self.session.flush()

    async def record_hit(self) -> None:
        """Count one cache hit."""
        await self._bump("hits")

    async def record_miss(self) -> None:
        """Count one cache miss."""
        await self._bump("misses")

    # --------------------------------------------------------------- lookup
    async def get(self, page_hash: str) -> CachedPage | None:
        """Return metadata for ``page_hash`` when both row and file exist."""
        row = await self.session.scalar(
            select(TranslationCache).where(TranslationCache.page_hash == page_hash)
        )
        if row is None:
            return None
        path = Path(row.image_path) if row.image_path else None
        if path is None or not path.is_file():
            file_path = self.disk.find(page_hash)
            if file_path is None:
                return None
            row.image_path = str(file_path)
        row.hits = (row.hits or 0) + 1
        row.last_accessed_at = utcnow()
        await self.session.flush()
        self.disk.touch(page_hash)
        return CachedPage.from_row(row)

    async def read_image(self, page_hash: str) -> bytes | None:
        """Read a translated PNG from disk."""
        return await asyncio.to_thread(self.disk.read, page_hash)

    async def save(
        self,
        *,
        page_hash: str,
        image_bytes: bytes | None,
        source_lang: str | None,
        target_lang: str | None,
        engine: str | None,
        width: int | None,
        height: int | None,
        blocks: int | None,
        title_id: str | None = None,
        chapter_id: str | None = None,
        page_index: int | None = None,
    ) -> None:
        """Persist (or refresh) the metadata row, writing the payload to disk."""
        image_path: str | None = None
        size_bytes = 0
        if image_bytes:
            path = await self.disk.put_bytes(page_hash, image_bytes, extension=".png")
            image_path = str(path)
            size_bytes = len(image_bytes)
        row = await self.session.scalar(
            select(TranslationCache).where(TranslationCache.page_hash == page_hash)
        )
        if row is None:
            row = TranslationCache(page_hash=page_hash)
            self.session.add(row)
        row.source_lang = source_lang
        row.target_lang = target_lang
        row.engine = engine
        row.width = width
        row.height = height
        row.blocks = blocks
        if image_path:
            row.image_path = image_path
            row.size_bytes = size_bytes
        row.title_id = title_id or row.title_id
        row.chapter_id = chapter_id or row.chapter_id
        if page_index is not None:
            row.page_index = page_index
        row.last_accessed_at = utcnow()
        await self.session.flush()

    # ---------------------------------------------------------------- stats
    async def stats(self) -> dict[str, Any]:
        """Cache stats for ``GET /translate/cache/stats``."""
        entries = int(
            await self.session.scalar(
                select(func.count()).select_from(TranslationCache)
            )
            or 0
        )
        total_bytes = int(
            await self.session.scalar(
                select(func.coalesce(func.sum(TranslationCache.size_bytes), 0))
            )
            or 0
        )
        counters = await self._counters()
        lookups = counters["hits"] + counters["misses"]
        return {
            "entries": entries,
            "bytes": total_bytes,
            "hits": counters["hits"],
            "misses": counters["misses"],
            "hit_rate": round(counters["hits"] / lookups, 3) if lookups else 0.0,
        }

    async def clear_older_than(self, older_than_days: float = 0) -> tuple[int, int]:
        """Delete cached pages older than ``older_than_days`` (0 = all).

        Returns:
            ``(cleared_entries, bytes_freed)``.
        """
        statement = select(TranslationCache)
        if older_than_days > 0:
            cutoff = datetime.now(UTC) - timedelta(days=older_than_days)
            statement = statement.where(TranslationCache.created_at < cutoff)
        rows = list((await self.session.scalars(statement)).all())
        cleared = 0
        freed = 0
        for row in rows:
            removed = await asyncio.to_thread(self.disk.delete, row.page_hash)
            freed += removed or (row.size_bytes or 0)
            await self.session.delete(row)
            cleared += 1
        await self.session.flush()
        if cleared:
            logger.info("translation cache cleared %d entries", cleared)
        return cleared, freed

    # ------------------------------------------------------------ reporting
    async def status_for_titles(self, title_ids: list[str]) -> dict[str, str]:
        """``translation_status`` per title id: ``none`` | ``partial`` | ``full``."""
        result = {title_id: "none" for title_id in title_ids}
        if not title_ids:
            return result
        rows = await self.session.execute(
            select(TranslationCache.title_id, func.count())
            .where(TranslationCache.title_id.in_(title_ids))
            .group_by(TranslationCache.title_id)
        )
        for title_id, count in rows.all():
            if not title_id:
                continue
            pages = int(count or 0)
            result[title_id] = "full" if pages >= FULL_TRANSLATION_PAGES else "partial"
        return result

    async def pages_for_chapter(self, chapter_id: str) -> dict[int, str]:
        """Map ``page_index -> page_hash`` for one chapter."""
        rows = await self.session.execute(
            select(TranslationCache.page_index, TranslationCache.page_hash).where(
                TranslationCache.chapter_id == chapter_id,
                TranslationCache.page_index.is_not(None),
            )
        )
        return {
            int(index): page_hash
            for index, page_hash in rows.all()
            if index is not None and page_hash
        }


def build_disk_caches(settings: Settings | None = None) -> tuple[DiskCache, DiskCache]:
    """Create the two on-disk caches: upstream images and translated pages."""
    settings = settings or get_settings()
    images = DiskCache(
        settings.cache_path,
        ttl_seconds=settings.cache_ttl_seconds,
        max_bytes=settings.cache_max_bytes,
        subdir="images",
    )
    translations = DiskCache(
        settings.cache_path,
        ttl_seconds=0,  # translated pages are immutable and evicted by LRU/age
        max_bytes=settings.cache_max_bytes,
        subdir="translate",
    )
    return images, translations


def guess_extension(content_type: str | None) -> str:
    """Extension for a content type (re-exported for the image proxy)."""
    return extension_for_content_type(content_type)


class AdapterPayloadCache:
    """Database cache of adapter payloads (titles, chapters, page lists).

    Two uses:

    * a short TTL makes repeated reader requests cheap (``GET /pages``);
    * with ``require_fresh=False`` the last known good payload is served when an
      upstream source is down, which keeps the library usable offline.
    """

    def __init__(self, session: AsyncSession, *, ttl_seconds: int = 3600) -> None:
        self.session = session
        self.ttl_seconds = max(0, int(ttl_seconds))

    def _is_fresh(self, fetched_at: datetime | None) -> bool:
        if self.ttl_seconds <= 0 or fetched_at is None:
            return False
        moment = fetched_at
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return (datetime.now(UTC) - moment).total_seconds() <= self.ttl_seconds

    async def get_title(self, title_id: str, *, require_fresh: bool = True) -> RawTitle | None:
        """Return a cached title payload (``None`` on miss)."""
        row = await self.session.get(CachedTitle, title_id)
        if row is None or not row.payload:
            return None
        if require_fresh and not self._is_fresh(row.fetched_at):
            return None
        return RawTitle.from_dict(row.payload)

    async def save_title(
        self, title_id: str, *, source_id: str, native_id: str, raw: RawTitle
    ) -> None:
        """Persist a title payload."""
        row = await self.session.get(CachedTitle, title_id)
        if row is None:
            row = CachedTitle(id=title_id)
            self.session.add(row)
        row.source_id = source_id
        row.native_id = native_id
        row.payload = raw.to_dict()
        row.fetched_at = utcnow()
        await self.session.flush()

    async def get_chapter(
        self, chapter_id: str, *, require_fresh: bool = True
    ) -> RawChapter | None:
        """Return a cached chapter payload (``None`` on miss)."""
        row = await self.session.get(CachedChapter, chapter_id)
        if row is None or not row.payload:
            return None
        if require_fresh and not self._is_fresh(row.fetched_at):
            return None
        chapter = row.payload.get("chapter")
        return RawChapter.from_dict(chapter) if isinstance(chapter, dict) else None

    async def save_chapter(
        self,
        chapter_id: str,
        *,
        source_id: str,
        title_id: str | None,
        raw: RawChapter,
        pages: list[RawPage] | None = None,
    ) -> None:
        """Persist chapter metadata and (optionally) its page list."""
        row = await self.session.get(CachedChapter, chapter_id)
        if row is None:
            row = CachedChapter(id=chapter_id)
            self.session.add(row)
        payload = dict(row.payload or {})
        payload["chapter"] = raw.to_dict()
        if pages is not None:
            payload["pages"] = [page.to_dict() for page in pages]
        row.source_id = source_id
        row.title_id = title_id
        row.payload = payload
        row.fetched_at = utcnow()
        await self.session.flush()

    async def get_pages(
        self, chapter_id: str, *, require_fresh: bool = False
    ) -> list[RawPage] | None:
        """Return a cached page list (``None`` on miss)."""
        row = await self.session.get(CachedChapter, chapter_id)
        if row is None or not row.payload:
            return None
        if require_fresh and not self._is_fresh(row.fetched_at):
            return None
        pages = row.payload.get("pages")
        if not isinstance(pages, list):
            return None
        return [RawPage.from_dict(item) for item in pages if isinstance(item, dict)]
