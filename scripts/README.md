# MangaFlow — вспомогательные скрипты

Все скрипты лежат в `scripts/` и запускаются из корня репозитория.
Для Windows — PowerShell 7 (`pwsh`), для Linux/macOS — `bash`.

---

## Быстрая шпаргалка

| Задача | Windows | Linux / macOS |
|---|---|---|
| Подготовить `client/` к сборке | `pwsh -File scripts/bootstrap_client.ps1` | `bash scripts/bootstrap_client.sh` |
| Re-gen платформенных папок с нуля | `pwsh -File scripts/bootstrap_client.ps1 -Clean` | `bash scripts/bootstrap_client.sh --clean` |
| Создать ключ подписи APK | `pwsh -File scripts/gen_keystore.ps1` | (keytool вручную, см. `docs/BUILD.md`) |
| Собрать APK (split-per-abi) | `pwsh -File scripts/build_apk.ps1` | `bash scripts/build_apk.sh` |
| Собрать APK, все ABI в одном | `pwsh -File scripts/build_apk.ps1 -Universal` | `bash scripts/build_apk.sh --universal` |
| Собрать `.aab` для Google Play | `pwsh -File scripts/build_apk.ps1 -Bundle` | `bash scripts/build_apk.sh --bundle` |
| Собрать desktop | `pwsh -File scripts/build_desktop.ps1` | `bash scripts/build_desktop.sh` |
| Desktop + zip/установщик | `pwsh -File scripts/build_desktop.ps1 -Package` | `bash scripts/build_desktop.sh --tar` |
| AppImage (Linux) | — | `bash scripts/build_desktop.sh --appimage` |
| `.dmg` (macOS) | — | `bash scripts/build_desktop.sh --dmg` |
| Поднять всё для разработки | `pwsh -File scripts/dev.ps1` | вручную (2 терминала) |
| Только backend + translator | `pwsh -File scripts/dev.ps1 -NoClient` | вручную |

---

## bootstrap_client

В репозитории `client/` содержит только `lib/`, `test/`, `pubspec.yaml`, `l10n.yaml`
и `platform_overrides/`. Платформенные папки генерируются:

1. `flutter create --platforms=android,windows,linux,macos --org app.mangaflow --project-name mangaflow`
   выполняется **во временном каталоге** — так `pubspec.yaml`, `lib/` и `test/` не могут быть перезаписаны;
2. сгенерированные `android/ windows/ linux/ macos/` копируются в `client/`;
3. поверх копируется `client/platform_overrides/**` (манифест, Gradle, network security
   config, proguard, key.properties.example);
4. `flutter pub get` + `flutter gen-l10n`.

Идемпотентен: повторный запуск просто перезапишет overrides.

---

## build_apk

Конвейер: проверки окружения → `flutter clean` → `pub get` → `gen-l10n` →
`flutter build apk --release --split-per-abi` → копирование в `dist/` → SHA-256 →
проверка манифеста через `aapt2` (если найден).

Выход:

```
dist/
├── app-armeabi-v7a-release.apk
├── app-arm64-v8a-release.apk
└── app-x86_64-release.apk
```

Если `client/android/app/key.properties` отсутствует, скрипт **предупреждает** и сборка
подписывается debug-ключом (годится для тестов, не для распространения). Флаг `-Sign`
превращает это предупреждение в ошибку — удобно для релизного CI.

---

## gen_keystore

Создаёт `client/android/app/mangaflow-release.jks` и `key.properties`
(оба в `.gitignore`). Пароль можно ввести или сгенерировать. Срок действия по умолчанию
10 000 дней.

> Keystore невосстановим. Потеряете файл — потеряете возможность обновлять приложение
> под тем же `applicationId`. Сделайте резервную копию **вне** репозитория.

---

## build_desktop

Определяет хост-ОС и собирает соответствующую цель. Если запрошена чужая платформа —
объясняет, что Flutter Desktop не кросс-компилируется, и завершается с кодом 1.

| ОС | Команда сборки | Результат |
|---|---|---|
| Windows | `flutter build windows --release` | `build/windows/x64/runner/Release/` (+ zip, + Inno Setup при наличии ISCC) |
| Linux | `flutter build linux --release` | `build/linux/x64/release/bundle/` (+ tar.gz, + AppImage при наличии `linuxdeploy`/`appimagetool`) |
| macOS | `flutter build macos --release` | `build/macos/Build/Products/Release/mangaflow.app` (+ `.dmg` через `hdiutil`) |

Отсутствие упаковщика (Inno Setup, linuxdeploy) не считается ошибкой: сборка остаётся
валидной, скрипт лишь печатает, как доустановить инструмент.

---

## dev

Поднимает `backend` (:8000) и `translator` (:8100) в фоне, при первом запуске создаёт
`.venv` и `.env` в каждом каталоге, ждёт `GET /health`, затем запускает Flutter.
Логи — в `logs/backend.log`, `logs/backend.err.log`, `logs/translator.log`.

Ctrl+C останавливает всё, что запустил скрипт (процессы, стартовавшие до него, не трогаются).

---

## Проверка синтаксиса скриптов без запуска

```powershell
# PowerShell
Get-ChildItem scripts\*.ps1 | ForEach-Object {
    $errors = $null
    [System.Management.Automation.Language.Parser]::ParseFile($_.FullName, [ref]$null, [ref]$errors) | Out-Null
    if ($errors) { "FAIL $($_.Name): $($errors[0].Message)" } else { "OK   $($_.Name)" }
}
```

```bash
# Bash
for f in scripts/*.sh; do bash -n "$f" && echo "OK   $f" || echo "FAIL $f"; done
```
