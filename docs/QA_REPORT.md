# MangaFlow — QA_REPORT.md

Отчёт QA-агента (фаза 4, ворота G4). Основание: [`ORCHESTRATION.md`](ORCHESTRATION.md) §4–5,
[`CONTRACTS.md`](CONTRACTS.md) §1, §5, §8, [`DECISIONS.md`](DECISIONS.md), [`BUILD.md`](BUILD.md).

**Правила этого отчёта.** Каждое утверждение сопровождается артефактом: вывод команды, число,
путь к логу или явное «не подтверждено» с причиной. Формулировки «работает», «почти готово»,
«должно работать» не используются. Продуктовый код не изменялся: расхождения зафиксированы в §6
и возвращены оркестратору.

Окружение прогонов: Windows (рабочая копия `…\default-workspace\mangaflow`), Python 3.12 +
`backend/.venv-verify`, Python 3.12 + `translator/.venv-verify`, Flutter 3.24.5 (Dart 3.5.4).
Дата прогонов: 2026-12-24. Все внешние источники контента заменены локальными fake-источниками;
сеть не использовалась ни одним тестом (единственные адреса — `127.0.0.1` и `example.org`/
`example.invalid`, к которым обращения не выполняются).

---

## 1. Что добавлено: архитектура и структура папок

```
mangaflow/
├── .github/workflows/
│   ├── ci.yml                 ← ИЗМЕНЁН: контрактный гейт отдельным шагом, job integration,
│   │                                     job translation-golden (реюз golden.yml)
│   ├── golden.yml             ← НОВЫЙ: golden-набор перевода; PR в translator/**, реюз
│   └── release.yml            ← НОВЫЙ: релиз по тегу v*, матрица из 4 целей
├── scripts/
│   ├── analyze_gate.py        ← НОВЫЙ: гейт `flutter analyze` (error → красный, warning → аннотация)
│   ├── check_ci_workflows.py  ← НОВЫЙ: правила валидации воркфлоу (CLI + тест)
│   └── verify_golden_gate.py  ← НОВЫЙ: воспроизведение golden-гейта + негативный контроль
├── tests/integration/         ← НОВЫЙ пакет интеграционных тестов
│   ├── pytest.ini             asyncio_mode=auto (конфиг рядом с тестами, продуктовые файлы не тронуты)
│   ├── conftest.py            фикстуры: fake-источник (loopback HTTP), воркер перевода процессом,
│   │                          приложение in-process через ASGITransport, токен, БД-хелперы
│   ├── fakes.py               детерминированные fake-источники, синтетические PNG,
│   │                          сборка WASM-плагинов из WAT (wasmtime.wat2wasm), хелперы
│   ├── test_reader_translate_plugins.py   каталог→тайтл→глава→страницы; /translate→PNG→cached;
│   │                                      SSRF-отказ; установка/enable/search плагина; integrity;
│   │                                      allowedDomains
│   ├── test_updates_dedup.py              /updates/refresh и идемпотентность known_*;
│   │                                      дедупликация external_ids, title_merges, unmerge
│   ├── test_sync_roundtrip.py             push→pull, 304, conflict/resolve, отказ по секретам,
│   │                                      экспорт без таблицы secrets, импорт на другой профиль
│   ├── test_failure_isolation.py          trap-плагин не ломает соседа и бэкенд; падающий
│   │                                      источник не ломает /catalog; JS → sandbox_unavailable
│   ├── test_ci_workflows.py               статические проверки воркфлоу + сверка секретов +
│   │                                      гейт `flutter analyze` (F-5: warning не роняет билд)
│   ├── test_findings_verification.py      приёмочные проверки закрытых F-1/F-2 + фиксация F-8
│   └── evidence/                          все машинные артефакты прогонов (логи, JSON, диффы)
└── docs/QA_REPORT.md          ← этот файл
```

Три уровня проверки, без дублирования существующего:

| Уровень | Где | Что закрывает |
|---|---|---|
| Модульные тесты продукта (не мои) | `backend/tests/**` (376), `translator/tests/**` (146), `client/test/**` (187) | внутренние инварианты модулей |
| Контрактный гейт (готовый, использован как есть) | `backend/tests/test_contract_parity.py` | §1 пути эндпоинтов, §5 таблицы БД |
| Интеграционные тесты (мои) | `tests/integration/**` (25) | стыки компонентов: backend↔translator, backend↔fake-источник, backend↔песочница, update worker, dedup, sync, CI-конвейер |

---

## 2. План и статусы

| # | Шаг | Статус | Артефакт |
|---|---|---|---|
| 1 | Бриф, §4 ORCHESTRATION, §1/§5/§8 CONTRACTS, DECISIONS, BUILD, существующий CI | выполнен | этот отчёт, §3 |
| 2 | Интеграционные тесты `tests/integration/**` | выполнен | `evidence/integration_pytest.log` → `26 passed, 1 xfailed` (итерация 2) |
| 3 | Golden-тесты в CI (команда, пороги, артефакты) | выполнен | `evidence/golden_gate.json`, `.github/workflows/golden.yml` |
| 4 | Релизный воркфлоу `.github/workflows/release.yml` | выполнен | `evidence/workflow_checks.json` → все правила OK |
| 5 | Чек-лист 13 критериев | выполнен | §5 (у каждого критерия артефакт или причина отсутствия) |
| 6 | Отчёт о несоответствиях (не исправляя продуктовый код) | выполнен | §6 (F-1…F-8, штатное поведение S-1/S-2) |
| 7 | Раздел «что не проверено и почему» | выполнен | §7 |

**Итерация 1 (по замечаниям оркестратора):**

| # | Замечание | Действие | Артефакт |
|---|---|---|---|
| 1 | F-5: `ci.yml`, job `client` не может стать зелёным (`flutter analyze` фатален на warning) | исправлено: гейт `scripts/analyze_gate.py` в `ci.yml` и `release.yml` + правило и тесты против регрессии | §3.4, `evidence/flutter_analyze_gate.log` |
| 2 | Отсутствие ключа подписи в рабочей копии оформить как штатное поведение, а не несоответствие; добавить про BOM | переформулировано в S-1; добавлено про `key.properties` без BOM (S-2) | §6, «Штатное поведение» |
| 3 | P-1: формулировка не должна читаться как «гейт бесполезен» | переформулировано: гейт нашёл пропуски в итерации 1, backend-agent их закрыл, сейчас `MISSING: []` | §6, P-1 |

**Итерация 2 (по замечаниям оркестратора):**

| # | Замечание | Действие | Артефакт |
|---|---|---|---|
| 4 | Тест `test_runtime_gap_evidence.py` фиксировал дефект F-2 как норму (`assert PROBE_PLUGIN not in …`) | переписан в `tests/integration/test_findings_verification.py`: проверяет **правильное** поведение — `enable`/`reload` подключают адаптер к реестру источников | §3.1, `evidence/findings_verification.json` |
| 5 | Не хватало сквозной проверки критерия 2 | добавлен e2e: `install → enable → GET /catalog?source=<plugin>` = 200 и непустой список, **и то же после перезапуска приложения на той же БД** (персистентность) | `test_plugin_enable_makes_it_searchable_and_a_restart_keeps_it` |
| 6 | F-7 закрыт plugin-host-agent, нужен перепрогон и обновление таблицы | перепрогон: `26 passed, 1 xfailed, 0 failed`; F-1, F-2, F-3, F-4, F-7 отмечены закрытыми; статусы 2, 9, 11 подняты; найден и зафиксирован новый дефект F-8 | §5, §6, §8 |

---

## 3. Код ключевых модулей

### 3.1 Сквозной интеграционный тест: backend ↔ fake-источник ↔ воркер перевода

