# MangaFlow — облачное развёртывание

Цель: **на машине разработчика не запущено ничего** — ни FastAPI, ни PostgreSQL, ни
воркер перевода. Только `git` и, при необходимости, эмулятор Flutter для локальной
проверки клиента. Всё остальное живёт в облаке и собирается GitHub Actions.

---

## 1. Что где живёт

```
┌──────────────────────── GitHub ────────────────────────┐
│  репозиторий (код)                                     │
│  Actions:                                              │
│    ci.yml                → тесты на каждый push/PR     │
│    build-clients.yml     → на тег v*: APK + Desktop ×3 │
│    deploy-backend.yml    → на push в main: деплой API  │
│    scheduled-refresh.yml → 4 раза в сутки: обход глав  │
│    golden.yml            → golden-набор перевода       │
│  Releases: APK, .zip, .AppImage, .dmg, SHA256SUMS      │
└───────────────┬───────────────────────┬────────────────┘
                │ deploy                │ download
                ▼                       ▼
   ┌────────────────────────┐   ┌──────────────────────┐
   │ ВНЕШНИЙ ХОСТИНГ        │   │ Пользователь         │
   │ A: Render Free         │   │ Android: APK         │
   │ B: Oracle Always Free  │   │ Desktop: .exe/.AppImage/.dmg
   │  backend + translator  │   └──────────────────────┘
   │  + PostgreSQL          │
   └────────────────────────┘
```

**GitHub здесь не хостит бэкенд** — и не может: Pages отдаёт только статику,
Codespaces засыпает и не годится для продакшена. GitHub — это хранилище кода,
CI/CD-движок и витрина релизов.

---

## 2. Выбор платформы: Render или Oracle

### Кратко

| | Render Free | Oracle Cloud Always Free |
|---|---|---|
| Время до первого деплоя | **~15 минут** | ~40 минут |
| Засыпает | **да, через 15 мин простоя** | нет |
| RAM | 512 МБ | до 24 ГБ (ARM Ampere) |
| Background Worker | **недоступен на free** | есть (обычный процесс) |
| PostgreSQL | free-тариф с ограничениями и сроком | своя в контейнере, без лимитов |
| Полноценный перевод (torch + OCR) | **невозможен** (512 МБ) | возможен |
| Администрирование | нулевое | обновления, firewall, сертификаты |

### Решение

**Render — быстрый старт. Oracle — рабочий вариант.**

Обоснование, а не вкусовщина:

1. **Background Worker на Render Free не существует.** Он доступен только на платных
   тарифах. Значит, update worker нельзя вынести в отдельный процесс — он работает
   внутри web-сервиса (`MANGAFLOW_UPDATE_ENABLED=true`, планировщик в lifespan).
   Это уже поддерживается бэкендом.
2. **Но во сне планировщик не тикает.** Сервис спит 15 минут из каждых 15+ —
   фоновый обход глав просто не состоится. Обходим внешним триггером:
   `scheduled-refresh.yml` будит сервис и вызывает `POST /updates/refresh`.
   **Важно:** держать Render бодрым пингом каждые 10 минут технически можно, но
   экономически бессмысленно — GitHub биллит минимум 1 минуту за запуск, это
   ~4300 минут/мес при бесплатном лимите 2000. Поэтому мы не боремся со сном,
   а принимаем его.
3. **512 МБ не хватает на машинный перевод.** torch + YOLOv8 + Manga-OCR/PaddleOCR —
   это гигабайты. На Render воркер живёт в **lite-режиме**: numpy-детектор пузырей,
   `stub` OCR, движок `echo`. Контур работает end-to-end, но текст не переводится.
   Для настоящего перевода нужен Oracle (или любой хост с ≥4 ГБ RAM).
4. **Oracle не засыпает** — критерий приёмки №5 (холодный старт) для него просто
   не возникает, а фоновый обход работает штатно, без внешнего cron.

**Практический путь:** начните с Render, чтобы увидеть работающее приложение за
15 минут. Когда понадобится настоящий перевод и фоновые обновления — переезжайте на
Oracle. Переезд дешёвый: те же Docker-образы, та же БД (PostgreSQL), тот же
`docker-compose.prod.yml`. Меняется только `MANGAFLOW_API_BASE_URL` в переменных
репозитория и пересборка релиза.

---

## 3. Вариант A — Render (быстрый старт)

### 3.1 Подготовка

