# MangaFlow — сборка и развёртывание

Оглавление: [Требования](#0-требования) · [Бэкенд](#1-бэкенд) · [Воркер перевода](#2-воркер-перевода) ·
[Клиент: первый запуск](#3-клиент-первый-запуск) · [Android APK](#4-android-apk) ·
[Desktop](#5-desktop) · [Docker](#6-docker) · [CI](#7-ci) · [Диагностика](#8-диагностика)

---

## 0. Требования

| Компонент | Версия | Зачем |
|---|---|---|
| Flutter SDK | 3.24+ (stable), Dart 3.5+ | клиент |
| Android SDK | Platform 34, Build-Tools 34, JDK 17 | APK |
| Python | 3.10 – 3.12 | бэкенд и воркер |
| Visual Studio 2022 (Desktop C++) | с workload «Desktop development with C++» | Windows-сборка |
| clang, cmake, ninja, GTK 3 dev | `apt install clang cmake ninja-build libgtk-3-dev` | Linux-сборка |
| Xcode 15+ | — | macOS-сборка |

Проверка окружения:

```bash
flutter doctor -v
python --version
```

---

## 1. Бэкенд

```bash
cd backend
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env            # Windows: copy .env.example .env
python run.py                   # -> http://127.0.0.1:8000/api/v1/health
```

Тесты и линт:

```bash
pip install -r requirements-dev.txt
pytest -q
ruff check app
```

Переменные окружения — [`docs/API.md`, раздел 11](API.md#11-переменные-окружения).
Ключевые:

| Переменная | Значение по умолчанию | Смысл |
|---|---|---|
| `MANGAFLOW_DATABASE_URL` | `sqlite+aiosqlite:///./data/mangaflow.db` | БД |
| `MANGAFLOW_SOURCES` | `mangadex,localfolder` | какие встроенные адаптеры включить |
| `MANGAFLOW_TRANSLATOR_URL` | `http://127.0.0.1:8100` | воркер перевода |
| `MANGAFLOW_RATE_LIMIT_PER_MINUTE` | `120` | лимит на IP |
| `MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS` | `false` | разрешить прокси на приватные адреса (нужно для локальных источников) |
| `MANGAFLOW_SECRET_KEY` | `change-me-in-production` | подпись локальных токенов — **обязательно заменить** |

---

## 2. Воркер перевода

### Lite (без ML, работает сразу, без ключей)

```bash
cd translator
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python run.py                   # -> http://127.0.0.1:8100/health
```

Lite-режим использует CV-фолбэк детекции и движок `echo` — страница обрабатывается
и отдаётся, но текст остаётся исходным. Этого достаточно, чтобы проверить весь контур.

### Full (YOLOv8 + Manga-OCR + PaddleOCR)

```bash
pip install -r requirements-full.txt
# CPU-only torch, если нет NVIDIA:
pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
```

Веса детектора пузырей — в `translator/models/bubble_yolov8n.pt`
(см. `translator/models/README.md`). Без файла автоматически включается lite-детектор,
сервис не падает.

Шрифт с кириллицей обязателен для рендера:

```bash
mkdir -p translator/fonts
curl -L -o translator/fonts/NotoSans-Regular.ttf \
  https://github.com/notofonts/noto-fonts/raw/main/hinted/ttf/NotoSans/NotoSans-Regular.ttf
```

`MANGAFLOW_FONT_PATH` указывает на файл шрифта.

### Движки перевода

| Движок | Что нужно | Сеть |
|---|---|---|
| `echo` (по умолчанию) | ничего | нет |
| `yandex` | `MANGAFLOW_YANDEX_API_KEY`, `MANGAFLOW_YANDEX_FOLDER_ID` | да |
| `google` | `MANGAFLOW_GOOGLE_API_KEY` | да |
| `libre` | self-hosted LibreTranslate (`MANGAFLOW_LIBRETRANSLATE_URL`) | локально |
| `ollama` | Ollama + модель (`MANGAFLOW_OLLAMA_MODEL`) | локально |

Проверка:

```bash
curl http://127.0.0.1:8100/health
curl -X POST http://127.0.0.1:8100/translate-text \
  -H 'content-type: application/json' \
  -d '{"texts":["こんにちは"],"source_lang":"ja","target_lang":"ru"}'
```

---

## 3. Клиент: первый запуск

Каталог `client/` содержит **только `lib/`, `test/`, `pubspec.yaml` и
`platform_overrides/`**. Платформенные папки (`android/`, `windows/`, `linux/`, `macos/`)
генерируются Flutter'ом и затем перекрываются нашими проверенными файлами:

```powershell
# Windows (PowerShell) — из корня репозитория
pwsh -File scripts/bootstrap_client.ps1
```

```bash
# Linux / macOS
bash scripts/bootstrap_client.sh
```

Скрипт делает ровно три вещи:

1. `flutter create --platforms=android,windows,linux,macos --org app.mangaflow --project-name mangaflow .` внутри `client/`;
2. копирует `client/platform_overrides/**` поверх результата;
3. `flutter pub get` + `flutter gen-l10n`.

После этого:

```bash
cd client
flutter run -d windows      # или -d linux / -d macos
flutter run -d <device-id>  # Android
```

В настройках приложения укажите адрес бэкенда:

| Где запущен клиент | Адрес |
|---|---|
| Desktop (та же машина) | `http://127.0.0.1:8000` |
| Android-эмулятор | `http://10.0.2.2:8000` (по умолчанию) |
| Android-телефон в одной сети с ПК | `http://192.168.x.x:8000` |
| Удалённый сервер | `https://manga.example.com` |

Кнопка **«Проверить подключение»** дергает `GET /health` и показывает версию бэкенда и
доступность воркера перевода.

---

## 4. Android APK

### 4.1 Разовый keystore

```powershell
pwsh -File scripts/gen_keystore.ps1
```

Скрипт создаёт `client/android/app/mangaflow-release.jks` и
`client/android/app/key.properties` (оба в `.gitignore`). Тот же результат вручную:

```bash
keytool -genkeypair -v \
  -keystore client/android/app/mangaflow-release.jks \
  -storetype JKS -keyalg RSA -keysize 2048 -validity 10000 \
  -alias mangaflow -storepass '<пароль>' -keypass '<пароль>' \
  -dname "CN=MangaFlow, OU=Self-hosted, O=MangaFlow, L=, S=, C="
```

`client/android/app/key.properties`:

```properties
storePassword=<пароль>
keyPassword=<пароль>
keyAlias=mangaflow
storeFile=mangaflow-release.jks
```

`android/app/build.gradle.kts` читает этот файл; **если файла нет — release-сборка
подписывается debug-ключом** и в лог печатается предупреждение. Это позволяет CI и
«просто попробовать» собирать APK без секретов, но для распространения нужен свой ключ.

### 4.2 Сборка

```bash
cd client
flutter clean
flutter pub get
flutter build apk --release --split-per-abi
```

Артефакты:

```
client/build/app/outputs/flutter-apk/
├── app-armeabi-v7a-release.apk     # старые 32-битные устройства
├── app-arm64-v8a-release.apk       # почти все современные телефоны
└── app-x86_64-release.apk          # эмуляторы
```

Универсальный APK (все ABI в одном файле, больше размером):

```bash
flutter build apk --release
# -> build/app/outputs/flutter-apk/app-release.apk
```

Android App Bundle для Google Play:

```bash
flutter build appbundle --release
# -> build/app/outputs/bundle/release/app-release.aab
```

Обёртки: `scripts/build_apk.ps1` (Windows) и `scripts/build_apk.sh` (Linux/macOS) —
делают `clean → pub get → gen-l10n → assemble`, копируют итог в `dist/` и печатают
`sha256`/размер. Флаги: `-Universal`, `-Bundle`.

### 4.3 Что уже настроено в манифесте

| Параметр | Значение |
|---|---|
| `applicationId` / `namespace` | `app.mangaflow.reader` |
| `minSdk` / `targetSdk` / `compileSdk` | `24` / `34` / `34` (Android 8.0+) |
| JDK / Kotlin | 17 |
| Разрешения | `INTERNET`, `ACCESS_NETWORK_STATE`, `WRITE_EXTERNAL_STORAGE` (≤ API 28), `READ_EXTERNAL_STORAGE` (≤ 32), `READ_MEDIA_IMAGES` (≥ 33) |
| Cleartext | разрешён только для `localhost`, `10.0.2.2` и приватных диапазонов (`res/xml/network_security_config.xml`) — чтобы клиент говорил со своим бэкендом по HTTP |
| Deep links | схема `mangaflow://` |
| Хранилище | `FileProvider` (`res/xml/file_paths.xml`) для скачанных глав и экспорта |
| R8 | `minifyEnabled` + `shrinkResources`, правила в `app/proguard-rules.pro` |

Установка на устройство:

```bash
adb install -r client/build/app/outputs/flutter-apk/app-arm64-v8a-release.apk
```

---

## 5. Desktop

### Windows → `.exe`

```powershell
cd client
flutter build windows --release
# -> build\windows\x64\runner\Release\mangaflow.exe  (+ DLLs, data\)
```

Для переноса на другую машину нужен **весь каталог** `Release\`, либо упаковка в
инсталлятор через [Inno Setup](https://jrsoftware.org/isinfo.php) /
[MSIX](https://learn.microsoft.com/windows/msix/):

```powershell
pwsh -File scripts/build_desktop.ps1 -Package
# dist\MangaFlow-<version>-windows-x64.zip
```

### Linux → `.AppImage`

```bash
sudo apt install clang cmake ninja-build libgtk-3-dev pkg-config
cd client && flutter build linux --release
# -> build/linux/x64/release/bundle/
```

AppImage:

```bash
bash scripts/build_desktop.sh --appimage
# внутри: linuxdeploy + appimagetool, артефакт dist/MangaFlow-<version>-x86_64.AppImage
```

Если `linuxdeploy` не установлен, скрипт печатает команды для скачивания и завершает
сборку `.tar.gz` — сборка не «падает из-за упаковщика».

### macOS → `.dmg`

```bash
cd client && flutter build macos --release
bash scripts/build_desktop.sh --dmg
# -> dist/MangaFlow-<version>.dmg  (hdiutil, стандартный для macOS)
```

Для распространения вне App Store нужно нотаризовать бандл
(`codesign --deep --force --options runtime` + `xcrun notarytool submit`); скрипт делает
ad-hoc подпись и сообщает, что нотаризация не выполнена.

Требования к сборке на конкретной ОС: Windows-сборка — только на Windows,
macOS — только на macOS, Linux — на Linux. Flutter Desktop не кросс-компилируется.

---

## 6. Docker

```bash
cp .env.example .env
docker compose up --build
```

Поднимается:

| Сервис | Порт | Примечание |
|---|---|---|
| `backend` | 8000 | `MANGAFLOW_DATABASE_URL` → PostgreSQL |
| `translator` | 8100 | `ARG INSTALL_FULL=false`; поставьте `true` для YOLO+OCR (образ вырастет до ~6 ГБ) |
| `postgres` | 5432 | том `pgdata` |
| `libretranslate` | 5000 | профиль `mt` — `docker compose --profile mt up` |

Клиент с телефона обращается к `http://<IP хоста>:8000`. Для локальных источников
выставьте `MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS=true`.

---

## 7. CI

`.github/workflows/ci.yml` выполняет три независимых джоба:

1. **backend** — Python 3.12, `ruff check`, `pytest`.
2. **translator** — Python 3.12, lite-зависимости, `pytest` (включая self-test пайплайна на синтетической странице).
3. **client** — Flutter stable, `bootstrap_client`, `flutter analyze`, `flutter test`,
   сборка APK (split-per-abi) и Windows-сборка; APK публикуется как artifact.

Секреты не нужны: без `key.properties` APK подписывается debug-ключом и предназначен
только для тестов.

---

## 8. Диагностика

| Симптом | Причина / решение |
|---|---|
| Клиент: «Нет соединения с сервером» | не тот `baseUrl`; для эмулятора нужен `10.0.2.2`, для телефона — IP ПК, не `localhost` |
| Android: `CLEARTEXT communication not permitted` | адрес не входит в `network_security_config.xml` — добавьте свой хост |
| `flutter build apk` падает с `Unsupported class file major version` | JDK не 17; `flutter config --jdk-dir <путь к JDK17>` |
| Воркер: `font not found` | положите TTF в `translator/fonts/` и укажите `MANGAFLOW_FONT_PATH` |
| Воркер: `detector` = `false` в `/health` | нет `models/bubble_yolov8n.pt` или не установлен `ultralytics` — работает lite-фallback |
| Перевод возвращает `503` | воркер не запущен или недоступен по `MANGAFLOW_TRANSLATOR_URL` |
| Каталог пуст | источник не добавлен/отключён, или требует конфигурации (`409`). Откройте экран «Источники» |
| Прокси изображений `400 private host` | это SSRF-защита; для локального источника выставьте `MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS=true` |
| Desktop: окно белое | забыли `flutter pub get` после изменения `pubspec.yaml` |
| Медленный первый перевод | грузятся веса моделей; они кэшируются в процессе после первого запроса |
| `flutter analyze`: `The method 'X' isn't defined` для строки локализации с `{count}` | `gen-l10n` генерирует для `{placeholder}` **позиционные** параметры: `l.catalogResultsCount(items.length)`, а не `count:`. Проверьте, что все вызовы позиционные |
| `Target of URI doesn't exist: 'package:mangaflow/l10n/generated/app_localizations.dart'` | не выполнен `flutter gen-l10n` — он запускается автоматически при сборке, но для IDE выполните вручную |
| Android: `adb: failed to parse ... apk` после `--split-per-abi` | это ожидаемо для универсального `adb install -r`; ставьте конкретный ABI-файл, например `app-arm64-v8a-release.apk` |
| Windows: `mangaflow.exe` запускается, но окно не появляется, в stderr `PathAccessException ... errno = 5` | На машине включён контроль целостности кода (**Smart App Control** и/или WDAC/AppLocker), и **неподписанный** exe не имеет права писать в профиль пользователя. Подписанные системные процессы (`cmd.exe`, `dart.exe`) пишут туда нормально — отсюда обманчивое впечатление, что дело в приложении. Решения: (1) подписать exe доверенным сертификатом; (2) выключить Smart App Control (Параметры → Конфиденциальность и защита → Безопасность Windows → Управление приложениями и браузером → Smart App Control → Выкл; обратно включить без переустановки Windows нельзя); (3) запускать на машине без SAC. Проверка: `Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\CI\Policy'` → `VerifiedAndReputablePolicyState` (1 = enforced, 2 = evaluation) |
| Windows: `Building with plugins requires symlink support` | нужен режим разработчика (Параметры → Для разработчиков) **или** запуск сборки от администратора: Flutter создаёт симлинки в `windows\flutter\ephemeral\.plugin_symlinks`. `flutter create` и `flutter pub get` работают без этого, а `flutter build windows` — нет |
| Windows: `SigningConfig "release" is missing required property "storePassword"` | `key.properties` записан с BOM: `java.util.Properties` не удаляет BOM, и первый ключ становится `\uFEFFstorePassword`. Наш `build.gradle.kts` теперь снимает BOM сам, но `gen_keystore.ps1` пишет файл без BOM начиная с этой версии |
| Windows: `atlstr.h: No such file or directory` | нативная зависимость требует компонент **ATL** в Visual Studio. В `pubspec.yaml` такой зависимости быть не должно; если появилась — либо добавьте ATL, либо (предпочтительно) уберите неиспользуемый пакет |
| Gradle: `Unresolved reference: Properties` в `settings.gradle.kts` | импорты перед блоком `pluginManagement` компилятор Kotlin DSL не применяет — используйте полные имена (`java.util.Properties()`) |
