# MangaFlow backend

Async FastAPI backend for the self-hosted **MangaFlow** manga/manhwa/manhua
aggregator. It implements the frozen contract in [`../docs/API.md`](../docs/API.md)
sections 0–11 and is consumed by the Flutter client described in
[`../docs/CLIENT_SPEC.md`](../docs/CLIENT_SPEC.md).

> **MangaFlow ships no catalog and no content.** Two sources are built in: the
> official public MangaDex API and *your own files on your own disk*. Everything else
> is a plugin **you** drop into `app/sources/plugins/` and are responsible for.

---

## 1. Quick start

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env      # then edit MANGAFLOW_SECRET_KEY
python run.py                    # http://127.0.0.1:8000
```

* API root: `http://127.0.0.1:8000/api/v1`
* OpenAPI docs: `http://127.0.0.1:8000/docs`
* Health (also unversioned): `GET /api/v1/health`, `GET /health`

SQLite is the default; the database file, WAL files and both caches are created on
first start under `backend/data/`.

### Docker

```powershell
docker build -t mangaflow-backend .
docker run --rm -p 8000:8000 -v ${PWD}/data:/app/data `
  -e MANGAFLOW_SECRET_KEY=$(openssl rand -hex 32) mangaflow-backend
```

The image runs as an unprivileged user (`uid 10001`) and ships a `HEALTHCHECK`
hitting `/api/v1/health`. Set `MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS=true` when the
translation worker or an image mirror lives on the same private network.

### Tests and lint

```powershell
pip install -r requirements-dev.txt
pytest -q              # httpx ASGITransport suite, no network, temp SQLite
ruff check .           # line length 100, py312
ruff format --check .
```

---

## 2. Configuration

Every setting is read from the environment with the `MANGAFLOW_` prefix; `.env` next
to `run.py` is loaded automatically. The full annotated list is in
[`.env.example`](.env.example). Everything from `docs/API.md` section 11 is
implemented:

| Variable | Default | Meaning |
|---|---|---|
| `MANGAFLOW_ENV` | `dev` | `dev` \| `prod` \| `test`; `dev` enables auto-reload |
| `MANGAFLOW_DATABASE_URL` | `sqlite+aiosqlite:///./data/mangaflow.db` | any SQLAlchemy async URL |
| `MANGAFLOW_CORS_ORIGINS` | `*` | comma separated origins, or `*` |
| `MANGAFLOW_SECRET_KEY` | `change-me-in-production` | signs auth tokens and local-file URLs |
| `MANGAFLOW_TRANSLATOR_URL` | `http://127.0.0.1:8100` | translation worker base URL |
| `MANGAFLOW_TRANSLATOR_ENABLED` | `true` | when false every translate call returns 503 |
| `MANGAFLOW_CACHE_DIR` | `./data/cache` | disk caches (resolved against `backend/`) |
| `MANGAFLOW_CACHE_TTL_SECONDS` | `86400` | proxied image TTL |
| `MANGAFLOW_RATE_LIMIT_PER_MINUTE` | `120` | token-bucket refill rate per client IP |
| `MANGAFLOW_SOURCES` | `mangadex,localfolder` | default-enabled **built-in** sources |
| `MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS` | `false` | disable the SSRF private-range check |
| `MANGAFLOW_HTTP_TIMEOUT` | `20` | outbound timeout (seconds) |
| `MANGAFLOW_USER_AGENT` | `MangaFlow/1.0 (+self-hosted)` | upstream User-Agent |

Additional switches (documented in `.env.example`): `MANGAFLOW_HOST`, `MANGAFLOW_PORT`,
`MANGAFLOW_LOG_LEVEL`, `MANGAFLOW_LOG_JSON`, `MANGAFLOW_DOCS_ENABLED`,
`MANGAFLOW_DB_ECHO`, `MANGAFLOW_TOKEN_TTL_SECONDS`, `MANGAFLOW_TRANSLATOR_TIMEOUT`,
`MANGAFLOW_TRANSLATOR_RETRIES`, `MANGAFLOW_TRANSLATOR_BATCH_CONCURRENCY`,
`MANGAFLOW_CACHE_MAX_BYTES`, `MANGAFLOW_CHAPTER_CACHE_TTL_SECONDS`,
`MANGAFLOW_IMAGE_MAX_BYTES`, `MANGAFLOW_IMAGE_WEBP_QUALITY`,
`MANGAFLOW_RATE_LIMIT_ENABLED`, `MANGAFLOW_RATE_LIMIT_BURST`, `MANGAFLOW_PLUGINS_DIR`,
`MANGAFLOW_SOURCE_BREAKER_SECONDS`, `MANGAFLOW_SOURCE_BREAKER_FAILURES`.

