# MangaFlow — архитектура

Документ описывает систему целиком: компоненты, потоки данных, схему БД, ключевые
решения и их компромиссы. Контракт API вынесен отдельно в [`API.md`](API.md),
структура клиента — в [`CLIENT_SPEC.md`](CLIENT_SPEC.md).

---

## 1. Обзор

Три независимо разворачиваемых процесса и один плагинный слой:

```
┌──────────────────────────────────────────────────────────────────────────────┐
│  CLIENT — Flutter (Android / Windows / Linux / macOS)                        │
│  presentation (screens, widgets)                                             │
│  state        (Riverpod StateNotifier/AsyncNotifier)                         │
│  data         (repositories → ApiClient | LocalStore)                        │
│  local        (SharedPreferences · Hive · файловый кэш изображений)          │
└───────────────┬───────────────────────────────────────────┬──────────────────┘
                │ REST /api/v1                              │ REST :8100
                ▼                                           │
┌───────────────────────────────────────────┐               │
│  BACKEND — FastAPI                        │               │
│  api/v1  (routers: catalog, titles, ...)  │               │
│  services (cache, images, translator_     │────────────────┘
│            client, metadata)              │  POST /translate-page
│  sources  (registry → adapters)           │
│  db       (SQLAlchemy async)              │
└───────────────┬───────────────────────────┘
                │ plugin contract
                ▼
┌───────────────────────────────────────────┐
│  SOURCES — адаптеры (плагины)             │
│  builtin: mangadex, local_folder          │
│  plugins/: добавляет пользователь          │
└───────────────────────────────────────────┘

┌───────────────────────────────────────────┐
│  TRANSLATOR — FastAPI :8100               │
│  pipeline: detect → ocr → translate →     │
│            render → cache                 │
└───────────────────────────────────────────┘
```

Почему так, а не «всё в клиенте»:

| Решение | Причина |
|---|---|
| Перевод на отдельном воркере | torch + веса YOLO + OCR-модели — это гигабайты; телефон их не тянет, а десктоп не должен блокировать UI. Воркер можно держать на машине с GPU. |
| Бэкенд отдельно от воркера | Разные профили нагрузки и жизненный цикл: каталог должен отвечать за миллисекунды, перевод — за секунды. Воркер можно выключить, приложение продолжит работать в режиме «только оригинал». |
| Источники как плагины | Юридическая развязка: в поставке нет ни одного третьестороннего сайта. Пользователь подключает то, что считает нужным. |
| Одна кодовая база Flutter | Android и Desktop получают функциональность одновременно; адаптивность решается `LayoutBuilder`, а не отдельным UI-проектом. |

---

## 2. Слой источников (plugin API)

### 2.1 Контракт адаптера

```python
class SourceAdapter(ABC):
    id: str                    # "mangadex" — префикс глобального id
    name: str                  # "MangaDex"
    version: str
    languages: list[str]       # ["ja", "ko", "zh", "en"]
    content_types: list[str]   # ["manga", "manhwa", "manhua"]
    requires_config: bool
    config_schema: dict        # JSON Schema для UI
    legal_note: str            # показывается пользователю в экране «Источники»

    async def search(self, query: SearchQuery) -> SearchResult: ...
    async def get_title(self, native_id: str) -> RawTitle: ...
    async def get_chapters(self, native_id: str) -> list[RawChapter]: ...
    async def get_pages(self, chapter_id: str) -> list[RawPage]: ...
    async def health(self) -> SourceHealth: ...
```

Адаптер **не знает** ни про HTTP-слой, ни про БД, ни про клиента — он возвращает
плоские dataclass-модели (`RawTitle`, `RawChapter`, `RawPage`), а бэкенд нормализует их
в `TitleCard`/`Chapter`/`Page` из [`API.md`](API.md).

### 2.2 Загрузка плагинов

`SourceRegistry.discover()`:

