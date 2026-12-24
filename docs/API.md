# MangaFlow — API contract v1 (source of truth)

> This file is the **frozen contract**. The Flutter client, the FastAPI backend and the
> translation worker must all match it. Change it here first, then in code.

## 0. Conventions

| Item | Value |
|---|---|
| Backend base URL | `http://<host>:8000/api/v1` |
| Translation worker base URL | `http://<host>:8100` |
| Content type | `application/json; charset=utf-8` (images: `image/*`) |
| Errors | `{"detail": "<human readable>"}` + proper HTTP status (FastAPI default) |
| Auth | optional `Authorization: Bearer <local-token>`; anonymous works |
| Time | ISO-8601 UTC strings, e.g. `2026-01-05T18:22:31Z` |
| Pagination | 1-based `page`, `page_size` (1..100, default 24) |
| **Global IDs** | every entity id is namespaced: `"<source_id>:<native_id>"` → `"mangadex:80145cd2-...";` clients pass it back verbatim (URL-encoded) |
| Casing | JSON is `snake_case`; Dart models map to camelCase fields manually |
| Nullability | `null` means "unknown", never `0`/`""` as a placeholder for unknown |

### Error codes used by the backend

| Status | When |
|---|---|
| 400 | malformed filter / bad source id |
| 404 | unknown title, chapter, source or translation hash |
| 409 | source disabled, or source requires configuration |
| 422 | pydantic validation error (FastAPI default body) |
| 429 | rate limit exceeded (`Retry-After` header set) |
| 502 | upstream source or translation provider failed |
| 503 | source circuit-breaker open / translator unreachable |

---

## 1. Meta

### `GET /health`
```json
{
  "status": "ok",
  "version": "1.0.0",
  "uptime_s": 42.5,
  "database": "ok",
  "sources_total": 3,
  "sources_enabled": 2,
  "translator": {"configured": true, "url": "http://127.0.0.1:8100", "reachable": true}
}
```

---

## 2. Sources (plugin layer)

A **source adapter** is a Python module dropped into `backend/app/sources/plugins/`.
Nothing about third-party sites is hardcoded in the shipped catalog — the user adds
sources themselves. See `docs/SOURCES.md`.

### `GET /sources`
```json
{
  "items": [
    {
      "id": "mangadex",
      "name": "MangaDex",
      "version": "1.0.0",
      "icon_url": null,
      "homepage": "https://mangadex.org",
      "languages": ["ja", "ko", "zh", "en"],
      "content_types": ["manga", "manhwa", "manhua"],
      "enabled": true,
      "requires_config": false,
      "config_schema": {},
      "legal_note": "Official public API. Respect the upstream terms of service.",
      "healthy": true
    }
  ]
}
```

### `POST /sources/{source_id}/config`
Body = the adapter's own config object (may be `{}`). Returns `SourceInfo`.

### `POST /sources/{source_id}/check`
```json
{"id": "mangadex", "healthy": true, "latency_ms": 118, "error": null}
```

### `POST /sources/{source_id}/enable` · body `{"enabled": true}` → `SourceInfo`
### `POST /sources/reload` → `{"loaded": 3, "items": [SourceInfo]}` — hot-reload `plugins/`

---

## 3. Catalog

### `GET /catalog`
Query parameters (all optional):

| Param | Type | Notes |
|---|---|---|
| `q` | str | free text search |
| `source` | str | restrict to one source id |
| `genres` | csv | genre ids, AND semantics |
| `tags` | csv | tag ids, AND semantics |
| `type` | enum | `manga` \| `manhwa` \| `manhua` |
| `status` | enum | `ongoing` \| `completed` \| `hiatus` \| `dropped` \| `unknown` |
| `year_from`, `year_to` | int | inclusive |
| `original_language` | str | `ja`, `ko`, `zh`, `en`, ... |
| `sort` | enum | `popular` \| `latest` \| `rating` \| `title` \| `chapters` (default `popular`) |
| `page`, `page_size` | int | |