### v2 settings

| Variable | Default | Meaning |
|---|---|---|
| `MANGAFLOW_API_VERSION` | `2` | value expected in `X-MangaFlow-Api-Version` |
| `MANGAFLOW_ALEMBIC_AUTOUPGRADE` | `true` | run `alembic upgrade head` on startup (D-09) |
| `MANGAFLOW_UPDATE_ENABLED` | `true` | master switch for the crawl (scheduler + manual refresh) |
| `MANGAFLOW_UPDATE_INTERVAL_MINUTES` | `30` | APScheduler interval (D-10) |
| `MANGAFLOW_UPDATE_MAX_PAGES` | `5` | pages per source per pass |
| `MANGAFLOW_UPDATE_CONCURRENCY` | `2` | per-domain concurrency for the crawl |
| `MANGAFLOW_UPDATE_JITTER_SECONDS` | `120` | jitter of the interval and of the startup crawl |
| `MANGAFLOW_UPDATE_LOCK_TTL_SECONDS` | `1800` | lifetime of the `updates` row in `job_locks` |
| `MANGAFLOW_SOURCE_BACKOFF_MAX_SECONDS` | `3600` | cap of the exponential backoff (D-11) |
| `MANGAFLOW_SOURCE_REQUEST_DELAY_MS` | `300` | politeness delay between requests to one domain |
| `MANGAFLOW_CF_COOKIE_JAR_ENABLED` | `true` | replay cookies per domain (Cloudflare) |
| `MANGAFLOW_DEDUP_ENABLED` | `true` | run the dedup stages after ingestion |
| `MANGAFLOW_DEDUP_AUTO_THRESHOLD` | `0.92` | `>=` merges automatically (D-07) |
| `MANGAFLOW_DEDUP_REVIEW_THRESHOLD` | `0.72` | `>=` (and `< AUTO`) queues a review candidate |
| `MANGAFLOW_SYNC_ENABLED` | `true` | enable `/sync/*` |
| `MANGAFLOW_SYNC_SKEW_SECONDS` | `300` | conflict window for the same `(kind, key)` (D-08) |
| `MANGAFLOW_SYNC_TRANSPORTS` | `http,folder,git,opds` | enabled carriers |
| `MANGAFLOW_SYNC_FOLDER` | `./data/sync` | directory of the `folder` transport |
| `MANGAFLOW_SYNC_GIT_REPO` / `MANGAFLOW_SYNC_GIT_TOKEN` | *(empty)* | git transport remote + token (secret, never logged) |
| `MANGAFLOW_OPDS_ENABLED` / `MANGAFLOW_OPDS_PAGE_SIZE` | `true` / `50` | OPDS catalog export |
| `MANGAFLOW_METRICS_TOKEN` | *(empty)* | required by `/metrics` when `MANGAFLOW_HOST` is not loopback (D-14) |
| `MANGAFLOW_PLUGIN_*` | see section 4 | sandbox resource limits (memory, fuel, timeout, rpm, ...) |

### PostgreSQL

```env
MANGAFLOW_DATABASE_URL=postgresql+asyncpg://mangaflow:secret@127.0.0.1:5432/mangaflow
```

`asyncpg` is imported lazily: if the URL points at PostgreSQL and the driver is
missing, startup fails immediately with an explicit message instead of a confusing
traceback.

### Schema / migrations

**v2 uses Alembic (D-09).** `init_db()` runs `alembic upgrade head` on startup when
`MANGAFLOW_ALEMBIC_AUTOUPGRADE=true` (the default outside tests) and falls back to
`Base.metadata.create_all` otherwise. A database created by the v1 `create_all` path is
adopted automatically: it is `stamp`ed at the baseline revision and only the v2 revision
is applied, so no table is ever re-created.

```powershell
# from backend/ ; the URL comes from MANGAFLOW_DATABASE_URL
python -m alembic upgrade head
python -m alembic downgrade base     # dropping everything also works
python -m alembic current
```

Revisions:

| Revision | Content |
|---|---|
| `0001_v1_baseline` | the v1 schema (profiles, favorites, history, bookmarks, downloads, caches, settings) |
| `0002_v2_tables` | every v2 table of `docs/CONTRACTS.md` section 5 (+ the v2 columns of `history`/`bookmarks`) |
| `0003_reader_settings` | `reader_settings_per_series` (per-series reader overrides, contract 2.7) |

To author a new revision, use `alembic revision --autogenerate -m "..."`; set
`MANGAFLOW_ALEMBIC_SCOPE=v1` to restrict autogenerate to the baseline tables (that is
how the first revision was produced). `tests/test_alembic.py` compares the migrated
schema against the ORM metadata, so the two cannot drift.

---

## 3. Layout

```
backend/
├── app/
│   ├── main.py            create_app(), lifespan, middleware, routers, scheduler
│   ├── core/              config, logging (redaction), errors, ratelimit, tokens, ids,
│   │                      metrics (Prometheus exporter), middleware, timeutil
│   ├── db/                Base/TimestampMixin, engine + session factory, models (v1),
│   │                      models_v2 (§5 tables), alembic runner
│   ├── schemas/           pydantic response/request models per API area (+ updates/sync/
│   │                      plugins/dedup for v2)
│   ├── api/               deps.py + v1/ route modules (one file per contract section)
│   ├── sources/           adapter ABC, dataclasses, registry, builtin/, plugins/
│   ├── services/          caches, images/SSRF, worker client, metadata + v2 services:
│   │                      dedup, updates, sync, sync_transports, opds, plugins,
│   │                      secrets_store, source_net, title_view
│   ├── worker/            APScheduler wiring + `python -m app.worker` process
│   ├── plugin_host/       WASM/JS sandbox (plugin-host agent) with the backend-facing
│   │                      `PluginRegistry.load_enabled()` seam
│   └── data/              genres.json (the only shipped catalog data)
├── alembic/               env.py + versions/0001_v1_baseline, 0002_v2_tables
├── alembic.ini            migration config (URL comes from MANGAFLOW_DATABASE_URL)
├── tests/                 offline httpx ASGITransport suite
├── run.py                 uvicorn runner (reads settings)
├── Dockerfile, requirements*.txt, pyproject.toml, .env.example
```

`app/api/deps.py` holds every request-scoped dependency: `get_session`,
`get_source_registry`, `get_translator`, the disk caches, `get_current_profile`
(optional bearer) and `get_active_profile` (anonymous fallback).

---

## 4. Endpoints

All paths are relative to `/api/v1`.

| Method | Path | Notes |
|---|---|---|
| GET | `/health` | uptime, DB ping, source counts, worker reachability |
| GET | `/sources` | every adapter + its `legal_note` |
| POST | `/sources/reload` | re-import built-ins and `plugins/` |
| POST | `/sources/{id}/config` | store the adapter's config object |
| POST | `/sources/{id}/check` | latency + error, updates breaker state |
| POST | `/sources/{id}/enable` | `{"enabled": bool}`, persisted |
| GET | `/catalog` | `q, source, genres, tags, type, status, year_from, year_to, original_language, sort, page, page_size` |
| GET | `/genres` | genre dictionary (`app/data/genres.json`) |
| GET | `/titles/{id}` | card + authors/artists/tags/chapters/related |
| GET | `/titles/{id}/chapters` | paginated chapters with per-profile flags |
| GET | `/chapters/{id}` | chapter + pages (cached in `cached_chapters`) |
| GET | `/pages?chapter_id=` | page list, `refresh=true` bypasses the cache |
| POST | `/translate` | one page through the worker, cached server-side |
| GET | `/translate/{hash}` | `image/png`, immutable caching, `404` on eviction |
| POST | `/translate/batch` | inline, bounded concurrency, per-page failures |
| GET | `/translate/cache/stats` | entries, bytes, hits, misses, hit_rate |
| DELETE | `/translate/cache?older_than_days=` | `{"cleared": n, "bytes_freed": n}` |
| GET | `/image?url=&referer=&w=` | SSRF-guarded proxy + disk cache + optional WebP |
| GET | `/local/file/{token}` | signed streaming of a configured local source |
| POST | `/auth/local` | device id → HMAC token + profile |
| GET | `/auth/me` | requires `Authorization: Bearer` |
| GET/POST/DELETE | `/library/favorites`, `/library/history`, `/library/bookmarks`, `/library/downloads`, `/library/progress` | see contract section 8 |
| GET | `/home` | continue reading, latest, popular, genres |
| GET/PUT | `/settings` | mirrored client preferences |