1. Импортирует `app.sources.builtin.*` (в поставке — `mangadex`, `local_folder`).
2. Сканирует `app/sources/plugins/*.py` (кроме `_*` и `*.example`) через `importlib.util.spec_from_file_location` в **изолированном namespace**.
3. Собирает модули, где есть `SOURCES = [AdapterClass, ...]` или подклассы `SourceAdapter`.
4. Битый плагин → запись в лог + пропуск, старт сервиса не падает.
5. `POST /sources/reload` повторяет шаги 2–3 без рестарта процесса.

Изоляция намеренно «мягкая» (тот же процесс): плагин — это доверенный код, который
пользователь поставил сам. Настоящая песочница здесь создала бы ложное чувство
безопасности и сломала бы асинхронный event loop.

### 2.3 Отказоустойчивость

* **Таймаут** на каждый вызов адаптера (`MANGAFLOW_SOURCE_TIMEOUT`, по умолчанию 20 с).
* **Circuit breaker**: после N подряд ошибок источник помечается «открытым» на
  `MANGAFLOW_SOURCE_BREAKER_SECONDS`; API отвечает `503` с понятным `detail`, не дожидаясь таймаута.
* **Кэш метаданных**: `cached_titles` / `cached_chapters` в БД, TTL по `MANGAFLOW_CACHE_TTL_SECONDS`.
  Клиент получает мгновенный ответ и параллельно идёт обновление (stale-while-revalidate).
* **Частичный отказ**: если один из нескольких источников упал, `/catalog` агрегирует
  остальные и помечает упавший в `warnings` — каталог не становится пустым.

---

## 3. Бэкенд

### 3.1 Слои

```
api/v1/*.py      тонкие роутеры: валидация (pydantic) → сервис → схема ответа
services/*.py    кэш, прокси изображений, клиент воркера, справочники
sources/*.py     реестр + адаптеры
db/*.py          модели и сессии SQLAlchemy 2.0 async
core/*.py        конфиг, логирование, rate limit, токены, глобальные id
schemas/*.py     pydantic-схемы (совпадают с docs/API.md)
```

Правило: роутер не содержит бизнес-логики и не ходит в сеть напрямую.

### 3.2 Глобальные идентификаторы

Любой id — это `"<source_id>:<native_id>"`, например
`mangadex:80145cd2-6f4e-4f5a-9a1e-2f1a6a3f9d10`. Клиент передаёт его обратно
как есть (URL-encoded). Это позволяет:

* не хранить в БД отображение «наши id ↔ id источника» для каталога;
* смешивать источники в одной выдаче без коллизий;
* оставаться читаемым при отладке.

Для локальных сущностей (история, избранное) в БД хранится **только** этот глобальный id
плюс снапшот метаданных.

### 3.3 Прокси изображений и SSRF

`GET /image?url=…` нужен потому, что многие CDN отдают картинки только с правильным
`Referer` и не имеют CORS. Прокси:

1. Проверяет схему (`http`/`https`).
2. Резолвит хост и отвергает loopback/private/link-local/reserved, если не выставлен
   `MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS=true` (нужен для docker-compose с локальным источником).
3. Ходит с таймаутом, ограничением размера ответа и белым списком content-type.
4. Кэширует на диск по `sha256(url + width)`, при `w=` пережимает в WebP (Pillow).

Это закрывает и приватность (клиент не светит свой IP источникам напрямую), и
классический SSRF через параметр `url`.

### 3.4 Rate limiting

Токен-бакет в памяти процесса, ключ — IP клиента, `MANGAFLOW_RATE_LIMIT_PER_MINUTE`.
Ответ `429` с `Retry-After`. Для одного пользователя self-hosted этого достаточно; при
горизонтальном масштабировании бакет переносится в Redis (точка расширения — `core/ratelimit.py`).

### 3.5 Схема БД

