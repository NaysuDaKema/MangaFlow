"""Deterministic, fully offline fixtures for the integration suite.

Everything in this module is invented data: synthetic PNG pages served by a loopback
HTTP server, in-memory source adapters and real WebAssembly plugin modules assembled
from WebAssembly Text with ``wasmtime.wat2wasm``.  No test in this package contacts a
content source; the only URLs that appear are ``example.org``/``example.invalid``
(never resolved) and ``127.0.0.1`` (the loopback page server started by the tests).
"""

from __future__ import annotations

import hashlib
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from typing import Any

from app.core.errors import UpstreamError
from app.sources.base import SourceAdapter, SourceCapabilities
from app.sources.models import (
    ChapterList,
    RawChapter,
    RawPage,
    RawTitle,
    SearchQuery,
    SearchResult,
)
from PIL import Image, ImageDraw

#: Fixture titles of the primary catalog source.
CATALOG_TITLES: tuple[dict[str, Any], ...] = (
    {
        "native_id": "alpha-1",
        "title": "Alpha Chronicle",
        "alt_titles": ["Альфа"],
        "type": "manga",
        "status": "ongoing",
        "year": 2020,
        "original_language": "ja",
        "genres": ["action"],
        "tags": ["magic"],
        "rating": 8.5,
        "external_ids": {"mal": "10001"},
    },
    {
        "native_id": "alpha-2",
        "title": "Beta Chronicle",
        "alt_titles": [],
        "type": "manhwa",
        "status": "completed",
        "year": 2019,
        "original_language": "ko",
        "genres": ["romance"],
        "tags": [],
        "rating": 7.0,
        "external_ids": {"mal": "10002"},
    },
)

#: Chapters per fixture title (``native_id`` -> chapters).
CATALOG_CHAPTERS: dict[str, tuple[dict[str, Any], ...]] = {
    "alpha-1": (
        {"native_id": "alpha-1-c1", "number": 1.0, "volume": 1, "pages": 2},
        {"native_id": "alpha-1-c2", "number": 2.0, "volume": 1, "pages": 3},
    ),
    "alpha-2": ({"native_id": "alpha-2-c1", "number": 1.0, "volume": None, "pages": 1},),
}


def png_page(index: int, *, width: int = 600, height: int = 800) -> bytes:
    """A synthetic manga-like page: white paper with outlined speech bubbles."""
    image = Image.new("RGB", (width, height), (246, 244, 240))
    draw = ImageDraw.Draw(image)
    for row in range(3):
        top = 60 + row * 220
        draw.rectangle([60, top, 300, top + 140], outline=(20, 20, 20), width=3)
        draw.text((78, top + 60), f"page {index} bubble {row + 1}", fill=(10, 10, 10))
    draw.line([(20, height - 30), (width - 20, height - 30)], fill=(90, 90, 90), width=2)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class PageServer:
    """Loopback HTTP server that serves the synthetic pages (the fake source)."""

    def __init__(self) -> None:
        self.pages: dict[str, bytes] = {
            f"page{index}.png": png_page(index) for index in range(1, 7)
        }
        self.requests: list[str] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                server.requests.append(self.path)
                name = self.path.rsplit("/", 1)[-1].split("?", 1)[0]
                payload = server.pages.get(name)
                if payload is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args: Any) -> None:
                return

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, name="fake-page-server", daemon=True
        )

    def start(self) -> PageServer:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    @property
    def base_url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{int(port)}"

    def url(self, name: str = "page1.png") -> str:
        """Absolute URL of one fixture page."""
        return f"{self.base_url}/{name}"


