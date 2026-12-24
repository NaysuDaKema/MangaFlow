# MangaFlow — CONTRACTS.md (единый источник правды, v2)

Дополняет и расширяет [`API.md`](API.md) (v1). **При расхождении приоритет у этого файла.**
Решения обоснованы в [`DECISIONS.md`](DECISIONS.md). Ни один подагент не меняет контракт
самостоятельно — только через возврат вопроса оркестратору.

---

## 0. Соглашения

| Пункт | Значение |
|---|---|
| База API | `http://<host>:8000/api/v1` |
| Воркер перевода | `http://<host>:8100` |
| Формат | `application/json; charset=utf-8` |
| Ошибки | `{"detail": "<строка>", "code": "<machine_code>"}` + HTTP-статус |
| Аутентификация | `Authorization: Bearer <local-token>` (локальный профиль, без пароля) |
| Время | ISO-8601 UTC, `2026-01-05T18:22:31Z`, миллисекундная точность в sync |
| Пагинация | `page` (1-based), `page_size` (1..100, по умолчанию 24) |
| Глобальные id | `"<source_id>:<native_id>"`, URL-encoded; для слитых тайтлов — `"merged:<uuid>"` |
| Идемпотентность | все `POST`, меняющие состояние, принимают `Idempotency-Key` |
| Метрики | `GET /metrics` — Prometheus text format |
| Версия API | заголовок `X-MangaFlow-Api-Version: 2`; несовпадение MAJOR → 400 |

### Коды ошибок

| HTTP | `code` | Когда |
|---|---|---|
| 400 | `bad_request` | некорректный фильтр, битый манифест |
| 401 | `unauthorized` | нет/просрочен токен |
| 403 | `forbidden` | плагин не разрешён, домен вне `allowedDomains` |
| 404 | `not_found` | нет тайтла/главы/хэша |
| 409 | `conflict` | конфликт sync, требуется `POST /sync/resolve` |
| 409 | `plugin_version_mismatch` | несовместимый `apiVersion` |
| 409 | `integrity_mismatch` | `integrityHash` не совпал |
| 413 | `payload_too_large` | превышен лимит тела/страницы |
| 422 | `validation_error` | pydantic |
| 429 | `rate_limited` | `Retry-After` обязателен |
| 502 | `source_error` | источник вернул ошибку |
| 503 | `translator_unavailable` | воркер перевода недоступен |
| 503 | `sandbox_unavailable` | plugin host не поднялся |

---

## 1. Карта эндпоинтов

Обязательные по заданию выделены **жирным**.

### 1.1 Служебные
| Метод | Путь | Назначение |
|---|---|---|
| GET | **`/health`** | статус, версии, доступность воркера, состояние песочницы |
| GET | **`/metrics`** | Prometheus |

> **Аддитивное расширение `/health` (принято оркестратором).** К шести ключам v1 добавлен
> седьмой — `golden`: результат последнего прогона golden-набора перевода
> (`{"iou":…, "cer":…, "bleu":…, "comet":{…}, "mock":bool, "passed":bool, "at":…}`).
> Замороженные шесть ключей не изменены. Бэкенд **не должен** валидировать `/health`
> строго по набору ключей — только по вхождению обязательных.

### 1.2 Каталог и тайтлы
| Метод | Путь | Назначение |
|---|---|---|
| GET | **`/catalog`** | поиск/фильтры/сортировка/пагинация |
| GET | `/genres` | справочник жанров |
| GET | **`/titles/{title_id}`** | карточка тайтла (слитая) |
| GET | **`/titles/{title_id}/chapters`** | главы |
| GET | `/titles/{title_id}/similar` | похожие |
| GET | `/titles/{title_id}/sources` | из каких источников собран (после дедупликации) |
| POST | `/titles/{title_id}/merge` | ручное слияние |
| POST | `/titles/{title_id}/unmerge` | разъединение (обратимость, D-07) |
| GET | `/dedup/candidates` | очередь нечётких совпадений |
| POST | `/dedup/candidates/{id}/resolve` | `accept` / `reject` |

### 1.3 Главы и страницы
| Метод | Путь | Назначение |
|---|---|---|
| GET | **`/chapters/{chapter_id}`** | глава + страницы |
| GET | **`/pages`** | страницы главы |
| GET | `/image` | прокси изображений (SSRF-guard) |

### 1.4 Перевод
| Метод | Путь | Назначение |
|---|---|---|
| POST | **`/translate`** | перевести страницу |
| POST | `/translate/batch` | пакет страниц |
| GET | `/translate/{page_hash}` | PNG перевода |
| GET | `/translate/cache/stats` | статистика кэша |
| DELETE | `/translate/cache` | очистка |
| GET/PUT | `/titles/{title_id}/glossary` | глоссарий тайтла (D-04) |
| GET | `/golden/report` | последний отчёт golden-набора. **Живёт на воркере перевода (порт 8100), не на бэкенде** — приведён здесь для полноты картины |

