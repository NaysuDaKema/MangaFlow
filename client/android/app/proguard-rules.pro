# R8 / ProGuard rules for MangaFlow.
#
# R8 runs with `proguard-android-optimize.txt` plus these rules. Anything that
# is only reached through reflection, JNI or platform-channel names must be
# kept explicitly, otherwise R8 renames or strips it and the app crashes at
# runtime in release builds.

-keep class app.mangaflow.reader.** { *; }
-keep class io.flutter.** { *; }
-dontwarn io.flutter.**
-keepattributes *Annotation*, Signature, InnerClasses, EnclosingMethod

# New plugins that rely on reflection (JSON serializers, platform-channel
# registries, lambda/method-handle based libraries, ...) need their own keep
# rules added here; R8 cannot see those references.

# --- v2: local notifications (D-12) -----------------------------------------
# flutter_local_notifications ships no consumer rules, and it serialises pending
# notifications through Gson reflection: without these keeps the release build
# compiles but the notification code fails at runtime.
-keep class com.dexterous.flutterlocalnotifications.** { *; }
-keep class com.google.gson.** { *; }
-keep class com.google.gson.reflect.TypeToken { *; }
-keep class * extends com.google.gson.reflect.TypeToken
-keepattributes Signature, *Annotation*, EnclosingMethod, InnerClasses
-dontwarn com.google.gson.**

# --- v2: periodic update poll (WorkManager) ---------------------------------
# WorkManager instantiates its workers and receivers by name from the merged
# manifest, and the plugin resolves its engine through reflection.
-keep class androidx.work.** { *; }
-keep class be.tramckrijte.workmanager.** { *; }
-dontwarn androidx.work.**
