// Flutter SDK path resolves from local.properties, the same way the
// `flutter create` template does, so the Flutter Gradle plugin can be
// included as an included build.
//
// NOTE: fully-qualified names (java.util.Properties, java.io.FileInputStream)
// are used deliberately. In settings.gradle.kts the `import` statements that
// precede the pluginManagement block are not applied by the Kotlin DSL script
// compiler, so `Properties()` / `FileInputStream()` would be unresolved.
pluginManagement {
    val localPropertiesFile = java.io.File(rootDir, "local.properties")
    require(localPropertiesFile.exists()) {
        "local.properties is missing. Run 'flutter pub get' (or open the project in an IDE that does) first."
    }

    val properties = java.util.Properties()
    java.io.FileInputStream(localPropertiesFile).use { stream -> properties.load(stream) }

    val flutterSdkPath = properties.getProperty("flutter.sdk")
    requireNotNull(flutterSdkPath) {
        "flutter.sdk is not set in ${localPropertiesFile.absolutePath}. Run 'flutter pub get' to regenerate it."
    }

    includeBuild("$flutterSdkPath/packages/flutter_tools/gradle")

    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}

// These versions must stay in sync with android/build.gradle.kts and
// android/gradle.properties: the Kotlin plugin version must match the
// kotlinOptions.jvmTarget / Java toolchain expectations of the modules, and
// the AGP version must stay compatible with the Flutter Gradle plugin.
plugins {
    id("dev.flutter.flutter-plugin-loader") version "1.0.0"
    id("com.android.application") version "8.1.0" apply false
    id("org.jetbrains.kotlin.android") version "1.9.22" apply false
}

include(":app")
