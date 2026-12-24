# MangaFlow

[![CI](https://github.com/NaysuDakema/MangaFlow/actions/workflows/ci.yml/badge.svg)](../../actions/workflows/ci.yml)
[![Build clients](https://github.com/NaysuDakema/MangaFlow/actions/workflows/build-clients.yml/badge.svg)](../../actions/workflows/build-clients.yml)
[![Deploy backend](https://github.com/NaysuDakema/MangaFlow/actions/workflows/deploy-backend.yml/badge.svg)](../../actions/workflows/deploy-backend.yml)
[![Release](https://img.shields.io/github/v/release/NaysuDakema/MangaFlow?display_name=tag)](../../releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

> **Замените `NaysuDakema/MangaFlow` на свой репозиторий** — иначе бейджи не отрисуются.

**Скачать готовое:** [Releases](../../releases) — APK для Android, `.zip` для Windows,
`.AppImage`/`.tar.gz` для Linux, `.dmg` для macOS. Установка — [`docs/INSTALL.md`](docs/INSTALL.md).

**Развернуть сервер в облаке (на вашей машине не будет запущено ничего):**
[`docs/CLOUD_DEPLOY.md`](docs/CLOUD_DEPLOY.md) — Render за ~15 минут или
Oracle Always Free за ~40 минут.

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/NaysuDakema/MangaFlow)

Кнопка выше разворачивает бэкенд, воркер перевода и PostgreSQL по `render.yaml`
одним подтверждением. После деплоя задайте переменную репозитория
`MANGAFLOW_API_BASE_URL` — она зашивается в сборки клиентов.

### Работающий экземпляр

| Сервис | Адрес | Состояние |
|---|---|---|
| Backend API | <https://mangaflow-api.onrender.com> | живой, `/health` → 200 |
| Воркер перевода | <https://mangaflow-translator-vk3t.onrender.com> | живой, `/health` → 200 |
| Каталог | <https://mangaflow-api.onrender.com/api/v1/catalog> | 96 108 тайтлов из MangaDex |
| Метрики | `/metrics` | закрыты токеном (`MANGAFLOW_METRICS_TOKEN`), снаружи 401 |

Проверено вживую 24.12.2026: `database: ok`, `sandbox: available (wasm)`,
`scheduler: running`, оба источника `healthy`. Оба сервиса на бесплатном тарифе,
поэтому засыпают — первый запрос после простоя занимает до 50 секунд.

**Self-hosted агрегатор манги, манхвы и маньхуа с автоматическим переводом на русский язык.**
Кроссплатформенный клиент (Android · Windows · Linux · macOS) + собственный бэкенд + воркер
перевода изображений.

> **Юридически.** MangaFlow — это *читалка и движок*, а не библиотека контента.
> В поставке **нет ни каталога, ни тайтлов, ни глав, ни обложек**. Приложение не содержит
> ссылок на пиратские ресурсы. Источники подключаются пользователем как плагины, и
> ответственность за использование каждого источника лежит на пользователе.
> Режим использования — self-hosted / личный. Подробнее: [`docs/LEGAL.md`](docs/LEGAL.md).
>
> MangaFlow не связан и не аффилирован ни с одним порталом манги, издательством или
> переводческой группой. Названия, логотипы и фирменный стиль третьих сторон не используются.

---

## Облачная схема (рекомендуемый режим)

На машине разработчика **ничего не запущено**: только `git`. Бэкенд и воркеры живут
на внешнем бесплатном хостинге, GitHub занимается сборкой и доставкой.

```
GitHub                          Внешний хостинг              Пользователь
─────────────────────────────   ──────────────────────────   ──────────────────────
код                             A) Render Free               Android: APK из Releases
ci.yml            (push/PR)       backend + translator(lite) Desktop: .zip/.AppImage/.dmg
build-clients.yml (тег v*)        + PostgreSQL free
deploy-backend.yml(push main)   B) Oracle Always Free ← рекоменд.
scheduled-refresh.yml (cron)      backend + translator(full)
golden.yml        (PR)            + PostgreSQL + nginx/TLS
      │                                   ▲
      └──── Releases: APK, Desktop ───────┘   только git push
            + SHA256SUMS
```

Почему так, а не «GitHub как хостинг»: Pages отдаёт только статику и не запускает
FastAPI, Codespaces засыпает и не годится для продакшена. GitHub — это хранилище,
CI/CD и витрина релизов.

| Документ | О чём |
|---|---|
| [`docs/CLOUD_DEPLOY.md`](docs/CLOUD_DEPLOY.md) | пошаговое развёртывание Render / Oracle, секреты, лимиты, диагностика |
| [`docs/INSTALL.md`](docs/INSTALL.md) | как пользователь ставит APK/Desktop и указывает адрес сервера |

---

## Что это

| Слой | Технология | Каталог |
|---|---|---|
| Клиент (Android + Desktop) | Flutter 3.24 / Dart 3.5 | [`client/`](client/) |
| Бэкенд (REST API, каталог, библиотека, кэш) | FastAPI + SQLAlchemy 2 (async) | [`backend/`](backend/) |
| Воркер перевода изображений | FastAPI + YOLOv8 + Manga-OCR/PaddleOCR + MT + Pillow | [`translator/`](translator/) |
| Слой источников | Плагинные адаптеры (`search/getTitle/getChapters/getPages`) | [`backend/app/sources/`](backend/app/sources/) |

```
┌──────────────────────── Flutter (одна кодовая база) ─────────────────────────┐
│  Android APK            Windows .exe        Linux .AppImage    macOS .dmg    │
│  bottom nav · свайпы    sidebar · сетка     хоткеи · сетка     …             │
└───────────────────────────────┬──────────────────────────────────────────────┘
                                │ REST /api/v1  (+ Bearer локального профиля)
                    ┌───────────▼───────────┐        ┌──────────────────────────┐
                    │   backend (FastAPI)   │  HTTP  │  translator (FastAPI)    │
                    │  каталог · библиотека │───────▶│  YOLO → OCR → MT → render│
                    │  кэш · rate limit     │        │  кэш по хэшу страницы    │
                    └───────────┬───────────┘        └──────────────────────────┘
                                │ plugin API
                    ┌───────────▼───────────┐
                    │  source adapters      │  ← пользователь добавляет сам
                    │  mangadex · local · … │
                    └───────────────────────┘
```

---

## Быстрый старт (5 минут, без GPU и без API-ключей)

```bash
# 1. Бэкенд
cd backend
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
python run.py                                    # http://127.0.0.1:8000/api/v1/health

# 2. Воркер перевода (lite-режим: без torch, движок echo)
cd ../translator
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python run.py                                    # http://127.0.0.1:8100/health

# 3. Клиент
cd ../client
flutter pub get && flutter gen-l10n
flutter run -d windows                           # или -d linux / -d macos / -d <android-device>
```

Проверка сквозного сценария:

```bash
curl http://127.0.0.1:8000/api/v1/health
curl "http://127.0.0.1:8000/api/v1/catalog?page=1&page_size=5"
curl -X POST http://127.0.0.1:8000/api/v1/translate \
     -H 'content-type: application/json' \
     -d '{"page_url":"https://example.org/page1.png","target_lang":"ru"}'
```

---

## Документация

| Файл | О чём |
|---|---|
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | компоненты, потоки данных, схема БД, решения и компромиссы |
| [`docs/API.md`](docs/API.md) | **замороженный контракт** REST API бэкенда и воркера |
| [`docs/CLIENT_SPEC.md`](docs/CLIENT_SPEC.md) | структура Flutter-проекта, экраны, тема, правила UX |
| [`docs/BUILD.md`](docs/BUILD.md) | сборка APK (подпись, split-per-abi) и Desktop (.exe/.AppImage/.dmg) |
| [`docs/SOURCES.md`](docs/SOURCES.md) | как писать плагин-источник, готовые примеры, безопасность |
| [`docs/LEGAL.md`](docs/LEGAL.md) | правовая модель, что можно и чего нельзя |

---

## Возможности

**Клиент**

- Каталог: поиск, жанры, теги, тип (манга/манхва/маньхуа), статус, год, язык оригинала, сортировка, бесконечная прокрутка.
- Карточка тайтла: обложка, описание, список глав, статус перевода, «Читать»/«Продолжить», избранное, скачивание глав.
- Библиотека: избранное, история, закладки, скачанное — полностью офлайн.
- Читалка: постраничный режим и вертикальный вебтун, зум, двойной тап, свайпы, предзагрузка, прогресс, переключатель **«Оригинал / Перевод»**.
- Настройки: адрес бэкенда + проверка связи, язык перевода, автоперевод, качество изображений, кэш, тема, локаль.
- Локальные профили без регистрации.
- Desktop: левая панель, широкая сетка, горячие клавиши. Android: нижняя навигация, bottom sheet фильтров, жесты.

**Бэкенд**

- Плагинная архитектура источников; в поставке только легальные/локальные адаптеры.
- Кэш метаданных и страниц, прокси изображений с защитой от SSRF, rate limiting, circuit breaker для источников.
- SQLite локально, PostgreSQL в docker-compose.
- Логи без токенов и персональных данных.

**Воркер перевода**

- YOLOv8 для детекции пузырей (+ lite-фолбэк без ML-зависимостей).
- Manga-OCR (ja) / PaddleOCR (zh, ko) / Tesseract / stub.
- Yandex · Google · LibreTranslate · Ollama · echo (офлайн).
- Рендер с затиранием оригинала, подбором кегля, автопереносом и поддержкой кириллицы.
- Кэш по `sha256(изображение) + языки + движок`.

---

## Лицензия

MIT — см. [`LICENSE`](LICENSE). Лицензия распространяется на **код**; контент, получаемый
через источники, лицензией не покрывается и остаётся собственностью правообладателей.
