# MangaFlow — источники и плагины

Источник (source adapter) — это Python-модуль, который умеет четыре вещи:
`search()`, `get_title()`, `get_chapters()`, `get_pages()`. Больше от него ничего не
требуется: кэширование, нормализация, проксирование изображений и rate limiting — задача
бэкенда.

> ⚠️ **Ответственность.** MangaFlow не поставляет ни каталога, ни контента, ни ссылок на
> ресурсы. Источники подключаете вы. Убедитесь, что использование выбранного источника не
> нарушает его условия и применимое законодательство. См. [`LEGAL.md`](LEGAL.md).

---

## 1. Куда класть плагин

```
backend/app/sources/plugins/
├── README.md                      # краткая памятка
├── example_source.py.example      # шаблон, НЕ загружается (суффикс .example)
├── my_source.py                   # ← ваш плагин (в .gitignore)
└── my_source.py.example           # ← версионируемая копия без секретов
```

`.gitignore` исключает `plugins/*.py`, поэтому рабочие плагины не попадут в публичный форк.

После копирования файла:

```bash
curl -X POST http://127.0.0.1:8000/api/v1/sources/reload
curl http://127.0.0.1:8000/api/v1/sources
```

Перезапуск бэкенда не нужен — реестр перечитывает каталог. Битый плагин логируется и
пропускается, остальные продолжают работать.

---

## 2. Контракт адаптера

```python
from app.sources.base import SourceAdapter, SourceHealth
from app.sources.models import (
    RawTitle, RawChapter, RawPage, SearchQuery, SearchResult,
)

class MySource(SourceAdapter):
    id = "mysource"                    # префикс глобального id: "mysource:<native_id>"
    name = "My Source"
    version = "1.0.0"
    homepage = "https://example.org"
    languages = ["ja", "ko"]
    content_types = ["manga", "manhwa"]
    requires_config = False
    config_schema = {}                 # JSON Schema; UI построит форму автоматически
    legal_note = "Пользовательский источник. Используйте на свой риск."

    async def search(self, query: SearchQuery) -> SearchResult: ...
    async def get_title(self, native_id: str) -> RawTitle: ...
    async def get_chapters(self, native_id: str) -> list[RawChapter]: ...
    async def get_pages(self, chapter_id: str) -> list[RawPage]: ...
    async def health(self) -> SourceHealth: ...

SOURCES = [MySource]                   # реестр ищет именно это имя
```

Полный рабочий шаблон — `backend/app/sources/plugins/example_source.py.example`
(с комментариями на русском: пагинация, ретраи, разбор HTML, конфигурация).

### Модели

```python
@dataclass(slots=True)
class SearchQuery:
    q: str | None = None
    genres: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    content_type: str | None = None      # manga | manhwa | manhua
    status: str | None = None            # ongoing | completed | hiatus | dropped
    year_from: int | None = None
    year_to: int | None = None
    original_language: str | None = None
    sort: str = "popular"                # popular | latest | rating | title | chapters
    page: int = 1
    page_size: int = 24

@dataclass(slots=True)
class RawTitle:
    native_id: str
    title: str
    alt_titles: list[str] = field(default_factory=list)
    cover_url: str | None = None
    description: str | None = None
    content_type: str = "manga"          # нормализуется бэкендом
    status: str = "unknown"
    year: int | None = None
    original_language: str = "ja"
    rating: float | None = None
    genres: list[str] = field(default_factory=list)   # id из app/data/genres.json
    tags: list[str] = field(default_factory=list)
    authors: list[str] = field(default_factory=list)
    artists: list[str] = field(default_factory=list)
    chapters_count: int | None = None
    updated_at: datetime | None = None
    source_url: str | None = None

@dataclass(slots=True)
class RawChapter:
    native_id: str
    title_id: str                        # native id тайтла
    number: float | None = None
    volume: int | None = None
    title: str | None = None
    language: str = "ru"
    pages_count: int | None = None
    published_at: datetime | None = None
    uploader: str | None = None

@dataclass(slots=True)
class RawPage:
    index: int
    url: str
    width: int | None = None
    height: int | None = None
```

### Правила

1. **Только `async`.** Сеть — `httpx.AsyncClient`, разбор HTML — `lxml`/`selectolax`,
   никаких `requests` и `time.sleep`.
2. **`native_id` стабилен.** Он попадает в глобальный id, избранное и историю пользователя.
   Меняете схему id — ломаете библиотеки пользователей.
3. **Никаких исключений наружу.** Бросайте `SourceError` (бэкенд превратит её в `502`);
   необработанное исключение тоже поймается, но потеряет контекст.