```json
{
  "items": [
    {
      "id": "mangadex:80145cd2-6f4e-4f5a-9a1e-2f1a6a3f9d10",
      "source_id": "mangadex",
      "source_name": "MangaDex",
      "title": "Example Title",
      "alt_titles": ["Пример"],
      "cover_url": "https://uploads.mangadex.org/covers/.../512.jpg",
      "cover_proxy_url": "/api/v1/image?url=https%3A%2F%2F...&w=512",
      "type": "manhwa",
      "status": "ongoing",
      "year": 2023,
      "original_language": "ko",
      "rating": 8.4,
      "genres": ["action", "drama"],
      "chapters_count": 120,
      "description": "Short synopsis...",
      "is_favorite": false,
      "translation_status": "none",
      "updated_at": "2026-01-05T18:22:31Z"
    }
  ],
  "total": 1284,
  "page": 1,
  "page_size": 24,
  "has_more": true
}
```

`translation_status`: `none` | `partial` | `full` — how much of this title is already
cached in Russian.

### `GET /genres` → `{"items": [{"id":"action","name":"Action","name_ru":"Экшен"}]}`

---

## 4. Titles & chapters

### `GET /titles/{title_id}` → `TitleDetail`
`TitleCard` **plus**:
```json
{
  "authors": ["Author A"],
  "artists": ["Artist B"],
  "tags": ["isekai", "magic"],
  "source_url": "https://mangadex.org/title/...",
  "chapters": [Chapter],
  "related": [TitleCard]
}
```

### `GET /titles/{title_id}/chapters?page=1&page_size=100`
```json
{"items": [Chapter], "total": 120, "page": 1, "page_size": 100, "has_more": true}
```

**`Chapter`**
```json
{
  "id": "mangadex:chapter-uuid",
  "title_id": "mangadex:title-uuid",
  "source_id": "mangadex",
  "number": 12.5,
  "volume": 2,
  "title": "The meeting",
  "language": "ru",
  "pages_count": 24,
  "published_at": "2025-11-02T10:00:00Z",
  "uploader": "scanlation-group",
  "is_bookmarked": false,
  "is_downloaded": false,
  "read": false,
  "progress": 0.35
}
```

### `GET /chapters/{chapter_id}` → `ChapterDetail`
= `Chapter` + `{"pages": [Page]}`

**`Page`**
```json
{
  "index": 0,
  "url": "https://.../1.png",
  "proxy_url": "/api/v1/image?url=https%3A%2F%2F...",
  "width": 800,
  "height": 1200,
  "translated": false,
  "translation_url": null,
  "page_hash": null
}
```

### `GET /pages?chapter_id=...&refresh=false` → `{"chapter_id": "...", "pages": [Page]}`

---

## 5. Translation

### `POST /translate`
```json
{
  "page_url": "https://.../1.png",
  "source_lang": null,
  "target_lang": "ru",
  "engine": null,
  "force": false,
  "title_id": "mangadex:...",
  "chapter_id": "mangadex:...",
  "page_index": 0
}
```
Response (the translated PNG itself is fetched from `image_url`):
```json
{
  "page_hash": "3f9c1a...e0",
  "cached": false,
  "engine": "yandex",
  "source_lang": "ja",
  "target_lang": "ru",
  "blocks": 17,
  "image_url": "/api/v1/translate/3f9c1a...e0",
  "width": 800,
  "height": 1200,
  "elapsed_ms": 4210
}
```

### `GET /translate/{page_hash}` → `image/png`
`404` when the hash is unknown/evicted. `Cache-Control: public, max-age=31536000, immutable`.

### `POST /translate/batch`
`{"pages":[{"page_url":"...","page_index":0}], "target_lang":"ru", "engine":null, "force":false}`
```json
{"job_id": "b7c2...", "status": "completed", "results": [TranslateResponse], "failed": []}
```
The reference implementation processes the batch inline (bounded concurrency) and returns
`status: "completed"`; `status: "running"` is reserved for future async workers.

