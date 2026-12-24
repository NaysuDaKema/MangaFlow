# Writing a MangaFlow source plugin (the legal seam)

> **MangaFlow ships no catalog and no content.** This directory is where *you* add
> the sources *you* are allowed to use. Responsibility for a plugin you drop here —
> and for the terms of service of the site it talks to — lies with you. Nothing in
> this repository points at, scrapes or redistributes a third-party site.

## How discovery works

`SourceRegistry.discover()` imports every `*.py` file in this directory (files
starting with `_` are ignored) in a fresh module namespace. A module is a source
when it provides at least one adapter class:

* it defines `SOURCES = [MyAdapter, ...]`, **or**
* it defines a class that subclasses `app.sources.base.SourceAdapter` and has a
  non-empty `id` (the registry finds it automatically).

Failure handling is deliberately forgiving:

* a plugin that raises on import (syntax error, missing dependency) is logged with
  `logger.warning` and **skipped** — the backend still starts;
* an adapter whose constructor raises is skipped the same way.

`POST /api/v1/sources/reload` re-imports this directory (using `importlib.reload`
for known modules and a brand-new module namespace otherwise) so you do not have to
restart the process. Enabled flags and configuration objects set through the API are
remembered across a reload.

## Minimal plugin

```python
from app.sources.base import SourceAdapter, SourceCapabilities
from app.sources.models import ChapterList, RawChapter, RawPage, RawTitle, SearchQuery, SearchResult


class MySource(SourceAdapter):
    id = "mysource"                 # lowercase slug, must be unique
    name = "My source"
    version = "1.0.0"
    homepage = "https://example.invalid"
    languages = ("en",)
    content_types = ("manga",)
    legal_note = "Describe why you may use this source. Shown in the UI."
    capabilities = SourceCapabilities()

    async def health(self) -> None: ...
    async def search(self, query: SearchQuery) -> SearchResult: ...
    async def get_title(self, native_id: str) -> RawTitle: ...
    async def get_chapters(self, title_native_id, *, page=1, page_size=100, languages=None) -> ChapterList: ...
    async def get_chapter(self, chapter_native_id: str) -> RawChapter: ...
    async def get_pages(self, chapter_native_id: str) -> list[RawPage]: ...


SOURCES = [MySource]
```

See `example_source.py.example` for a fully commented template (the `.example`
suffix keeps it out of discovery; copy it to `example_source.py` to activate).

## Rules of the road

1. **Never** import `app.api`, `app.db` or `app.services.cache` from a plugin. The
   adapter-facing surface is `app.sources.base`, `app.sources.models`,
   `app.core.errors` and `app.core.ids`.
2. Return `RawTitle` / `RawChapter` / `RawPage` dataclasses, not pydantic models.
   Native ids stay upstream-native; the API layer wraps them into global ids.
3. Raise `app.core.errors.NotFoundError` for a genuine "not found" (it maps to a
   `404` and does **not** trip the source circuit breaker) and let unexpected
   exceptions bubble up: the registry maps them to `502` and, after
   `MANGAFLOW_SOURCE_BREAKER_FAILURES` failures, opens the breaker for
   `MANGAFLOW_SOURCE_BREAKER_SECONDS`.
4. Page URLs must be `http(s)`. They are served through the SSRF-guarded image
   proxy; private/loopback hosts are rejected unless
   `MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS=true`.
5. Be polite: cache your HTTP client on the instance, set a `User-Agent`, honour the
   upstream rate limits and close the client in `aclose()`. The shipped MangaDex
   adapter shows the pattern.
6. Configuration: declare `config_schema` (JSON Schema subset) and set
   `requires_config = True`; users then `POST /api/v1/sources/<id>/config`.
7. Do not log URLs with tokens, credentials or personal data. The logging layer
   redacts `Authorization` headers, `api_key`/`token`/`password` parameters and
   collapses full URLs to their host — keep it that way by not building your own
   formatters.

## Files here

| File | Purpose |
|---|---|
| `README.md` | this document |
| `example_source.py.example` | commented template, not loaded |

Dropping a real `.py` file in this directory is all that is needed; a reload picks
it up immediately.
