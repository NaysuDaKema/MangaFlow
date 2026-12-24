# MangaFlow — ORCHESTRATION.md

План работы оркестратора: фазы, передача артефактов, ворота приёмки, протокол возврата
на доработку, CI-секреты.

Основание: [`CONTRACTS.md`](CONTRACTS.md) (что делать) и [`DECISIONS.md`](DECISIONS.md)
(почему так). Оба файла читаются подагентами **до** начала работы и не редактируются ими.

---

## 1. Схема взаимодействия подагентов

```
                    ┌──────────────────────────────────────────┐
                    │  ОРКЕСТРАТОР (Tech Lead)                 │
                    │  CONTRACTS.md · DECISIONS.md             │
                    │  приёмка · возврат на доработку          │
                    └───────────────┬──────────────────────────┘
                                    │ контракты (read-only для всех)
        ┌───────────────────────────┼───────────────────────────────┐
        │                           │                               │
        ▼ (фаза 1)                  ▼ (фаза 2, параллельно)         ▼ (фаза 2)
┌───────────────────┐    ┌────────────────────┐        ┌──────────────────────┐
│ backend-agent     │    │ plugin-host-agent  │        │ translation-agent    │
│ backend/**        │    │ backend/app/       │        │ translator/**        │
│                   │    │   plugin_host/**   │        │                      │
│ /updates          │    │ sandbox, manifest  │        │ глоссарий, контекст, │
│ /subscriptions    │    │ lifecycle, proxy   │        │ инпейнтинг, golden   │
│ /sync /plugins    │    │ audit, лимиты      │        │ метрики CER/BLEU     │
│ /metrics          │    │                    │        │                      │
│ update worker     │◀───┤ зависит от         │        │                      │
│ дедупликация      │    │ SourceAdapter      │        │                      │
│ Alembic           │    │ (только контракт)  │        │                      │
└─────────┬─────────┘    └────────────────────┘        └──────────┬───────────┘
          │                                                        │
          │  (фаза 3)                        (фаза 3, независимо)   │
          ▼                                                        │
┌───────────────────────────────────────────┐                      │
│ flutter-agent                             │                      │
│ client/**                                 │                      │
│ обновления, подписки, sync, UI плагинов,  │                      │
│ уведомления, CBZ, per-series, a11y        │                      │
└─────────────────┬─────────────────────────┘                      │
                  │                                                 │
                  ▼ (фаза 4)                                        ▼
        ┌──────────────────────────────────────────────────────────────┐
        │ qa-agent                                                      │
        │ tests/integration/** · .github/workflows/** · docs/QA_REPORT  │
        │ сквозные тесты · golden в CI · релиз по тегу · чек-лист 13/13 │
        └──────────────────────────────────────────────────────────────┘
```

**Почему именно такой порядок.** `plugin-host` и `translation` опираются на контракты, а не
на код бэкенда, поэтому идут параллельно с ним. `flutter` ждёт стабилизации эндпоинтов
(иначе клиент переписывается дважды). `qa` идёт последним: он проверяет систему, а не
отдельные модули.

---

## 2. Фазы, вход и выход

### Фаза 0 — контракты (оркестратор)
*Вход:* требования заказчика. *Выход:* `docs/CONTRACTS.md`, `docs/DECISIONS.md`.
**Ворота G0:** контракт содержит все 13 эндпоинтов из задания, схему БД на 18+ таблиц,
манифест плагина, формат sync, ABI песочницы. ✅ выполнено.

### Фаза 1 — backend-agent
*Вход:* `CONTRACTS.md`, `DECISIONS.md`, существующий `backend/` (v1).
*Выход:* `backend/**` с `/updates`, `/subscriptions`, `/sync/*`, `/plugins/*`, `/metrics`,
update worker, дедупликация, Alembic.
**Ворота G1 (проверяет оркестратор):**
1. Все эндпоинты из §1 `CONTRACTS.md` присутствуют по точным путям и методам.
2. Схема БД содержит все таблицы из §5 с указанными колонками и индексами.
3. Миграции Alembic применяются с нуля и откатываются (`upgrade head` / `downgrade base`).
4. Инварианты §8 (№1, 2, 8–12) покрыты тестами бэкенда.
5. `pytest` зелёный, `ruff` чистый, `/metrics` отдаёт валидный Prometheus-текст.
6. Нет редактирования `CONTRACTS.md`/`DECISIONS.md`.

