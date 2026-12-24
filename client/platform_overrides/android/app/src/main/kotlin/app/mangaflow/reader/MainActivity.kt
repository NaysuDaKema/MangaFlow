package app.mangaflow.reader

import io.flutter.embedding.android.FlutterActivity

/**
 * Launcher activity MangaFlow.
 *
 * Пакет ОБЯЗАН совпадать с `namespace` из `android/app/build.gradle.kts`
 * (`app.mangaflow.reader`), потому что манифест объявляет активность как
 * `android:name=".MainActivity"` — то есть относительно namespace.
 *
 * `flutter create --org app.mangaflow --project-name mangaflow` кладёт свою
 * MainActivity в пакет `app.mangaflow.mangaflow` (org + имя проекта), и тогда
 * в APK оказывается класс `app.mangaflow.mangaflow.MainActivity`, а манифест
 * ссылается на `app.mangaflow.reader.MainActivity`. Лаунчер такой класс не
 * находит, и приложение не запускается с ClassNotFoundException.
 *
 * Этот файл накладывается поверх сгенерированного через
 * `scripts/bootstrap_client.ps1|sh`, который заодно удаляет чужой пакет.
 */
class MainActivity : FlutterActivity()
