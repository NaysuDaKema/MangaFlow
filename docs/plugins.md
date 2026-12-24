# Плагины: песочница, манифест, жизненный цикл

Источник правды по контракту — [`CONTRACTS.md`](CONTRACTS.md) §3–§5, §8 и
[`DECISIONS.md`](DECISIONS.md) D-01, D-02, D-16. Этот документ описывает реализацию
plugin host: что именно запускается, как ограничивается и как подключается к бэкенду.

---

## 1. Модель угроз и граница изоляции

Плагин — **недоверенный код третьей стороны**. Граница изоляции ровно одна: **WASM**
(`wasmtime`, линейная память модуля). JavaScript не является отдельной границей —
QuickJS компилируется в WASM и исполняется внутри той же песочницы (D-01).

| Что запрещено | Как обеспечено |
|---|---|
| Исполнение кода плагина в процессе Python | плагин — это `.wasm`-модуль; хост вызывает только `mf_call` |
| `flutter_js`, PyMiniRacer, `quickjs` (Python-пакет) | не входят в зависимости; JS идёт только через QuickJS-in-WASM |
| Доступ к файлам, процессу, таймерам | в линкере объявлены **только** функции `mangaflow`; модуль с любым другим импортом отклоняется до запуска |
| Прямой выход в сеть | единственный путь — `mangaflow.fetch` → `NetworkProxy` |
| Бесконечный CPU / память | fuel, epoch interruption, `StoreLimits` |
| Подмена кода после установки | `sha256` модуля сверяется при `install`, при каждом `enable` и при загрузке в реестр |

D-02: plugin host живёт только на бэкенде; клиент получает нормализованные данные и
никогда не исполняет плагины.

---

## 2. Структура кода

```
backend/app/plugin_host/
  __init__.py        публичные экспорты
  config.py          лимиты из MANGAFLOW_PLUGIN_* (§4.4, §7)
  errors.py          иерархия ошибок с HTTP-кодами из CONTRACTS §0
  semver.py          разбор/сравнение semver
  manifest.py        валидатор manifest.json (§4.1)
  sandbox.py         wasmtime: ABI §4.2/§4.3, лимиты §4.4, пул инстансов
  js_runtime.py      QuickJS-in-WASM: загрузка рантайма, статические проверки JS
  proxy.py           host.fetch: allowedDomains, rate limit, таймаут, 8 MiB, redirects
  ratelimit.py       token bucket на плагин
  audit.py           plugin_audit, редакция секретов
  metrics.py         счётчики Prometheus
  store.py           plugins / plugin_configs / plugin_audit / secrets
  lifecycle.py       validate/install/enable/disable/update/uninstall
  executor.py        песочница + мост к event loop + деградация + аудит
  registry.py        PluginRegistry.load_enabled() -> list[SourceAdapter]

backend/app/api/v1/plugins.py     эндпоинты §1.8
backend/tests/test_plugin_*.py    тесты (манифест, прокси, песочница, lifecycle, API)
plugins/example_wasm/             пример на WASM (сборка без тулчейна)
plugins/example_js/               пример на JS (QuickJS-in-WASM)
```

---

## 3. ABI песочницы

### Экспорт модуля (§4.2)

```wasm
mf_alloc(len: i32) -> i32              ;; выделить буфер
mf_free(ptr: i32, len: i32)            ;; освободить
mf_call(req_ptr: i32, req_len: i32) -> i32   ;; 0 = ошибка, иначе ptr результата
mf_result_len() -> i32                 ;; длина результата
memory                                 ;; линейная память
```

Запрос — компактный UTF-8 JSON:

```json
{"method":"search","params":{"query":"dune","page":1},"apiVersion":"1.0","pluginId":"example"}
```

`method` ∈ `search | getTitle | getChapters | getPages | latest | newTitles | manifest |
health`. Ответ: `{"ok":true,"data":{...}}` либо
`{"ok":false,"error":{"code":"...","message":"...","retryable":true}}`.

### Импорт модуля `mangaflow` (§4.3)

| Функция | Назначение |
|---|---|
| `fetch(method_ptr, method_len, url_ptr, url_len, opts_ptr, opts_len) -> i32` | единственный путь в сеть; возвращает `{"status","headers","body"}` или `{"error":{...}}` |
| `log(level, ptr, len)` | запись в журнал (значение редактируется при аудите) |
| `now_ms() -> i64` | время хоста |
| `random(ptr, len)` | `os.urandom` |
| `cache_get(key_ptr, key_len) -> i32` | кэш плагина (TTL 1 ч, 512 записей) |
| `cache_set(key_ptr, key_len, val_ptr, val_len)` | запись в кэш |
| `config_get(key_ptr, key_len) -> i32` | значение из `plugin_configs` (секреты плагина доступны самому плагину) |
| `sleep_ms(ms)` | пауза, не выходящая за бюджет вызова |

Дополнительно для рантайма QuickJS объявлен модуль `mangaflow_env` с
`api_version() -> i32` (=100 для контракта 1.0). Обычный плагин, импортирующий его,
отклоняется валидатором импортов.

### Политика отказов

