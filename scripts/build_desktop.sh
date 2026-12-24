#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# MangaFlow — сборка desktop-версии (Linux / macOS / Windows через Git Bash).
#
#   bash scripts/build_desktop.sh                 # сборка для текущей ОС
#   bash scripts/build_desktop.sh --appimage      # + AppImage (Linux)
#   bash scripts/build_desktop.sh --dmg           # + .dmg (macOS)
#   bash scripts/build_desktop.sh --tar           # + .tar.gz (Linux)
#   bash scripts/build_desktop.sh --no-clean
#
# Flutter Desktop не кросс-компилируется: цель обязана совпадать с хостом.
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

APPIMAGE=0; DMG=0; TARBALL=0; NO_CLEAN=0
for arg in "$@"; do
  case "$arg" in
    --appimage) APPIMAGE=1 ;;
    --dmg)      DMG=1 ;;
    --tar)      TARBALL=1 ;;
    --no-clean) NO_CLEAN=1 ;;
    -h|--help)  sed -n '2,12p' "$0"; exit 0 ;;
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

case "$(uname -s)" in
  Linux*)  TARGET=linux ;;
  Darwin*) TARGET=macos ;;
  MINGW*|MSYS*|CYGWIN*) TARGET=windows ;;
  *) c_err "Неподдерживаемая ОС: $(uname -s)"; exit 1 ;;
esac

command -v flutter >/dev/null || { c_err "Flutter SDK не найден в PATH"; exit 1; }
[ -d "$CLIENT_DIR/$TARGET" ] || { c_err "Нет client/$TARGET. Сначала: bash scripts/bootstrap_client.sh"; exit 1; }

echo "Хост: $TARGET"

# ── Требования ───────────────────────────────────────────────────────────────
c_cyan "Проверка инструментов сборки"
case "$TARGET" in
  linux)
    MISSING=0
    for t in cmake ninja clang pkg-config; do
      if command -v "$t" >/dev/null; then c_ok "$t"; else c_warn "$t не найден"; MISSING=1; fi
    done
    pkg-config --exists gtk+-3.0 2>/dev/null && c_ok "gtk+-3.0" || { c_warn "libgtk-3-dev не найден"; MISSING=1; }
    if [ "$MISSING" -eq 1 ]; then
      c_warn "Установите: sudo apt install clang cmake ninja-build libgtk-3-dev pkg-config"
    fi
    ;;
  macos)
    command -v xcodebuild >/dev/null && c_ok "xcodebuild" || c_warn "Xcode не найден"
    ;;
esac

# ── Сборка ───────────────────────────────────────────────────────────────────
cd "$CLIENT_DIR"
[ "$NO_CLEAN" -eq 0 ] && { c_cyan "flutter clean"; flutter clean; } || c_warn "--no-clean"

c_cyan "flutter pub get"; flutter pub get

# Адрес бэкенда, зашиваемый в сборку (CI передаёт MANGAFLOW_API_BASE_URL).
DART_DEFINES=()
if [ -n "${MANGAFLOW_API_BASE_URL:-}" ]; then
  DART_DEFINES+=("--dart-define=MANGAFLOW_API_BASE_URL=${MANGAFLOW_API_BASE_URL}")
  c_cyan "Адрес бэкенда в сборке: ${MANGAFLOW_API_BASE_URL}"
fi

c_cyan "flutter build $TARGET --release"
flutter build "$TARGET" --release "${DART_DEFINES[@]+"${DART_DEFINES[@]}"}"

case "$TARGET" in
  linux)   BUNDLE="$CLIENT_DIR/build/linux/x64/release/bundle" ;;
  macos)   BUNDLE="$CLIENT_DIR/build/macos/Build/Products/Release" ;;
  windows) BUNDLE="$CLIENT_DIR/build/windows/x64/runner/Release" ;;
esac
[ -d "$BUNDLE" ] || { c_err "Не найден каталог сборки: $BUNDLE"; exit 1; }

c_cyan "Результат"
echo "    $BUNDLE"
du -sh "$BUNDLE" | sed 's/^/    размер: /'

VERSION="$(grep -E '^version:' "$CLIENT_DIR/pubspec.yaml" | head -n1 | awk '{print $2}' | cut -d'+' -f1)"
VERSION="${VERSION:-1.0.0}"
mkdir -p "$DIST_DIR"

