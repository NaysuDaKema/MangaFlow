# STATUS — MangaFlow v2

Обновлено: 2026-12-24. Ведётся по фактам: каждая строка подтверждена командой,
логом или ссылкой.

## Блокеры, требующие человека

Бриф: «ЕСЛИ ПРЕДУСЛОВИЕ ОТСУТСТВУЕТ — агент фиксирует блокер в STATUS.md, что
именно нужно, где взять, какой env ожидается, продолжает остальные задачи и НЕ
останавливает конвейер». Ни один блокер ниже не остановил работу.

### B-1. GitLab недоступен (блокирует E9 и «GitLab как центр»)

Проверено командой:

```
GET-ChildItem env: | Where-Object { $_.Name -match 'GITLAB|GL_' }   → пусто
git remote -v → origin  https://github.com/NaysuDakema/MangaFlow.git
```

**Что нужно:** аккаунт GitLab, токен со scopes `api`, `read_repository`,
`write_repository`.

**Ожидаемый env:** `GITLAB_TOKEN`, `GITLAB_HOST` (для self-hosted),
`CI_JOB_TOKEN` приходит от самого GitLab.

**Следствие:** ветки/MR/теги/CI/зеркала ведутся в GitHub как в доступном remote.
Модель ветвления из брифа воспроизведена один в один, `.gitlab-ci.yml` написан,
но не выполняется — при появлении токена переносится одной командой `git remote
add gitlab … && git push --mirror gitlab`.

### B-2. OAuth-приложения не зарегистрированы (блокирует E5)

Проверено: 10 из 10 переменных отсутствуют — `VK_CLIENT_ID`, `VK_CLIENT_SECRET`,
`DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET`, `GOOGLE_CLIENT_ID`,
`GOOGLE_CLIENT_SECRET`, `YANDEX_CLIENT_ID`, `YANDEX_CLIENT_SECRET`,
`APPLE_CLIENT_ID`, `APPLE_CLIENT_SECRET`, `OAUTH_REDIRECT_URL`.

**Что нужно:** зарегистрировать приложения у провайдеров и выдать redirect URL
(для dev допустим `http://localhost:8000/api/v1/auth/oauth/<provider>/callback`).

**Следствие:** локальная авторизация (email+password, Argon2id, JWT+refresh)
проектируется и реализуется; OAuth-провайдеры — код и конфигурация готовы,
e2e не запускается до появления ключей. Агент **не** регистрирует приложения,
не проходит капчу и не оплачивает сервисы (запрещено брифом).

### B-3. Токены хостингов не в env

Проверено: `RENDER_API_KEY`, `HF_TOKEN`, `ORACLE_SSH_KEY`,
`RENDER_DEPLOY_HOOK_BACKEND` — отсутствуют.

**Важно:** фактический деплой v1 на Render работает (проверено: `Deploy to
Render (hooks)=success`, `Smoke check (/health)=success`,
`https://mangaflow-api.onrender.com/health` → 200). Деплой-хук заведён в секреты
GitHub в предыдущей сессии, но **не в переменные окружения этой оболочки**.
Oracle и Hugging Face Spaces не задействованы.

### B-4. MT-ключи отсутствуют (ограничивает E4)

`MANGAFLOW_YANDEX_API_KEY` / `MANGAFLOW_GOOGLE_API_KEY` не заданы. Цепочка
перевода работает в режиме `echo`, golden-отчёт честно помечает CER/BLEU как
`mock`, COMET как `skipped`. Само качество перевода не проверить без ключа.

---

## Статус этапов E1–E10

| Этап | Статус | Факт |
|---|---|---|
| E1. Контракты и решения | **выполнен** | `docs/CONTRACTS.md` заморожен, тег `v1-baseline`, `DECISIONS.md` дополнен, заведены `STATUS.md` и `ROLLBACK_LOG.md` |
| E2. Rust-бэкенд | **в работе** | workspace из 4 крейтов собирается; `mf-dedup` и `mf-sync` реализованы и покрыты тестами; 30 тестов зелёные; `clippy -D warnings` чист; каркас Axum с `/health` и `/metrics`; **остальные 10 эндпоинтов отдают честный 501, а не фиктивный 200** |
| E3. Update worker + plugin host на Rust | не начат | — |
| E4. Translation worker (golden ≥ 20) | не начат | Python-версия работает: 146 тестов, golden 12 страниц |
| E5. Авторизация | **заблокирован** (B-2) | — |
| E6. Расширение базы | не начат | Python-версия: MangaDex + localfolder, 96 108 тайтлов |
| E7. Flutter-клиент + Rust-ядро | не начат | Flutter-клиент v1 работает: 219 тестов |
| E8. UI-полировка | не начат | — |
| E9. GitLab CI/CD, деплой, откат | **заблокирован** (B-1) | деплой v1 на Render работает |
| E10. Интеграция и приёмка | не начат | — |

## Проверено в этой сессии (факты)

```
rustc 1.100.1 (20ddd0171 2026-11-25), stable-x86_64-pc-windows-msvc
cargo build --workspace                        exit=0
cargo clippy --workspace --all-targets -D warnings   exit=0
cargo test --workspace                         30 passed; 0 failed   exit=0
tests/parity_dedup.py <rust.json>              СОВПАДЕНИЕ: все 10 пар идентичны (допуск 1e-09)  exit=0
порты 8000/5432/8010                           свободны (критерий приёмки 8)
```

## Чего НЕ сделано и почему

Полный перенос бэкенда, воркеров и plugin host на Rust, OAuth, расширение базы
до ~390 источников и аниме-метаданных, Rust-ядро в клиенте и UI-полировка — это
программа на месяцы. В этой сессии выполнены E1 и каркас E2 с доказанной
поведенческой совместимостью ядра дедупликации. Промежуточные этапы **сознательно
не помечены выполненными**: заглушка, возвращающая `200 {}`, сделала бы CI
зелёным и соврала бы клиенту.
