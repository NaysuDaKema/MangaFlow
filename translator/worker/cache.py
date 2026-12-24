"""Disk cache for translated pages.

Layout::

    data/cache/<aa>/<hash>.png    # rendered page (omitted for ocr_only runs)
    data/cache/<aa>/<hash>.json   # blocks + metadata

The hash is ``sha256(image_bytes + source_lang + target_lang + engine +
render_mode)`` -- this is the ``page_hash`` returned by ``/translate-page`` and
the key the FastAPI backend uses for ``GET /translate/{page_hash}``.

Features: TTL expiry, total-size LRU eviction (by access time), hit/miss
counters and ``clear(older_than_days=...)``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger("mangaflow.worker.cache")

META_VERSION = 1
_KEY_SEP = "\x1f"


@dataclass
class CacheEntry:
    """A cache hit: metadata plus the rendered PNG (when present)."""

    key: str
    meta: dict[str, Any]
    image: bytes | None
    png_path: Path | None
    json_path: Path
    age_s: float
    size_bytes: int

    @property
    def has_image(self) -> bool:
        return self.image is not None


def make_key(
    image_bytes: bytes,
    source_lang: str,
    target_lang: str,
    engine: str,
    render_mode: str,
    extra: str = "",
) -> str:
    """Cache key / ``page_hash``.

    ``sha256(image_bytes + source_lang + target_lang + engine + render_mode)``
    with an explicit unit separator so concatenation stays unambiguous.
    ``extra`` carries the v2 knobs (glossary, cross-page title, inpainting mode)
    so that changing them can never serve a stale page; it is empty by default,
    which keeps every v1 key byte-identical.
    """
    digest = hashlib.sha256()
    digest.update(image_bytes)
    digest.update(_KEY_SEP.encode("utf-8"))
    digest.update(
        _KEY_SEP.join(
            str(part or "").strip().lower() for part in (source_lang, target_lang, engine, render_mode)
        ).encode("utf-8")
    )
    if extra:
        digest.update(_KEY_SEP.encode("utf-8"))
        digest.update(str(extra).encode("utf-8"))
    return digest.hexdigest()


class DiskCache:
    """Small, dependency-free, thread-safe page cache."""

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        ttl_seconds: int = 86400,
        max_bytes: int = 2 * 1024 * 1024 * 1024,
        enabled: bool = True,
    ) -> None:
        self.root = Path(root)
        self.ttl_seconds = int(ttl_seconds or 0)
        self.max_bytes = int(max_bytes or 0)
        self.enabled = bool(enabled)
        self.hits = 0
        self.misses = 0
        self.writes = 0
        self.evictions = 0
        self._lock = threading.RLock()
        if self.enabled:
            self.root.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # paths
    # ------------------------------------------------------------------
    def key(
        self,
        image_bytes: bytes,
        source_lang: str,
        target_lang: str,
        engine: str,
        render_mode: str,
        extra: str = "",
    ) -> str:
        """``sha256(image_bytes + source_lang + target_lang + engine + render_mode)``."""
        return make_key(image_bytes, source_lang, target_lang, engine, render_mode, extra)

    def path_for(self, key: str, suffix: str) -> Path:
        safe = "".join(ch for ch in key if ch.isalnum())[:64] or "empty"
        return self.root / safe[:2] / f"{safe}{suffix}"

    def info(self) -> dict[str, Any]:
        return {
            "root": str(self.root),
            "enabled": self.enabled,
            "ttl_seconds": self.ttl_seconds,
            "max_bytes": self.max_bytes,
        }

    # ------------------------------------------------------------------
    # read
    # ------------------------------------------------------------------
    def get(self, key: str, *, want_image: bool = True) -> CacheEntry | None:
        """Return a live entry or ``None`` (expired entries are removed)."""
        if not self.enabled or not key:
            return None
        json_path = self.path_for(key, ".json")
        try:
            stat = json_path.stat()
        except OSError:
            with self._lock:
                self.misses += 1
            return None
        age = time.time() - stat.st_mtime
        if self.ttl_seconds > 0 and age > self.ttl_seconds:
            log.info("cache expire key=%s age_s=%.1f", key[:12], age)
            self.delete(key)
            with self._lock:
                self.misses += 1
            return None
        try:
            with json_path.open("r", encoding="utf-8") as handle:
                meta = json.load(handle)
        except (OSError, ValueError) as exc:
            log.warning("cache entry unreadable key=%s err=%s", key[:12], exc)
            self.delete(key)
            with self._lock:
                self.misses += 1
            return None

        png_path = self.path_for(key, ".png")
        image: bytes | None = None
        size_bytes = stat.st_size
        if png_path.exists():
            try:
                image = png_path.read_bytes()
                size_bytes += len(image)
            except OSError:  # pragma: no cover - defensive
                image = None
        if want_image and image is None:
            # No png on disk (an ocr_only entry, or the file was pruned): the
            # caller asked for a rendered page, so this is a miss.
            with self._lock:
                self.misses += 1
            return None
        self._touch(json_path, png_path if image is not None else None)
        with self._lock:
            self.hits += 1
        return CacheEntry(
            key=key,
            meta=meta,
            image=image,
            png_path=png_path if image is not None else None,
            json_path=json_path,
            age_s=age,
            size_bytes=size_bytes,
        )

    def get_image(self, key: str) -> bytes | None:
        path = self.path_for(key, ".png")
        try:
            return path.read_bytes()
        except OSError:
            return None

    def _touch(self, *paths: Path | None) -> None:
        now = time.time()
        for path in paths:
            if path is None:
                continue
            try:
                os.utime(path, (now, now))
            except OSError:  # pragma: no cover - defensive
                pass

    # ------------------------------------------------------------------
    # write
    # ------------------------------------------------------------------
    def put(self, key: str, meta: dict[str, Any], image: bytes | None = None) -> bool:
        if not self.enabled or not key:
            return False
        payload = dict(meta)
        payload["cache_version"] = META_VERSION
        payload["key"] = key
        payload["cached_at"] = time.time()
        payload["has_image"] = image is not None
        json_path = self.path_for(key, ".json")
        png_path = self.path_for(key, ".png")
        try:
            json_path.parent.mkdir(parents=True, exist_ok=True)
            if image is not None:
                self._atomic_write(png_path, image)
            self._atomic_write(
                json_path,
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            )
        except OSError as exc:
            log.warning("cache write failed key=%s err=%s", key[:12], exc)
            return False
        with self._lock:
            self.writes += 1
        self._evict_if_needed()
        return True

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        with tmp.open("wb") as handle:
            handle.write(data)
        os.replace(tmp, path)

    # ------------------------------------------------------------------
    # housekeeping
    # ------------------------------------------------------------------
    def delete(self, key: str) -> int:
        freed = 0
        for suffix in (".json", ".png"):
            path = self.path_for(key, suffix)
            try:
                freed += path.stat().st_size
                path.unlink()
            except OSError:
                pass
        return freed

    def _iter_entries(self) -> list[tuple[str, Path, int, float]]:
        """``[(key, json_path, size_bytes, mtime)]`` for every cached entry."""
        found: list[tuple[str, Path, int, float]] = []
        if not self.enabled or not self.root.exists():
            return found
        for json_path in self.root.glob("*/*.json"):
            key = json_path.stem
            size = 0
            try:
                size += json_path.stat().st_size
            except OSError:
                continue
            png_path = json_path.with_suffix(".png")
            mtime = json_path.stat().st_mtime
            if png_path.exists():
                try:
                    png_stat = png_path.stat()
                    size += png_stat.st_size
                    mtime = max(mtime, png_stat.st_mtime)
                except OSError:  # pragma: no cover - defensive
                    pass
            found.append((key, json_path, size, mtime))
        return found

    def _evict_if_needed(self) -> None:
        if not self.enabled or self.max_bytes <= 0:
            return
        entries = self._iter_entries()
        total = sum(item[2] for item in entries)
        if total <= self.max_bytes:
            return
        target = int(self.max_bytes * 0.9)
        entries.sort(key=lambda item: item[3])  # oldest first = LRU
        for key, _path, size, _mtime in entries:
            if total <= target:
                break
            self.delete(key)
            total -= size
            with self._lock:
                self.evictions += 1
        log.info("cache evicted to bytes=%d", total)

    def purge_expired(self) -> int:
        if not self.enabled or self.ttl_seconds <= 0:
            return 0
        cutoff = time.time() - self.ttl_seconds
        removed = 0
        for key, _path, _size, mtime in self._iter_entries():
            if mtime < cutoff:
                self.delete(key)
                removed += 1
        return removed

    # ------------------------------------------------------------------
    # stats / clear
    # ------------------------------------------------------------------
    def stats(self) -> dict[str, int]:
        """Contract shape: ``{"entries": n, "bytes": n}``."""
        entries = self._iter_entries()
        return {"entries": len(entries), "bytes": int(sum(item[2] for item in entries))}

    def counters(self) -> dict[str, Any]:
        """Hit/miss counters (logged and exposed in the worker log)."""
        with self._lock:
            hits, misses, writes, evictions = self.hits, self.misses, self.writes, self.evictions
        total = hits + misses
        return {
            "hits": hits,
            "misses": misses,
            "writes": writes,
            "evictions": evictions,
            "hit_rate": round(hits / total, 4) if total else 0.0,
        }

    def reset_counters(self) -> None:
        with self._lock:
            self.hits = self.misses = self.writes = self.evictions = 0

    def clear(self, older_than_days: float | None = None) -> dict[str, int]:
        """Delete entries (all, or only those older than ``older_than_days``)."""
        if not self.enabled:
            return {"cleared": 0}
        cutoff = None
        if older_than_days is not None:
            cutoff = time.time() - float(older_than_days) * 86400.0
        cleared = 0
        for key, _path, _size, mtime in self._iter_entries():
            if cutoff is not None and mtime >= cutoff:
                continue
            self.delete(key)
            cleared += 1
        for stray in self._iter_stray_files():
            try:
                stray.unlink()
            except OSError:  # pragma: no cover - defensive
                pass
        log.info("cache cleared entries=%d older_than_days=%s", cleared, older_than_days)
        return {"cleared": cleared}

    def _iter_stray_files(self) -> Iterable[Path]:
        if not self.enabled or not self.root.exists():
            return []
        return [path for path in self.root.glob("*/*") if path.suffix in {".tmp"}]

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return f"DiskCache(root={self.root!r}, ttl={self.ttl_seconds}, max_bytes={self.max_bytes})"


__all__ = ["META_VERSION", "CacheEntry", "DiskCache", "make_key"]