`tests/integration/test_reader_translate_plugins.py::test_translate_returns_a_png_and_the_second_call_is_cached`

```python
body = {"page_url": page_server.url("page1.png"), "source_lang": "ja", "target_lang": "ru"}
first = await client.post("/translate", json=body)          # → воркер (реальный процесс uvicorn)
assert first.status_code == 200 and first.json()["cached"] is False
image = await client.get(f"/translate/{first.json()['page_hash']}")
assert image.content.startswith(PNG_MAGIC)                  # PNG действительно отдан
second = await client.post("/translate", json=body)
assert second.json()["cached"] is True                      # второй вызов — из кэша
```

Цепочка целиком реальная: `httpx.ASGITransport` → приложение бэкенда → `TranslatorClient`
(настоящий HTTP) → `uvicorn worker.main:app` (отдельный процесс, отдельный venv) → CV/OCR/MT/
render → PNG → диск-кэш воркера → БД-индекс бэкенда. Локальный fake-хост страниц поднимается
`ThreadingHTTPServer` на `127.0.0.1:0` (`fakes.PageServer`), картинки — синтетические PNG,
сгенерированные Pillow. Внешние источники не используются.

Каталог/читалка (`test_catalog_title_chapter_pages_against_the_fake_source`):

```python
catalog = await client.get("/catalog", params={"source": "fakealpha", "page_size": 10})
assert [item["id"] for item in catalog.json()["items"]] == ["fakealpha:alpha-1", "fakealpha:alpha-2"]
chapters = await client.get("/titles/fakealpha:alpha-1/chapters")   # → 2 главы
chapter  = await client.get("/chapters/fakealpha:alpha-1-c2")       # → 3 страницы
```

Плагин через песочницу (`test_plugin_install_enable_and_search_through_the_sandbox`):
install манифеста (multipart) → `enable` → `POST /plugins/reload` → `register_into` (то, что делает
`app.main` на старте, — см. F-2) → `GET /catalog?source=fixture_wasm` возвращает тайтл,
который отдал WASM-модуль. Модуль собран в тесте из WebAssembly Text (`wasmtime.wat2wasm`), то есть
исполняется настоящий ABI `mf_alloc/mf_call/mf_result_len`, а не Python-заглушка.

### 3.2 Golden-job

`.github/workflows/golden.yml` (реюз: вызывается из `ci.yml` и `release.yml`, сам запускается на PR
в `translator/**`):

```yaml
- name: "Golden без ключей MT (мок — это НЕ проверка качества перевода)"
  if: env.YANDEX_API_KEY == ''
  run: |
    echo "::warning title=METRICS ON MOCK::..."
    python -m worker.golden --golden-dir golden --report "$RUNNER_TEMP/golden-report.json" \
      --ocr-source mock --mt-source mock --fail-under-iou 0.70 --fail-under-cer 0.20
```

Локальная проверка воспроизводимости той же команды — `scripts/verify_golden_gate.py`:

| Прогон | Порог | Код возврата | Значение |
|---|---|---|---|
| Штатный (как в CI) | `--fail-under-iou 0.70 --fail-under-cer 0.20` | **0** (ожидалось 0) | IoU 0.769283, CER 0.111111, `mock: true` |
| Негативный контроль | `--fail-under-iou 0.999999` | **1** (ожидалось 1) | `failed_checks: ["iou"]`, `passed: false` |

`evidence/golden_gate.json`, `evidence/golden_ci_command.log`, `evidence/golden_negative_control.log`.
Артефакты job'а: `golden-report.json` и `golden_report.diff` (унифицированный дифф против
закоммиченного `translator/golden/report.json`) — `evidence/golden_report.diff`.

**Честность чисел.** Отчёт содержит `"mock": true`: OCR-гипотеза — текст фикстуры с
детерминированным искажением 12 %, MT-гипотеза — эталонный перевод с шумом. IoU 0.769283
измерен на реальном lite-детекторе (весов YOLO нет), CER/BLEU — **не** измерение качества
перевода. COMET пропущен (`torch`/`unbabel-comet` не установлены). Порог BLEU для прогона с
реальными ключами вынесен в переменную репозитория `GOLDEN_BLEU_MIN` со консервативным
значением 0.10 и **не откалиброван** (ключей нет — см. §7).

### 3.3 Релизный воркфлоу

`.github/workflows/release.yml`, триггер `push: tags: ['v*']` (+ `workflow_dispatch`),
`permissions: contents: write`.

```yaml
jobs:
  quality:                 # backend (ruff + контрактный гейт + pytest), translator (pytest),
                           # flutter analyze + flutter test
  translation-golden:      # uses: ./.github/workflows/golden.yml (secrets: inherit)
  build:                   # matrix: 4 цели, каждая ОС собирает свою
    needs: [quality, translation-golden]
    strategy:
      fail-fast: false
      matrix:
        include:
          - { os: ubuntu-latest,  target: apk }
          - { os: windows-latest, target: windows }
          - { os: ubuntu-latest,  target: linux }
          - { os: macos-latest,   target: macos }
```

* Android: `bootstrap_client.sh` → шаг подписи → `flutter build apk --release --split-per-abi` →
  artifact `mangaflow-apk` (`if-no-files-found: error`).
* Windows: `pwsh -File scripts/build_desktop.ps1 -Package` → `dist/MangaFlow-*-windows-x64.zip`.
* Linux: системные зависимости → `bash scripts/build_desktop.sh --appimage` (+ tar.gz, если
  `linuxdeploy`/`appimagetool` не скачались — это `::warning`, не падение сборки).
* macOS: `bash scripts/build_desktop.sh --dmg` с предупреждением, что нотаризация не выполняется.
* Подпись APK: `key.properties` создаётся из секретов; если `ANDROID_KEYSTORE_BASE64` пуст —
  `::warning title=Debug signing::…` и сборка продолжается debug-ключом (PR-сборки не падают).
* `release` job: `actions/download-artifact` → `softprops/action-gh-release` (публикация артефактов
  в Release, `generate_release_notes: true`).

`flutter analyze` в релизном воркфлоу идёт через тот же гейт `scripts/analyze_gate.py` (§3.4):
`error -` → красный билд, `warning -` → `::warning`-аннотация (текущие 6 warning в `client/`
зафиксированы в отчёте, но сборку не блокируют).

### 3.4 Гейт `flutter analyze` (исправление F-5)

`flutter analyze` возвращает exit 1 и на предупреждениях (`--fatal-warnings` включён по умолчанию),
поэтому job `client` в `ci.yml` не мог стать зелёным при 0 ошибок и 6 предупреждениях — это дефект
конвейера, а не клиента. Гейт вынесен в один проверяемый модуль
`scripts/analyze_gate.py` и используется обоими воркфлоу одинаково:

```yaml
- name: Статический анализ (error — красный билд, warning — аннотация)
  working-directory: client
  run: |
    set -o pipefail
    flutter analyze --no-fatal-infos > analyze.log 2>&1 || true
    python3 "$GITHUB_WORKSPACE/scripts/analyze_gate.py" --log analyze.log
```

Логика (`verdict`/`exit_code_for`): `error - …` → `::error` + exit 1; `warning - …` → `::warning` +
exit 0; `info` → счётчик; отсутствие отчёта от инструмента → exit 1 (сломанный анализатор не
проходит). Прогон этого шага локально на текущем коде:

| Шаг | Код возврата | Вывод |
|---|---|---|
| `flutter analyze --no-fatal-infos` | 1 | 15 issues (0 error, 6 warning, 9 info) |
| `scripts/analyze_gate.py --log analyze.log` | **0** | `error=0 warning=6 info=9 (flutter сообщил issues=15) -> ok` + `::warning` про G3 |