def _raw_title(entry: dict[str, Any], source_id: str) -> RawTitle:
    """Build a ``RawTitle`` for a fixture entry."""
    native_id = str(entry["native_id"])
    return RawTitle(
        source_id=source_id,
        native_id=native_id,
        title=str(entry["title"]),
        alt_titles=list(entry.get("alt_titles") or []),
        cover_url=f"https://cdn.example.org/{source_id}/{native_id}/cover.jpg",
        type=entry.get("type"),
        status=entry.get("status"),
        year=entry.get("year"),
        original_language=entry.get("original_language"),
        rating=entry.get("rating"),
        genres=list(entry.get("genres") or []),
        tags=list(entry.get("tags") or []),
        chapters_count=len(CATALOG_CHAPTERS.get(native_id, ())),
        description=f"{entry['title']} (fixture)",
        authors=["Fixture Author"],
        artists=["Fixture Artist"],
        source_url=f"https://example.org/{source_id}/{native_id}",
        updated_at=str(entry.get("updated_at") or "2026-01-05T18:22:31Z"),
        # ``RawTitle`` from v1 has no ``external_ids`` attribute; the contract's field
        # travels in ``extra`` and is read back by ``external_ids_from_raw``.
        extra={"external_ids": dict(entry.get("external_ids") or {})},
    )


def _raw_chapter(source_id: str, title_native_id: str, entry: dict[str, Any]) -> RawChapter:
    return RawChapter(
        source_id=source_id,
        native_id=str(entry["native_id"]),
        title_native_id=title_native_id,
        number=entry["number"],
        volume=entry.get("volume"),
        title=f"Chapter {entry['number']}",
        language="en",
        pages_count=int(entry["pages"]),
        published_at="2025-11-02T10:00:00Z",
        uploader="fixture-group",
    )


