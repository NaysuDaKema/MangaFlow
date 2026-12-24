# MangaFlow platform overrides

These files replace parts of the platform folders that Flutter generates.
`flutter create` is run once, as:

```powershell
flutter create --platforms=android,windows,linux,macos --org app.mangaflow --project-name mangaflow
```

That generates `android/`, `windows/`, `linux/` and `macos/` inside `client/`.
`scripts/bootstrap_client.ps1` then copies every file under
`client/platform_overrides/` to the same relative path under `client/`,
overwriting the generated version. The layout here therefore mirrors the
Flutter project, so `platform_overrides/android/app/build.gradle.kts` replaces
`client/android/app/build.gradle.kts`.

Generated files that are *not* listed below are used as-is. `gradlew`,
`gradle/wrapper/` and `local.properties` also come from `flutter create` /
`flutter pub get` and are intentionally absent here.

## Overridden files

| File | Why it is overridden |
| --- | --- |
| `android/settings.gradle.kts` | Pins the AGP/Kotlin plugin versions used by the build. |
| `android/build.gradle.kts` | Relocates the Gradle build directory to `client/build`. |
| `android/gradle.properties` | JVM/AndroidX settings tuned for R8 + split-per-ABI builds. |
| `android/app/build.gradle.kts` | App id, minSdk 24, targetSdk 34, release signing, R8 config. |
| `android/app/src/main/AndroidManifest.xml` | Permissions, cleartext config, FileProvider, deep links. |
| `android/app/src/main/res/xml/network_security_config.xml` | Allows plain HTTP only to the user's own backend hosts. |
| `android/app/src/main/res/xml/file_paths.xml` | Paths exposed by the FileProvider for downloads. |
| `android/app/proguard-rules.pro` | Keep rules for reflection-based code after R8. |
| `android/app/key.properties.example` | Documents the release keystore properties file. |