### 1.5 Профиль и библиотека
| Метод | Путь | Назначение |
|---|---|---|
| POST | **`/auth/local`** | локальный профиль по `device_id` |
| GET | `/auth/me` | профиль |
| GET | `/library/favorites` · POST · DELETE | избранное |
| GET | `/library/history` · DELETE | история |
| POST | `/library/progress` | прогресс |
| GET | `/library/bookmarks` · POST · DELETE | закладки |
| GET | `/library/downloads` · POST · DELETE | скачанное |
| GET | `/library/settings/per-series/{title_id}` · PUT | настройки читалки на тайтл |
| GET | `/home` | лента главной |

### 1.6 Подписки и обновления
| Метод | Путь | Назначение |
|---|---|---|
| GET | **`/subscriptions`** | список подписок |
| POST | **`/subscriptions`** | подписаться (`notify_mode`, `chapters_filter`) |
| PATCH | `/subscriptions/{title_id}` | изменить настройки подписки |
| DELETE | `/subscriptions/{title_id}` | отписаться |
| GET | **`/updates`** | лента новых глав/тайтлов |
| POST | **`/updates/refresh`** | принудительный обход (async-задача) |
| GET | `/updates/jobs/{job_id}` | статус обхода |
| POST | `/updates/ack` | отметить доставленные уведомления |

### 1.7 Синхронизация
| Метод | Путь | Назначение |
|---|---|---|
| GET | **`/sync/state`** | снимок состояния + `ETag` |
| POST | **`/sync/push`** | отправить записи (`If-Match`) |
| GET | **`/sync/pull`** | получить изменения (`If-None-Match` → 304) |
| POST | `/sync/resolve` | ручное разрешение конфликта |
| GET | `/sync/devices` | устройства профиля |
| POST | `/sync/export` | экспорт конверта (folder/git/WebDAV) |
| POST | `/sync/import` | импорт конверта |
| GET | `/opds` | OPDS 2.0 каталог (JSON) |
| GET | `/opds/1.2` | OPDS 1.2 (Atom XML) |
| GET | `/opds/search` | OPDS-поиск |

### 1.8 Плагины
| Метод | Путь | Назначение |
|---|---|---|
| GET | **`/plugins`** | реестр |
| POST | **`/plugins/install`** | установка (multipart: `manifest.json` + `module.wasm`/`.js`) |
| GET | `/plugins/{id}` | карточка + манифест + аудит |
| POST | `/plugins/{id}/enable` · `/disable` | включение |
| POST | `/plugins/{id}/update` | обновление с проверкой хэша |
| DELETE | `/plugins/{id}` | удаление |
| POST | `/plugins/{id}/config` | конфигурация по `configSchema` |
| GET | `/plugins/{id}/audit` | журнал вызовов/сети/ошибок |
| POST | `/plugins/{id}/check` | health-check |
| POST | `/plugins/reload` | перечитать каталог плагинов |

Полная детализация v1-эндпоинтов (`/catalog`, `/titles`, `/chapters`, `/pages`,
`/translate`, `/auth/local`, `/library/*`, `/home`, `/settings`, `/image`) — в
[`API.md`](API.md), разделы 3–10. Их схемы в v2 **не меняются**, добавляются только поля,
помеченные ниже как *(v2)*.

---

## 2. Модели

### 2.1 TitleCard *(v2-поля помечены)*
```json
{
  "id": "merged:8f14e45f",
  "source_ids": ["mangadex:80145cd2-...", "localfolder:One Piece"],
  "primary_source_id": "mangadex",
  "title": "Example Title",
  "alt_titles": ["Пример"],
  "cover_url": "https://...",
  "cover_proxy_url": "/api/v1/image?url=...",
  "type": "manhwa",
  "status": "ongoing",
  "year": 2023,
  "original_language": "ko",
  "rating": 8.4,
  "genres": ["action", "drama"],
  "chapters_count": 120,
  "description": "...",
  "is_favorite": false,
  "is_subscribed": true,
  "translation_status": "partial",
  "unread_chapters": 3,
  "last_chapter_at": "2026-01-04T09:12:00Z",
  "updated_at": "2026-01-05T18:22:31Z",
  "dedup": {
    "score": 0.97,
    "method": "external_id",
    "merged_at": "2026-01-01T00:00:00Z"
  }
}
```
`unread_chapters`, `last_chapter_at`, `is_subscribed`, `dedup`, `source_ids`,
`primary_source_id` — **(v2)**.

### 2.2 Chapter
```json
{
  "id": "mangadex:chapter-uuid",
  "title_id": "merged:8f14e45f",
  "source_id": "mangadex",
  "number": 12.5, "volume": 2,
  "title": "The meeting", "language": "ru",
  "pages_count": 24,
  "published_at": "2025-11-02T10:00:00Z",
  "uploader": "group",
  "is_new": true,
  "is_bookmarked": false, "is_downloaded": false,
  "read": false, "progress": 0.35
}
```
`is_new` — **(v2)**, вычисляется относительно `known_chapters.first_seen_at`.

### 2.3 Page, TranslationResult — без изменений (см. `API.md` §4, §5).