| Ситуация | Поведение |
|---|---|
| `host.fetch` на домен вне `allowedDomains` | исключение → вызов падает с `403 forbidden`, запрос **не уходит** (проверка до транспорта) |
| `host.fetch` при исчерпанном rate limit | `429 rate_limited`, запрос не уходит, плагин → `degraded` |
| таймаут/5xx/обрыв в `host.fetch` | плагину возвращается `{"error":{...}}`, чтобы он мог обработать ситуацию |
| trap / OOM / fuel / время | вызов падает с `502/503`, инстанс уничтожается, плагин → `degraded` |
| нарушение ABI (нет экспорта, чужой импорт, невалидный JSON) | `400 bad_request`, модуль не запускается |

---

## 4. Лимиты (§4.4)

| Лимит | По умолчанию | Env |
|---|---|---|
| Память на инстанс | 64 MiB (`StoreLimits`) | `MANGAFLOW_PLUGIN_MEMORY_MB` |
| CPU (fuel) на вызов | 500 млн | `MANGAFLOW_PLUGIN_FUEL` |
| Время вызова | 10 с (epoch interruption, тик = timeout/20) | `MANGAFLOW_PLUGIN_TIMEOUT_SECONDS` |
| Запросов в сеть / мин / плагин | 60 (token bucket, burst = rpm/4) | `MANGAFLOW_PLUGIN_RPM` |
| Размер ответа `fetch` | 8 MiB | `MANGAFLOW_PLUGIN_MAX_RESPONSE_BYTES` |
| Размер ответа `mf_call` | 4 MiB | `MANGAFLOW_PLUGIN_MAX_CALL_BYTES` |
| Параллельных инстансов на плагин | 4 | `MANGAFLOW_PLUGIN_POOL_SIZE` |
| Размер запроса `fetch` | 1 MiB (константа) | — |
| Размер манифеста | 32 KiB (константа) | — |
| Подписанная установка | обязательна | `MANGAFLOW_PLUGIN_ALLOW_UNSIGNED` |
| Артефакт QuickJS-in-WASM | не входит в поставку | `MANGAFLOW_PLUGIN_QUICKJS_WASM` |
| Хост-прокси для `fetch` | нет | `MANGAFLOW_PLUGIN_PROXY_URL` |
| Максимум редиректов | 5 | `MANGAFLOW_PLUGIN_MAX_REDIRECTS` |

Превышение лимита памяти/CPU/времени/частоты помечает плагин `degraded`: дальнейшие
вызовы отвечают `503 plugin_degraded` до повторного `enable` (или `update`), при этом
**остальные плагины и бэкенд продолжают работать**.

---

## 5. Жизненный цикл

```
install ──► installed ──enable──► enabled ──disable──► disabled
                  ▲                  │                     │
                  │                  └──сбой/OOM/лимит──► degraded
                  └──────── update (semver ↑) ─────────────┘
```

* `POST /plugins/install` — валидация манифеста (включая `apiVersion` и
  `allowedDomains`), сверка `integrityHash`, запись `manifest.json` + модуля в
  `MANGAFLOW_PLUGINS_DIR/<id>/`. Несовпадение — `409 integrity_mismatch`, на диск не
  пишется ничего.
* `POST /plugins/{id}/enable` — повторная сверка хэша **файла на диске**; при
  несовпадении — `409`, плагин остаётся выключенным. Health-probe не влияет на
  статус (плагин без `health` не считается сломанным), но пишется в аудит.
* `POST /plugins/{id}/update` — только строго больший semver; хэш нового модуля
  сверяется, старый модуль заменяется, executor пересобирается.
* `DELETE /plugins/{id}` — закрытие инстансов, удаление каталога (с проверкой, что
  путь внутри `MANGAFLOW_PLUGINS_DIR`) и записей.
* `POST /plugins/reload` — перечитать включённые плагины; хэш модуля проверяется
  заново, поэтому подмена файла после установки не активируется.

---

## 6. Мост к бэкенду

```python
from app.plugin_host import PluginRegistry, PluginManager

manager = PluginManager()                     # store/proxy/audit подставляются
registry = PluginRegistry(manager=manager)
adapters: list[SourceAdapter] = await registry.load_enabled()
await registry.register_into(app.state.registry)   # появляются в GET /sources
```

`SandboxSourceAdapter` реализует §3: `search`, `get_title`, `get_chapters`, `get_pages`,
`latest`, `new_titles`, `health`, `aclose`, а также `external_ids` (нужны дедупликации
D-07) в типе `PluginTitle`. Плагин, который не загрузился (нет файла, нарушен ABI, нет
QuickJS-рантайма), **пропускается** с записью в аудит — `load_enabled()` не падает
из-за одного сломанного плагина.

Приложение обвязывается в `create_app`:

```python
manager = PluginManager(settings=plugin_settings, plugins_dir=plugin_settings.plugins_path())
registry = PluginRegistry(manager=manager, app_settings=config)
await registry.load_enabled()
app.state.plugin_manager, app.state.plugin_registry = manager, registry
```

`app/api/v1/router.py` подключает роутер опционально (try/except ImportError), поэтому
отсутствие плагинов не мешает старту.