Артефакты: `evidence/flutter_analyze.log`, `evidence/flutter_analyze_gate.log`. Регрессия закрыта
тремя проверками: правило `check_ci_workflows.py` (голый `flutter analyze` без гейта — ошибка
правила, негативный контроль выполнен), тест на синтетических логах (`warning` → 0, `error` → 1,
пустой вывод → 1) и тест на реальном логе текущего репозитория (`error=0` → 0).

`--run` (самостоятельный запуск `flutter` из Python) в этой рабочей копии Windows **не
используется**: `flutter.BAT` не запускается из Python-процесса (зависает до вывода, проверено с
`stdin=DEVNULL` и с перенаправлением в файл), поэтому локальное воспроизведение шага сделано
двумя его командами, а CI использует `--log`.

### 3.5 Контрактный гейт в CI

`backend/tests/test_contract_parity.py` запускается отдельным первым шагом
(`pytest -q tests/test_contract_parity.py`) и исключён из общего прогона
(`--ignore=tests/test_contract_parity.py`) — включён ровно один раз, без дублирования.

Результат на текущем коде: `3 passed in 0.85s`, `EXIT=0` (`evidence/contract_parity.log`).
Утверждение о «найденных гейтом пропусках пути/таблиц» на текущем коде **не воспроизводится**:
расхождений §1/§5 гейт не показывает (см. §6, примечание P-1).

---

## 4. Команды запуска

### 4.1 Локально

```powershell
# из корня репозитория
# 1) интеграционные тесты (поднимают воркер перевода сам, dual-venv)
backend\.venv-verify\Scripts\python.exe -m pytest tests/integration -q

# 2) контрактный гейт
cd backend; .\.venv-verify\Scripts\python.exe -m pytest tests/test_contract_parity.py

# 3) golden-гейт: воспроизведение CI-команды + негативный контроль
backend\.venv-verify\Scripts\python.exe scripts\verify_golden_gate.py

# 4) проверка воркфлоу (YAML-парсер + правила)
backend\.venv-verify\Scripts\python.exe scripts\check_ci_workflows.py

# 5) гейт статического анализа ровно в том виде, в каком он стоит в CI
#    (сначала: . "C:\Users\Zerge\mangaflow-toolchain\env.ps1" — PATH к Flutter)
cd client
flutter analyze --no-fatal-infos > ..\tests\integration\evidence\flutter_analyze.log 2>&1
# EXIT=1: предупреждения фатальны по умолчанию — исходный дефект F-5
cd ..
backend\.venv-verify\Scripts\python.exe scripts\analyze_gate.py --log tests\integration\evidence\flutter_analyze.log
# error=0 warning=6 info=9 -> ok, EXIT=0

# 6) продуктовые наборы
cd backend;    .\.venv-verify\Scripts\python.exe -m pytest          # 376 passed (ревизия до правок backend-agent 16:49–16:57)
cd translator; .\.venv-verify\Scripts\python.exe -m pytest          # 146 passed
cd client;     flutter test                                         # 187 passed, exit 0
```

Интеграционные тесты сами находят интерпретатор воркера: `MANGAFLOW_TEST_TRANSLATOR_PYTHON`
→ `translator/.venv-verify` → `sys.executable`. В CI оба набора зависимостей ставятся в одно
окружение, поэтому подставляется `sys.executable`.

`pytest tests/integration -q` (итерация 2, после закрытия F-1/F-2/F-7):

* из корня репозитория — **`26 passed, 1 xfailed, 0 failed in 181.40s`, EXIT=0**
  (`evidence/integration_pytest.log`); `xfail` — единственная проверка F-8 (см. §6), то есть
  дефект зафиксирован в коде, а не «подогнан» в тесте;
* из `backend/` тем же интерпретатором (`pytest ..\tests\integration -q`) — **`26 passed`,
  EXIT=0** (`evidence/integration_pytest_from_backend.log`), в том числе с `--durations`;
* история: на ревизии до правок backend-agent (16:47) — `23 passed`; на промежуточной ревизии
  16:57–17:2x — `23 passed, 2 failed` из-за регрессии F-7 (схема `plugin_audit`), закрытой
  plugin-host-agent.

Тестов 27: 7 (CI-воркфлоу) + 7 (читалка/перевод/плагины) + 3 (изоляция сбоев) + 3 (update/dedup) +
4 (sync) + 3 (проверка закрытых находок).

### 4.2 CI

| Файл | Триггер | Джобы |
|---|---|---|
| `ci.yml` | push/PR | `backend` (ruff + контрактный гейт + pytest), `integration` (tests/integration), `translator`, `translation-golden` (реюз `golden.yml`), `client` (analyze + test + APK) |
| `golden.yml` | PR в `translator/**`, `workflow_dispatch`, `workflow_call` | `translation-golden` |
| `release.yml` | тег `v*`, `workflow_dispatch` | `quality`, `translation-golden`, `build` ×4, `release` |

Правила, которые проверяет `scripts/check_ci_workflows.py` (и тест `test_ci_workflows.py`):
триггер `v*`; наличие всех четырёх пар `(runner, target)`; шаг сборки для каждой цели; гейты
`flutter analyze`/`flutter test`/`pytest`/`ruff`/`compileall`; golden-команда с порогами; создание
`key.properties`; debug-fallback; `if-no-files-found: error` у артефактов; публикация Release;
список секретов; **запрет `${{ secrets.* }}` внутри `run:`** (секреты только через `env:`/`with:`);
запрет похожих на секрет литералов. Результат: `{"release.yml": [], "golden.yml": [], "ci.yml": []}`,
EXIT=0 (`evidence/workflow_checks.json`).

### 4.3 Полная таблица секретов CI

GitHub → Settings → Secrets and variables → Actions. Секреты передаются только через `secrets.*`
и только в `env:`/`with:` (правило проверяется тестом). `GITHUB_TOKEN` выдаётся автоматически.