### `GET /translate/cache/stats`
```json
{"entries": 412, "bytes": 734003200, "hits": 980, "misses": 120, "hit_rate": 0.891}
```
### `DELETE /translate/cache?older_than_days=30` → `{"cleared": 12, "bytes_freed": 10485760}`

---

## 6. Image proxy

### `GET /image?url=<percent-encoded>&referer=<optional>&w=<optional int>`
Streams upstream bytes. Adds `Referer`/`User-Agent` (many CDNs hotlink-protect),
caches on disk keyed by `sha256(url + w)`, re-encodes to WebP when `w` is given and
`Accept` allows it. `Content-Type`, `ETag`, `Cache-Control` are set.

**SSRF guard:** only `http`/`https`; private/loopback/link-local targets are rejected
with `400` unless `ALLOW_PRIVATE_IMAGE_HOSTS=true` (needed for the Docker/dev compose
setup).

---

## 7. Local profiles & auth

No mandatory registration. `device_id` is a random UUID generated on first launch
and stored locally.

### `POST /auth/local`
`{"device_id":"9f2c...","nickname":"Reader"}` →
```json
{"token": "eyJ...", "profile": {"id": "u_ab12", "nickname": "Reader", "created_at": "2026-01-05T18:22:31Z"}}
```
The token is an HMAC-signed opaque string (no password, no PII in logs).

### `GET /auth/me` (Bearer) → `Profile`

---

## 8. Library (favorites / history / bookmarks / downloads)

### Favorites
* `GET /library/favorites?page&page_size` → `CatalogPage` of `TitleCard`
* `POST /library/favorites` body `{"title_id": "..."}` → `{"ok": true, "is_favorite": true}`
* `DELETE /library/favorites/{title_id}` → `{"ok": true, "is_favorite": false}`

### History
* `GET /library/history?page&page_size` → `{"items":[HistoryEntry], "total":n, "page":1, "page_size":24, "has_more":false}`
* `POST /library/progress` body `{"title_id":"...","chapter_id":"...","page":7,"pages_count":24}` → `{"ok":true}`
* `DELETE /library/history/{title_id}` → `{"ok":true}`
* `DELETE /library/history` → `{"cleared": n}`

**`HistoryEntry`**
```json
{
  "title_id": "mangadex:...", "chapter_id": "mangadex:...",
  "title_name": "Example Title", "cover_url": "https://...",
  "chapter_number": 12.5, "page": 7, "pages_count": 24,
  "progress": 0.29, "updated_at": "2026-01-05T18:22:31Z"
}
```

### Bookmarks
* `GET /library/bookmarks` → `{"items": [Chapter]}`
* `POST /library/bookmarks` body `{"chapter_id":"..."}` → `{"ok":true,"is_bookmarked":true}`
* `DELETE /library/bookmarks/{chapter_id}` → `{"ok":true,"is_bookmarked":false}`

### Downloads (server-side manifest of chapters the *client* stored offline)
* `GET /library/downloads` → `{"items":[{"chapter_id":"...","title_id":"...","title_name":"...","chapter_number":12.5,"pages_count":24,"cached_at":"..."}]}`
* `POST /library/downloads` body `{"chapter_id":"...","title_id":"...","title_name":"...","chapter_number":12.5,"pages_count":24}` → `{"ok":true}`
* `DELETE /library/downloads/{chapter_id}` → `{"ok":true}`

---

## 9. Home feed

### `GET /home`
```json
{
  "continue_reading": [HistoryEntry],
  "latest": [TitleCard],
  "popular": [TitleCard],
  "genres": [{"id":"action","name":"Action","name_ru":"Экшен"}]
}
```
Sections that cannot be produced (source down, no history) come back as `[]`, never `null`.

---

## 10. Client settings (server mirror, optional)

* `GET /settings` → `{"translation_target_lang":"ru","auto_translate":true,"image_quality":"high","theme":"dark","reader_mode":"auto"}`
* `PUT /settings` (partial body) → full object

The client is the source of truth for settings; this endpoint only mirrors them so a
second device on the same backend keeps the same preferences.

---

# Translation worker API (`translator/`, default port **8100**)

