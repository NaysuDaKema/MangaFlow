# MangaFlow — macOS desktop notes

Nothing here overrides the generated runner by default: `flutter create` output is
used as-is. The desktop window is configured in Dart (`lib/main.dart` via
`window_manager`: 1440×900, minimum 1024×700, title "MangaFlow"), not here.

## Build (must run on macOS — Flutter Desktop does not cross-compile)

```bash
cd client && flutter pub get && flutter build macos --release
```

Output: `client/build/macos/Build/Products/Release/mangaflow.app` — run with
`open …/mangaflow.app`, and copy the whole `.app` bundle.

## Prerequisites

* Xcode 15+ (`xcode-select --install` for the CLI tools).
* Flutter SDK with macOS desktop enabled (`flutter config --enable-macos-desktop`).
* CocoaPods (`pod --version`) for the plugin pods.

## Packaging

* `bash scripts/build_desktop.sh --dmg` (`hdiutil`) → `dist/MangaFlow-<version>.dmg`.
* The bundle is unsigned: distribution outside the App Store needs
  `codesign --deep --force --options runtime --sign "Developer ID Application: …"`,
  then `xcrun notarytool submit … --wait` and `xcrun stapler staple`.

`flutter create` generates `client/macos/`; `scripts/bootstrap_client.ps1` and
`scripts/bootstrap_client.sh` copy `client/platform_overrides/` over it.