---

## 7. Секреты

* `POST /plugins/{id}/config` с `secretKeys: [...]` (или ключом, похожим на секрет:
  `token`, `secret`, `password`, `cookie`, `authorization`, `api_key`, ...) пишет
  значение в `secrets` (`scope = "plugin:<id>"`), а не в `plugin_configs`.
* `GET /plugins/{id}/config` возвращает только не-секретные значения; секретные ключи
  перечислены с `is_secret: true` и без `value`.
* Журнал `plugin_audit` редактирует значения секретных ключей и **никогда** не пишет
  тела запросов/ответов.
* Сам плагин читает свои секреты через `mangaflow.config.get(...)` — иначе
  авторизованные источники были бы невозможны.

Секреты не попадают в `/sync/*`, экспорт и метрики (инвариант 1 §8).

---

## 8. Наблюдаемость

* `plugin_audit` — метод, домен, HTTP-статус, длительность, fuel, пик памяти, байты,
  код ошибки. Один ряд на вызов плагина и один на каждый `host.fetch`.
  Свободного текстового поля в таблице нет (§5 заморожен), поэтому короткий текст
  (для строк без машинного кода) кладётся в `error_code` — обрезанный до 64 символов, —
  а полная строка пишется в структурный лог процесса. `GET /plugins/{id}/audit` для
  строк из БД возвращает `detail: null`.
* Метрики: `mangaflow_plugin_calls_total`, `..._errors_total{code}`,
  `..._degraded_total`, `..._network_requests_total`, `..._fuel_used_total`.
* `GET /plugins/{id}/audit` — журнал; `GET /plugins/{id}` — карточка + хвост журнала.

### 8.1. Схема БД: один источник правды

Таблицы `plugins`, `plugin_configs`, `plugin_audit`, `secrets` принадлежат бэкенду
(`app/db/models_v2.py` + миграция Alembic); plugin host их **не создаёт и не изменяет**.
`SqlPluginStore` держит только *ожидаемый* набор колонок (`EXPECTED_SCHEMA`) и сверяет
его с живой базой:

* `await store.verify_schema()` — явная проверка; при расхождении бросает
  `PluginSchemaMismatchError` (`500 plugin_schema_mismatch`) со списком отсутствующих и
  лишних колонок и подсказкой `alembic upgrade head`;
* та же проверка выполняется лениво при первом обращении к store, поэтому расхождение
  нельзя незаметно «переждать»: первая же запись аудита падает с внятным кодом;
* `ensure_schema()` сохранён как устаревший синоним `verify_schema()` — он больше ничего
  не создаёт;
* соответствие `EXPECTED_SCHEMA` ORM-метаданным закреплено тестом
  `test_expected_schema_matches_the_backend_orm_metadata` (и регрессом F-7 в
  `backend/tests/test_plugin_store.py`, где схема строится схемой бэкенда, а не своей).

---

## 9. Разработка плагина

```bash
# WASM: сборка примера без тулчейна (только wasmtime)
python plugins/example_wasm/build.py
python plugins/example_wasm/build.py --hash      # обновить integrityHash в манифесте

# JS: сборки нет, но нужен артефакт QuickJS-in-WASM
python plugins/example_js/build.py --check
export MANGAFLOW_PLUGIN_QUICKJS_WASM=/path/to/quickjs.wasm

# установка
curl -X POST http://localhost:8000/api/v1/plugins/install \
  -F manifest=@plugins/example_wasm/manifest.json \
  -F module=@plugins/example_wasm/module.wasm
curl -X POST http://localhost:8000/api/v1/plugins/example_wasm/enable
```

**Любая пересборка модуля меняет его байты** → `integrityHash` в манифесте нужно
обновить, иначе установка (и включение) законно откажет с `409 integrity_mismatch`.

---

## 10. Тесты

```bash
cd backend
pytest tests/test_plugin_*.py -q
python -m compileall -q app
ruff check app/plugin_host app/api/v1/plugins.py tests/test_plugin_*.py
```

Что покрыто: несовместимый `apiVersion` (409), подмена хэша (409, ничего не
устанавливается и не включается), `fetch` вне `allowedDomains` (403 + проверка
**мок-транспортом**, что запрос не ушёл), падение плагина при живом соседе, OOM с
`degraded`, прерывание CPU-цикла по fuel/epoch, 1000 вызовов без роста RSS,
недоступность секретов через API и аудит, а также сборка/запуск обоих примеров.

Отдельно (`tests/test_plugin_store.py`): CRUD поверх **схемы бэкенда**, совпадение
`EXPECTED_SCHEMA` с ORM-метаданными, отказ на расходящейся схеме и регресс F-7 —
аудит-строка с текстом вставляется в `plugin_audit` без колонки `detail`.

Что **не** проверяется автоматически: реальный артефакт QuickJS-in-WASM (в поставке
его нет — используется контрактный стаб), сеть с настоящими сайтами (запрещено),
PostgreSQL-вариант `SqlPluginStore` (нет сервера БД в тестовом окружении; отличается
только `CAST(:x AS JSONB)` и introspection через `information_schema`).