class CatalogSource(SourceAdapter):
    """A small in-memory catalog source (search / title / chapters / pages)."""

    id = "fakealpha"
    name = "Fake Alpha"
    version = "1.0.0"
    homepage = "https://example.org"
    languages = ("ja", "ko")
    content_types = ("manga", "manhwa")
    legal_note = "Integration fixture; no network access."
    capabilities = SourceCapabilities(
        search=True, browse=True, chapters=True, pages=True, genres=False
    )

    def __init__(self, page_server: PageServer, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.page_server = page_server
        self.searches = 0

    def _entry(self, native_id: str) -> dict[str, Any]:
        for entry in CATALOG_TITLES:
            if entry["native_id"] == native_id:
                return entry
        raise UpstreamError(f"fixture title {native_id!r} does not exist")

    async def search(self, query: SearchQuery) -> SearchResult:
        self.searches += 1
        entries = list(CATALOG_TITLES)
        if query.q:
            needle = query.q.casefold()
            entries = [item for item in entries if needle in str(item["title"]).casefold()]
        total = len(entries)
        start = (max(1, query.page) - 1) * query.page_size
        window = entries[start : start + query.page_size]
        return SearchResult(
            items=[_raw_title(item, self.id) for item in window],
            total=total,
            page=max(1, query.page),
            page_size=query.page_size,
            has_more=start + len(window) < total,
        )

    async def get_title(self, native_id: str) -> RawTitle:
        return _raw_title(self._entry(native_id), self.id)

    async def get_chapters(
        self,
        title_native_id: str,
        *,
        page: int = 1,
        page_size: int = 100,
        languages: list[str] | None = None,
    ) -> ChapterList:
        self._entry(title_native_id)
        entries = list(CATALOG_CHAPTERS.get(title_native_id, ()))
        return ChapterList(
            items=[_raw_chapter(self.id, title_native_id, item) for item in entries],
            total=len(entries),
            page=page,
            page_size=page_size,
            has_more=False,
        )

    async def get_chapter(self, chapter_native_id: str) -> RawChapter:
        for title_native_id, entries in CATALOG_CHAPTERS.items():
            for entry in entries:
                if entry["native_id"] == chapter_native_id:
                    return _raw_chapter(self.id, title_native_id, entry)
        raise UpstreamError(f"fixture chapter {chapter_native_id!r} does not exist")

    async def get_pages(self, chapter_native_id: str) -> list[RawPage]:
        chapter = await self.get_chapter(chapter_native_id)
        names = sorted(self.page_server.pages)
        return [
            RawPage(
                index=index,
                url=self.page_server.url(names[index % len(names)]),
                width=600,
                height=800,
            )
            for index in range(int(chapter.pages_count or 1))
        ]

    async def get_related(self, title_native_id: str) -> list[RawTitle]:
        return [
            _raw_title(entry, self.id)
            for entry in CATALOG_TITLES
            if entry["native_id"] != title_native_id
        ][:1]


class CrawlSource(SourceAdapter):
    """A source that can be crawled (``latest``/``new_titles``) for the update worker.

    ``rotation`` holds one batch of titles per pass number; the update worker never sees
    a page 2, so one batch is enough per pass.
    """

    id = "fakebeta"
    name = "Fake Beta"
    version = "1.0.0"
    homepage = "https://example.org"
    languages = ("ja",)
    content_types = ("manga",)
    legal_note = "Integration fixture; no network access."
    capabilities = SourceCapabilities(
        search=True, browse=True, chapters=True, pages=True, genres=False
    )

    #: Titles per pass; a pass number larger than the list repeats the last batch.
    BATCHES: tuple[tuple[dict[str, Any], ...], ...] = (
        (
            {
                "native_id": "beta-1",
                "title": "Shared Saga",
                "type": "manga",
                "year": 2021,
                "original_language": "ja",
                "external_ids": {"mal": "55501"},
            },
            {
                "native_id": "beta-2",
                "title": "Beta Only",
                "type": "manga",
                "year": 2022,
                "original_language": "ja",
                "external_ids": {"mal": "55502"},
            },
        ),
    )

    def __init__(self, page_server: PageServer, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.page_server = page_server
        self.passes = 0
        self.fail_passes: set[int] = set()

    async def _batch(self, page: int) -> list[RawTitle]:
        self.passes += 1
        if self.passes in self.fail_passes:
            raise UpstreamError("fixture crawl failure")
        if page != 1:
            return []
        index = min(len(self.BATCHES), max(1, self.passes)) - 1
        return [_raw_title(entry, self.id) for entry in self.BATCHES[index]]

    async def new_titles(self, page: int = 1) -> list[RawTitle]:
        return await self._batch(page)

    async def latest(self, page: int = 1) -> list[RawTitle]:
        if page != 1:
            return []
        return []

    async def search(self, query: SearchQuery) -> SearchResult:
        entries = list(self.BATCHES[0])
        if query.q:
            needle = query.q.casefold()
            entries = [item for item in entries if needle in str(item["title"]).casefold()]
        return SearchResult(
            items=[_raw_title(item, self.id) for item in entries],
            total=len(entries),
            page=1,
            page_size=query.page_size or 24,
            has_more=False,
        )

    async def get_title(self, native_id: str) -> RawTitle:
        for entry in self.BATCHES[0]:
            if entry["native_id"] == native_id:
                return _raw_title(entry, self.id)
        raise UpstreamError(f"fixture title {native_id!r} does not exist")

    async def get_chapters(
        self,
        title_native_id: str,
        *,
        page: int = 1,
        page_size: int = 100,
        languages: list[str] | None = None,
    ) -> ChapterList:
        entry = {
            "native_id": f"{title_native_id}-c1",
            "number": 1.0,
            "volume": 1,
            "pages": 2,
        }
        return ChapterList(
            items=[_raw_chapter(self.id, title_native_id, entry)],
            total=1,
            page=page,
            page_size=page_size,
            has_more=False,
        )

    async def get_pages(self, chapter_native_id: str) -> list[RawPage]:
        names = sorted(self.page_server.pages)
        return [
            RawPage(index=index, url=self.page_server.url(names[index]), width=600, height=800)
            for index in range(2)
        ]


class SharedCrawlSource(CrawlSource):
    """A second crawlable source that shares one external id with :class:`CrawlSource`.

    Deterministic deduplication (D-07) must merge the two rows into one canonical title
    and journal the operation in ``title_merges``.
    """

    id = "fakegamma"
    name = "Fake Gamma"
    BATCHES = (
        (
            {
                "native_id": "gamma-1",
                "title": "Shared Saga",
                "type": "manga",
                "year": 2021,
                "original_language": "ja",
                "external_ids": {"mal": "55501"},
            },
        ),
    )


class ExplodingSource(SourceAdapter):
    """A source whose catalog call always fails (failure-isolation fixture)."""

    id = "fakeexplode"
    name = "Fake Exploding"
    version = "1.0.0"
    homepage = "https://example.org"
    legal_note = "Integration fixture; never answers."
    capabilities = SourceCapabilities(
        search=True, browse=True, chapters=False, pages=False, genres=False
    )

    async def search(self, query: SearchQuery) -> SearchResult:
        raise UpstreamError("fixture source is down")


# --------------------------------------------------------------------------- wasm
def wat_to_wasm(wat: str) -> bytes:
    """Assemble WebAssembly Text into a binary module."""
    import wasmtime

    return bytes(wasmtime.wat2wasm(wat))


def abi_module(response: str = '{"ok":true,"data":{"ok":true}}', *, behavior: str = "static") -> bytes:
    """Build a plugin module implementing the documented ABI (CONTRACTS.md 4.2).

    Args:
        response: JSON returned for ``behavior="static"``.
        behavior: ``static`` returns ``response``; ``trap`` executes ``unreachable``.
    """
    if behavior == "trap":
        body = "unreachable"
    else:
        body = (
            "(global.set $result_len (call $strlen (i32.const 1024))) "
            "(i32.const 1024)"
        )
    escaped = response.replace("\\", "\\\\").replace('"', '\\"')
    wat = f"""
(module
  (import "mangaflow" "log" (func $log (param i32 i32 i32)))
  (memory (export "memory") 1)
  (global $bump (mut i32) (i32.const 65536))
  (global $result_len (mut i32) (i32.const 0))
  (data (i32.const 1024) "{escaped}\\00")
  (func $strlen (param $ptr i32) (result i32)
    (local $n i32)
    (block $done
      (loop $loop
        (br_if $done (i32.eqz (i32.load8_u (i32.add (local.get $ptr) (local.get $n)))))
        (local.set $n (i32.add (local.get $n) (i32.const 1)))
        (br $loop)))
    local.get $n)
  (func (export "mf_alloc") (param $len i32) (result i32)
    (local $ptr i32) (local $need i32) (local $have i32)
    global.get $bump
    local.set $ptr
    (local.set $need (i32.add (local.get $ptr) (local.get $len)))
    (local.set $have (i32.mul (memory.size) (i32.const 65536)))
    (if (i32.gt_u (local.get $need) (local.get $have))
      (then (drop (memory.grow
        (i32.div_u (i32.add (i32.sub (local.get $need) (local.get $have)) (i32.const 65535))
                   (i32.const 65536))))))
    (local.set $have (i32.mul (memory.size) (i32.const 65536)))
    (if (i32.gt_u (local.get $need) (local.get $have)) (then (return (i32.const 0))))
    local.get $need
    global.set $bump
    local.get $ptr)
  (func (export "mf_free") (param i32 i32))
  (func (export "mf_result_len") (result i32) (global.get $result_len))
  (func (export "mf_call") (param $req_ptr i32) (param $req_len i32) (result i32)
    (call $log (i32.const 1) (local.get $req_ptr) (local.get $req_len))
    {body})
)
"""
    return wat_to_wasm(wat)


def manifest_dict(
    module: bytes,
    *,
    plugin_id: str,
    integrity: str | None = None,
    domains: list[str] | None = None,
    version: str = "1.0.0",
    api_version: str = "1.0",
    runtime: str = "wasm",
) -> dict[str, Any]:
    """A valid manifest for ``module`` (CONTRACTS.md 4.1)."""
    return {
        "apiVersion": api_version,
        "id": plugin_id,
        "name": f"Fixture plugin {plugin_id}",
        "version": version,
        "author": "Integration suite",
        "description": "Fixture plugin; talks to example.org only.",
        "sourceUrl": "https://example.org",
        "allowedDomains": domains if domains is not None else ["example.org", "*.example.org"],
        "integrityHash": integrity
        if integrity is not None
        else "sha256:" + hashlib.sha256(module).hexdigest(),
        "runtime": runtime,
        "entry": "module.wasm" if runtime == "wasm" else "index.js",
        "permissions": ["net", "cache", "config"],
        "languages": ["en"],
        "contentTypes": ["manga"],
        "configSchema": {},
        "legalNote": "Fixture plugin. No real catalog.",
    }


def plugin_upload(module: bytes, manifest: dict[str, Any]) -> dict[str, Any]:
    """``files=`` payload for ``POST /plugins/install``."""
    return {
        "manifest": (
            "manifest.json",
            json.dumps(manifest).encode("utf-8"),
            "application/json",
        ),
        "module": ("module.wasm", module, "application/wasm"),
    }


def search_response(entries: list[dict[str, Any]]) -> str:
    """A plugin ``search`` reply carrying fixture titles."""
    return json.dumps(
        {"ok": True, "data": {"items": entries, "total": len(entries), "page": 1}},
        ensure_ascii=False,
    )


# --------------------------------------------------------------------------- misc
def install_fake_sources(
    application: Any,
    page_server: PageServer,
    *,
    catalog: bool = True,
    crawl: bool = True,
    shared_crawl: bool = False,
    exploding: bool = False,
) -> dict[str, Any]:
    """Register the fixture adapters and disable every other source.

    Mirrors what the application factory does with built-in adapters: the returned
    mapping lets a test reach the fixture adapter (for counters such as ``searches``).
    """
    registry = application.state.registry
    for adapter in registry.all():
        adapter.enabled = False
    created: dict[str, Any] = {}
    if catalog:
        created["catalog"] = registry.register(
            CatalogSource(page_server, settings=application.state.settings), builtin=True
        )
    if crawl:
        created["crawl"] = registry.register(
            CrawlSource(page_server, settings=application.state.settings), builtin=True
        )
    if shared_crawl:
        created["shared_crawl"] = registry.register(
            SharedCrawlSource(page_server, settings=application.state.settings), builtin=True
        )
    if exploding:
        created["exploding"] = registry.register(
            ExplodingSource(settings=application.state.settings), builtin=True
        )
    return created


async def table_count(application: Any, model: Any) -> int:
    """Number of rows of one ORM table in the application database."""
    from sqlalchemy import func, select

    async with application.state.database.session() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


async def run_refresh(client: Any, *, timeout: float = 30.0) -> dict[str, Any]:
    """Trigger ``POST /updates/refresh`` and wait for the job to reach a terminal state."""
    import asyncio

    started = await client.post("/updates/refresh")
    assert started.status_code == 202, started.text
    job_id = started.json()["job_id"]
    deadline = asyncio.get_running_loop().time() + timeout
    last: dict[str, Any] = {}
    while asyncio.get_running_loop().time() < deadline:
        polled = await client.get(f"/updates/jobs/{job_id}")
        assert polled.status_code == 200, polled.text
        last = polled.json()
        if last["status"] in {"completed", "failed"}:
            return last
        await asyncio.sleep(0.05)
    raise AssertionError(f"update job {job_id} did not finish in {timeout}s: {last}")


async def fetch_rows(application: Any, statement: Any) -> list[Any]:
    """Run a ``select()`` against the application database and return the rows."""
    async with application.state.database.session() as session:
        return list((await session.scalars(statement)).all())


def free_port() -> int:
    """An unused loopback TCP port."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def repo_root() -> Path:
    """Repository root (``.../mangaflow``)."""
    return Path(__file__).resolve().parents[2]