### 2.4 UpdateEntry *(v2)*
```json
{
  "id": "upd_01H...",
  "kind": "chapter",
  "title_id": "merged:8f14e45f",
  "title_name": "Example Title",
  "cover_url": "https://...",
  "chapter_id": "mangadex:chapter-uuid",
  "chapter_number": 121,
  "chapter_title": "...",
  "source_id": "mangadex",
  "detected_at": "2026-01-05T18:20:00Z",
  "notified": false
}
```

### 2.5 Subscription *(v2)*
```json
{
  "title_id": "merged:8f14e45f",
  "title_name": "Example Title",
  "cover_url": "https://...",
  "created_at": "2026-01-01T00:00:00Z",
  "notify_mode": "new_chapters",
  "chapters_filter": {"min_number": null, "language": "ru", "skip_fillers": false},
  "last_notified_at": "2026-01-04T09:15:00Z",
  "unread_count": 3
}
```
`notify_mode`: `all` | `new_chapters` | `muted`.

### 2.6 SyncEnvelope *(v2)*
```json
{
  "format": "mangaflow.sync",
  "version": 1,
  "profile_id": "u_ab12",
  "device_id": "9f2c...",
  "revision": 42,
  "generated_at": "2026-01-05T18:22:31.123Z",
  "records": [
    {
      "kind": "progress",
      "key": "merged:8f14e45f",
      "updated_at": "2026-01-05T18:20:00.000Z",
      "device_id": "9f2c...",
      "deleted": false,
      "conflict": false,
      "data": {"chapter_id": "mangadex:...", "page": 7, "pages_count": 24, "progress": 0.29}
    }
  ],
  "checksum": "sha256:..."
}
```

**Разрешённые `kind` (закрытый список, D-08):**
`progress` · `bookmark` · `read_state` · `library` · `favorite` · `reader_settings`
(per-series) · `source_list` · `subscription` · `glossary`.

**Запрещено структурно:** cookies, `Authorization`, API-ключи, пароли, `device_id`
другого устройства, любые поля с именами, содержащими `token|secret|password|cookie|key`.
Импорт записи с таким полем → `422 validation_error`. Инвариант покрыт тестом.

**Конфликты.** Если две записи с одним `(kind, key)` имеют `|Δupdated_at| <=
MANGAFLOW_SYNC_SKEW_SECONDS` (300) и разные `device_id` → обе помечаются
`conflict: true` и **не применяются**. Разрешение: `POST /sync/resolve`
`{"kind":"progress","key":"...","winner_device_id":"9f2c...","resolution":"manual"|"keep_both"}`.

**Транспорты** (D-08): `http` (ETag + op-log, референсный), `folder`
(Syncthing/WebDAV — тот же JSON-конверт файлом `mangaflow-sync.json`), `git`
(ветка `mangaflow-sync`, коммит на push), `opds` (только импорт/экспорт каталога).

**`checksum` — информационное поле.** Это `sha256:` по каноническому JSON записей,
отсортированных по `(kind, key)`. Бэкенд **не валидирует** его при импорте и не должен:
конверт может быть собран другим устройством или другой версией клиента, и расхождение
контрольной суммы не является основанием отказывать в импорте. Клиент использует его как
диагностику. (Решение зафиксировано оркестратором после сверки клиента и бэкенда.)

### 2.7 ReaderSettingsPerSeries *(v2)*

`GET`/`PUT /library/settings/per-series/{title_id}`. Per-series настройки читалки;
`null` в любом поле означает «наследовать глобальную настройку».

```json
{
  "title_id": "merged:8f14e45f",
  "mode": "webtoon",
  "fit": "width",
  "brightness": 1.0,
  "rtl": true,
  "preload_count": 3,
  "updated_at": "2026-01-05T18:22:31Z"
}
```

`mode`: `paged` | `webtoon` | `null` · `fit`: `width` | `height` | `screen` | `null`.
`PUT` принимает частичный объект (все поля, кроме `title_id`, необязательны). `GET`
на тайтл без сохранённых настроек возвращает объект со всеми `null`, а **не** `404`.

---

## 3. Интерфейс source adapter

Обязательные методы (сигнатуры зафиксированы, порядок аргументов — часть контракта):

```python
class SourceAdapter(Protocol):
    # Метаданные (класс-атрибуты или свойства)
    id: str; name: str; version: str; api_version: str        # "1.0"
    languages: list[str]; content_types: list[str]
    requires_config: bool; config_schema: dict; legal_note: str

    async def search(self, query: str, filters: dict) -> SearchResult: ...
    async def get_title(self, id: str) -> Title: ...
    async def get_chapters(self, title_id: str) -> list[Chapter]: ...
    async def get_pages(self, chapter_id: str) -> list[Page]: ...
    async def latest(self, page: int = 1) -> list[Title]: ...      # недавно обновлённые
    async def new_titles(self, page: int = 1) -> list[Title]: ...  # недавно добавленные
```