| Секрет | Обязателен | Зачем | Как получить |
|---|---|---|---|
| `ANDROID_KEYSTORE_BASE64` | **да** для подписанного релиза | keystore для `client/android/app/key.properties` | `[Convert]::ToBase64String([IO.File]::ReadAllBytes("C:\Users\Zerge\mangaflow-keystore\mangaflow-release.jks"))`. Хранилище найдено вне репозитория (`C:\Users\Zerge\mangaflow-keystore\`, рядом `key.properties`); содержимое и пароли не читались и в отчёт не попадают |
| `ANDROID_KEYSTORE_PASSWORD` | **да** | `storePassword` в `key.properties` | из `key.properties` рядом с keystore (в репозиторий не коммитится, `.gitignore:11`) |
| `ANDROID_KEY_ALIAS` | **да** | `keyAlias` | `mangaflow` (`scripts/gen_keystore.ps1:40`, `BUILD.md` §4.1) |
| `ANDROID_KEY_PASSWORD` | **да** | `keyPassword` | из `key.properties` |
| `MANGAFLOW_SECRET_KEY` | нет (есть fallback `ci-test-key`) | подпись локальных токенов в релизных тестах | `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `YANDEX_API_KEY` | нет | golden на реальном MT (D-04, первый в цепочке) | Yandex Cloud → сервисный аккаунт → API-ключ Translate |
| `YANDEX_FOLDER_ID` | нет | `folderId` для Yandex Translate v2 | Yandex Cloud → каталог (folder) |
| `GOOGLE_API_KEY` | нет | резервный MT (D-04, второй в цепочке) | Google Cloud Console → APIs & Services → Credentials |
| `BLOB_SIGNING_CERT_PFX` | нет | подпись Windows-сборки (снимает блокировку SAC, `BUILD.md` §8) | сертификат code signing в `.pfx` (УЦ или self-signed) |
| `BLOB_SIGNING_CERT_PASSWORD` | нет | пароль к `.pfx` | при выпуске сертификата |
| `GITHUB_TOKEN` | автоматически | публикация GitHub Release | выдаётся раннером |

Переменная репозитория (не секрет): `GOLDEN_BLEU_MIN` — порог BLEU для прогона с реальными ключами
(по умолчанию `0.10`, не откалиброван).

Секреты не требуются на PR: без `key.properties` APK подписывается debug-ключом (в лог печатается
`::warning`), golden идёт на движке `echo`/моке и не ходит в сеть.

---

## 5. Чек-лист: 13 критериев приёмки

Статусы: **подтверждено артефактом** · **подтверждено частично** · **не подтверждено**.

**Состояние на момент сдачи итерации 2.** Интеграционный набор — 27 тестов: **26 проходят,
1 xfailed, 0 падений** (`26 passed, 1 xfailed in 181.40s`, EXIT=0). `xfail` — проверка F-8
(новый дефект, найден в этой итерации: первый вызов через плагин блокируется на ~33 с и теряет
запись аудита; см. §6). Критерии **2, 9, 11** перепроверены после закрытия F-1/F-2/F-7 и подняты
до «подтверждено артефактом»; основания — в строках таблицы ниже и в §6.

| # | Критерий (ORCHESTRATION §4) | Статус | Артефакт / обоснование |
|---|---|---|---|
| 1 | Запуск на Windows/Linux/macOS и Android APK | **не подтверждено** | APK: 3 split-файла в `dist/` (sha256 и размеры — `evidence/dist_artifacts.txt`), подпись проверена `apksigner verify --print-certs`: `CN=MangaFlow, OU=Self-hosted, O=MangaFlow, C=RU` (не debug-ключ) — `evidence/apk_signature.txt`. **Установка на устройство:** `adb devices` → пустой список (`evidence/adb_devices.txt`). **Windows:** `flutter build windows --release` → `EXIT=1`, «Building with plugins requires symlink support» (`evidence/windows_build_attempt.log`); Developer Mode выключен (нет ключа `HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock`), процесс не elevated, `VerifiedAndReputablePolicyState=2` (SAC = evaluation). Файл `dist/MangaFlow-1.0.0-windows-x64.zip` (12 343 344 байта, 14:35 сегодня) существует, но воспроизводимость в текущем окружении **не подтверждена**. **Linux/macOS:** шаги добавлены в `release.yml`, прогон GitHub Actions не выполнялся |
| 2 | Каталог грузит тайтлы из подключённого источника | **подтверждено артефактом** | `/catalog` → 2 тайтла fake-источника, `/titles` → главы, `/chapters` → 3 страницы. E2E без ручных шагов (F-2 закрыт): `install → enable → GET /sources` содержит плагин → `GET /catalog?source=probe_evidence` → **200, `total: 1`, `probe_evidence:probe-1`**, и то же после **перезапуска приложения на той же БД и том же каталоге плагинов** (`test_plugin_enable_makes_it_searchable_and_a_restart_keeps_it`, `evidence/findings_verification.json`). Остаток: реальные источники контента не использовались (запрещено брифом) |
| 3 | Читалка открывает главу; бесшовная вертикальная лента | **подтверждено частично** | `flutter test` → 187 passed, EXIT=0 (`evidence/flutter_test.log`), включая `webtoon wins for every content type`, `reader_controller_test.dart`, `image_pipeline_test.dart`. Ручной прогон GUI не выполнялся: устройства/эмулятора нет |
| 4 | «Перевести» → русский перевод с кириллицей | **подтверждено частично** | Конвейер отдаёт PNG (тест §3.1) и `target_lang=ru`; golden-набор содержит `*.ref.ru.txt`. Реального MT нет: CER/BLEU помечены `mock` (`evidence/golden_gate.json`), COMET пропущен. Как проверка качества перевода — **не подтверждено** |
| 5 | Кэш переведённых страниц | **подтверждено артефактом** | Второй `POST /translate` → `cached: true`, тот же `page_hash`; `cache/stats` → `hits: 1, misses: 1`. Латентность: воркер сообщает `elapsed_ms=12` (< 50 мс) для попадания, полный оборот in-process измерен 51.75 мс (`evidence/translate_cache.json`) |
| 6 | История и избранное сохраняются локально | **не подтверждено** | Есть модульные тесты сериализации (`favorite / historyItem / bookmark / download`) и серверные эндпоинты `/library/*`. Проверка «перезапуск приложения → данные на месте» требует запуска клиента: не выполнялась |
| 7 | Фоновый воркер добавляет новые тайтлы и главы | **подтверждено артефактом** | `POST /updates/refresh` → `new_titles=2, new_chapters=1, sources_ok=1`; `known_titles` 0→2, `known_chapters` 0→1, `update_events` = 2 (1 chapter + 1 title), `/updates` отдаёт запись, `/updates/ack` → `acknowledged=2`. Второй прогон: `new_titles=0, new_chapters=0`, счётчики не изменились (`test_updates_refresh_grows_known_tables_and_a_second_pass_adds_nothing`) |
| 8 | Android-уведомления о новых главах подписок | **не подтверждено** | Серверная половина подтверждена: `POST /subscriptions` → 201, событие главы в `update_events`, фильтр `chapters_filter`. Доставка уведомления (flutter_local_notifications + WorkManager) требует устройства/эмулятора: не выполнялась |
| 9 | Дедупликация тайтлов с разных источников | **подтверждено артефактом** | Один `external_ids` из двух источников → ровно один журнал `title_merges` (`method=external_id`, `canonical=fakebeta:beta-1`, `merged=[fakegamma:gamma-1]`), `GET /titles/fakebeta:beta-1/sources` отдаёт оба источника; `unmerge` возвращает исходное состояние. После закрытия F-1 **три обхода подряд** дают `title_merges = 1/1/1`, канонический владелец стабилен, `known_titles`/`titles` не растут (`test_repeated_crawl_is_idempotent_for_merges_and_known_rows` + `test_a_repeated_crawl_keeps_known_rows_and_the_merged_view_stable`) |
| 10 | Синхронизация Android ↔ Desktop ≥1 режимом | **подтверждено частично** | HTTP-транспорт целиком: push A → pull B (запись с `device_id` A), повторный pull с `If-None-Match` → **304** с пустым телом, конфликт внутри skew → `conflicts: 1`, `conflict: true`, автослияния нет, `POST /sync/resolve` применяет версию победителя; `sync/devices` содержит оба устройства. Обмен между двумя реальными приложениями (Android↔Desktop) не выполнялся |
| 11 | Плагины в песочнице, сбой не роняет приложение | **подтверждено артефактом** | Реальный WASM-ABI: install → enable → search; `trap`-плагин падает, соседний плагин отвечает и `/catalog`, `/health`, `/metrics` возвращают 200; JS-плагин без QuickJS-артефакта → `sandbox_unavailable` в карточке и аудите, `POST /plugins/reload` → `items: []` (нет фолбэка в Python-процесс); контракт §4.4 (память/fuel/timeout, `degraded`, изоляция) покрыт `backend/tests/test_plugin_sandbox.py`. **Остаток:** журнал `plugin_audit` за первый вызов через плагин теряется, а сам вызов блокируется на ~33 с — новый дефект F-8 (§6), зафиксирован тестом с `xfail` |
| 12 | Golden-тесты перевода проходят в CI | **подтверждено частично** | Команда и пороги воспроизведены локально: exit 0 при `--fail-under-iou 0.70 --fail-under-cer 0.20` и exit 1 при невозможном пороге (`evidence/golden_gate.json`). Джоб `translation-golden` присутствует в `ci.yml`, `golden.yml`, `release.yml`. Фактический прогон GitHub Actions не выполнялся → «зелёный на PR» не подтверждено. Метрики получены на моке |
| 13 | Инструкция по сборке APK и Desktop | **подтверждено частично** | `docs/BUILD.md` (363 строки): команды APK/Desktop/Docker, диагностика SAC и симлинков; `scripts/build_apk.*`, `build_desktop.*`, `gen_keystore.ps1`; артефакты в `dist/`. Релизный конвейер, исполняющий инструкцию, не запускался в Actions |

### 5.1 Изменения таблицы критериев в итерации 2

| # | Критерий | Было (итерация 1) | Стало (итерация 2) | Основание |
|---|---|---|---|---|
| 2 | Каталог грузит тайтлы из подключённого источника | подтверждено частично | **подтверждено артефактом** | e2e без ручных шагов: `install → enable` → плагин в `/sources` → `/catalog?source=probe_evidence` = 200 / `total: 1`; то же после перезапуска на той же БД (`evidence/findings_verification.json` → `F2_plugin_enable_and_restart`). F-2 закрыт |
| 9 | Дедупликация тайтлов с разных источников | подтверждено артефактом | **подтверждено артефактом** (усилено) | добавлено требование идемпотентности: три обхода → `title_merges = 1/1/1`, канонический владелец стабилен (`F1_repeated_crawl_idempotent`). F-1 закрыт |
| 11 | Плагины в песочнице, сбой не роняет приложение | подтверждено артефактом | **подтверждено артефактом** (с остатком) | прежние доказательства + e2e регистрации источника; остаток — F-8 (первый вызов через плагин 32.8 с и потеря записи аудита), зафиксирован `xfail`-тестом |
| 1, 3, 4, 5, 6, 7, 8, 10, 12, 13 | без изменений | — | — | см. строки выше: причина в каждом случае — отсутствие устройства/ОС/ключей/прогона Actions, либо мок-метрики |

Остальные критерии не менялись: для 1, 3, 6, 8, 12, 13 не появилось новых артефактов (нет устройства,
ОС, ключей MT и прогона GitHub Actions), критерии 5 и 7 остаются подтверждёнными, 4 и 10 —
подтверждёнными частично по тем же причинам, что и в итерации 1.

---

## 6. Несоответствия и наблюдения

Продуктовый код QA-агент не изменял ни в одной итерации: файлы `backend/app/**`,
`translator/worker/**`, `client/lib/**` и документы `docs/CONTRACTS.md`, `docs/DECISIONS.md`,
`docs/ORCHESTRATION.md`, `docs/BUILD.md` остались нетронутыми. Найденные расхождения закрывали
владельцы соответствующих областей: F-1/F-2/F-3/F-4 — backend-agent, F-7 — plugin-host-agent,
F-5 — QA (в моей зоне). Машинные доказательства текущего состояния —
`tests/integration/evidence/findings_verification.json` (файл заменил `runtime_gaps.json`, который
фиксировал дефекты до их закрытия и удалён, чтобы не выдавать устаревшее за текущее).

Сводка статусов: **F-1 закрыт** (backend-agent), **F-2 закрыт** (backend-agent),
**F-3 закрыт** (backend-agent), **F-4 закрыт** (backend-agent), **F-5 закрыт** (QA, итерация 1),
**F-7 закрыт** (plugin-host-agent), **F-8 открыт** (найден в итерации 2, решение — вне зоны QA).

### F-1. Повторный обход добавляет журналы `title_merges` и переключает канонический тайтл

**Статус: закрыт backend-agent.** `merge_titles` теперь сводит оба ряда к корню группы слияния, и
слияние внутри одной группы — no-op, возвращающий существующий журнал (докстринг функции). Проверка
QA: три обхода подряд дают `title_merges = 1/1/1`, `canonical_of("fakebeta:beta-1")` и
`canonical_of("fakegamma:gamma-1")` стабильно `fakebeta:beta-1`, `known_titles`/`known_chapters`/
`titles` не растут — `test_repeated_crawl_is_idempotent_for_merges_and_known_rows`
(`evidence/findings_verification.json` → `F1_repeated_crawl_idempotent`).

* **Путь:** `backend/app/services/dedup.py` (`upsert_title`, ветка детерминированного совпадения; `canonical_of`).
* **Ожидалось (код сам это утверждает):** «Ingesting a title we already absorbed must not create a second merge journal: the match is redirected to the canonical row, which makes re-crawling idempotent.»
* **Ожидалось (контракт, `CONTRACTS.md` §6):** «новый тайтл/глава — это отсутствие строки в `known_titles`/`known_chapters`, **а не** сравнение с датой. Поэтому повторный обход не создаёт дублей»; `DECISIONS.md` D-07: «Каждое слияние пишется в `title_merges` (кто, когда, почему, score, участники), поддерживается разъединение».
* **Фактическое:** три обхода подряд дают `title_merges` = 1 → 3 → 5 при неизменных `known_titles`/`known_chapters`/`titles`; среди журналов есть `method=fuzzy` с `canonical=fakegamma:gamma-1, merged=[fakebeta:beta-1]` при одновременно активном `method=external_id` с обратным направлением; `resolve_canonical("fakebeta:beta-1")` возвращает `fakebeta:beta-1` после первого обхода и `fakegamma:gamma-1` после второго.
* **Влияние:** неограниченный рост `title_merges`; `GET /titles/{id}/sources` после второго обхода разрешается в другого канонического владельца; `unmerge` после двух обходов не восстанавливает исходное состояние (остаются активные журналы, `is_merged` у канонического ряда остаётся `true`). Тест 10 инварианта (`test_two_sources_with_the_same_external_id_merge_and_unmerge`) проходит только после **одного** обхода — так он и написан.
* **Доказательство (до закрытия):** `evidence/runtime_gaps.json` → `gap_F1_repeated_crawl_rejournals_merges` (файл удалён после закрытия; текущее состояние — `evidence/findings_verification.json` → `F1_repeated_crawl_idempotent`).

### F-2. Плагин, установленный через API, не становится источником в работающем процессе и теряется при рестарте

**Статус: закрыт backend-agent.** В `backend/app/api/v1/plugins.py` добавлен
`register_plugin_sources()` (строки 87–100), который вызывается после `/plugins/reload`,
`/plugins/{id}/enable` и `/plugins/{id}/update`; для disable/uninstall есть
`disable_plugin_source()`. Хранилище плагинов — `SqlPluginStore` поверх БД бэкенда
(`backend/app/services/plugins.py:724–738`), поэтому запись переживает перезапуск. Проверка QA:
`GET /sources` содержит `probe_evidence` уже после `enable`, `/catalog?source=probe_evidence` →
200 / `total: 1` / `probe_evidence:probe-1`, и то же после перезапуска приложения на той же БД и
каталоге плагинов — `test_plugin_enable_makes_it_searchable_and_a_restart_keeps_it`.

* **Путь:** `backend/app/api/v1/plugins.py` (`reload_plugins`, строки 129–135) — `PluginRegistry.reload()` вызывается, но `register_into()` (существует в `backend/app/plugin_host/registry.py:516`) не вызывается ни одним маршрутом; `backend/app/plugin_host/lifecycle.py:77–82` — управляемый по умолчанию `InMemoryPluginStore`; `backend/app/main.py:70–74` — на старте строится **второй** `PluginManager`, чьё хранилище пусто.
* **Ожидалось (`CONTRACTS.md` §1.8):** «`POST /plugins/reload` — перечитать каталог плагинов»; `ORCHESTRATION.md` §4, критерий 2 — «e2e: install плагин → `/catalog` → непустой список»; `DECISIONS.md` D-02 — «Plugin host живёт в бэкенде. Клиент получает уже нормализованные данные»; `CONTRACTS.md` §5 — таблица `plugins` с `installed_at`, `enabled`, `status` (персистентность).
* **Фактическое:** после install → enable → reload: `POST /plugins/reload` → `items: ["probe_evidence"]`, но `GET /sources` содержит только `fakebeta, fakegamma, localfolder, mangadex`; `/catalog?source=probe_evidence` → 404 `source_not_found`; новый `PluginManager` (то, что строит `app.main`) видит **0** плагинов; адаптер появляется в реестре источников только после явного вызова `register_into` (1 адаптер).
* **Влияние:** установленный пользователем плагин не становится источником до перезапуска процесса; после перезапуска запись о нём отсутствует (модули на диске остаются: `manifest.json`, `module.wasm`).
* **Доказательство (до закрытия):** `evidence/runtime_gaps.json` → `gap_F3_plugin_install_is_not_wired_into_the_running_backend` (удалён после закрытия; текущее состояние — `evidence/findings_verification.json` → `F2_plugin_enable_and_restart`).

### F-3. `RawTitle` не содержит обязательного `external_ids`

**Статус: закрыт backend-agent.** В `RawTitle` появилось поле `external_ids`
(`dataclasses.fields(RawTitle)` содержит `external_ids`), контракт §3 выполняется для любого
адаптера, а не только для моста `PluginTitle`.

* **Путь:** `backend/app/sources/models.py:102–124` (`RawTitle`).
* **Ожидалось (`CONTRACTS.md` §3):** «`Title` / `Chapter` / `Page` — те же поля, что `RawTitle` / `RawChapter` / `RawPage` из `SOURCES.md` §2, плюс обязательные `external_ids: dict` … — **нужны для дедупликации (D-07)**».
* **Фактическое:** поля `external_ids` в `RawTitle` нет. Обход сделан в двух местах: `PluginTitle` (`backend/app/plugin_host/registry.py:45–55`, комментарий: «The v1 model in `app.sources.models` predates the contract's `external_ids` field, so the bridge carries it in a subclass») и чтение `extra["external_ids"]` в `external_ids_from_raw` (`backend/app/services/dedup.py:161–180`).
* **Влияние:** сторонний адаптер, устанавливающий `external_ids` так, как требует контракт (атрибут), их теряет: Python-адаптер получит `AttributeError`-совместимое поведение `getattr(..., None)` → пустой словарь → детерминированная дедупликация деградирует до нечёткой. Интеграционные fake-источники вынуждены передавать идентификаторы через `extra`.
* **Доказательство:** `tests/integration/fakes.py` (`extra={"external_ids": …}`), `grep` по `RawTitle` (поля нет).

### F-4. Разные значения по умолчанию для каталога плагинов

**Статус: закрыт backend-agent.** `Settings.plugins_path` теперь по умолчанию
`./data/plugins` (`resolve_path(self.plugins_dir or "./data/plugins")`) — совпадает со значением
`PluginHostSettings.plugins_dir` и с `CONTRACTS.md` §7.

* **Путь:** `backend/app/core/config.py:150–153` → `backend/app/sources/plugins`; `backend/app/plugin_host/config.py:60,124` → `./data/plugins` (относительно `backend/`).
* **Ожидалось (`CONTRACTS.md` §7):** `MANGAFLOW_PLUGINS_DIR=./data/plugins`.
* **Фактическое:** при незаданной переменной ядро и plugin host указывают на разные каталоги; совпадение достигается только явной установкой `MANGAFLOW_PLUGINS_DIR`.
* **Влияние:** поиск v1 Python-плагинов (`SourceRegistry.plugins_path`) и установка v2-плагинов работают с разными каталогами.

### F-5. `ci.yml` (job `client`): `flutter analyze` ронял билд на предупреждениях — **исправлено**

* **Путь (было):** `.github/workflows/ci.yml`, шаг «Статический анализ» — голый `flutter analyze --no-fatal-infos`.
* **Ожидалось (`ORCHESTRATION.md` §2, ворота G3):** «`flutter analyze` без ошибок»; предупреждения и info не должны блокировать сборку.
* **Фактическое (до правки):** `flutter analyze --no-fatal-infos` → exit 1, «15 issues found»: 0 `error`, 6 `warning`, 9 `info`. `--no-fatal-infos` не спасает, потому что `--fatal-warnings` включён по умолчанию: job `client` был красным на любом push/PR.
* **Исправление (итерация 1):** гейт вынесен в `scripts/analyze_gate.py`; `error -` → `::error` + exit 1, `warning -` → `::warning` + exit 0, отсутствие отчёта инструмента → exit 1. Подключён одинаково в `ci.yml` и `release.yml` (§3.4). Локальное воспроизведение шага: `flutter analyze` → exit 1, `analyze_gate.py --log` → **exit 0** (`error=0 warning=6 info=9`). Регрессия закрыта правилом `check_ci_workflows.py` (негативный контроль: подмена шага на голый `flutter analyze` → ошибка правила) и тестами `test_analyze_gate_lets_warnings_pass_and_blocks_errors`, `test_analyze_gate_passes_on_the_real_flutter_output`.
* **Остаток:** 6 предупреждений и 9 info в `client/**` не устранены (вне write scope QA); критерий G3 «`analyze` без замечаний» остаётся невыполненным, но это больше не блокирует конвейер.

### F-7. `plugin_audit` в БД бэкенда несовместима с `SqlPluginStore.append_audit` (регрессия правок 16:49–16:57) — закрыт

**Статус: закрыт plugin-host-agent** (в переписке оркестратора — F-7; в первой редакции отчёта этот
пункт шёл под номером F-6). `SqlPluginStore` больше не создаёт таблицы: `SCHEMA_DDL` заменён на
`EXPECTED_SCHEMA`, `ensure_schema()` — устаревший алиас, который только проверяет схему,
`verify_schema()` сравнивает живой набор колонок с ожидаемым и падает с
`PluginSchemaMismatchError` при расхождении. Проверка QA: `EXPECTED_SCHEMA` для `plugins`,
`plugin_configs`, `plugin_audit`, `secrets` совпадает с колонками ORM `models_v2`
(`plugin_audit` без `detail`); интеграционные тесты с install/enable/audit проходят.

* **Путь (было):** `backend/app/plugin_host/store.py` (`SCHEMA_DDL` и `append_audit`) против `backend/app/db/models_v2.py::PluginAudit` / миграции; подключение `SqlPluginStore` — `backend/app/services/plugins.py:724–738` (появилось в 16:52–16:56 в рамках закрытия F-2).
* **Ожидалось (`CONTRACTS.md` §5):** таблица `plugin_audit` — `id, plugin_id, at, method, domain, url_host, status_code, duration_ms, fuel_used, memory_peak_bytes, ok, error_code, bytes_in, bytes_out`; колонки `detail` в контракте нет.
* **Фактическое (до закрытия):** ORM/Alembic создавали `plugin_audit` **без** `detail` (14 колонок), а `SqlPluginStore.SCHEMA_DDL` объявлял `detail TEXT` и `append_audit` вставлял его. Поскольку `ensure_schema()` выполнял `CREATE TABLE IF NOT EXISTS`, на базе, созданной бэкендом, таблица оставалась без `detail`, и первая же запись аудита падала: `sqlite3.OperationalError: table plugin_audit has no column named detail`.
* **Воспроизведение (историческое):** `pytest tests/integration/test_runtime_gap_evidence.py -q` падал на шаге `enable` (лог: `evidence/plugin_audit_schema_mismatch.log` оставлен как след дефекта); тот же эффект был в `test_failure_isolation.py::test_js_plugin_is_sandbox_unavailable_and_never_falls_back_to_python`. Сейчас обе проверки проходят.
* **Влияние:** установка/включение плагина через API на реальной базе бэкенда завершается 500. Собственные тесты plugin-host не ловят это, потому что создают схему своим DDL (`SqlPluginStore.ensure_schema`), а не схемой бэкенда — расхождение видно только на интеграционном уровне.
* **Решение (принято plugin-host-agent):** убрать `detail` и передать владение схемой бэкенду (`verify_schema()` вместо `CREATE TABLE`). Дополнительно закрыт класс дефекта: расхождение схемы теперь ловится явной ошибкой `PluginSchemaMismatchError`, а не «тихим» падением записи аудита.

### F-8. Первый вызов через плагин блокируется на ~33 с и теряет запись в `plugin_audit` (новый, открыт)

**Статус: открыт.** Найден в итерации 2 при проверке F-2/F-7; решение — вне зоны QA
(`backend/app/**`), поэтому дефект зафиксирован тестом `xfail(strict=False)` и этим разделом.

* **Путь:** запись аудита плагина (`backend/app/plugin_host/store.py::SqlPluginStore.append_audit`,
  вызывается из песочницы) против жизненного цикла сессии запроса (`backend/app/api/deps.py::get_session`
  + `get_or_create_anonymous_profile`).
* **Ожидалось (`CONTRACTS.md` §5, §1.8):** `plugin_audit` — «журнал вызовов и сети», `GET /plugins/{id}/audit`
  его отдаёт; `ORCHESTRATION.md` §4, критерий 11 требует наблюдаемости вызовов плагинов; запрос
  каталога не должен ждать блокировку записи.
* **Фактическое:** если вызов плагина происходит в том же запросе, который создаёт анонимный профиль
  (первый запрос сессии), запись аудита идёт отдельным соединением и ждёт блокировку записи SQLite
  до таймаута подключения (30 с): вызов завершается через **32 768 мс** с кодом 200 и корректным
  результатом, а запись `search` за этот вызов **теряется** (в логе —
  `ERROR mangaflow.plugin_host.store: could not persist audit entry`). Повторный вызов того же
  эндпоинта — **7.8 мс**, и запись аудита появляется.
* **Эксперимент, подтверждающий причину:** если предварительно выполнить `GET /catalog?source=fakealpha`
  (создаёт профиль и отпускает блокировку), тот же вызов плагина — **21.7 мс**; если вызов плагина идёт
  первым — **32 772 мс** и потеря аудита. То есть причина — контенция записи аудита с незакрытой
  транзакцией запроса, а не медленная песочница.
* **Влияние:** первый показ каталога через плагин в новой сессии/после очистки профиля — пауза ~33 с
  (для мобильного клиента это выглядит как зависание); журнал аудита за этот вызов отсутствует, то есть
  наблюдаемость (критерий 11) для первого вызова не выполняется. На PostgreSQL эффект может отличаться
  (блокировка строки вместо файловой), но контенция «запись аудита против незакрытой транзакции
  запроса» остаётся.
* **Доказательство:** `tests/integration/evidence/findings_verification.json` →
  `F8_first_plugin_call_blocks_and_loses_the_audit_entry` (`first_catalog_ms: 32768.5`,
  `repeat_catalog_ms: 7.8`, `audit_methods_after_first_call: [health, enable, install]` — `search`
  отсутствует, `first_call_journalled: false`). Проверка:
  `test_plugin_audit_entry_survives_the_first_catalog_call` (сейчас `xfail`, порог в тесте — 5 с).
* **Что нужно для закрытия:** писать аудит после завершения транзакции запроса либо в её составе,
  либо вынести запись в очередь/фоновую задачу с ретраем; критерий приёмки — запись `search`
  присутствует сразу после первого вызова, а сам вызов укладывается в бюджет.

### Штатное поведение (подтверждено, отклонением не является)

* **S-1. Ключа подписи APK в рабочей копии нет — так и задумано.** `client/android/app/key.properties`
  и `client/android/app/mangaflow-release.jks` отсутствуют, потому что попадают под `.gitignore`
  (`.gitignore:9`, `.gitignore:11`, `.gitignore:84`) и не должны коммититься (`docs/BUILD.md` §4.1:
  «если файла нет — release-сборка подписывается debug-ключом и в лог печатается предупреждение»;
  `docs/ORCHESTRATION.md` §5.2: секреты задаются в GitHub → Settings → Secrets). Вместо ключа в
  репозитории лежит шаблон `client/android/app/key.properties.example` со значениями `CHANGE_ME`.
  **Правильная формулировка:** подпись воспроизводится только из секретов CI; в рабочей копии ключа
  нет by design. Проверенные факты: APK в `dist/` подписаны сертификатом
  `CN=MangaFlow, OU=Self-hosted, O=MangaFlow, C=RU` (`evidence/apk_signature.txt`), а повторная
  локальная сборка без `key.properties` даст debug-подпись — именно поэтому в `release.yml` есть
  ветка `::warning title=Debug signing::`, чтобы PR-сборки не падали.
* **S-2. `key.properties` в `release.yml` пишется без BOM.** `java.util.Properties.load` читает
  ISO-8859-1 и BOM не удаляет: первый ключ становится `\uFEFFstorePassword`, и сборка падает с
  «SigningConfig "release" is missing required property "storePassword"» (`docs/BUILD.md` §8,
  этот дефект уже ловили). В воркфлоу файл собирается через `printf` в bash — BOM не добавляется.
  Дополнительно `client/android/app/build.gradle.kts` сам снимает BOM перед разбором
  (`keystorePropertiesFile.readBytes()` + пропуск BOM), поэтому BOM не может быть причиной отказа
  сборки, даже если файл подготовлен редактором. Кодировки выводов CI: секреты идут через `env:`,
  в командную строку не подставляются (правило проверяется тестом).

### Наблюдения (не отклонения от контракта)

* **P-1 (уточнено в итерации 1).** Контрактный гейт свою задачу выполнил: в итерации 1 он нашёл
  пропуски путей/таблиц, которые пропустил ручной гейт, backend-agent их закрыл, и **сейчас** на
  текущей ревизии он зелёный — `3 passed`, `EXIT=0`, `MISSING: []`. Измерено тем же парсером, что
  использует гейт: 61 строгий пара `(метод, путь)` в §1 против 79 маршрутов приложения под
  `/api/v1`, 7 «семейных» префиксов, 27 таблиц §5 против 35 объявленных моделями — расхождений нет.
  Оркестратор независимо сообщил 54 контрактных пути против 68 фактических (иная норма подсчёта:
  уникальные пути, а не пары «метод+путь»); вывод тот же — `MISSING: []`. По времени правок
  (`docs/CONTRACTS.md` 16:11:42, `test_contract_parity.py` 16:14:41, `backend/app/**` 16:13–16:17)
  видно, что контракт и код были приведены в соответствие **до** старта QA-фазы (16:19:47), поэтому
  найденные ранее расхождения в текущем состоянии не воспроизводятся. Гейт включён в CI отдельным
  первым шагом (§3.5) и остаётся действующим защитником от регрессий контракта.
* **O-1.** `is_merged` означает «ряд участвует в слиянии» и выставляется **и** каноническому, **и** поглощённому ряду (`backend/app/services/dedup.py:372–375`). В `CONTRACTS.md` §5 колонка объявлена (`is_merged BOOLEAN NOT NULL DEFAULT FALSE`), её семантика не зафиксирована. Интеграционный тест определяет канонический ряд по журналу, а не по флагу. Побочный эффект F-1: после двух обходов `unmerge` оставляет `is_merged=true` у канонического ряда.
* **O-2.** Код содержит аддитивные сущности, которых нет в `CONTRACTS.md` §1.8: `POST /plugins/{id}/validate`, `GET /plugins/{id}/config`. Гейт §1 проверяет только «контракт ⊆ код», поэтому такие добавления он не видит.
* **O-3.** `models_v2.Chapter`/`KnownChapter` содержат `merged_from_title_id`, которого нет в §5; колонка нужна для обратимости `unmerge`. Добавление колонок контракту не противоречит (G1: «Схема БД содержит все таблицы из §5 с указанными колонками и индексами»).
* **O-4.** Слабые значения по умолчанию в dev-конфигурации: `MANGAFLOW_SECRET_KEY=change-me-in-production` (`backend/.env.example`, бэкенд печатает предупреждение), `POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:-mangaflow}` (`docker-compose.yml:25`). Компрометации нет (боевые значения не коммитятся), но при развёртывании их нужно менять.
* **O-5.** `MANGAFLOW_SOURCES=""` не мешает регистрации встроенных адаптеров: `mangadex` и `localfolder` присутствуют в реестре и лишь отключены. Соответствует формулировке `BUILD.md` («какие встроенные адаптеры включить»), но не «какие загрузить».

---

## 7. Что не проверено и почему

| Область | Почему не проверено | Что нужно, чтобы закрыть |
|---|---|---|
| Реальный MT (Yandex/Google/Libre/Ollama) и метрики качества перевода | Нет ключей MT и сетевого доступа; golden-прогон помечает CER/BLEU как `mock`, COMET пропущен (нет `torch`) | добавить `YANDEX_API_KEY`/`YANDEX_FOLDER_ID` в секреты, откалибровать `GOLDEN_BLEU_MIN` |
| Реальные веса YOLO | Файл `translator/models/bubble_yolov8n.pt` отсутствует, `ultralytics` не установлен; активен lite-детектор (в golden `detector_resolved=lite`) | `pip install -r requirements-full.txt` + веса |
| LaMa-инпейнтинг | Нет `onnxruntime` и весов `models/lama.onnx`; режим деградирует до `opencv-numpy` (в отчёте golden: `inpaint: opencv-numpy`, `cv2` отсутствует) | full-зависимости + веса |
| Реальный OCR (manga-ocr/PaddleOCR) | Не установлены; рабочая копия идёт по stub/Tesseract-пути | full-зависимости |
| Сборка Windows на этой машине | `flutter build windows --release` → exit 1 «requires symlink support»; Developer Mode выключен, процесс не elevated; SAC `VerifiedAndReputablePolicyState=2` | включить Developer Mode или права администратора; либо подписанный exe + политика без SAC |
| Запуск GUI Windows-сборки | Не выполнялся (нужен интерактивный рабочий стол; неподписанный exe в SAC-политике не пишет в профиль — `BUILD.md` §8) | подписать exe или отключить SAC на тестовой машине |
| Сборка Linux/AppImage и macOS/dmg | Нет этих ОС; шаги описаны в `release.yml`, но GitHub Actions не запускался | прогон релиза на теге `v*` |
| Нотаризация macOS | Нет Apple Developer ID; в воркфлоу только ad-hoc подпись + предупреждение | `codesign` + `xcrun notarytool` с сертификатами |
| Установка APK на физическое устройство | `adb devices` → пусто (нет устройства и эмулятора) | подключить устройство/эмулятор, `adb install -r app-arm64-v8a-release.apk` |
| Ручной прогон читалки, локальной истории/избранного (перезапуск приложения), Android-уведомлений | Нет запуска GUI/устройства | ручной прогон по шагам из `ORCHESTRATION.md` §4 (критерии 3, 6, 8) |
| Прогон CI в GitHub Actions | В этой среде нет запуска Actions (нет push/PR в удалённый репозиторий) | push в `main`/PR и тег `v*` |
| Python-плагины (v1, `module_path` → `.py`) | Изолированная песочница D-01 вытеснила Python-путь; проверялся только WASM-ABI | отдельная задача, если v1-плагины остаются поддерживаемыми |
| Боевой PostgreSQL | Все прогоны на SQLite (`MANGAFLOW_DATABASE_URL=sqlite+aiosqlite://…`) | прогон на PostgreSQL-инстансе |

---

## 8. Артефакты прогонов

Всё в `tests/integration/evidence/`:

| Файл | Содержимое |
|---|---|
| `integration_pytest.log` | итерация 2: `26 passed, 1 xfailed, 0 failed in 181.40s`, EXIT=0 |
| `integration_pytest_from_backend.log` | тот же набор, запущенный из `backend/` (`pytest ..\tests\integration -q --durations=8`), EXIT=0 |
| `contract_parity.log` | `3 passed`, EXIT=0 |
| `backend_pytest.log` | `376 passed, 68 warnings`, EXIT=0 (ревизия до правок 16:49–16:57) |
| `translator_pytest.log` | `146 passed`, EXIT=0 |
| `flutter_analyze.log` | 15 issues (0 error, 6 warning, 9 info), `flutter analyze` EXIT=1 |
| `flutter_analyze_gate.log` | гейт шага CI: `error=0 warning=6 info=9 -> ok`, **EXIT=0** (исправление F-5) |
| `flutter_test.log` | `All tests passed!` (187), EXIT=0 |
| `plugin_audit_schema_mismatch.log` | исторический след закрытого F-7: `table plugin_audit has no column named detail` |
| `golden_gate.json`, `golden_ci_command.log`, `golden_negative_control.log` | golden: exit 0 при порогах CI, exit 1 при невозможном пороге |
| `golden-report.json`, `golden_report.diff` | отчёт golden этой сборки и дифф против закоммиченного baseline |
| `translate_cache.json` | `cached: true`, `elapsed_ms` попадания 12, полный оборот 51.75 мс |
| `findings_verification.json` | текущее состояние: F-1 (обходы 1/1/1, стабильный канонический), F-2 (реестр после enable и после перезапуска, каталог 200/1), **F-8** (`first_catalog_ms`, отсутствие записи аудита) |
| `workflow_checks.json` | `{"release.yml": [], "golden.yml": [], "ci.yml": []}`, EXIT=0 |
| `windows_build_attempt.log` | `flutter build windows --release` → ошибка симлинков |
| `apk_signature.txt`, `dist_artifacts.txt`, `adb_devices.txt` | подпись APK, sha256/размеры артефактов, список устройств (пуст) |
| `translator-worker.log` | stderr воркера перевода, поднятого интеграционным тестом |

---

## 9. Соблюдение границ правки

Все созданные и изменённые файлы (по времени изменения, сессия QA началась 16:19:47):

| Файл | Время |
|---|---|
| `tests/integration/**` (conftest, fakes, pytest.ini, 6 тестовых модулей) | 16:25–16:43, 17:3x–17:5x (итерация 2: `test_findings_verification.py` вместо `test_runtime_gap_evidence.py`, e2e критерия 2, `xfail` для F-8) |
| `.github/workflows/ci.yml`, `golden.yml`, `release.yml` | 16:42, 17:0x (итерация 1: гейт `flutter analyze`) |
| `scripts/check_ci_workflows.py`, `scripts/verify_golden_gate.py` | 16:39, 17:0x (итерация 1) |
| `scripts/analyze_gate.py` | 17:0x (итерация 1) |
| `docs/QA_REPORT.md` | 16:45, 17:1x (итерация 1), 17:5x (итерация 2) |

Файлы вне write scope в этой сессии не изменялись: `backend/app/**` (последние правки 16:13–16:17,
до старта QA), `backend/tests/**` (16:14–16:17), `client/lib/**` (15:48–16:04), `translator/worker/**`
(последняя правка раньше 15:48), `docs/CONTRACTS.md` (16:11), `docs/DECISIONS.md` (14:37),
`docs/ORCHESTRATION.md` (14:39), `docs/BUILD.md` (14:35). Единственные побочные записи за пределами
scope — артефакты сборки `client/build/**`, `client/windows/flutter/ephemeral/**` от попытки
`flutter build windows --release` (сборочный вывод, не исходники).