# ── Упаковка: tar.gz ─────────────────────────────────────────────────────────
# tar.gz на Linux делаем ВСЕГДА, даже когда запрошен AppImage: appimagetool
# может отказаться (права на каталог, отсутствие инструмента), и тогда
# dist/ остался бы пустым, а публикация артефактов в CI упала бы на
# «No files were found with the provided path: dist/*».
if [ "$TARBALL" -eq 1 ] || [ "$TARGET" = linux ]; then
  c_cyan "Упаковка tar.gz"
  OUT="$DIST_DIR/MangaFlow-$VERSION-$TARGET-x64.tar.gz"
  tar -czf "$OUT" -C "$(dirname "$BUNDLE")" "$(basename "$BUNDLE")"
  c_ok "$(basename "$OUT")  ($(du -h "$OUT" | cut -f1))"
fi

# ── Упаковка: AppImage ───────────────────────────────────────────────────────
if [ "$APPIMAGE" -eq 1 ]; then
  if [ "$TARGET" != linux ]; then
    c_warn "--appimage применим только к Linux"
  elif ! command -v linuxdeploy >/dev/null || ! command -v appimagetool >/dev/null; then
    c_warn "linuxdeploy/appimagetool не найдены — AppImage не собран."
    echo "    Скачать:"
    echo "      https://github.com/linuxdeploy/linuxdeploy/releases/download/continuous/linuxdeploy-x86_64.AppImage"
    echo "      https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage"
    echo "    Поместите их в PATH с именами linuxdeploy и appimagetool."
  else
    c_cyan "Сборка AppImage"
    APPDIR="$(mktemp -d)"
    # appimagetool требует, чтобы каталог был читаем и исполняем для всех:
    # mktemp -d создаёт 0700 и упаковщик падает с
    # «this directory has mode 0700 (rwx------)».
    chmod 755 "$APPDIR"
    cp -R "$BUNDLE/." "$APPDIR/"
    cat > "$APPDIR/mangaflow.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=MangaFlow
Comment=Self-hosted manga, manhwa and manhua reader
Exec=mangaflow
Icon=mangaflow
Categories=Graphics;Viewer;
Terminal=false
EOF
    cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
exec "$HERE/mangaflow" "$@"
EOF
    chmod +x "$APPDIR/AppRun"
    [ -f "$APPDIR/data/flutter_assets/assets/icon/icon.png" ] && \
      cp "$APPDIR/data/flutter_assets/assets/icon/icon.png" "$APPDIR/mangaflow.png"
    ARCH=x86_64 appimagetool "$APPDIR" "$DIST_DIR/MangaFlow-$VERSION-x86_64.AppImage" || c_warn "appimagetool вернул ошибку"
    rm -rf "$APPDIR"
    [ -f "$DIST_DIR/MangaFlow-$VERSION-x86_64.AppImage" ] && c_ok "MangaFlow-$VERSION-x86_64.AppImage"
  fi
fi

# ── Упаковка: .dmg ───────────────────────────────────────────────────────────
if [ "$DMG" -eq 1 ]; then
  if [ "$TARGET" != macos ]; then
    c_warn "--dmg применим только к macOS"
  elif ! command -v hdiutil >/dev/null; then
    c_warn "hdiutil не найден"
  else
    c_cyan "Сборка .dmg"
    APP="$BUNDLE/mangaflow.app"
    STAGE="$(mktemp -d)"
    cp -R "$APP" "$STAGE/"
    ln -s /Applications "$STAGE/Applications"
    OUT="$DIST_DIR/MangaFlow-$VERSION.dmg"
    rm -f "$OUT"
    hdiutil create -volname "MangaFlow" -srcfolder "$STAGE" -ov -format UDZO "$OUT"
    rm -rf "$STAGE"
    c_ok "MangaFlow-$VERSION.dmg"
    c_warn "Бандл не нотаризован. Для распространения: codesign + xcrun notarytool submit"
  fi
fi

echo
printf '\033[32mГотово.\033[0m Артефакты: %s\n' "$DIST_DIR"
case "$TARGET" in
  linux)   echo "  Запуск: $BUNDLE/mangaflow" ;;
  macos)   echo "  Запуск: open $BUNDLE/mangaflow.app" ;;
  windows) echo "  Запуск: $BUNDLE/mangaflow.exe" ;;
esac
echo
c_warn "Копируйте ВЕСЬ каталог сборки, а не только исполняемый файл."
