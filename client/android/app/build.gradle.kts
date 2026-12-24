import java.io.ByteArrayInputStream
import java.util.Properties

// MangaFlow Android application module.
//
// Build commands (run from the Flutter project root, i.e. `client/`):
//   flutter build apk --release --split-per-abi   # signed release APKs
//   flutter build appbundle --release             # Play Store bundle
//
// Release APK outputs:
//   build/app/outputs/flutter-apk/app-armeabi-v7a-release.apk
//   build/app/outputs/flutter-apk/app-arm64-v8a-release.apk
//   build/app/outputs/flutter-apk/app-x86_64-release.apk
//
// Signing is read from `app/key.properties` (see key.properties.example).
// When that file (or its storeFile) is missing, the release build falls back
// to the debug signing config and the resulting APK must NOT be distributed.

plugins {
    id("com.android.application")
    id("kotlin-android")
    id("dev.flutter.flutter-gradle-plugin")
}

// --- Release signing configuration -----------------------------------------
val keystoreProperties = Properties()
val keystorePropertiesFile = if (project.file("key.properties").exists()) {
    project.file("key.properties")
} else {
    rootProject.file("key.properties")
}
if (keystorePropertiesFile.exists()) {
    // `java.util.Properties.load` decodes ISO-8859-1 and does NOT strip a UTF-8 BOM.
    // An editor (or PowerShell's `Set-Content -Encoding UTF8`) that writes a BOM
    // silently mangles the very first key — "storePassword" becomes
    // "\uFEFFstorePassword" — and the release build then dies with the confusing
    // "SigningConfig "release" is missing required property "storePassword"".
    // Strip the BOM before parsing so a BOM is never the reason a build fails.
    val raw = keystorePropertiesFile.readBytes()
    val offset = if (
        raw.size >= 3 &&
        raw[0] == 0xEF.toByte() && raw[1] == 0xBB.toByte() && raw[2] == 0xBF.toByte()
    ) 3 else 0
    ByteArrayInputStream(raw, offset, raw.size - offset).use { stream ->
        keystoreProperties.load(stream)
    }
}
val hasReleaseKeystore =
    keystorePropertiesFile.exists() && keystoreProperties.getProperty("storeFile") != null

android {
    namespace = "app.mangaflow.reader"
    compileSdk = 34

    // Pinned instead of `flutter.ndkVersion` so CI uses a deterministic NDK.
    // It must match the NDK version the Flutter template for the pinned SDK
    // expects; bump it together with the Flutter SDK upgrade.
    ndkVersion = "26.1.10909125"

    // NOTE: `ndk.abiFilters` is deliberately NOT set here.
    // ABI splitting is handled by `flutter build apk --split-per-abi`, which
    // already produces app-armeabi-v7a-release.apk, app-arm64-v8a-release.apk
    // and app-x86_64-release.apk. Setting abiFilters as well would silently
    // restrict which of those APKs are built.

    signingConfigs {
        create("release") {
            if (hasReleaseKeystore) {
                keyAlias = keystoreProperties.getProperty("keyAlias")
                keyPassword = keystoreProperties.getProperty("keyPassword")
                storePassword = keystoreProperties.getProperty("storePassword")
                storeFile = file(keystoreProperties.getProperty("storeFile"))
            }
        }
    }

    defaultConfig {
        applicationId = "app.mangaflow.reader"
        minSdk = 24
        targetSdk = 34
        versionCode = flutter.versionCode
        versionName = flutter.versionName
        multiDexEnabled = true
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
            signingConfig = if (hasReleaseKeystore) {
                signingConfigs.getByName("release")
            } else {
                signingConfigs.getByName("debug")
            }
        }
    }

    compileOptions {
        // Required by flutter_local_notifications (v2, D-12): the plugin module is
        // compiled with core library desugaring, so the app module must enable it
        // too or D8 fails the release build.
        isCoreLibraryDesugaringEnabled = true
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies {
    // Must be >= the version the notification plugin requests (1.2.2 there);
    // 2.x is the current line and is compatible with AGP 8.1 / Java 17.
    coreLibraryDesugaring("com.android.tools:desugar_jdk_libs:2.0.4")
}

if (!hasReleaseKeystore) {
    logger.warn(
        "MangaFlow: no release keystore found (app/key.properties or its storeFile is missing). " +
            "The release APK/AAB will be signed with the DEBUG keystore and is unsuitable for distribution."
    )
}