```
profiles(id, device_id UNIQUE, nickname, created_at, last_seen_at)
favorites(profile_id, title_id, snapshot JSON, created_at)          PK(profile_id, title_id)
history(profile_id, title_id, chapter_id, page, pages_count,
        title_name, cover_url, chapter_number, updated_at)          PK(profile_id, title_id)
bookmarks(profile_id, chapter_id, snapshot JSON, created_at)        PK(profile_id, chapter_id)
downloads(profile_id, chapter_id, title_id, title_name,
          chapter_number, pages_count, cached_at)                   PK(profile_id, chapter_id)
cached_titles(source_id, native_id, payload JSON, fetched_at)       PK(source_id, native_id)
cached_chapters(source_id, chapter_id, payload JSON, fetched_at)    PK(source_id, chapter_id)
translation_cache(page_hash, page_url, engine, source_lang,
                  target_lang, blocks JSON, bytes INT, created_at)  PK(page_hash)
settings(profile_id, key, value)                                    PK(profile_id, key)
source_configs(source_id, enabled, config JSON, updated_at)         PK(source_id)
```

`snapshot JSON` (а не FK на каталог) — сознательный выбор: каталог живёт в источниках и
может быть недоступен, а библиотека должна открываться офлайн.

SQLite по умолчанию (`sqlite+aiosqlite`), PostgreSQL — сменой `MANGAFLOW_DATABASE_URL`.
Схема создаётся на старте (`init_db()`); для продакшена заготовлено место под Alembic.

### 3.6 Логирование

* JSON-строки, уровень из `MANGAFLOW_LOG_LEVEL`.
* Фильтр редактирования: заголовок `Authorization`, query-параметры
  `api_key|key|token|password|secret`, тела с ключами. Upstream-URL логируются **только хостом**.
* Персональные данные: `device_id` — не логируется целиком; `nickname` — не логируется.

---

## 4. Воркер перевода

### 4.1 Пайплайн

```
URL/файл ─▶ imaging.decode ─▶ detect (YOLOv8 | lite-CV) ─▶ ocr (manga-ocr | paddle | tesseract | stub)
                                                              │
                                                     languages.detect(script)
                                                              ▼
                          render ◀─ translate (yandex|google|libre|ollama|echo)
                       (erase+typeset)         батчами, с глоссарием страницы
                              │
                              ▼
                   cache: sha256(image)+langs+engine ─▶ PNG + JSON блоков
```

Каждая стадия **деградирует, а не падает**:

| Стадия | Полный режим | Lite-режим (без ML) |
|---|---|---|
| detect | ultralytics YOLOv8 | NumPy/Pillow: бинаризация → связные компоненты → фильтры по площади/заполнению → слияние боксов |
| ocr | manga-ocr (ja), PaddleOCR (zh/ko), Tesseract | заглушка + `warning`, страница всё равно отдаётся |
| translate | Yandex / Google / LibreTranslate / Ollama | `echo` — офлайн-пасс, работает без ключей и сети |
| render | всегда доступен (Pillow) | то же |

Благодаря этому `pip install -r requirements.txt` (лёгкий набор) даёт **работающий**
сервис для отладки, а `requirements-full.txt` включает качество.

### 4.2 Рендер: почему это самая сложная часть

Требования, определяющие алгоритм:

1. **Затереть оригинал, не испортив рисунок.** Маска из полигона блока, размытие границ,
   заливка доминирующим цветом фона, сэмплированным по периметру маски. Для сложных
   фонов — режим `overlay` (полупрозрачная плашка), который всегда безопасен.
2. **Подогнать текст под пузырь.** Бинарный поиск максимального кегля, при котором
   `ImageDraw.textbbox` укладывается в `bbox` минус паддинг; жадный перенос по словам с
   переносом длинных слов по слогам/дефису; вертикальное центрирование.
3. **Кириллица.** Шрифт обязателен; `MANGAFLOW_FONT_PATH` → Noto Sans / DejaVu Sans.
   Отсутствие шрифта — внятная ошибка на старте, а не «квадратики» на странице.
4. **Повёрнутый текст.** Рендер на прозрачном слое с обратным поворотом.

### 4.3 Кэш