### Фаза 2 — plugin-host-agent ∥ translation-agent
*Вход обоим:* `CONTRACTS.md`, `DECISIONS.md` (+ существующий код своей области).
**Ворота G2a (plugin-host):** тесты из §8 (3–7) зелёные; примеры плагинов (WASM и JS)
исполняются; лимиты CPU/памяти/времени срабатывают; падение плагина не влияет на соседей.
**Ворота G2b (translation):** golden-набор ≥ 12 страниц (ja вертикальный с фуриганой,
ko вебтун, zh маньхуа, SFX на фоне), метрики CER/BLEU/COMET/IoU считаются и логируются;
глоссарий и кросс-страничный контекст влияют на результат (тест «до/после»); lite-режим
по-прежнему без ML-зависимостей.

### Фаза 3 — flutter-agent
*Вход:* `CONTRACTS.md`, `DECISIONS.md`, `client/` (v1), стабильные схемы бэкенда.
*Выход:* `client/**` с экранами обновлений/подписок/синхронизации/плагинов, уведомлениями,
CBZ-экспортом, per-series настройками, isolate-декодированием, Semantics.
**Ворота G3:** `flutter analyze` без ошибок; `flutter test` зелёный; APK собирается
`--split-per-abi`; Desktop собирается под текущую ОС; все новые экраны имеют
skeleton/error/empty; ARB-ключи ru/en совпадают по составу.

### Фаза 4 — qa-agent
*Вход:* результаты всех фаз. *Выход:* `tests/integration/**`, `.github/workflows/build-clients.yml`,
`docs/QA_REPORT.md`, обновлённый чек-лист.
**Ворота G4 (финальные):** все 13 критериев приёмки подтверждены артефактом
(лог, скриншот, отчёт теста или явный ручной шаг); отчёт о несоответствиях без
формулировок «почти готово».

---

## 3. Протокол возврата на доработку

Подагент **не принимается**, если выполнено любое из:

| Причина | Формулировка возврата |
|---|---|
| Путь/метод эндпоинта расходится с контрактом | «`POST /updates/refresh` реализован как `GET /refresh-updates` — привести к контракту §1.6» |
| Поле JSON названо иначе | «В `UpdateEntry` поле `detected_at`, а в коде `created_at`» |
| Таблица/колонка из §5 отсутствует | «Нет таблицы `dedup_candidates` и её `UNIQUE(left_title_id, right_title_id)`» |
| Инвариант §8 не покрыт тестом | «Инвариант 5 (403 вне allowedDomains) не покрыт — добавить тест» |
| Решение из `DECISIONS.md` пересмотрено самовольно | «Выбран JS-движок в процессе вместо WASM — вернуться к D-01» |
| «Почти готово» без артефакта проверки | «Требуется вывод команды, а не утверждение» |

Возврат оформляется как задача с **конкретным списком** несоответствий: файл, строка,
ожидаемое, фактическое. Максимум 2 итерации на подагента, затем — перепланирование
(уменьшение объёма или замена исполнителя).

---

## 4. Чек-лист приёмки: 13 критериев

| # | Критерий | Как проверяется | Статус v1 | Кто закрывает |
|---|---|---|---|---|
| 1 | Запуск на Windows/Linux/macOS и Android APK | сборка ×3 ОС в CI; ручной запуск APK на устройстве | ⚠️ Windows собирается, но на этой машине блокируется Smart App Control; APK собран и подписан | qa + flutter |
| 2 | Каталог грузит тайтлы из подключённого источника | e2e: install плагин → `/catalog` → непустой список | ✅ на MangaDex/localfolder | backend + plugin-host |
| 3 | Читалка открывает главу; бесшовная вертикальная лента | widget-тест + ручной прогон | ✅ реализовано | flutter |
| 4 | «Перевести» → русский перевод с кириллицей | golden-тест + `_selftest_after_ru.png` | ✅ e2e на синтетической странице | translation |
| 5 | Кэш переведённых страниц | тест: второй вызов `cached: true`, latency < 50 мс | ✅ | translation |
| 6 | История и избранное сохраняются локально | перезапуск приложения, данные на месте | ✅ | flutter |
| 7 | Фоновый воркер добавляет новые тайтлы и главы | `POST /updates/refresh` → рост `known_*`, запись в `update_events` | ❌ новое | backend |
| 8 | Android-уведомления о новых главах подписок | ручной прогон: подписка → обход → уведомление | ❌ новое | flutter + backend |
| 9 | Дедупликация тайтлов с разных источников | тест: один `external_ids` из двух источников → один тайтл + `title_merges` | ❌ новое | backend |
| 10 | Синхронизация Android ↔ Desktop ≥1 режимом | e2e: прогресс на A → появляется на B; `ETag` 304 | ❌ новое | backend + flutter + qa |
| 11 | Плагины в песочнице, сбой не роняет приложение | тесты лимитов и изоляции сбоев | ❌ новое | plugin-host |
| 12 | Golden-тесты перевода проходят в CI | job `translation-golden` зелёный на PR | ❌ новое | qa + translation |
| 13 | Инструкция по сборке APK и Desktop | `docs/BUILD.md` + релиз-артефакты | ✅ | qa |

