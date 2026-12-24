#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# MangaFlow — подготовка client/ к сборке (Linux / macOS).
#
# Генерирует платформенные папки Flutter во ВРЕМЕННОМ каталоге и накладывает
# поверх них проверенные файлы из client/platform_overrides/.
#
#   bash scripts/bootstrap_client.sh [--clean] [--skip-pub-get]
#
# Флаги:
#   --clean         удалить существующие android|windows|linux|macos
#   --skip-pub-get  не запускать flutter pub get / gen-l10n
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

CLEAN=0
SKIP_PUB_GET=0
for arg in "$@"; do
  case "$arg" in
    --clean)        CLEAN=1 ;;
    --skip-pub-get) SKIP_PUB_GET=1 ;;
    -h|--help)      sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "Неизвестный аргумент: $arg" >&2; exit 2 ;;
  esac
done

c_cyan()  { printf '\033[36m==> %s\033[0m\n' "$1"; }
c_ok()    { printf '\033[32m    %s\033[0m\n'  "$1"; }
c_warn()  { printf '\033[33m    %s\033[0m\n'  "$1"; }
c_err()   { printf '\033[31m    %s\033[0m\n'  "$1" >&2; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CLIENT_DIR="$REPO_ROOT/client"
OVERRIDES="$CLIENT_DIR/platform_overrides"
PLATFORMS=(android windows linux macos)

c_cyan "MangaFlow: подготовка клиента"
echo "    repo:   $REPO_ROOT"
echo "    client: $CLIENT_DIR"

# ── 1. Проверки ──────────────────────────────────────────────────────────────
[ -d "$CLIENT_DIR" ] || { c_err "Не найден каталог client/: $CLIENT_DIR"; exit 1; }
[ -d "$OVERRIDES" ]  || { c_err "Не найден platform_overrides/: $OVERRIDES"; exit 1; }

if ! command -v flutter >/dev/null 2>&1; then
  c_err "Flutter SDK не найден в PATH."
  echo "    Установите Flutter 3.24+ (stable): https://docs.flutter.dev/get-started/install" >&2
  echo "    Затем: flutter doctor -v" >&2
  exit 1
fi
echo "    flutter: $(command -v flutter)"
flutter --version | head -n 1 | sed 's/^/    /'

# ── 2. Очистка (опционально) ─────────────────────────────────────────────────
if [ "$CLEAN" -eq 1 ]; then
  c_cyan "Удаление существующих платформенных папок"
  for p in "${PLATFORMS[@]}"; do
    if [ -d "$CLIENT_DIR/$p" ]; then
      c_warn "rm -rf $p"
      rm -rf "$CLIENT_DIR/$p"
    fi
  done
fi

# ── 3. Генерация во временном каталоге ───────────────────────────────────────
TMP="$(mktemp -d "${TMPDIR:-/tmp}/mangaflow_gen_XXXXXX")"
cleanup() { rm -rf "$TMP"; }
trap cleanup EXIT

c_cyan "flutter create --platforms=$(IFS=,; echo "${PLATFORMS[*]}") (во временном каталоге)"
flutter create \
  --platforms=android,windows,linux,macos \
  --org app.mangaflow \
  --project-name mangaflow \
  --description "MangaFlow - self-hosted manga, manhwa and manhua reader with automatic Russian translation" \
  "$TMP"

for p in "${PLATFORMS[@]}"; do
  if [ ! -d "$TMP/$p" ]; then c_warn "платформа $p не сгенерирована - пропуск"; continue; fi
  mkdir -p "$CLIENT_DIR/$p"
  cp -R "$TMP/$p/." "$CLIENT_DIR/$p/"
  c_ok "сгенерировано: $p/"
done

[ -f "$TMP/.metadata" ] && cp "$TMP/.metadata" "$CLIENT_DIR/.metadata" && c_ok "обновлён .metadata"
if [ -f "$TMP/.gitignore" ] && [ ! -f "$CLIENT_DIR/.gitignore" ]; then
  cp "$TMP/.gitignore" "$CLIENT_DIR/.gitignore"; c_ok "создан client/.gitignore"
fi

# ── 4. Наложение platform_overrides ──────────────────────────────────────────
c_cyan "Наложение platform_overrides/"
APPLIED=0
while IFS= read -r -d '' f; do
  rel="${f#"$OVERRIDES"/}"
  case "$(basename "$rel")" in README.md) continue ;; esac
  mkdir -p "$(dirname "$CLIENT_DIR/$rel")"
  cp "$f" "$CLIENT_DIR/$rel"
  c_ok "override: $rel"
  APPLIED=$((APPLIED + 1))