4. **Уважайте источник.** Не более `concurrency` одновременных запросов, разумная задержка,
   свой `User-Agent`. Реестр ведёт учёт ошибок и открывает circuit breaker.
5. **Не логируйте токены.** Фильтр логирования вырежет известные ключи, но не полагайтесь
   только на него.
6. **`legal_note` обязателен** — он виден пользователю в экране «Источники».

---

## 3. Конфигурация адаптера

Если `requires_config = True`, опишите `config_schema` — UI построит форму:

```python
requires_config = True
config_schema = {
    "type": "object",
    "required": ["base_url"],
    "properties": {
        "base_url": {"type": "string", "title": "Адрес источника", "format": "uri"},
        "api_key":  {"type": "string", "title": "API-ключ", "x-secret": True},
        "mirror":   {"type": "boolean", "title": "Использовать зеркало", "default": False},
    },
}
```

Пользователь сохраняет значения через `POST /sources/{id}/config`; адаптер получает их в
`self.config` и через `await self.load_config()`.

`x-secret: true` — поле маскируется в UI и **никогда** не возвращается в `GET /sources`.

---

## 4. Готовые библиотеки-парсеры

Не обязательно писать адаптер с нуля. Удобные обёртки (подключаются как зависимости
**вашего** плагина, не входят в поставку):

| Библиотека | Что даёт | Замечание |
|---|---|---|
| `kotatsu-parsers` | десятки источников на Kotlin/JVM | требует JVM-мост; проще вынести в отдельный микросервис и обращаться к нему из адаптера |
| `nyora` | агрегатор японских/корейских источников | Python-обёртка, проверяйте актуальность |
| MangaDex API | официальный REST/JSON | уже реализован как `mangadex` |
| ComicGUISpider | китайские платформы (спайдер) | только для личного использования; проверяйте условия конкретной платформы |
| `manga-py` | загрузка глав из поддерживаемых источников | удобно вызывать как подпроцесс |

Пример адаптера-обёртки вокруг `manga-py`:

```python
import asyncio, json, sys
from app.sources.base import SourceAdapter
from app.sources.models import RawPage

class MangaPySource(SourceAdapter):
    id, name, version = "mangapy", "manga-py bridge", "1.0.0"
    languages, content_types = ["ja", "ko", "zh"], ["manga", "manhwa", "manhua"]
    legal_note = "Мост к manga-py. Ответственность за источник — на пользователе."

    async def get_pages(self, chapter_id: str) -> list[RawPage]:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "mangapy", "--json", chapter_id,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, _ = await proc.communicate()
        data = json.loads(out)
        return [RawPage(index=i, url=u) for i, u in enumerate(data["pages"])]
```

Внешние инструменты запускайте **подпроцессом в отдельном сервисе**: бэкенд асинхронный,
и блокирующая JVM/Python-нагрузка в том же процессе убьёт его пропускную способность.

---

## 5. Юридический чек-лист перед добавлением источника

- [ ] Источник имеет публичный API или явно разрешает автоматический доступ.
- [ ] Условия использования не запрещают агрегацию/кэширование.
- [ ] Контент не является платным и не защищён DRM (обход — не делаем).
- [ ] Я не распространяю каталог источников вместе с приложением.
- [ ] Я не публикую собранные сборки как сервис для третьих лиц.
- [ ] `legal_note` заполнен и честно описывает ситуацию.

---

## 6. Отладка

```bash
# Список источников и их состояние
curl -s http://127.0.0.1:8000/api/v1/sources | jq

# Проверка одного источника
curl -s -X POST http://127.0.0.1:8000/api/v1/sources/mysource/check | jq

# Перезагрузка плагинов без рестарта
curl -s -X POST http://127.0.0.1:8000/api/v1/sources/reload | jq

# Поиск только по одному источнику
curl -s "http://127.0.0.1:8000/api/v1/catalog?source=mysource&q=test&page_size=3" | jq

# Логи загрузчика плагинов
MANGAFLOW_LOG_LEVEL=DEBUG python run.py 2>&1 | grep -i source
```

Типовые ошибки:

| Ошибка | Причина |
|---|---|
| `source not found` после `reload` | модуль не определяет `SOURCES` и не содержит подкласса `SourceAdapter` |
| Плагин не найден | файл назван `*.py.example` (суффикс `.example` исключает загрузку) |
| `409 source requires configuration` | `requires_config = True`, но `POST /sources/{id}/config` не вызван |
| `503 circuit breaker open` | источник отдавал ошибки; подождите `MANGAFLOW_SOURCE_BREAKER_SECONDS` или вызовите `/check` |
| Пустой каталог при рабочем источнике | источники применяют фильтры по-разному; попробуйте без `type`/`status` |