`filters` (dict, все ключи опциональны): `genres[]`, `tags[]`, `type` (`manga|manhwa|manhua`),
`status`, `year_from`, `year_to`, `original_language`, `sort`
(`popular|latest|rating|title|chapters`), `page`, `page_size`.

`SearchResult`: `{"items": [Title], "total": int|null, "page": int, "has_more": bool}`.
`Title` / `Chapter` / `Page` — те же поля, что `RawTitle` / `RawChapter` / `RawPage` из
[`SOURCES.md`](SOURCES.md) §2, плюс обязательные `external_ids: dict`
(например `{"mangadex": "uuid", "mal": "12345", "anilist": "987"}`) — **нужны для
дедупликации (D-07)**.

`latest(page)` и `new_titles(page)` — **(v2)**, используются update worker'ом.
Источник, не умеющий их, возвращает `NotImplementedError`; обход пропускает его без
пометки источника сломанным.

---

## 4. Манифест плагина и ABI песочницы

### 4.1 Манифест `manifest.json`
```json
{
  "apiVersion": "1.0",
  "id": "example_source",
  "name": "Example Source",
  "version": "1.2.0",
  "author": "Jane Doe",
  "description": "Что делает плагин",
  "sourceUrl": "https://example.org",
  "allowedDomains": ["example.org", "*.example.org", "cdn.example.org"],
  "integrityHash": "sha256:3f9c1a...e0",
  "runtime": "wasm",
  "entry": "module.wasm",
  "permissions": ["net", "cache", "config"],
  "languages": ["ja", "ko"],
  "contentTypes": ["manga", "manhwa"],
  "configSchema": {},
  "legalNote": "Пользовательский источник. Ответственность на пользователе."
}
```

| Поле | Тип | Проверка |
|---|---|---|
| `apiVersion` | `"MAJOR.MINOR"` | MAJOR == 1, MINOR <= 0, иначе `409 plugin_version_mismatch` |
| `id` | `[a-z0-9_]{3,48}` | уникален, не совпадает со встроенным |
| `version` | semver | для `/plugins/{id}/update` должен быть выше установленной |
| `integrityHash` | `sha256:<hex>` | обязателен; сверяется с SHA-256 модуля при install **и** при каждом enable |
| `runtime` | `wasm` \| `js` | `js` — QuickJS внутри WASM (D-01) |
| `allowedDomains` | непустой массив | точное совпадение или `*.suffix`; IP-литералы запрещены |
| `permissions` | подмножество `net,cache,config` | `net` обязателен, если плагин ходит в сеть |
| `sourceUrl` | https | отображается пользователю |
| `description`, `author` | непустые | лимит 500/120 символов |
| `legalNote` | непустая | показывается в UI и в предупреждении |

Манифест больше 32 КБ, неизвестное поле верхнего уровня, `allowedDomains` с
`*`/`localhost`/приватным IP → отказ установки.

### 4.2 ABI: что экспортирует модуль

```wasm
;; память
mf_alloc(len: i32) -> i32              ;; выделить буфер
mf_free(ptr: i32, len: i32)            ;; освободить
;; вызов
mf_call(req_ptr: i32, req_len: i32) -> i32   ;; 0 = ошибка, иначе ptr результата
mf_result_len() -> i32                        ;; длина результата в байтах
```

`req` — UTF-8 JSON: `{"method":"search","params":{...},"apiVersion":"1.0","pluginId":"..."}`.
`method` ∈ `search | getTitle | getChapters | getPages | latest | newTitles | manifest | health`.
Ответ — UTF-8 JSON: `{"ok":true,"data":{...}}` либо
`{"ok":false,"error":{"code":"...","message":"...","retryable":true}}`.

### 4.3 ABI: что импортирует модуль (module `mangaflow`)

```wasm
fetch(method_ptr, method_len, url_ptr, url_len, opts_ptr, opts_len) -> i32
    ;; opts: {"headers":{...},"body":"...","timeoutMs":5000}
    ;; host: проверка allowedDomains -> rate limit -> таймаут -> лимит размера (8 MiB)
    ;; возвращает ptr на JSON {"status":200,"headers":{...},"body":"..."} либо {"error":{...}}
log(level: i32, ptr: i32, len: i32)
now_ms() -> i64
random(ptr: i32, len: i32)
cache_get(key_ptr, key_len) -> i32
cache_set(key_ptr, key_len, val_ptr, val_len)
config_get(key_ptr, key_len) -> i32
sleep_ms(ms: i32)
```

### 4.4 Ресурсные лимиты (жёсткие, настраиваются)

| Лимит | По умолчанию | Env |
|---|---|---|
| Память на инстанс | 64 MiB | `MANGAFLOW_PLUGIN_MEMORY_MB` |
| CPU (fuel) | 500 млн «топлива» на вызов | `MANGAFLOW_PLUGIN_FUEL` |
| Время одного вызова | 10 с (epoch interruption) | `MANGAFLOW_PLUGIN_TIMEOUT_SECONDS` |
| Запросов в сеть / мин / плагин | 60 | `MANGAFLOW_PLUGIN_RPM` |
| Размер ответа `fetch` | 8 MiB | `MANGAFLOW_PLUGIN_MAX_RESPONSE_BYTES` |
| Размер ответа `mf_call` | 4 MiB | — |
| Параллельных инстансов | 4 | `MANGAFLOW_PLUGIN_POOL_SIZE` |

