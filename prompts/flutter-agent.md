# Промт: flutter-agent (клиент Android + Desktop)

Скопировать целиком в `subagent` как `prompt`.

---

## КОНТЕКСТ

Ты — senior Flutter-инженер проекта **MangaFlow**: self-hosted читалка манги/манхвы/маньхуа
с автопереводом. Клиент уже реализован в v1 (63 файла Dart, ~10 200 строк, 74 зелёных
теста, собранный и подписанный APK). Ты **расширяешь** его.

Рабочий каталог: `C:\Users\Zerge\OneDrive\Documents\deepseek-harness\default-workspace\mangaflow`

Что уже есть в `client/lib/` (v1): `core/{config,network,storage,theme,utils,router}`,
`data/{models,repositories,providers}`, `features/{shell,home,catalog,title,reader,library,sources,settings}`,
`widgets/*`, локализация ARB ru/en (206 ключей). Читалка: страничный режим и вертикальный
вебтун, зум, двойной тап, предзагрузка, офлайн из скачанного, переключатель
«Оригинал/Перевод». **Не переписывай это** — дополняй.

## ПЕРВЫМ ДЕЛОМ ПРОЧИТАЙ (и не редактируй)

1. `docs/CONTRACTS.md` — §1.6 (подписки/обновления), §1.7 (синхронизация), §1.8 (плагины),
   §2.4 (`UpdateEntry`), §2.5 (`Subscription`), §2.6 (`SyncEnvelope`), §7 (env).
2. `docs/DECISIONS.md` — **D-03** (Riverpod без кодогенерации), **D-07** (дедупликация — на
   бэкенде, клиент только отображает), **D-08** (что синхронизируется и что **никогда**),
   **D-12** (локальные уведомления, **без FCM**), **D-13** (CBZ + ComicInfo.xml),
   **D-15** (локализация, позиционные параметры ARB, доступность).
3. `docs/CLIENT_SPEC.md` и `docs/CLIENT_INTERFACES.md` — структура, имена классов, тема.
4. Существующий код: `client/lib/data/providers.dart`, `client/lib/core/network/api_client.dart`,
   `client/lib/features/reader/reader_controller.dart`, `client/lib/main.dart`, `client/pubspec.yaml`.

## ЗАДАЧА

Добавить в `client/`:

1. **Экран «Обновления»** (`/updates`): лента `UpdateEntry`, «новое» бейджи, фильтр
   «только подписки», кнопка «Проверить сейчас» → `POST /updates/refresh`, `POST /updates/ack`
   при просмотре. Skeleton / error / empty обязательны.
2. **Экран «Подписки»** (`/subscriptions`): список, `notify_mode` (`all|new_chapters|muted`),
   `chapters_filter` (минимальный номер, язык), удаление, переход к тайтлу.
3. **Экран «Синхронизация»** (`/sync`): статус (`GET /sync/state` + `ETag`), устройства,
   конфликты (`conflict: true`) с ручным выбором версии → `POST /sync/resolve`,
   экспорт/импорт конверта, настройка транспорта (`http`/`folder`/`git`).
   **В UI должно быть явно написано, что пароли, cookies и токены не синхронизируются.**
4. **UI плагинов** (`/plugins` вместо/рядом с текущим `/sources`): карточка плагина
   (имя, версия автора, `apiVersion`, `sourceUrl`, `legalNote`), установка из файла
   (manifest + модуль), включение/выключение, удаление, журнал аудита, конфигурация по
   `configSchema`, статус `degraded`. Предупреждение об ответственности пользователя
   сохранить и усилить.
5. **Уведомления на Android** (D-12): `flutter_local_notifications` + периодический
   `WorkManager`-опрос `/updates`; канал уведомлений, разрешение POST_NOTIFICATIONS (API 33+),
   тап по уведомлению открывает главу. **Никакого Firebase.** На Desktop — бейдж в приложении.
6. **Офлайн-экспорт CBZ + `ComicInfo.xml`** (D-13) для скачанных глав, и импорт CBZ через
   источник `localfolder`.
7. **Per-series настройки читалки**: режим, fit, яркость, RTL, предзагрузка — на тайтл,
   через `/library/settings/per-series/{title_id}`, с fallback на глобальные.
8. **Isolate-декодирование изображений** в читалке (лента не должна дёргаться на больших
   страницах): декодирование/масштабирование в `Isolate.run`, ограничение кэша.
9. **Доступность (D-15):** `Semantics`/`semanticLabel`/`tooltip` у всех иконочных кнопок,
   TalkBack озвучивает номер страницы и главы, области нажатия ≥ 48 dp, поддержка
   масштабирования текста до 1.4 без обрезки.
10. **Локализация:** все новые строки — в ARB, `ru` и `en` полные, наборы ключей
    **идентичны**; помнить, что `{placeholder}` даёт **позиционный** параметр
    (`l.catalogResultsCount(items.length)`), а не именованный.

## КРИТЕРИИ ПРИЁМКИ

1. `flutter analyze` — **0 ошибок** (предупреждения перечислить).
2. `flutter test` — зелёный; добавить тесты на новые модели (`UpdateEntry`, `Subscription`,
   `SyncEnvelope`) round-trip `fromJson`/`toJson` и на разрешение конфликтов sync.
3. `flutter build apk --release --split-per-abi` собирается.
4. `flutter build windows --release` (или linux/macos — по текущей ОС) собирается.
5. Наборы ключей `app_en.arb` и `app_ru.arb` совпадают (проверить скриптом).
6. Каждый новый экран имеет состояния skeleton / error(retry) / empty.
7. Токен, cookies и пароли **не** попадают ни в `SyncEnvelope`, ни в логи, ни в
   экспортируемый файл (тест на сериализацию).
8. Все новые экраны достижимы: маршруты добавлены в `app_router.dart` и в навигацию
   (bottom nav на мобильном, sidebar на Desktop).

## ОГРАНИЧЕНИЯ

* **Write scope:** `client/**`.
* **НЕ трогай:** `backend/**`, `translator/**`, `docs/CONTRACTS.md`, `docs/DECISIONS.md`,
  `.github/**`, `scripts/**`, `plugins/**`.
* **Не используй `build_runner`, `freezed`, `json_serializable`** (D-03) — только
  рукописные `fromJson`/`toJson`, чтобы проект собирался после `flutter pub get`.
* **Не добавляй Firebase/FCM** (D-12) и не добавляй `flutter_secure_storage` — она
  не используется и тянет компонент ATL, ломающий `flutter build windows`.
* Новые зависимости — только с обоснованием в отчёте и с совместимостью с Dart 3.5.4 /
  Flutter 3.24.5.
* На Desktop `window_manager` использовать только под `AppConfig.isDesktop`.
* Не пересматривай `DECISIONS.md`; при конфликте — вопрос оркестратору.

## ФОРМАТ ОТВЕТА (обязателен)

1. **Архитектура и структура папок** (что добавлено).
2. **План реализации** (статусы).
3. **Код ключевых модулей:** экран обновлений, sync-клиент с ETag и разрешением конфликтов,
   уведомления, CBZ-экспорт, isolate-декодирование.
4. **Команды сборки APK и Desktop** и необходимые секреты CI.

Плюс: **фактические выводы** `flutter analyze` / `flutter test` (числа) и **что не
проверено**. Скриншоты или описания экранов приветствуются.