Errors always use FastAPI's `{"detail": "..."}` body: `400` malformed filter/blocked
URL, `401` bad token (`/auth/me`), `404` unknown title/chapter/source/hash, `409`
source disabled or unconfigured, `422` validation, `429` rate limit (with
`Retry-After`), `502` upstream failure, `503` open circuit breaker or unreachable
translation worker.

### v2 endpoints

Added by v2 (contract sections 1.2, 1.6, 1.7, 1.1). Every response also carries
`{"detail": ..., "code": "<machine_code>"}` on errors.

| Method | Path | Notes |
|---|---|---|
| GET | `/metrics` | Prometheus text format (D-14); also mounted unversioned as `/metrics` |
| GET | `/subscriptions` | follows of the active profile (`notify_mode`, `chapters_filter`) |
| POST | `/subscriptions` | subscribe (`201`); re-subscribing updates the settings |
| PATCH/DELETE | `/subscriptions/{title_id}` | change settings / unsubscribe |
| GET | `/updates` | feed from `update_events` (`kind`, `unread_only`, pagination) |
| POST | `/updates/refresh` | `202` + `update_jobs` id; the crawl runs in the background |
| GET | `/updates/jobs/{job_id}` | `queued\|running\|completed\|failed` + counters |
| POST | `/updates/ack` | mark entries delivered (`{"ids": [...]}` or `{"all": true}`) |
| GET | `/sync/state` | snapshot + strong `ETag` |
| POST | `/sync/push` | apply records; `If-Match` precondition → `409` on mismatch |
| GET | `/sync/pull` | incremental pull; `If-None-Match` → `304` with no body |
| POST | `/sync/resolve` | manual conflict resolution (`manual` / `keep_both`) |
| GET | `/sync/devices` | devices that ever synced this profile |
| POST | `/sync/export` · `/sync/import` | envelope over `folder`/`git` (and `http`/`opds` descriptors) |
| GET | `/opds`, `/opds/1.2`, `/opds/search` | catalog export (OPDS 2.0 JSON / 1.2 Atom); **never** progress |
| GET | `/titles/{id}/sources`, `/titles/{id}/merge`, `/titles/{id}/unmerge` | dedup provenance and reversibility (D-07) |
| GET | `/titles/{id}/similar` | similar titles by genres/type/year/rating; empty page when there is no data (never `404`) |
| GET/PUT | `/titles/{id}/glossary` | per-title term pairs for the translator (D-04); `PUT` replaces the set |
| GET/PUT | `/library/settings/per-series/{title_id}` | per-series reader settings; `null` = inherit the global value, no saved row still answers `200` |
| GET | `/dedup/candidates`, POST `/dedup/candidates/{id}/resolve` | fuzzy review queue (`accept`/`reject`) |

`POST /health` reports the plugin **sandbox**, the update **scheduler**, the
**database**, the **translation worker** and the last crawl (`update_worker`).

### Plugin lifecycle (F-2)

`app.main` builds **one** plugin runtime per process and stores it on
`app.state.plugin_manager` / `app.state.plugin_registry`; the `/plugins*` endpoints
reuse it instead of creating a second manager. The runtime is built over
`SqlPluginStore` (the `plugins`/`plugin_configs`/`plugin_audit`/`secrets` tables), so:

* `POST /plugins/install` + `POST /plugins/{id}/enable` persist the plugin;
* `POST /plugins/reload` and `POST /plugins/{id}/enable` register the loaded adapters
  as **sources** (`PluginRegistry.register_into`), which is what makes
  `/catalog?source=<plugin>` answer instead of `404 source_not_found`;
* `POST /plugins/{id}/disable` and `DELETE /plugins/{id}` stop serving the source;
* a restarted process loads the same plugin from the database - no re-install;
* the sandbox and the backend use the same directory (`MANGAFLOW_PLUGINS_DIR`,
  default `./data/plugins`, resolved against `backend/` by both).

Client sync note: `secrets` is structurally unreachable from `/sync/*` - the record kind
list is closed and any field whose name contains `token|secret|password|cookie|key`
inside `data` is answered with `422 validation_error` (invariant covered by
`tests/test_sync.py::test_secrets_are_never_serialized`).
`checksum` of an envelope is **informational** (contract 2.6): the backend never
validates it on import, because the envelope may come from another device or client
version.