Превышение → `409`/`403` с `code`, плагин помечается `degraded`, **остальные плагины и
бэкенд продолжают работать** (изоляция сбоев).

### 4.5 JS-плагин (`runtime: "js"`)

Файл `index.js`, исполняется в QuickJS внутри WASM. Обязан определить:

```js
globalThis.mangaflow_handlers = {
  async search(query, filters) { const r = await mangaflow.fetch("GET", "https://example.org/search?q=" + encodeURIComponent(query)); return {...}; },
  async getTitle(id) {...},
  async getChapters(titleId) {...},
  async getPages(chapterId) {...},
  async latest(page) {...},
  async newTitles(page) {...},
  async health() { return { ok: true }; },
};
```
Доступно: `mangaflow.fetch`, `mangaflow.log`, `mangaflow.now`, `mangaflow.cache`,
`mangaflow.config`, `mangaflow.random`. Нет `fs`, `require`, `process`, таймеров и
`eval` — движок собран без них.

> **Статус JS-рантайма (зафиксировано оркестратором).** Артефакт QuickJS-in-WASM —
> крупная сторонняя сборка и **в поставку не входит**. Если артефакта нет, хост отвечает
> `503 sandbox_unavailable` и **никогда не откатывается** к исполнению JS в процессе
> Python (это прямо запрещено D-01). Поэтому `runtime: "js"` — заявленная, но требующая
> отдельной сборки возможность; `runtime: "wasm"` работает из коробки. Это осознанное
> ограничение, а не дефект: молчаливый фолбэк в небезопасный режим был бы хуже отказа.

---

## 5. Схема БД

PostgreSQL (сервер) / SQLite (локально), Alembic (D-09). Все временные метки — `timestamptz`.

### Справочные и кэш источников
```sql
titles(
  id TEXT PK,                      -- "merged:<uuid>" или "<source>:<native>"
  primary_source_id TEXT NOT NULL,
  native_id TEXT NOT NULL,
  external_ids JSONB NOT NULL DEFAULT '{}',
  title TEXT NOT NULL, alt_titles JSONB DEFAULT '[]',
  cover_url TEXT, description TEXT,
  content_type TEXT, status TEXT, year INT, original_language TEXT,
  rating REAL, genres JSONB DEFAULT '[]', tags JSONB DEFAULT '[]',
  authors JSONB DEFAULT '[]', artists JSONB DEFAULT '[]',
  chapters_count INT, source_url TEXT,
  is_merged BOOLEAN NOT NULL DEFAULT FALSE,
  fetched_at TIMESTAMPTZ NOT NULL, updated_at TIMESTAMPTZ,
  UNIQUE(primary_source_id, native_id)
);
CREATE INDEX ON titles (lower(title));           -- нечёткая дедупликация
CREATE INDEX ON titles USING gin (external_ids);  -- детерминированная

chapters(
  id TEXT PK, title_id TEXT NOT NULL REFERENCES titles(id) ON DELETE CASCADE,
  source_id TEXT NOT NULL, native_id TEXT NOT NULL,
  number NUMERIC, volume INT, title TEXT, language TEXT,
  pages_count INT, published_at TIMESTAMPTZ, uploader TEXT,
  page_list JSONB, fetched_at TIMESTAMPTZ NOT NULL,
  UNIQUE(source_id, native_id)
);
CREATE INDEX ON chapters (title_id, number DESC);

pages_cache(
  chapter_id TEXT NOT NULL, page_index INT NOT NULL,
  url TEXT NOT NULL, width INT, height INT,
  image_sha256 TEXT, cached_path TEXT,
  fetched_at TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (chapter_id, page_index)
);

source_settings(
  source_id TEXT PK, enabled BOOLEAN NOT NULL DEFAULT FALSE,
  config JSONB NOT NULL DEFAULT '{}',     -- значения; секреты -> secrets
  concurrency INT DEFAULT 2, request_delay_ms INT DEFAULT 300,
  healthy BOOLEAN, degraded_until TIMESTAMPTZ,
  last_checked_at TIMESTAMPTZ, last_error TEXT, updated_at TIMESTAMPTZ NOT NULL
);
```