### `GET /health`
```json
{
  "status": "ok",
  "version": "1.0.0",
  "device": "cpu",
  "models": {"detector": true, "ocr_ja": true, "ocr_cjk": true},
  "engines": ["yandex", "google", "libre", "ollama", "echo"],
  "fonts": ["NotoSans-Regular.ttf"]
}
```

### `POST /translate-page`
Accepts **either** JSON **or** `multipart/form-data` (field `file`).

JSON body:
```json
{
  "image_url": "https://.../1.png",
  "image_base64": null,
  "source_lang": "auto",
  "target_lang": "ru",
  "engine": null,
  "render": true,
  "force": false,
  "ocr_only": false
}
```
Provide exactly one of `image_url` / `image_base64` / multipart `file`.

Response:
```json
{
  "page_hash": "3f9c1a...e0",
  "width": 800,
  "height": 1200,
  "source_lang": "ja",
  "target_lang": "ru",
  "engine": "yandex",
  "cached": false,
  "elapsed_ms": 4210,
  "blocks": [
    {
      "id": 0,
      "bbox": [120, 340, 260, 180],
      "polygon": [[120,340],[380,340],[380,520],[120,520]],
      "source_text": "こんにちは",
      "translated_text": "Привет",
      "confidence": 0.94,
      "angle": 0.0,
      "font_size": 18
    }
  ],
  "image_base64": "iVBORw0KGgo...",
  "image_mime": "image/png",
  "warnings": []
}
```
`bbox` is `[x, y, width, height]` in pixels of the **original** image.
`image_base64` is omitted when `ocr_only=true`.

### `POST /translate-text`
`{"texts":["こんにちは"],"source_lang":"ja","target_lang":"ru","engine":null}`
→ `{"translations":["Привет"],"engine":"yandex","cached":[false]}`

### `GET /cache/stats` → `{"entries": n, "bytes": n}`
### `DELETE /cache` → `{"cleared": n}`

---

## 11. Environment variables

### Backend (`backend/.env`)
```
MANGAFLOW_ENV=dev
MANGAFLOW_DATABASE_URL=sqlite+aiosqlite:///./data/mangaflow.db
MANGAFLOW_CORS_ORIGINS=*
MANGAFLOW_SECRET_KEY=change-me-in-production
MANGAFLOW_TRANSLATOR_URL=http://127.0.0.1:8100
MANGAFLOW_TRANSLATOR_ENABLED=true
MANGAFLOW_CACHE_DIR=./data/cache
MANGAFLOW_CACHE_TTL_SECONDS=86400
MANGAFLOW_RATE_LIMIT_PER_MINUTE=120
MANGAFLOW_SOURCES=mangadex,localfolder
MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS=false
MANGAFLOW_HTTP_TIMEOUT=20
MANGAFLOW_USER_AGENT=MangaFlow/1.0 (+self-hosted)
```

### Translation worker (`translator/.env`)
```
MANGAFLOW_WORKER_PORT=8100
MANGAFLOW_DEVICE=auto                 # auto | cpu | cuda
MANGAFLOW_DETECTOR_WEIGHTS=models/bubble_yolov8n.pt
MANGAFLOW_OCR_JA_BACKEND=manga_ocr    # manga_ocr | paddle | stub
MANGAFLOW_OCR_CJK_BACKEND=paddle      # paddle | stub
MANGAFLOW_MT_ENGINE=echo              # yandex | google | libre | ollama | echo
MANGAFLOW_YANDEX_API_KEY=
MANGAFLOW_YANDEX_FOLDER_ID=
MANGAFLOW_GOOGLE_API_KEY=
MANGAFLOW_LIBRETRANSLATE_URL=http://127.0.0.1:5000
MANGAFLOW_OLLAMA_URL=http://127.0.0.1:11434
MANGAFLOW_OLLAMA_MODEL=qwen2.5:7b-instruct
MANGAFLOW_FONT_PATH=fonts/NotoSans-Regular.ttf
MANGAFLOW_CACHE_DIR=./data/cache
```
