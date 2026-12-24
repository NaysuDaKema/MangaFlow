# STATUS — MangaFlow v2

Обновлено: 2026-12-24 (сессия 2). Ведётся по фактам: каждая строка подтверждена
командой, логом или ссылкой.

## Блокеры, требующие человека

Ни один открытый блокер не остановил работу — по правилу брифа они фиксируются,
а конвейер продолжается.

### B-1. GitLab — ЗАКРЫТ как ненужный

**Дата закрытия:** 2026-12-24. GitLab не используется; GitHub — единственный
центр управления, CI/CD и отката (решение D-22). `.gitlab-ci.yml` удалён.

### B-2. OAuth-приложения не зарегистрированы (блокирует только OAuth-провайдеров)

Проверено: отсутствуют все 10 переменных — `VK_CLIENT_ID`, `VK_CLIENT_SECRET`,
`DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET`, `GOOGLE_CLIENT_ID`,
`GOOGLE_CLIENT_SECRET`, `YANDEX_CLIENT_ID`, `YANDEX_CLIENT_SECRET`,
`APPLE_CLIENT_ID`, `APPLE_CLIENT_SECRET`, плюс `OAUTH_REDIRECT_URL`.

**Что нужно:** зарегистрировать приложения у провайдеров; redirect URL, например
`http://localhost:8000/api/v1/auth/oauth/<provider>/callback`.

**Важно:** блокирует ТОЛЬКО OAuth. Локальная авторизация (email+password,
Argon2id, JWT+refresh, rate limiting, audit) — подэтап E5a, от B-2 не зависит.
Агент не регистрирует приложения, не проходит капчу и не оплачивает сервисы.

### B-3. Токены хостингов не в env

`RENDER_API_KEY`, `HF_TOKEN`, `ORACLE_SSH_KEY` отсутствуют. Деплой v1 на Render
при этом работает: `Deploy to Render (hooks)=success`, `Smoke check (/health)=success`,
`https://mangaflow-api.onrender.com/health` → 200.

**Новый секрет для резервирования:** `MIRROR_REMOTE_URL` — без него
`.github/workflows/mirror.yml` пропускает зеркалирование (с предупреждением), но
bundle всё равно собирается.

### B-4. MT-ключи отсутствуют (ограничивает качество перевода)

`MANGAFLOW_YANDEX_API_KEY` / `MANGAFLOW_GOOGLE_API_KEY` не заданы. Golden-отчёт
честно помечает CER/BLEU как `mock`, COMET как `skipped`.

---

## Статус этапов

| Этап | Статус | Факт |
|---|---|---|
| **E1.** Контракты и решения | **выполнен** | тег `v1-baseline`, `DECISIONS.md` D-20…D-25 |
| **E2.** Rust-бэкенд | **в работе** | см. разбивку ниже |
| E3. Update worker + plugin host | не начат | — |
| E4. Translation worker | не начат | Python-версия: 146 тестов, golden 12 страниц |
| **E5a.** Локальная авторизация | не начат | OAuth-часть заблокирована B-2 |
| E5b. OAuth-провайдеры | **заблокирован** B-2 | — |
| E6. Расширение базы | не начат | Python-версия: 96 108 тайтлов из MangaDex |
| E7. Flutter + Rust-ядро | не начат | Flutter v1: 219 тестов |
| E8. UI-полировка | не начат | — |
| **E9.** GitHub CI/CD, защита, резерв | **выполнен** | см. разбивку ниже |
| E10. Приёмка | не начат | — |

## E2 — что именно сделано и что нет

| Пункт | Статус | Доказательство |
|---|---|---|
| Cargo-workspace, 4 крейта | **готово** | `cargo build --workspace` exit=0 |
| `mf-dedup`: нормализация, оценка, пороги | **готово** | 12 тестов; паритет с Python 10/10, допуск 1e-9 |
| `mf-sync`: LWW, окно 300 с, ETag | **готово** | 9 тестов |
| `mf-contracts`: типы API | **готово** | 6 тестов |
| **27 таблиц в SQLx-миграции** | **готово** | `rust/migrations/0001_initial.sql`, 27 `CREATE TABLE`, 12 771 байт |
| **Паритетный тест схемы** | **готово** | `tests/integration/test_rust_schema.py` — 4 теста: набор таблиц, отсутствие легаси, наличие в моделях, совпадение колонок |
| `mf-server`: Axum `/health`, `/metrics` | **готово** | 3 теста |
| **12/12 эндпоинтов** | **2/12** | `/health`, `/metrics` работают; остальные 10 отдают честный `501` (D-23) |
| Бенчмарки criterion на `/health`, `/metrics` | не начато | — |

### Находка при генерации схемы

В Python-метаданных **35 таблиц**, а контракт v2 — **27**. Восемь лишних
(`cached_chapters`, `cached_titles`, `downloads`, `favorites`, `profiles`,
`settings`, `source_configs`, `translation_cache`) — легаси v1, чью роль заняли
`library`/`bookmarks`/`subscriptions`. В схему v2 они **не включены**, и тест
`test_legacy_tables_are_not_smuggled_in` не даст вернуть их обратно.

## E9 — GitHub как центр (выполнено)

| Пункт | Артефакт |
|---|---|
| CI для Rust | `.github/workflows/rust.yml`: fmt, clippy `-D warnings`, test, паритет с Python, `cargo-deny` |
| `cargo deny` | `rust/deny.toml` — лицензии, уязвимости, дубли, источники |
| Dependabot | `.github/dependabot.yml` — cargo, pub, pip ×2, actions, docker; группировка мелких апдейтов |
| Secret scanning | `.github/workflows/gitleaks.yml` (push + еженедельный полный скан истории) + push protection в настройках репозитория |
| **Outbound-резервирование** | `.github/workflows/mirror.yml`: `git push --mirror` во внешний remote ежесуточно и на тег; `git bundle` со всей историей, **проверяемый клонированием из файла**, прикладывается к артефактам и релизу |
| Пайплайн на тег | `build-clients.yml` (APK split-per-abi + Desktop ×3), `mirror.yml` прикладывает bundle к релизу |
| Branch protection / rulesets | **требует ручного шага человека** — настройки репозитория, а не файл в git |

## Проверено в этой сессии (факты)

```
cargo fmt --all --check                      exit=0
cargo clippy --workspace --all-targets -D warnings   exit=0
cargo test --workspace                       30 passed; 0 failed
tests/parity_dedup.py <rust.json>            СОВПАДЕНИЕ: все 10 пар (допуск 1e-09)
pytest tests/integration/test_rust_schema.py 4 passed
валидность YAML                               9 файлов .github/ — OK
порты 8000/5432/8010                          свободны (критерий приёмки 8)
```

**Поймано собственным гейтом:** `cargo fmt --all --check`, добавленный в
`rust.yml`, падал на `examples/parity.rs` — код был отформатирован до коммита.
Без прогона этой команды CI стал бы красным на первом же запуске.

## Чего НЕ сделано и почему

Перенос 12 эндпоинтов, авторизация, расширение базы, Rust-ядро в клиенте и
UI-полировка — это программа на месяцы. В этой сессии закрыты E1, E9, схема БД
(27 таблиц с паритетным тестом) и ядро дедупликации/синхронизации с доказанным
паритетом. Незавершённые этапы **сознательно не помечены выполненными**:
заглушка, возвращающая `200 {}`, сделала бы CI зелёным и соврала бы клиенту.
