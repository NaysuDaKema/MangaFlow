# MangaFlow — Linux desktop notes

Nothing in this folder overrides the generated runner by default: `flutter create`
output is used as-is. The desktop window is configured in Dart (`lib/main.dart` via
`window_manager`: 1440×900, minimum 1024×700, title "MangaFlow"), not here.

## Build (must run on Linux — Flutter Desktop does not cross-compile)

```bash
cd client && flutter pub get && flutter build linux --release
```

Output: `client/build/linux/x64/release/bundle/` — run `./bundle/mangaflow`, and copy
the whole bundle directory rather than the executable alone. The build scripts abort
when host and target differ.

## Prerequisites

* Flutter SDK with Linux desktop enabled (`flutter config --enable-linux-desktop`).
* `sudo apt install clang cmake ninja-build libgtk-3-dev pkg-config`.

## Packaging

* `bash scripts/build_desktop.sh --appimage` — needs `linuxdeploy` + `appimagetool`
  on `PATH` → `dist/MangaFlow-<version>-x86_64.AppImage`.
* `bash scripts/build_desktop.sh --tar` → `dist/MangaFlow-<version>-linux-x64.tar.gz`
  (the default for a Linux host without `--appimage`).

`flutter create` generates `client/linux/`; `scripts/bootstrap_client.ps1` and
`scripts/bootstrap_client.sh` copy `client/platform_overrides/` over it.