### Пользователи и библиотека
```sql
users_local(
  id TEXT PK, device_id TEXT UNIQUE NOT NULL, nickname TEXT,
  created_at TIMESTAMPTZ NOT NULL, last_seen_at TIMESTAMPTZ,
  settings JSONB NOT NULL DEFAULT '{}'
);

library(                                  -- «в библиотеке» (отличается от избранного)
  profile_id TEXT NOT NULL REFERENCES users_local(id) ON DELETE CASCADE,
  title_id TEXT NOT NULL, snapshot JSONB NOT NULL,
  added_at TIMESTAMPTZ NOT NULL, deleted BOOLEAN NOT NULL DEFAULT FALSE,
  PRIMARY KEY (profile_id, title_id)
);

history(
  profile_id TEXT NOT NULL REFERENCES users_local(id) ON DELETE CASCADE,
  title_id TEXT NOT NULL, chapter_id TEXT NOT NULL,
  page INT NOT NULL DEFAULT 0, pages_count INT NOT NULL DEFAULT 0,
  title_name TEXT, cover_url TEXT, chapter_number NUMERIC,
  progress REAL NOT NULL DEFAULT 0,
  updated_at TIMESTAMPTZ NOT NULL, device_id TEXT,
  PRIMARY KEY (profile_id, title_id)
);
CREATE INDEX ON history (profile_id, updated_at DESC);

bookmarks(
  profile_id TEXT NOT NULL REFERENCES users_local(id) ON DELETE CASCADE,
  chapter_id TEXT NOT NULL, title_id TEXT NOT NULL, snapshot JSONB NOT NULL,
  note TEXT, created_at TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (profile_id, chapter_id)
);

reader_settings_per_series(
  profile_id TEXT NOT NULL, title_id TEXT NOT NULL,
  mode TEXT, fit TEXT, brightness REAL, rtl BOOLEAN, preload_count INT,
  updated_at TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (profile_id, title_id)
);
```

### Подписки и обновления
```sql
subscriptions(
  profile_id TEXT NOT NULL REFERENCES users_local(id) ON DELETE CASCADE,
  title_id TEXT NOT NULL, notify_mode TEXT NOT NULL DEFAULT 'new_chapters',
  chapters_filter JSONB NOT NULL DEFAULT '{}',
  created_at TIMESTAMPTZ NOT NULL, last_notified_at TIMESTAMPTZ,
  PRIMARY KEY (profile_id, title_id)
);

known_titles(                              -- дедупликация: что мы уже видели
  source_id TEXT NOT NULL, native_id TEXT NOT NULL,
  external_ids JSONB NOT NULL DEFAULT '{}', normalized_title TEXT NOT NULL,
  title_id TEXT,                           -- на какой канонический тайтл сведён
  first_seen_at TIMESTAMPTZ NOT NULL, last_seen_at TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (source_id, native_id)
);
CREATE INDEX ON known_titles (normalized_title);

known_chapters(                            -- дедупликация глав и «что нового»
  source_id TEXT NOT NULL, native_id TEXT NOT NULL,
  title_id TEXT NOT NULL, number NUMERIC, language TEXT,
  content_hash TEXT,                       -- дедуп одинаковых глав с разных источников
  first_seen_at TIMESTAMPTZ NOT NULL, is_new BOOLEAN NOT NULL DEFAULT TRUE,
  PRIMARY KEY (source_id, native_id)
);
CREATE INDEX ON known_chapters (title_id, first_seen_at DESC);

dedup_candidates(
  id TEXT PK, left_title_id TEXT NOT NULL, right_title_id TEXT NOT NULL,
  score REAL NOT NULL, method TEXT NOT NULL, evidence JSONB NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'pending',  -- pending|accepted|rejected
  created_at TIMESTAMPTZ NOT NULL, resolved_at TIMESTAMPTZ,
  UNIQUE(left_title_id, right_title_id)
);

title_merges(                              -- обратимость (D-07)
  id TEXT PK, canonical_title_id TEXT NOT NULL,
  merged_title_ids JSONB NOT NULL, score REAL, method TEXT NOT NULL,
  performed_by TEXT, created_at TIMESTAMPTZ NOT NULL, reverted_at TIMESTAMPTZ
);

update_jobs(                               -- обходы источников
  id TEXT PK, status TEXT NOT NULL,        -- queued|running|completed|failed
  started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ,
  sources_total INT, sources_ok INT, sources_failed INT,
  new_titles INT, new_chapters INT, error TEXT, triggered_by TEXT
);

update_events(                             -- лента /updates
  id TEXT PK, profile_id TEXT, kind TEXT NOT NULL,
  title_id TEXT NOT NULL, chapter_id TEXT, payload JSONB NOT NULL,
  detected_at TIMESTAMPTZ NOT NULL, notified BOOLEAN NOT NULL DEFAULT FALSE,
  acknowledged_at TIMESTAMPTZ
);
CREATE INDEX ON update_events (profile_id, detected_at DESC);

job_locks(                                 -- распределённые блокировки (D-10)
  name TEXT PK, owner TEXT NOT NULL,
  acquired_at TIMESTAMPTZ NOT NULL, expires_at TIMESTAMPTZ NOT NULL
);
```

