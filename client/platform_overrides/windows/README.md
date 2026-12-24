# MangaFlow — Windows desktop notes

Nothing here overrides the generated runner by default: `flutter create` output is
used as-is. The desktop window is configured in Dart (`lib/main.dart` via
`window_manager`: 1440×900, minimum 1024×700, title "MangaFlow"), not here.

## Build (must run on Windows — Flutter Desktop does not cross-compile)

```powershell
cd client; flutter pub get; flutter build windows --release
```

Output: `client/build/windows/x64/runner/Release/` — `mangaflow.exe` plus the runtime
DLLs and `data/`. Copy the whole `Release` directory, not just the `.exe`. The build
scripts refuse a mismatched host/target pair.

## Prerequisites

* Flutter SDK with Windows desktop enabled (`flutter config --enable-windows-desktop`).
* Visual Studio 2022 with the **"Desktop development with C++"** workload (MSVC v143 +
  Windows 10/11 SDK); `scripts/build_desktop.ps1` probes it with `vswhere`.

## Packaging

* `pwsh -File scripts/build_desktop.ps1 -Package` → `dist/MangaFlow-<version>-windows-x64.zip`.
* With Inno Setup 6 installed (`ISCC.exe`) the same flag also builds
  `scripts/windows/mangaflow.iss`; otherwise only the zip is produced.

`flutter create` generates `client/windows/`; `scripts/bootstrap_client.ps1` and
`scripts/bootstrap_client.sh` copy `client/platform_overrides/` over it.