1. Форкните/залейте репозиторий на GitHub (публичный — экономит минуты Actions).
2. Зарегистрируйтесь на [render.com](https://render.com) через GitHub.

### 3.2 Создание сервисов через Blueprint

В репозитории уже лежит `render.yaml`. В Render: **New → Blueprint → выбрать
репозиторий → Apply**. Создадутся:

| Ресурс | Что это |
|---|---|
| `mangaflow-db` | PostgreSQL 16, free |
| `mangaflow-api` | backend (FastAPI + update worker + plugin host), Docker, free |
| `mangaflow-translator` | воркер перевода, lite-режим, Docker, free |

`MANGAFLOW_SECRET_KEY` и `MANGAFLOW_METRICS_TOKEN` Render сгенерирует сам.
Переменные с `sync: false` (`MANGAFLOW_YANDEX_API_KEY` и т.п.) нужно ввести вручную
в панели — в репозитории их нет и быть не должно.

### 3.3 Ключи машинного перевода

Без ключей цепочка `yandex → google → libre → ollama` падает в `echo`, то есть
текст не переводится (страницы отдаются с оригинальным текстом). Чтобы перевод
заработал, задайте в **обоих** сервисах:

- `MANGAFLOW_YANDEX_API_KEY`, `MANGAFLOW_YANDEX_FOLDER_ID` (Yandex Cloud → сервисный аккаунт);
- `MANGAFLOW_GOOGLE_API_KEY` (GCP → Credentials).

и в сервисе `mangaflow-translator` поставьте `MANGAFLOW_MT_ENGINE=yandex`.

### 3.4 Деплой-хуки

**Settings → Deploy Hook** у каждого сервиса → скопировать URL → положить в секреты
GitHub (см. §5). После этого workflow `deploy-backend.yml` начнёт их дёргать.

### 3.5 Адрес бэкенда

Скопируйте публичный URL сервиса `mangaflow-api` (вида
`https://mangaflow-api.onrender.com`) и:

1. GitHub → **Settings → Variables → Actions → New variable**:
   `MANGAFLOW_API_BASE_URL = https://mangaflow-api.onrender.com`
   Это значение зашивается в APK/Desktop при сборке релиза.
2. Продублируйте его в `README.md` (раздел «Адрес бэкенда»).

### 3.6 Проверка

```bash
curl -s https://mangaflow-api.onrender.com/health
# первый запрос может занять 10–30 с — сервис просыпается
curl -s https://mangaflow-api.onrender.com/metrics | head
```

---

## 4. Вариант B — Oracle Cloud Always Free

### 4.1 Создание VM

1. [cloud.oracle.com](https://cloud.oracle.com) → Always Free аккаунт.
2. **Compute → Instances → Create**:
   - Image: **Ubuntu 22.04** (не Oracle Linux — скрипт рассчитан на apt);
   - Shape: **VM.Standard.A1.Flex** (Ampere ARM), 2–4 OCPU, 12–24 ГБ RAM;
   - добавьте свой SSH-ключ;
   - публичный IPv4 — назначить.
3. **Networking → VCN → Security Lists → Default**: добавьте Ingress Rules
   `0.0.0.0/0` на TCP **80** и **443**.
   ⚠️ Это только половина дела: образ Oracle дополнительно режет порты своим
   `iptables`. Скрипт ниже открывает и его.

### 4.2 DNS

A-запись `mangaflow.example.org` → публичный IP VM. **Сделайте это до запуска
скрипта**, иначе Let's Encrypt не выдаст сертификат.

### 4.3 Разовая настройка

```bash
ssh ubuntu@<IP>
sudo apt-get update && sudo apt-get install -y git
REPO_URL=https://github.com/<owner>/<repo>.git \
DOMAIN=mangaflow.example.org \
sudo -E bash -c 'git clone "$REPO_URL" /opt/mangaflow && cd /opt/mangaflow && bash deploy/bootstrap-vm.sh'
```

Скрипт `deploy/bootstrap-vm.sh` (идемпотентен, можно запускать повторно):

1. ставит Docker и compose-v2;
2. открывает 80/443 в `iptables` **и сохраняет правила** (иначе после перезагрузки
   Oracle снова их закроет);
3. клонирует/обновляет репозиторий в `/opt/mangaflow`;
4. создаёт `deploy/.env` из шаблона и **генерирует** `MANGAFLOW_SECRET_KEY`
   и `POSTGRES_PASSWORD` (права 600);
5. рендерит `deploy/nginx.conf` из `deploy/nginx.conf.template` с вашим доменом;
6. выпускает TLS-сертификат Let's Encrypt через webroot;
7. поднимает стек и ждёт `/health`.

После этого откройте `deploy/.env` и заполните ключи MT, затем:

```bash
sudo docker compose -f docker-compose.prod.yml up -d
```

### 4.4 Автопродление сертификата

```bash
sudo crontab -e
# добавьте:
0 3 * * * cd /opt/mangaflow && docker compose -f docker-compose.prod.yml run --rm certbot renew --quiet && docker compose -f docker-compose.prod.yml exec -T nginx nginx -s reload
```

### 4.5 Деплой из GitHub Actions

Добавьте секреты `SSH_HOST`, `SSH_USER` (обычно `ubuntu`), `SSH_KEY`
(приватный ключ целиком, с `BEGIN`/`END`). Workflow сам определит Oracle по наличию
`SSH_HOST` и при пуше в `main` выполнит на VM: `git fetch`, `reset --hard origin/main`,
`docker compose pull && up -d` и `alembic upgrade head` внутри контейнера.

### 4.6 ⚠️ ARM и PaddleOCR

Инстансы Always Free — **ARM (aarch64)**. Для китайского и корейского OCR нужен
PaddlePaddle, который **официальных aarch64-колёс не публикует**. Варианты:

- `MANGAFLOW_OCR_CJK_BACKEND=tesseract` — работает из коробки, качество ниже;
- собрать Paddle из исходников (долго, не гарантировано);
- взять x86-инстанс вне Always Free (платно).

Японский (`manga-ocr`) и lite-детектор на ARM работают штатно. Это ограничение
платформы, а не кода, и оно зафиксировано в `DECISIONS.md`.

---

## 5. Секреты GitHub

**Settings → Secrets and variables → Actions → Secrets**

| Секрет | Обязателен | Назначение | Как получить |
|---|---|---|---|
| `ANDROID_KEYSTORE_BASE64` | для подписанного APK | keystore в base64 | `[Convert]::ToBase64String([IO.File]::ReadAllBytes("mangaflow-release.jks"))` |
| `ANDROID_KEYSTORE_PASSWORD` | для подписанного APK | `storePassword` | из `key.properties` |
| `ANDROID_KEY_ALIAS` | для подписанного APK | `keyAlias` (обычно `mangaflow`) | `scripts/gen_keystore.ps1` |
| `ANDROID_KEY_PASSWORD` | для подписанного APK | `keyPassword` | из `key.properties` |
| `MANGAFLOW_SECRET_KEY` | для деплоя | подпись токенов профилей | `python -c "import secrets;print(secrets.token_urlsafe(48))"` |
| `RENDER_DEPLOY_HOOK_BACKEND` | вариант A | триггер деплоя API | Render → сервис → Deploy Hook |
| `RENDER_DEPLOY_HOOK_TRANSLATOR` | вариант A | триггер деплоя воркера | Render → сервис → Deploy Hook |
| `SSH_HOST` / `SSH_USER` / `SSH_KEY` / `SSH_PORT` | вариант B | доступ к VM | IP VM, `ubuntu`, приватный ключ, `22` |
| `MANGAFLOW_DATABASE_URL` | опц. | прогон миграций из CI | Render → БД → Internal/External URL |
| `YANDEX_API_KEY`, `YANDEX_FOLDER_ID`, `GOOGLE_API_KEY` | опц. | golden-тесты на реальном MT | консоли провайдеров |
| `BLOB_SIGNING_CERT_PFX` + пароль | опц. | подпись Windows-exe | сертификат code signing |

**Settings → Variables → Actions**

| Переменная | Зачем |
|---|---|
| `MANGAFLOW_API_BASE_URL` | адрес API, зашиваемый в сборки и используемый smoke-проверкой |
| `MANGAFLOW_RUN_REMOTE_MIGRATIONS` | `true` — прогонять Alembic из CI, а не полагаться на автозапуск при старте |
| `MANGAFLOW_VM_DIR` | каталог на VM (по умолчанию `/opt/mangaflow`) |

> **Без секретов ничего не падает.** Сборка клиентов пройдёт с debug-подписью и
> предупреждением; `deploy-backend.yml` определит `target=none` и завершится с
> warning. Это сделано специально, чтобы форки и PR оставались зелёными.

---

## 6. Как выпустить релиз

```bash
git tag -a v1.1.0 -m "MangaFlow 1.1.0"
git push origin v1.1.0
```

Дальше автоматически:

1. `build-clients.yml` прогоняет ворота качества (backend pytest + контрактный гейт,
   translator pytest, `flutter analyze` через гейт ошибок, `flutter test`);
2. параллельно `golden.yml` считает метрики перевода;
3. если оба зелёные — матрица собирает APK (split-per-abi) и Desktop под Windows,
   Linux (+AppImage) и macOS (+dmg);
4. `release` прикладывает всё к GitHub Release, добавляет `SHA256SUMS.txt` и тело
   релиза со ссылками на скачивание.

**Проверить, что адрес зашит правильно:** в логе job `build` есть строка
`::notice title=API base URL::В сборку зашивается …`.

---

## 7. Ограничения бесплатных тарифов и как их обойти

### 7.1 Render Free засыпает через 15 минут

| Что происходит | Как обходим |
|---|---|
| Первый запрос **около минуты**. Официально (`render.com/docs/free.md`): сервис останавливается после **15 минут без входящего трафика**, а подъём занимает *«about one minute»*; панель Render пишет мягче — «50 seconds or more» | Клиент держит connect 30 с и **receive 120 с** (двукратный запас над «около минуты»), показывает состояние **«Сервер просыпается»** вместо ошибки и шлёт `/health` при старте приложения, чтобы прогреть инстанс заранее. 60 с здесь было бы впритык — уменьшать нельзя |
| Планировщик не тикает во сне | `scheduled-refresh.yml` будит сервис и вызывает `POST /updates/refresh` 4 раза в сутки |
| Держать бодрым пингом каждые 10 мин | **Не делаем**: 4320 запусков/мес × минимум 1 минута = превышение лимита 2000 минут |

Если холодный старт неприемлем — Oracle: там сна нет, и вся эта секция становится
неактуальной.

### 7.2 Render Free PostgreSQL

Бесплатные тарифы БД меняются (лимит размера, срок жизни, число подключений).
**Проверьте актуальные условия в панели перед тем, как хранить там что-то ценное.**
Заложите регулярный дамп:

```bash
# раз в неделю, локально или в Actions
pg_dump "$MANGAFLOW_DATABASE_URL" --no-owner --format=custom -f mangaflow-$(date +%F).dump
# восстановление
pg_restore --no-owner --clean --if-exists -d "$MANGAFLOW_DATABASE_URL" mangaflow-YYYY-MM-DD.dump
```

Важно: **прогресс чтения, избранное и закладки дублируются в локальном хранилище
клиента** (Hive). Даже полная потеря серверной БД не лишает пользователя библиотеки —
теряются только подписки и очередь обновлений.

### 7.3 Лимиты GitHub Actions

- Публичный репозиторий — минуты бесплатны; приватный — 2000 минут/мес.
- Самое дорогое — матрица Desktop (3 ОС). Она запускается **только на тег**, никогда
  на каждый коммит.
- Кэш: `subosito/flutter-action@v2` с `cache: true`, `actions/setup-python` с
  `cache: pip`.
- Оценка релиза: ~15–25 минут на матрицу из 4 job'ов.

### 7.4 Публичный URL виден всем

| Мера | Где реализована |
|---|---|
| Ограничение частоты 10 r/s (картинки 30 r/s) | `deploy/nginx.conf.template` |
| Rate limiting приложения (per-IP) | `MANGAFLOW_RATE_LIMIT_PER_MINUTE` |
| `/metrics` не отдаётся наружу | nginx возвращает 403; локально доступен на loopback |
| SSRF-защита прокси изображений | `MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS=false` |
| HSTS, `X-Frame-Options: DENY`, `nosniff`, `no-referrer` | nginx |
| OCSP/секреты не логируются | фильтр редактирования в `backend/app/core/logging.py` |

Если нужен закрытый инстанс — добавьте в nginx `auth_basic` или ограничьте
`allow`/`deny` по IP.

---

## 8. Миграция между платформами

Обе платформы используют одни и те же образы и один и тот же `MANGAFLOW_DATABASE_URL`.

**Render → Oracle**

1. `pg_dump` с Render (см. §7.2), `pg_restore` в контейнерную БД на VM;
2. `deploy/.env` на VM: тот же `MANGAFLOW_SECRET_KEY` (иначе разлогинятся профили);
3. GitHub: удалить `RENDER_DEPLOY_HOOK_*`, добавить `SSH_*`;
4. GitHub: переменную `MANGAFLOW_API_BASE_URL` → новый домен;
5. пересобрать релиз (`git tag v1.1.1`) — иначе в APK останется старый адрес.

**Oracle → любой Docker-хостинг**: `docker-compose.prod.yml` переносится как есть.

---

## 9. Диагностика

| Симптом | Причина / решение |
|---|---|
| `deploy-backend.yml` пишет `target=none` | не задан ни `RENDER_DEPLOY_HOOK_BACKEND`, ни `SSH_HOST` |
| Smoke-check упал на 180 с | сервис не запустился: смотрите логи в панели; на Render — проверьте, что health check path `/api/v1/health` |
| `alembic` в контейнере: `Can't locate revision` | образ собран без каталога `alembic/` — пересоберите (это уже исправлено в `backend/Dockerfile`) |
| APK просит адрес заново | `MANGAFLOW_API_BASE_URL` не задан при сборке; проверьте `::notice` в логе |
| `flutter analyze` красный | гейт `scripts/analyze_gate.py` считает ошибкой только `error -`; предупреждения дают аннотацию, не падение |
| Сертификат Let's Encrypt не выпускается | A-запись ещё не разошлась, либо порт 80 закрыт в Security List **или** в iptables |
| После перезагрузки VM пропал доступ | правила iptables не сохранились: `sudo netfilter-persistent save` |
| Плагин не появляется в `/catalog` | `POST /plugins/reload`, затем проверьте `GET /sources` — плагин должен быть `enabled=true` |

---

## 10. Чек-лист верификации

---

## 11. Грабли, проверенные на живом деплое

Всё ниже ломало реальный деплой — с точными формулировками ошибок Render.

### 11.1 Регион базы обязан совпадать с регионом сервисов

`region` у базы **по умолчанию `oregon`**, даже если у сервисов указан `frankfurt`.
Приватная сеть Render работает только внутри одного региона, поэтому внутреннее имя
базы из другого региона не разрешается:

```
File "asyncpg/connect_utils.py", line 802, in _create_ssl_connection
socket.gaierror: [Errno -2] Name or service not known
2026-12-24T15:09:11+0000 ERROR   uvicorn.error: Application startup failed. Exiting.
```

**Всегда указывайте `region` и у `databases`, и у `services` — одно и то же значение.**
Изменить регион после создания нельзя: базу придётся пересоздать.

### 11.2 `DATABASE_URL` приходит без драйвера

Render отдаёт `postgresql://user:pass@host/db`, а приложение асинхронное
(`AsyncSession`). На голом `postgresql://` SQLAlchemy выбирает синхронный psycopg
и падает ещё до старта:

```
ModuleNotFoundError: No module named 'psycopg'
ERROR   uvicorn.error: Application startup failed. Exiting.
```

`Settings._normalise_database_url` приводит схему к `postgresql+asyncpg://` и
переименовывает `sslmode` в `ssl` (asyncpg не понимает libpq-параметр). Тот же приём
применён к адресу воркера перевода (`fromService: property: hostport` даёт
`host:port` без схемы).

### 11.3 `dockerBuildArgs` в спеке Blueprint не существует

```
Error:
field dockerBuildArgs not found in type file.Service
```

Передавать build-arg'и из Blueprint нельзя. В `translator/Dockerfile`
`ARG INSTALL_FULL=false` стоит по умолчанию, поэтому lite-режим получается сам,
а поле из `render.yaml` надо просто убрать.

### 11.4 Blueprint из публичного URL и авто-деплой

Подключение репозитория по публичному URL (без Render GitHub App) не требует
авторизации, но отключает PR Previews и Auto-Deploy. Авто-деплой при этом работает
через `deploy-backend.yml` + deploy hook Render — добавьте его в секреты
`RENDER_DEPLOY_HOOK_BACKEND`.

### 11.5 `Manual sync` не пересобирает сервисы

Sync перечитывает `render.yaml` и приводит к нему **ресурсы**, но не запускает
пересборку кода. Если менялся код, а не конфигурация, нужен
*сервис → Manual Deploy → Deploy latest commit*.

### 11.6 Render добавляет суффикс к внутреннему имени сервиса

Внутреннее имя воркера оказалось `mangaflow-translator-vk3t`, а не
`mangaflow-translator` (Render добавляет суффикс для уникальности). Именно поэтому
адрес воркера задаётся через `fromService: property: hostport`, а не строкой —
подстановка подхватила фактическое имя:

```json
"translator": {"configured": true, "url": "http://mangaflow-translator-vk3t:10000", "reachable": false}
```

### 11.7 `translator.reachable: false` при живом воркере — это норма

В `/health` бэкенда воркер может показываться недоступным, хотя его публичный
`/health` отвечает 200. Причина — бесплатный тариф: спящий инстанс поднимается до
50 с, а `MANGAFLOW_TRANSLATOR_HEALTH_TIMEOUT` по умолчанию 3 с. Первый реальный
запрос на перевод «разбудит» воркер и уложится в `MANGAFLOW_TRANSLATOR_TIMEOUT`
(180 с). Если хотите, чтобы индикатор не мигал, поднимите health-таймаут до ~60 с —
ценой того, что `/health` будет отвечать медленнее.

### 11.8 Метрики в проде закрыты токеном

Render генерирует `MANGAFLOW_METRICS_TOKEN` (`generateValue: true`), и `/metrics`
отдаёт **401** без заголовка. Это правильное поведение: наружу метрики не должны
уходить. Для доступа передайте `Authorization: Bearer <токен>` (значение смотрите
в панели Render → сервис → Environment).

## 12. Результат живого развёртывания (24.12.2026)

| Что проверено | Результат |
|---|---|
| `GET /health` | 200, `status: ok`, `database: ok`, `api_version: 2` |
| Плагинная песочница | `sandbox.available: true`, `runtime: wasm` |
| Фоновый воркер | `scheduler.running: true`, интервал 60 мин |
| `GET /api/v1/catalog` | 200, **96 108** тайтлов — источник MangaDex работает |
| `GET /api/v1/sources` | `mangadex` и `localfolder` — `enabled=true, healthy=true` |
| Воркер перевода `/health` | 200, golden-отчёт: 12 страниц, IoU 0.769 (реальный детектор), CER/BLEU `mock`, COMET `skipped` |
| `GET /metrics` | 401 — закрыт токеном (ожидаемо) |

Регион всех трёх ресурсов — **Frankfurt**. База `mangaflow-db`, PostgreSQL 16,
бесплатный тариф, срок жизни до 23.01.2027.

### 12.1 Чего проверить не удалось: реальный холодный старт

Замер **не состоялся**: в чистом окне 16 минут без единого запроса бесплатный
инстанс **не уснул** — `uptime_s` продолжал расти, ответ пришёл за 0.2 с. То есть
наблюдать подъём не получилось, и «переживает ли клиент холодный старт» проверено
не эмпирически, а по документации Render.

Отдельно: при замере нельзя опрашивать сервис по кругу — **каждый запрос сбрасывает
счётчик простоя**, поэтому «проверяю каждые 10 минут» не даёт инстансу уснуть
никогда. Корректная схема — одно окно простоя без единого запроса, затем один замер.

| # | Критерий | Как проверить | Ожидаемый результат |
|---|---|---|---|
| 1 | Тег `v*` → APK + Desktop в Releases | `git tag v1.0.0 && git push origin v1.0.0`, открыть Actions и Releases | 4 job'а зелёные, в релизе ≥6 файлов + `SHA256SUMS.txt` |
| 2 | APK ставится и запускается | скачать `app-arm64-v8a-release.apk`, `adb install -r`, открыть | приложение запускается, каталог грузится |
| 3 | Desktop работает с тем же бэкендом | распаковать `.zip`, запустить `mangaflow.exe` | тот же каталог, что и на Android |
| 4 | Бэкенд отвечает по HTTPS | `curl -s https://<домен>/health` | HTTP 200, `"status":"ok"`, `"database":"ok"` |
| 5 | Холодный старт переживается | не трогать Render 20 минут, затем открыть приложение | «Сервер просыпается», затем данные без ошибки |
| 6 | Автодеплой при push в main | изменить `backend/README.md`, запушить | `deploy-backend.yml` запустился и задеплоил |
| 7 | Миграции применяются | `curl https://<домен>/health` → `database: ok`; на VM `docker compose exec backend python -m alembic current` | `0003_reader_settings (head)` |
| 8 | Секреты не утекают | в логах job'ов поискать значения паролей/ключей | не найдено; секреты только в `env:` |
| 9 | На машине разработчика ничего не запущено | `Get-NetTCPConnection -State Listen \| ? LocalPort -in 8000,5432,8010` | пусто |
| 10 | Инструкция воспроизводима | пройти §3 или §4 на чистом аккаунте | за ≤40 минут получен работающий `/health` |