Adapter contract note (section 3): `RawTitle.external_ids` exists on the **base** model
now; an adapter may still put it in `extra["external_ids"]` (v1 style) and both paths feed
deterministic dedup. `PluginTitle` in the sandbox keeps its own field and stays
compatible.

---

## 5. Sources and plugins

`app/sources/plugins/` is loaded with `importlib`: a module is a source when it
exports `SOURCES = [AdapterClass, ...]` **or** defines a `SourceAdapter` subclass with
a non-empty `id`. Broken plugins are logged and skipped; `POST /sources/reload`
re-imports everything in a fresh module namespace and keeps the enabled flags and
configurations you set through the API.

* Built-ins: `mangadex` (official public API, ~4 req/s ceiling, no auth) and
  `localfolder` (your own folders, `.cbz`/`.zip` archives).
* `MANGAFLOW_SOURCES` selects which **built-in** sources start enabled; plugins are
  enabled unless you disable them. `POST /sources/{id}/enable` and
  `/sources/{id}/config` are persisted in the `source_configs` table.
* Each adapter exposes `legal_note`, shown by the client's Sources screen.

Full instructions and a commented template:
[`app/sources/plugins/README.md`](app/sources/plugins/README.md) and
[`app/sources/plugins/example_source.py.example`](app/sources/plugins/example_source.py.example).

### local folder layout

```
D:\manga\
├── Berserk\                 -> title "Berserk"
│   ├── Chapter 001\         -> chapter, images inside
│   └── Chapter 002.cbz      -> chapter from an archive
├── Solo Leveling\           -> title, loose images = one chapter
│   ├── 001.jpg
│   └── 002.jpg
└── One Shot.cbz             -> title with a single chapter
```

Configure it once:

```powershell
curl -X POST http://127.0.0.1:8000/api/v1/sources/localfolder/config `
  -H 'content-type: application/json' -d '{"path":"D:\\manga"}'
```

Images are served through `GET /api/v1/local/file/{token}`. The token is an
HMAC-signed locator valid only for one path, and the endpoint refuses any path
outside a configured root — so `/image` can keep rejecting everything that is not
http(s).

---

## 6. Security notes

* **SSRF.** `GET /image` accepts only `http`/`https`, rejects URLs with embedded
  credentials, resolves the host and refuses loopback/private/link-local/reserved/
  multicast and non-global addresses (IPv4-mapped IPv6 is unwrapped). Redirect targets
  are re-validated before the body is read. `MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS=true`
  disables the address check for trusted/offline setups only.
* **No PII in the database.** A client `device_id` is stored only as a truncated
  SHA-256 digest (`profiles.device_hash`); tokens carry the profile id plus the same
  digest, never the raw value.
* **No secrets in logs.** The root logger has a redaction filter that collapses every
  URL to `scheme://host`, masks `Authorization`/`X-Api-Key`/`Cookie` header values and
  masks `api_key`, `token`, `password`, `secret`, `signature`, `device_id`, `url=` and
  `referer` parameters (plain or percent-encoded). `MANGAFLOW_LOG_JSON=true` emits one
  JSON object per line with the same guarantees.
* **Rate limiting.** In-process token bucket per client IP with `Retry-After` on
  `429`; `/health` is exempt. Idle buckets are swept periodically and the table is
  hard-capped (`MANGAFLOW_RATE_LIMIT_MAX_BUCKETS`) so a long-running process cannot
  leak memory. Behind a reverse proxy make sure `X-Forwarded-For` handling matches
  your deployment (`uvicorn --proxy-headers` is enabled by `run.py`).
* **Bounded resources.** `MANGAFLOW_IMAGE_MAX_BYTES` caps proxied downloads, PIL's
  decompression-bomb limit is set, the disk caches evict LRU beyond
  `MANGAFLOW_CACHE_MAX_BYTES`, and the image proxy refuses to follow a redirect into
  private space.
* **Tokens.** `MANGAFLOW_SECRET_KEY` signs both auth tokens and local-file locators —
  change it and keep it secret. Tokens are HMAC-SHA256 (stdlib only, no JWT library)
  with an explicit expiry (`MANGAFLOW_TOKEN_TTL_SECONDS`).
* **Legal.** The repository contains a genre dictionary and no catalog. Source
  adapters are the user's responsibility; `/sources` exposes each `legal_note` so the
  client can display it.

---

## 7. Behaviour worth knowing

* **Anonymous mode.** `docs/API.md` says anonymous access works. Library endpoints
  therefore operate on a single shared `u_local` profile when no bearer token is
  present, which is the sensible model for a self-hosted single-user backend. Call
  `POST /auth/local` to get a per-device profile instead.
