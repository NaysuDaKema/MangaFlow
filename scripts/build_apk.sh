#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# MangaFlow — сборка release-APK (Linux / macOS).
#
#   bash scripts/build_apk.sh                 # split-per-abi (3 APK)
#   bash scripts/build_apk.sh --universal     # один APK со всеми ABI
#   bash scripts/build_apk.sh --bundle        # .aab для Google Play
#   bash scripts/build_apk.sh --no-clean      # быстрее при повторной сборке
#   bash scripts/build_apk.sh --sign          # падать, если нет key.properties
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

UNIVERSAL=0; BUNDLE=0; NO_CLEAN=0; REQUIRE_SIGN=0
for arg in "$@"; do
  case "$arg" in
    --universal) UNIVERSAL=1 ;;
    --bundle)    BUNDLE=1 ;;
    --no-clean)  NO_CLEAN=1 ;;
    --sign)      REQUIRE_SIGN=1 ;;
    -h|--help)   sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "Неизвестный аргумент: $arg" >&2; exit 2 ;;
  esac
done

c_cyan(){ printf '\033[36m==> %s\033[0m\n' "$1"; }
c_ok(){   printf '\033[32m    %s\033[0m\n' "$1"; }
c_warn(){ printf '\033[33m    %s\033[0m\n' "$1"; }
c_err(){  printf '\033[31m    %s\033[0m\n' "$1" >&2; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CLIENT_DIR="$REPO_ROOT/client"
DIST_DIR="$REPO_ROOT/dist"
START=$(date +%s)

# ── 0. Проверки ──────────────────────────────────────────────────────────────
c_cyan "Проверка окружения"
command -v flutter >/dev/null || { c_err "Flutter SDK не найден в PATH"; exit 1; }
[ -d "$CLIENT_DIR/android" ] || { c_err "Нет client/android/. Сначала: bash scripts/bootstrap_client.sh"; exit 1; }

KEY_PROPS="$CLIENT_DIR/android/app/key.properties"
if [ -f "$KEY_PROPS" ]; then
  c_ok "key.properties найден — APK будет подписан вашим release-ключом"
else
  c_warn "key.properties НЕ найден: APK подписывается DEBUG-ключом (только для тестов)"
  if [ "$REQUIRE_SIGN" -eq 1 ]; then c_err "--sign указан, но подписывать нечем"; exit 1; fi
fi
command -v adb >/dev/null && c_ok "adb: $(command -v adb)" || c_warn "adb не найден (не нужен для сборки)"
flutter --version | head -n 1 | sed 's/^/    /'

# ── 1–2. Сборка ──────────────────────────────────────────────────────────────
cd "$CLIENT_DIR"
if [ "$NO_CLEAN" -eq 0 ]; then c_cyan "flutter clean"; flutter clean; else c_warn "--no-clean"; fi

# Адрес бэкенда, зашиваемый в сборку. CI передаёт его через MANGAFLOW_API_BASE_URL;
# в приложении значение можно переопределить в настройках.
DART_DEFINES=()
if [ -n "${MANGAFLOW_API_BASE_URL:-}" ]; then
  DART_DEFINES+=("--dart-define=MANGAFLOW_API_BASE_URL=${MANGAFLOW_API_BASE_URL}")
  c_cyan "Адрес бэкенда в сборке: ${MANGAFLOW_API_BASE_URL}"
fi

c_cyan "flutter pub get";  flutter pub get
c_cyan "flutter gen-l10n"; flutter gen-l10n || c_warn "gen-l10n вернул ошибку (не критично)"

if [ "$BUNDLE" -eq 1 ]; then
  c_cyan "flutter build appbundle --release"
  flutter build appbundle --release "${DART_DEFINES[@]+"${DART_DEFINES[@]}"}"
  GLOB="build/app/outputs/bundle/release"
elif [ "$UNIVERSAL" -eq 1 ]; then
  c_cyan "flutter build apk --release  (универсальный APK)"
  flutter build apk --release "${DART_DEFINES[@]+"${DART_DEFINES[@]}"}"
  GLOB="build/app/outputs/flutter-apk"
else
  c_cyan "flutter build apk --release --split-per-abi"
  flutter build apk --release --split-per-abi "${DART_DEFINES[@]+"${DART_DEFINES[@]}"}"
  GLOB="build/app/outputs/flutter-apk"
fi

ELAPSED=$(( $(date +%s) - START ))
c_ok "Сборка завершена за $((ELAPSED / 60)) мин $((ELAPSED % 60)) с"

# ── 3. Копирование в dist/ ───────────────────────────────────────────────────
c_cyan "Копирование артефактов в dist/"
mkdir -p "$DIST_DIR"
shopt -s nullglob
FOUND=0
for f in "$GLOB"/*.apk "$GLOB"/*.aab; do
  [ -f "$f" ] || continue
  cp -f "$f" "$DIST_DIR/"
  base="$(basename "$f")"
  size="$(du -h "$DIST_DIR/$base" | cut -f1)"
  if command -v sha256sum >/dev/null; then hash="$(sha256sum "$DIST_DIR/$base" | cut -c1-16)"
  else hash="$(shasum -a 256 "$DIST_DIR/$base" | cut -c1-16)"; fi
  c_ok "$base  ($size)  sha256=${hash}…"
  FOUND=$((FOUND + 1))
done
[ "$FOUND" -gt 0 ] || { c_err "Артефакты не найдены"; exit 1; }

echo
printf '\033[32mАртефакты: %s\033[0m\n' "$DIST_DIR"
echo
echo "Установка на устройство:"
echo "  adb install -r \"$DIST_DIR/app-arm64-v8a-release.apk\""
[ -f "$KEY_PROPS" ] || { echo; printf '\033[33mВНИМАНИЕ: сборка подписана debug-ключом.\033[0m\n'; printf '\033[33mДля публикации создайте keystore (см. docs/BUILD.md).\033[0m\n'; }