### Синхронизация
```sql
sync_state(
  profile_id TEXT NOT NULL REFERENCES users_local(id) ON DELETE CASCADE,
  kind TEXT NOT NULL, key TEXT NOT NULL,
  revision BIGINT NOT NULL, updated_at TIMESTAMPTZ NOT NULL,
  device_id TEXT NOT NULL, deleted BOOLEAN NOT NULL DEFAULT FALSE,
  conflict BOOLEAN NOT NULL DEFAULT FALSE, data JSONB NOT NULL,
  PRIMARY KEY (profile_id, kind, key)
);
CREATE INDEX ON sync_state (profile_id, revision);

sync_devices(
  id TEXT PK, profile_id TEXT NOT NULL, device_name TEXT,
  platform TEXT, last_seen_at TIMESTAMPTZ NOT NULL,
  last_revision BIGINT NOT NULL DEFAULT 0
);

sync_conflicts(                            -- журнал для ручного разрешения
  id TEXT PK, profile_id TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL,
  device_a TEXT NOT NULL, device_b TEXT NOT NULL,
  data_a JSONB NOT NULL, data_b JSONB NOT NULL,
  detected_at TIMESTAMPTZ NOT NULL, resolved_at TIMESTAMPTZ, resolution TEXT
);

sync_log(                                  -- op-log для ETag/инкрементального pull
  revision BIGSERIAL PK, profile_id TEXT NOT NULL,
  kind TEXT NOT NULL, key TEXT NOT NULL, device_id TEXT NOT NULL,
  op TEXT NOT NULL,                        -- upsert|delete|resolve
  at TIMESTAMPTZ NOT NULL
);
```

### Плагины и перевод
```sql
plugins(
  id TEXT PK, name TEXT NOT NULL, version TEXT NOT NULL,
  api_version TEXT NOT NULL, author TEXT, description TEXT, source_url TEXT,
  runtime TEXT NOT NULL,                   -- wasm|js
  manifest JSONB NOT NULL, integrity_hash TEXT NOT NULL,
  module_path TEXT NOT NULL, allowed_domains JSONB NOT NULL,
  permissions JSONB NOT NULL DEFAULT '[]',
  enabled BOOLEAN NOT NULL DEFAULT FALSE,
  builtin BOOLEAN NOT NULL DEFAULT FALSE,
  status TEXT NOT NULL DEFAULT 'installed',-- installed|enabled|disabled|degraded|error
  last_error TEXT,
  installed_at TIMESTAMPTZ NOT NULL, updated_at TIMESTAMPTZ NOT NULL
);

plugin_configs(
  plugin_id TEXT NOT NULL REFERENCES plugins(id) ON DELETE CASCADE,
  key TEXT NOT NULL, value JSONB NOT NULL, is_secret BOOLEAN NOT NULL DEFAULT FALSE,
  PRIMARY KEY (plugin_id, key)
);                                          -- is_secret=true -> значение в secrets

plugin_audit(                               -- журнал вызовов и сети
  id BIGSERIAL PK, plugin_id TEXT NOT NULL,
  at TIMESTAMPTZ NOT NULL, method TEXT, domain TEXT, url_host TEXT,
  status_code INT, duration_ms INT, fuel_used BIGINT, memory_peak_bytes BIGINT,
  ok BOOLEAN NOT NULL, error_code TEXT,
  bytes_in INT, bytes_out INT
);
CREATE INDEX ON plugin_audit (plugin_id, at DESC);

secrets(                                    -- НИКОГДА не синхронизируется (D-08)
  scope TEXT NOT NULL,                       -- "plugin:<id>" | "source:<id>" | "profile"
  key TEXT NOT NULL, value_encrypted BYTEA NOT NULL,
  created_at TIMESTAMPTZ NOT NULL, updated_at TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (scope, key)
);

translations_cache(
  page_hash TEXT PK, page_url TEXT NOT NULL,
  engine TEXT NOT NULL, source_lang TEXT NOT NULL, target_lang TEXT NOT NULL,
  render_mode TEXT NOT NULL DEFAULT 'replace',
  title_id TEXT, chapter_id TEXT,
  blocks JSONB NOT NULL, width INT NOT NULL, height INT NOT NULL,
  bytes INT NOT NULL, created_at TIMESTAMPTZ NOT NULL, last_hit_at TIMESTAMPTZ
);
CREATE INDEX ON translations_cache (title_id, chapter_id);

glossaries(
  title_id TEXT NOT NULL, source_term TEXT NOT NULL, target_term TEXT NOT NULL,
  case_sensitive BOOLEAN NOT NULL DEFAULT FALSE, note TEXT,
  updated_at TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (title_id, source_term)
);
```

Инвариант: `secrets` не имеет ни одного внешнего ключа в `sync_state` и не упоминается
в сериализаторе конверта; тест `test_secrets_never_serialized` обязателен.

---

## 6. Update worker

**Триггеры:** APScheduler `interval` (по умолчанию 30 мин, `MANGAFLOW_UPDATE_INTERVAL_MINUTES`),
`POST /updates/refresh` (ручной), старт процесса (со сдвигом, чтобы не бить источники
одновременно).

**Алгоритм одного обхода:**
1. `job_locks` — взять блокировку `updates:<profile>`; не взяли → выход (другая реплика работает).
2. Для каждого **включённого** источника, у которого есть `latest`/`newTitles`:
   a. `new_titles(page)` и `latest(page)` подряд, лимит страниц `MANGAFLOW_UPDATE_MAX_PAGES` (5).
   b. Нормализация → upsert в `known_titles`; `first_seen_at` не перезаписывается.
   c. Дедупликация (D-07): детерминированная сразу, нечёткая — через пороги.
   d. Для новых тайтлов из подписок — `get_chapters` → upsert в `known_chapters`
      по `(source_id, native_id)`; `content_hash` = sha256(номер+язык+первые 3 url).