Ключ: `sha256(байты изображения ‖ source_lang ‖ target_lang ‖ engine ‖ render_mode)`.
Хранятся и PNG, и JSON блоков — поэтому повторный запрос отвечает мгновенно и без OCR.
TTL и LRU-эвикция по суммарному размеру. Клиент дополнительно держит
`page_url → page_hash`, чтобы вообще не дёргать воркер повторно.

---

## 5. Клиент

См. [`CLIENT_SPEC.md`](CLIENT_SPEC.md). Ключевые архитектурные решения:

* **Offline-first.** Hive-боксы — источник истины для библиотеки; сеть лишь обновляет кэш.
  Библиотека и скачанные главы работают без бэкенда.
* **Riverpod без кодогенерации.** Проект собирается после `flutter pub get`; никакого
  `build_runner` в CI, что резко снижает хрупкость сборки.
* **Один экран — три состояния.** `skeleton → data | error(retry)`, плюс честный `empty`.
* **Адаптивность через breakpoint 900 px**, а не через отдельные сборки: `NavigationBar`
  снизу на телефоне, расширенный `NavigationRail` + левая панель фильтров на десктопе.
* **Читалка — центр продукта.** Два режима (страничный / вебтун), предзагрузка ±N страниц,
  сохранение прогресса локально и (debounce 2 с) на бэкенд, переключение «Оригинал/Перевод»
  с кэшем `page_url → page_hash`.

---

## 6. Поток: «пользователь нажал Перевести»

```
ReaderScreen
  └─ TranslateRepository.translate(pageUrl)
       ├─ LocalStore.cacheIndex[pageUrl]  ── есть ─▶ отдаём кэшированный image_url
       └─ POST /api/v1/translate {page_url, target_lang:"ru"}
            └─ backend services.translator_client
                 └─ POST :8100/translate-page {image_url, target_lang}
                      ├─ cache.get(hash) ── hit ─▶ PNG + JSON блоков
                      └─ pipeline: detect → ocr → translate → render → cache.put
                 ◀─ {page_hash, cached, blocks, image_base64}
            ├─ сохраняем PNG в файловый кэш бэкенда
            └─ ◀─ {page_hash, cached, blocks, image_url:"/api/v1/translate/<hash>"}
       ├─ LocalStore.cacheIndex[pageUrl] = page_hash
       └─ UI: AnimatedSwitcher → translated image, доступен переключатель «Оригинал»
```

Точки отказа и поведение: воркер недоступен → `503`, клиент показывает SnackBar с
«Повторить» и **оставляет оригинал**; страница не скачалась → `502`; таймаут прокси → повтор
из клиента (exponential backoff, 2 попытки).

---

## 7. Развёртывание

| Сценарий | Как |
|---|---|
| Локально, всё на одной машине (типовой) | `backend` :8000 + `translator` :8100 + клиент, `baseUrl=http://127.0.0.1:8000` |
| Android-телефон + ПК | клиент указывает `http://<IP ПК>:8000` в настройках; нужен доступ в локальной сети и `usesCleartextTraffic` (уже включён) |
| Android-эмулятор | `http://10.0.2.2:8000` (значение по умолчанию) |
| Docker | `docker compose up` — `backend` + `translator` + `postgres` (+ опционально `libretranslate`) |
| Воркер на GPU-машине | `MANGAFLOW_TRANSLATOR_URL=http://gpu-host:8100` в `.env` бэкенда |

---

## 8. Границы и компромиссы

* **Плагины в том же процессе** — доверие к коду пользователя. Изоляция не делается сознательно.
* **Rate limit в памяти** — при нескольких репликах бэкенда нужен Redis.
* **SQLite по умолчанию** — последовательные записи; для одного пользователя этого хватает,
  для многопользовательского self-hosted — PostgreSQL в compose.
* **Перевод изображений синхронный** (в пределах запроса). Батч обрабатывается с ограниченной
  конкурентностью; очередь задач (Celery/ARQ) — очевидная точка роста, поле `job_id` в контракте уже зарезервировано.
* **Lite-детектор пузырей** уступает YOLOv8 на сложных страницах — это осознанный размен
  «работает без GPU» против «максимальное качество».