done < <(find "$OVERRIDES" -type f -print0)
echo "    применено файлов: $APPLIED"

# Gradle не допускает одновременного существования build.gradle и build.gradle.kts.
# `flutter create` до 3.29 генерирует Groovy-файлы, а наши overrides — Kotlin DSL.
for pair in \
  "android/build.gradle.kts:android/build.gradle" \
  "android/settings.gradle.kts:android/settings.gradle" \
  "android/app/build.gradle.kts:android/app/build.gradle"
do
  kts="${pair%%:*}"; grv="${pair##*:}"
  if [ -f "$CLIENT_DIR/$kts" ] && [ -f "$CLIENT_DIR/$grv" ]; then
    rm -f "$CLIENT_DIR/$grv"
    c_warn "удалён конфликтующий $grv — используется .kts"
  fi
done

# `flutter create --org app.mangaflow --project-name mangaflow` кладёт MainActivity
# в пакет `app.mangaflow.mangaflow`, а namespace приложения — `app.mangaflow.reader`.
# Манифест объявляет ".MainActivity" относительно namespace, поэтому в APK нужен
# ровно `app.mangaflow.reader.MainActivity`; иначе приложение устанавливается, но
# НЕ запускается: ClassNotFoundException: app.mangaflow.reader.MainActivity
for lang in kotlin java; do
  langdir="$CLIENT_DIR/android/app/src/main/$lang"
  [ -d "$langdir" ] || continue
  find "$langdir" -type f -name 'MainActivity.*' ! -path '*app/mangaflow/reader/*' -print0 |
    while IFS= read -r -d '' f; do
      rm -f "$f"
      c_warn "удалён сгенерированный $(basename "$f") вне пакета app/mangaflow/reader (ломал запуск)"
    done
done

# Версия приложения берётся ИЗ ТЕГА. Иначе `version:` в pubspec.yaml приходится
# поднимать руками, и релиз vX.Y.Z приносит файлы с именем прошлой версии:
# пользователь скачивает «MangaFlow-1.0.2-...» из релиза v1.0.3 и не понимает,
# что установил. Локальные сборки (без GITHUB_REF_TYPE) не трогаем.
if [ "${GITHUB_REF_TYPE:-}" = "tag" ] && [ -n "${GITHUB_REF_NAME:-}" ]; then
  app_version="${GITHUB_REF_NAME#v}"
  build_number="${GITHUB_RUN_NUMBER:-1}"
  if sed -i -E "s/^version: .*/version: ${app_version}+${build_number}/" "$CLIENT_DIR/pubspec.yaml"; then
    c_ok "версия из тега: ${app_version}+${build_number}"
  else
    c_warn "не удалось записать версию из тега в pubspec.yaml"
  fi
fi

# ── 5. Зависимости ───────────────────────────────────────────────────────────
if [ "$SKIP_PUB_GET" -eq 1 ]; then
  c_warn "--skip-pub-get: пропускаю flutter pub get / gen-l10n"
else
  c_cyan "flutter pub get"
  ( cd "$CLIENT_DIR" && flutter pub get )
  c_cyan "flutter gen-l10n"
  ( cd "$CLIENT_DIR" && flutter gen-l10n ) || c_warn "gen-l10n вернул ошибку (не критично: генерация идёт и при сборке)"
fi

echo
printf '\033[32mГотово. Дальше:\033[0m\n'
echo "  cd client"
echo "  flutter devices"
echo "  flutter run -d linux              # или -d macos / -d <android-id>"
echo "  bash ../scripts/build_apk.sh"
