"""Disk cache: key derivation, TTL, LRU eviction, stats and clearing."""

from __future__ import annotations

import os
import time
from pathlib import Path

from worker.cache import DiskCache, make_key

IMAGE = b"\x89PNG\r\n\x1a\n fake page bytes"


def test_key_is_sha256_and_depends_on_every_component() -> None:
    base = make_key(IMAGE, "ja", "ru", "echo", "replace")
    assert len(base) == 64 and all(char in "0123456789abcdef" for char in base)
    assert make_key(IMAGE, "ja", "ru", "echo", "replace") == base
    assert make_key(IMAGE + b"x", "ja", "ru", "echo", "replace") != base
    assert make_key(IMAGE, "ko", "ru", "echo", "replace") != base
    assert make_key(IMAGE, "ja", "en", "echo", "replace") != base
    assert make_key(IMAGE, "ja", "ru", "yandex", "replace") != base
    assert make_key(IMAGE, "ja", "ru", "echo", "overlay") != base


def test_layout_is_sharded_by_hash_prefix(tmp_cache: DiskCache) -> None:
    key = make_key(IMAGE, "ja", "ru", "echo", "replace")
    assert tmp_cache.put(key, {"blocks": []}, b"png-bytes")
    png = tmp_cache.path_for(key, ".png")
    assert png.exists() and png.parent.name == key[:2]
    assert png.read_bytes() == b"png-bytes"


def test_put_get_roundtrip_and_stats(tmp_cache: DiskCache) -> None:
    key = make_key(IMAGE, "ja", "ru", "echo", "replace")
    meta = {"width": 800, "height": 1200, "blocks": [{"id": 0}], "source_lang": "ja"}
    assert tmp_cache.put(key, meta, b"page")

    entry = tmp_cache.get(key)
    assert entry is not None
    assert entry.image == b"page"
    assert entry.meta["blocks"] == [{"id": 0}]
    assert entry.meta["has_image"] is True
    assert tmp_cache.counters()["hits"] == 1

    stats = tmp_cache.stats()
    assert set(stats) == {"entries", "bytes"}
    assert stats["entries"] == 1 and stats["bytes"] > 0


def test_missing_png_is_a_miss_when_an_image_is_required(tmp_cache: DiskCache) -> None:
    key = make_key(IMAGE, "ja", "ru", "echo", "replace")
    tmp_cache.put(key, {"blocks": [], "has_image": False}, None)
    assert tmp_cache.get(key) is None  # image required -> miss
    assert tmp_cache.get(key, want_image=False) is not None  # ocr_only style hit


def test_ttl_expiry_removes_the_entry(tmp_cache: DiskCache) -> None:
    key = make_key(IMAGE, "ja", "ru", "echo", "replace")
    tmp_cache.put(key, {"blocks": []}, b"page")
    stale = time.time() - tmp_cache.ttl_seconds - 60
    json_path = tmp_cache.path_for(key, ".json")
    os.utime(json_path, (stale, stale))
    assert tmp_cache.get(key) is None
    assert not json_path.exists()
    assert tmp_cache.stats()["entries"] == 0


def test_lru_eviction_keeps_total_bytes_bounded(tmp_path: Path) -> None:
    cache = DiskCache(tmp_path / "lru", ttl_seconds=0, max_bytes=4096)
    keys = []
    for index in range(6):
        key = make_key(IMAGE + bytes([index]), "ja", "ru", "echo", "replace")
        keys.append(key)
        cache.put(key, {"index": index}, b"x" * 1024)
        time.sleep(0.02)
    stats = cache.stats()
    assert stats["bytes"] <= 4096
    assert 0 < stats["entries"] < 6
    # the newest entry survived, the oldest was evicted
    assert cache.get(keys[-1]) is not None
    assert cache.get(keys[0]) is None
    assert cache.counters()["evictions"] >= 1


def test_clear_all_and_older_than(tmp_cache: DiskCache) -> None:
    old_key = make_key(IMAGE, "ja", "ru", "echo", "replace")
    new_key = make_key(IMAGE + b"1", "ja", "ru", "echo", "replace")
    tmp_cache.put(old_key, {"blocks": []}, b"a")
    tmp_cache.put(new_key, {"blocks": []}, b"b")
    stale = time.time() - 40 * 86400
    for suffix in (".json", ".png"):
        os.utime(tmp_cache.path_for(old_key, suffix), (stale, stale))

    assert tmp_cache.clear(older_than_days=30) == {"cleared": 1}
    assert tmp_cache.stats()["entries"] == 1
    assert tmp_cache.get(new_key) is not None

    assert tmp_cache.clear() == {"cleared": 1}
    assert tmp_cache.stats() == {"entries": 0, "bytes": 0}


def test_disabled_cache_is_a_noop(tmp_path: Path) -> None:
    cache = DiskCache(tmp_path / "off", enabled=False)
    key = make_key(IMAGE, "ja", "ru", "echo", "replace")
    assert cache.put(key, {"blocks": []}, b"a") is False
    assert cache.get(key) is None
    assert cache.stats() == {"entries": 0, "bytes": 0}
    assert cache.clear() == {"cleared": 0}


def test_corrupt_json_is_dropped(tmp_cache: DiskCache) -> None:
    key = make_key(IMAGE, "ja", "ru", "echo", "replace")
    tmp_cache.put(key, {"blocks": []}, b"page")
    tmp_cache.path_for(key, ".json").write_text("{not json", encoding="utf-8")
    assert tmp_cache.get(key) is None
    assert tmp_cache.stats()["entries"] == 0