* **Multi-source catalog.** With one source the upstream pagination is passed through.
  With several, each source is asked for `page * page_size` items, the merged list is
  sorted locally and the requested window is sliced; `total` is the sum of upstream
  totals (an upper bound, not an exact count). `has_more` is computed from the merged
  list.
* **Chapter order.** `/titles/{id}` embeds up to 200 chapters in source reading order
  (ascending); `/titles/{id}/chapters` is the paginated list for full navigation.
* **`translation_status`** is derived from the local translation cache: `none` for
  zero cached pages, `partial` below `FULL_TRANSLATION_PAGES` (30) pages, `full`
  above. It is a heuristic on purpose — the backend cannot know a source's real page
  total for every title.
* **`healthy` in `/sources`** reflects the last `POST /sources/{id}/check` or the
  circuit-breaker state; a never-checked source reports `true` (matching the contract
  example) instead of triggering a network call on every listing.
* **Cached payloads** (`cached_titles`, `cached_chapters`) make the reader fast and
  act as a last-known-good fallback: when a source fails and a stale payload exists,
  it is served with a warning log instead of a `502`.
* **Circuit breaker.** `MANGAFLOW_SOURCE_BREAKER_FAILURES` consecutive failures open
  the breaker for `MANGAFLOW_SOURCE_BREAKER_SECONDS`; calls then fail fast with `503`
  while other sources keep working. `404`/`409` from a source do not trip it.
* **Translation degradation.** With the worker down, `/translate*` returns `503` with
  a clear detail; catalog, reader, library proxying and local sources are unaffected.
* **Rate-limit exemptions.** `/health` and `/api/v1/health` are never throttled so
  client pings and container probes keep working.

## 8. Update worker (v2)

The crawl runs from three places, all of them calling
`app.services.updates.run_update_pass` - the scheduler only decides *when*:

```powershell
# 1. inside the API process (APScheduler; on by default)
python run.py
# 2. as a separate process
python -m app.worker                 # crawl now, then every interval
python -m app.worker --once          # single pass, exit (cron friendly)
python -m app.worker --paused        # stay up without crawling
python -m app.worker --sources mangadex --max-pages 2
# 3. over HTTP
curl -X POST http://127.0.0.1:8000/api/v1/updates/refresh
```

* a pass takes the `updates` row of `job_locks`; a second replica (or a second API
  process) skips instead of crawling twice (D-10);
* "new" means *absent from* `known_titles`/`known_chapters` - never a date comparison -
  so repeating a pass creates no duplicates and skipping passes loses nothing;
* merging is idempotent: both sides of a match are first reduced to their merge-group
  root, so a repeated crawl cannot add a second (mutually inverse) journal and
  `unmerge` still restores the pre-merge state after any number of passes (D-07);
* a failing source is backed off (D-11), marked `degraded` in `source_settings` and the
  remaining sources still run; a source without `latest`/`newTitles` is skipped
  silently;
* counters land in `update_jobs`, in `/health` and in the Prometheus metrics.

## 9. Known gaps

1. Batches run inline (`status: "completed"`); `status: "running"` is reserved for a
   future async worker, exactly as the contract states.
2. ~~No Alembic migrations~~ — v2 ships them (`alembic/`, see section 2).
3. `DELETE /translate/cache` evicts the **backend** cache; the translation worker has
   its own `DELETE /cache` (not called implicitly).
4. The rate limiter is per process, so multiple uvicorn workers each get their own
   budget. Use a single worker, or front the deployment with a proxy limiter.
5. `GET /catalog` `year_from`/`year_to` are applied client-side of the upstream query
   (MangaDex only accepts a single year), so a ranged filter narrows the fetched page.
6. The `git` sync transport shells out to the `git` binary; without it the endpoint
   answers `503` instead of failing silently.
7. `app/api/v1/plugins.py` (the `/plugins*` sandbox endpoints) belongs to the
   plugin-host agent; the backend only wires it (`register_into` on reload/enable,
   the shared SQL-backed manager from `app/services/plugins.py`), and
   `app/api/v1/router.py` still imports the module opportunistically so the API boots
   before the sandbox lands. Changes to that file should stay additive to the
   documented response shapes.
8. The `folder`/`git` transports are covered by unit tests against a temporary
   directory; the `git` transport is not exercised against a live remote.