Легенда: ✅ закрыто текущим кодом · ⚠️ закрыто частично · ❌ требует реализации в v2.

---

## 5. CI: воркфлоу и секреты

### 5.1 Воркфлоу

| Файл | Триггер | Что делает |
|---|---|---|
| `.github/workflows/ci.yml` | push/PR | backend (ruff+pytest), translator (pytest), client (analyze+test+APK) |
| `.github/workflows/build-clients.yml` | тег `v*` | сборка APK split-per-abi, Desktop ×3, golden-тесты перевода, публикация артефактов в Release |
| `.github/workflows/golden.yml` | PR в `translator/**` | golden-набор перевода + публикация diff-картинок как artifact |

### 5.2 Секреты (GitHub → Settings → Secrets and variables → Actions)

| Секрет | Обязателен | Назначение |
|---|---|---|
| `ANDROID_KEYSTORE_BASE64` | **да** для релиза | `mangaflow-release.jks` в base64 (`[Convert]::ToBase64String([IO.File]::ReadAllBytes(...))`) |
| `ANDROID_KEYSTORE_PASSWORD` | **да** | `storePassword` |
| `ANDROID_KEY_ALIAS` | **да** | `mangaflow` |
| `ANDROID_KEY_PASSWORD` | **да** | `keyPassword` |
| `MANGAFLOW_SECRET_KEY` | да | подпись локальных токенов (тесты) |
| `YANDEX_API_KEY`, `YANDEX_FOLDER_ID` | нет | golden-тесты на реальном MT (иначе `echo`) |
| `GOOGLE_API_KEY` | нет | резервный MT в golden |
| `BLOB_SIGNING_CERT_PFX` | нет | подпись Windows-сборки (снимает блокировку SAC) |

`GITHUB_TOKEN` выдаётся автоматически — для публикации Release.

CI **не требует** секретов на PR: без `key.properties` APK подписывается debug-ключом
(в лог печатается предупреждение), golden-тесты идут на движке `echo` и не ходят в сеть.

### 5.3 Матрица сборки

```yaml
strategy:
  matrix:
    include:
      - os: ubuntu-latest    target: apk           # split-per-abi
      - os: windows-latest   target: windows
      - os: ubuntu-latest    target: linux         # + AppImage
      - os: macos-latest     target: macos         # + dmg
```

Flutter Desktop не кросс-компилируется — каждая ОС собирает свою цель (см. `BUILD.md`).

---

## 6. Правила взаимодействия с подагентами

1. Подагенту передаётся **только** его область + ссылки на `CONTRACTS.md` и `DECISIONS.md`.
2. Формат ответа подагента обязателен: 1) архитектура и структура папок; 2) план
   реализации; 3) код ключевых модулей; 4) команды запуска/сборки и секреты CI.
3. Подагент **не трогает** файлы вне своего write scope (см. таблицу ниже).
4. Подагент **не редактирует** `CONTRACTS.md` и `DECISIONS.md`; при противоречии —
   возвращает вопрос оркестратору.
5. Любое утверждение о готовности сопровождается **выводом команды**, а не словами.

| Подагент | Write scope |
|---|---|
| backend-agent | `backend/app/{api,db,services,schemas,worker,core}/**`, `backend/alembic/**`, `backend/tests/**`, `backend/requirements*.txt`, `backend/README.md` |
| plugin-host-agent | `backend/app/plugin_host/**`, `backend/app/api/v1/plugins.py`, `backend/tests/test_plugin_*.py`, `plugins/**`, `docs/plugins.md` |
| translation-agent | `translator/**` |
| flutter-agent | `client/**` |
| qa-agent | `tests/integration/**`, `.github/workflows/**`, `scripts/**`, `docs/QA_REPORT.md` |

Пересечения запрещены: `backend/app/sources/**` принадлежит backend-agent,
`backend/app/plugin_host/**` — plugin-host-agent, и они не правят файлы друг друга.