3. Ошибки источника: backoff, `degraded_until`, **обход остальных продолжается**.
4. Сформировать `update_events` для подписок; проставить `notified=false`.
5. Записать `update_jobs` (метрики обхода), снять блокировку.

**Дедупликация и «новое»:** новый тайтл/глава — это отсутствие строки в
`known_titles`/`known_chapters`, **а не** сравнение с датой. Поэтому повторный обход не
создаёт дублей, а пропуск обходов не «теряет» новинки.

**Cloudflare/backoff (D-11):** браузероподобные заголовки, cookie jar на домен,
экспоненциальный backoff с джиттером, per-domain семафор, распознавание CF-challenge →
домен в паузу, источник `degraded`.

**Метрики:** `mangaflow_updates_runs_total{status}`, `..._new_titles_total{source}`,
`..._new_chapters_total{source}`, `..._duration_seconds`, `..._source_errors_total{source,code}`.

---

## 7. Переменные окружения (v2-добавления)

```env
# --- общие (v1 см. API.md §11) ---
MANGAFLOW_API_VERSION=2

# --- БД / миграции ---
MANGAFLOW_ALEMBIC_AUTOUPGRADE=true

# --- update worker ---
MANGAFLOW_UPDATE_ENABLED=true
MANGAFLOW_UPDATE_INTERVAL_MINUTES=30
MANGAFLOW_UPDATE_MAX_PAGES=5
MANGAFLOW_UPDATE_CONCURRENCY=2
MANGAFLOW_SOURCE_BACKOFF_MAX_SECONDS=3600
MANGAFLOW_CF_COOKIE_JAR_ENABLED=true

# --- дедупликация ---
MANGAFLOW_DEDUP_ENABLED=true
MANGAFLOW_DEDUP_AUTO_THRESHOLD=0.92
MANGAFLOW_DEDUP_REVIEW_THRESHOLD=0.72

# --- плагины ---
MANGAFLOW_PLUGINS_DIR=./data/plugins
MANGAFLOW_PLUGIN_MEMORY_MB=64
MANGAFLOW_PLUGIN_FUEL=500000000
MANGAFLOW_PLUGIN_TIMEOUT_SECONDS=10
MANGAFLOW_PLUGIN_RPM=60
MANGAFLOW_PLUGIN_MAX_RESPONSE_BYTES=8388608
MANGAFLOW_PLUGIN_POOL_SIZE=4
MANGAFLOW_PLUGIN_ALLOW_UNSIGNED=false

# --- синхронизация ---
MANGAFLOW_SYNC_ENABLED=true
MANGAFLOW_SYNC_SKEW_SECONDS=300
MANGAFLOW_SYNC_TRANSPORTS=http,folder,git,opds
MANGAFLOW_SYNC_FOLDER=./data/sync
MANGAFLOW_SYNC_GIT_REPO=
MANGAFLOW_SYNC_GIT_TOKEN=            # секрет, не логируется
MANGAFLOW_OPDS_ENABLED=true

# --- метрики ---
MANGAFLOW_METRICS_TOKEN=             # обязателен при биндинге на 0.0.0.0

# --- перевод (v2-добавления) ---
MANGAFLOW_MT_CHAIN=yandex,google,libre,ollama
MANGAFLOW_GLOSSARY_ENABLED=true
MANGAFLOW_CROSS_PAGE_CONTEXT=true
MANGAFLOW_INPAINT_MODE=opencv        # opencv|lama|diffusion|overlay
```

---

## 8. Инварианты, проверяемые тестами (не «пожелания»)

1. `secrets` никогда не попадает в `/sync/*`, экспорт и логи.
2. Конверт sync с полем `token|secret|password|cookie` → `422`.
3. Плагин с `apiVersion: "2.0"` → `409 plugin_version_mismatch`.
4. Плагин с несовпадающим `integrityHash` → `409 integrity_mismatch`, не устанавливается.
5. `host.fetch` на домен вне `allowedDomains` → `403`, вызов не уходит в сеть.
6. Падение/зависание плагина не влияет на другие плагины и на бэкенд (тест на 2 плагина).
7. Плагин, съедающий память, убивается по лимиту и помечается `degraded`.
8. Повторный обход источников не создаёт дублей в `known_titles`/`known_chapters`.
9. Тайтл с одинаковым `external_ids` из двух источников → автослияние, `title_merges` заполнен.
10. `unmerge` возвращает исходное состояние.
11. `GET /sync/pull` с актуальным `If-None-Match` → `304` без тела.
12. Конфликт в пределах skew → `conflict: true`, автослияния нет, `/sync/resolve` работает.
13. Все 13 критериев приёмки проекта имеют автоматическую проверку либо явный ручной шаг.
