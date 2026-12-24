# MangaFlow — Flutter client spec (source of truth)

Single codebase → **Android (APK)** + **Windows / Linux / macOS desktop**.
Product name: **MangaFlow**. Package/bundle id: `app.mangaflow.reader`.
Original design language (dark, cover-first, Mangalib-*inspired*), **no** copied names,
logos, trademarks or content.

> **Signatures live in [`CLIENT_INTERFACES.md`](CLIENT_INTERFACES.md).** This document
> describes structure, behaviour and design. Where the two disagree about a class name,
> a method signature or a route, `CLIENT_INTERFACES.md` wins.

---

## 1. Stack

| Concern | Choice | Why |
|---|---|---|
| Framework | Flutter 3.24+ (stable), Dart 3.5+ | one codebase, desktop + mobile |
| State | `flutter_riverpod` 2.x (`StateNotifier`/`AsyncNotifier` + `Provider`) | testable, no codegen required |
| Routing | `go_router` 14.x | declarative, deep links, shell routes |
| HTTP | `dio` 5.x + `dio_cache_interceptor` (optional) | interceptors, cancellation |
| Models | hand-written `fromJson`/`toJson` (no build_runner) | the project must build with plain `flutter pub get` |
| Local storage | `shared_preferences` (settings) + `hive`/`hive_flutter` (library, history, offline index) + `path_provider` + plain files for images | offline-first |
| Images | `cached_network_image` | disk cache + placeholders |
| i18n | `flutter_localizations` + `intl` + ARB (`l10n.yaml`) | ru + en |
| Perf | `precacheImage`, `ListView.builder`, `RepaintBoundary` | smooth reader |

**Hard rule:** the app must build with only `flutter pub get` — no `build_runner`
step, no generated code committed except `flutter gen-l10n` output.

---

## 2. Directory layout (must match)

```
client/
├── pubspec.yaml
├── analysis_options.yaml
├── l10n.yaml
├── lib/
│   ├── main.dart                       # bootstrap: Hive init, ProviderScope, runApp
│   ├── app.dart                        # MaterialApp.router, theme, locale
│   ├── core/
│   │   ├── config/
│   │   │   ├── app_config.dart         # defaultBaseUrl per platform, env override via --dart-define
│   │   │   └── app_constants.dart
│   │   ├── network/
│   │   │   ├── api_client.dart         # Dio wrapper, retries, error mapping
│   │   │   ├── api_exception.dart
│   │   │   └── endpoints.dart          # path builders (mirror docs/API.md)
│   │   ├── storage/
│   │   │   ├── local_store.dart        # Hive boxes: favorites, history, bookmarks, downloads, cache_index
│   │   │   ├── settings_store.dart     # SharedPreferences-backed AppSettings
│   │   │   └── download_manager.dart   # offline chapter download + delete
│   │   ├── theme/
│   │   │   ├── app_colors.dart
│   │   │   └── app_theme.dart          # dark default + light, accent orange/violet
│   │   └── utils/
│   │       ├── debouncer.dart
│   │       └── formatters.dart
│   ├── data/
│   │   ├── models/                     # TitleCard, TitleDetail, Chapter, ChapterPage, SourceInfo,
│   │   │   │                           # HistoryEntry, Genre, TranslationResult, Profile,
│   │   │   │                           # DownloadRecord, CatalogPage, CatalogQuery, HomeFeed
│   │   │   │                           # (AppSettings itself lives in core/storage/settings_store.dart)
│   │   ├── repositories/
│   │   │   ├── catalog_repository.dart
│   │   │   ├── library_repository.dart
│   │   │   ├── sources_repository.dart
│   │   │   ├── translate_repository.dart
│   │   │   └── home_repository.dart
│   │   └── providers.dart              # riverpod providers wiring repos + stores
│   ├── features/
│   │   ├── shell/app_shell.dart        # adaptive: NavigationBar (mobile) / NavigationRail+sidebar (desktop)
│   │   ├── home/home_screen.dart
│   │   ├── catalog/
│   │   │   ├── catalog_screen.dart
│   │   │   ├── catalog_controller.dart
│   │   │   └── widgets/{filters_panel.dart,filters_sheet.dart,sort_menu.dart}
│   │   ├── title/title_screen.dart
│   │   ├── reader/
│   │   │   ├── reader_screen.dart
│   │   │   ├── reader_controller.dart
│   │   │   └── widgets/{paged_reader.dart,webtoon_reader.dart,reader_overlay.dart}
│   │   ├── library/library_screen.dart
│   │   ├── sources/sources_screen.dart
│   │   └── settings/settings_screen.dart
│   ├── widgets/
│   │   ├── cover_image.dart
│   │   ├── title_grid.dart
│   │   ├── title_card_tile.dart
│   │   ├── shimmer.dart            # Shimmer · SkeletonBox · TitleGridSkeleton · ListSkeleton
│   │   ├── error_view.dart
│   │   ├── empty_view.dart
│   │   └── section_header.dart
│   └── l10n/
│       ├── app_en.arb
│       └── app_ru.arb
├── test/
│   ├── models_test.dart
│   ├── api_client_test.dart
│   └── reader_controller_test.dart
└── platform_overrides/                 # copied over the `flutter create` output
    ├── android/app/src/main/AndroidManifest.xml
    ├── android/app/build.gradle.kts
    ├── android/app/key.properties.example
    ├── android/app/proguard-rules.pro
    ├── android/build.gradle.kts
    ├── android/settings.gradle.kts
    ├── android/gradle.properties
    ├── android/app/src/main/res/xml/{network_security_config.xml,file_paths.xml}
    └── README.md
```

> **Import paths:** all four skeleton widgets (`Shimmer`, `SkeletonBox`, `TitleGridSkeleton`,
> `ListSkeleton`) live in **`widgets/shimmer.dart`**. There is no `skeleton.dart`,
> `list_skeleton.dart` or `title_grid_skeleton.dart`.

`android/`, `windows/`, `linux/`, `macos/` are produced by
`flutter create --platforms=android,windows,linux,macos .` and then overwritten from
`platform_overrides/` by `scripts/bootstrap_client.ps1` (see `docs/BUILD.md`).
This is deliberate: hand-written Gradle/CMake runners rot fast, the override files
stay small and reviewable.

---

## 3. Naming rules

* Classes: `TitleCard`, `TitleDetail`, `Chapter`, `ChapterPage`, `SourceInfo`,
  `HistoryEntry`, `Genre`, `TranslationResult`, `AppSettings`.
* Repositories: `<Area>Repository`, injected via `Provider` in `data/providers.dart`.
* Controllers: `CatalogController`, `ReaderController` (`StateNotifier<XState>`),
  exposed as `catalogControllerProvider`, `readerControllerProvider`.
* **Never** name anything `Mangalib`, `MangaVerse`, `Lib`, or reuse third-party trademarks.

---

## 4. Networking layer

`AppConfig.defaultBaseUrl`:
* Android emulator → `http://10.0.2.2:8000`
* Android device → `http://192.168.x.x:8000` (user edits it in Settings)
* Desktop → `http://127.0.0.1:8000`
* override: `--dart-define=MANGAFLOW_API_BASE_URL=...`

`ApiClient` responsibilities:
* `baseUrl` changeable at runtime (`setBaseUrl`) → Settings screen "Server" field + "Test connection".
* `connectTimeout` 10 s, `receiveTimeout` 30 s, `sendTimeout` 30 s.
* adds `Authorization: Bearer` when a token exists.
* maps `DioException` → `ApiException(kind, message, statusCode)` where
  `kind ∈ {network, timeout, notFound, rateLimited, server, badResponse, cancelled}`.
* exposes `Future<bool> ping()` hitting `GET /health`.
* cancels in-flight requests on demand (`CancelToken`) — used by the reader when
  the user jumps chapters.
* **never** logs tokens or full headers.

---

## 5. Screens (must all exist and be reachable)

Global ids look like `mangadex:80145cd2-…` and may contain `:` and `/`. Path parameters would
need `%2F`, which routers treat inconsistently, so **ids travel as query parameters**
(`Uri.encodeComponent` in, `Uri.decodeComponent` out). See `CLIENT_INTERFACES.md` §0.

| Route | Query | Screen | Notes |
|---|---|---|---|
| `/` | — | redirect → `/home` | — |
| `/home` | — | `HomeScreen` | "Продолжить чтение" rail, "Новинки", "Популярное", genre chips |
| `/catalog` | optional `q` | `CatalogScreen` | search field, grid, filters (left panel on desktop ≥900 px, bottom sheet on mobile), sort menu, infinite scroll, skeleton loaders |
| `/title` | `titleId` | `TitleScreen` | blurred cover header, synopsis, chips, chapter list, `Читать` / `Продолжить`, favorite toggle, download chapter |
| `/reader` | `chapterId`, optional `titleId` | `ReaderScreen` | paged (manga) / vertical (webtoon), zoom, double-tap zoom, swipe, preload, tap-to-hide overlay, `Оригинал/Перевод` switch |
| `/library` | optional `tab` | `LibraryScreen` | tabs: Избранное / История / Закладки / Скачано |
| `/sources` | — | `SourcesScreen` | list of plugins, health check, enable/disable, **legal warning banner**, "add source" instructions |
| `/settings` | — | `SettingsScreen` | server URL + ping, target language, auto-translate toggle, image quality, cache size + clear, theme, reader mode, locale |

`/home`, `/catalog`, `/library`, `/sources`, `/settings` are branches of a
`StatefulShellRoute.indexedStack` rendered by `AppShell`. `/title` and `/reader` are
root-level routes (full screen, no navigation chrome). Named routes: `home`, `catalog`,
`title`, `reader`, `library`, `sources`, `settings`.

### Reader behaviour (acceptance-critical)
* `ReaderController.load(chapterId)` → `GET /chapters/{id}` → pages.
* mode auto-detect: `TitleCard.type == manhwa/manhua` → vertical webtoon, else paged.
  Manual override in settings (`reader_mode: auto|paged|webtoon`).
* preloads next `preloadCount = 3` images via `precacheImage`.
* "Перевести" button → `POST /translate` for the visible page(s), then swaps the
  image to `image_url`; per-page toggle `оригинал / перевод`.
* progress is written locally **and** `POST /library/progress` (debounced 2 s).
* offline: if the chapter is downloaded, read from disk and skip the network.

---

## 6. Adaptive UI rules

| Breakpoint | Behaviour |
|---|---|
| `< 900 px` (phone/tablet) | `NavigationBar` bottom, 5 destinations, cards 2–3 per row, filters in `showModalBottomSheet`, swipe gestures |
| `>= 900 px` (desktop) | persistent left `NavigationRail` + expanded sidebar with labels, cover grid 4–7 per row, filters as left panel, keyboard shortcuts |

Keyboard shortcuts (desktop, via `Shortcuts`/`CallbackShortcuts`):
`←/→` previous/next page · `↑/↓` scroll webtoon · `Space` next page · `F` fullscreen ·
`T` translate page · `Esc` close reader · `Ctrl+,` settings · `Ctrl+F` catalog search.

---

## 7. Theme tokens

```dart
// app_colors.dart
const kBg          = Color(0xFF0F1115); // app background
const kSurface     = Color(0xFF171A21); // cards, sheets
const kSurfaceAlt  = Color(0xFF1F232C); // inputs, chips
const kAccent      = Color(0xFFFF6B35); // primary accent (orange)
const kAccentAlt   = Color(0xFF7C5CFF); // secondary accent (violet)
const kTextPrimary = Color(0xFFECEFF4);
const kTextMuted   = Color(0xFF9AA4B2);
const kDanger      = Color(0xFFE5484D);
const kSuccess     = Color(0xFF30A46C);
```
Dark theme is the **default** (`ThemeMode.dark`), light theme is provided.
Cover aspect ratio **2:3**, radius 12, subtle elevation; skeletons use a shimmer
gradient, not a spinner.

---

## 8. Persistence (offline-first)

| Box / store | Contents |
|---|---|
| `settings` (SharedPreferences) | baseUrl, locale, theme, targetLang, autoTranslate, imageQuality, readerMode, preloadCount |
| `favorites` (Hive) | `TitleCard` snapshots, keyed by global id |
| `history` (Hive) | `HistoryEntry` keyed by title id, newest first, capped at 500 |
| `bookmarks` (Hive) | bookmarked chapter ids + `Chapter` snapshot |
| `downloads` (Hive + filesystem) | chapter → list of local file paths, `data/downloads/<chapterId>/<index>.png` |
| `cache_index` (Hive) | page url → translation page_hash, so we never re-translate |

The UI must render from local data **immediately** and refresh from the network in the
background (stale-while-revalidate). If the backend is unreachable, Library and
downloaded chapters keep working.

---

## 9. Error & empty states

Every screen that loads data must implement three states:
`skeleton` → `data` | `error(message, retry)` and, when the list is legitimately empty,
`empty(icon, title, subtitle)`. No raw exception text in the UI; `ApiException.message`
is already localized-ish English/Russian and shown in a `SnackBar` or inline.

---

## 10. Localization

`l10n.yaml`:
```yaml
arb-dir: lib/l10n
template-arb-file: app_en.arb
output-localization-file: app_localizations.dart
output-class: AppLocalizations
```
Keys are English identifiers; `app_ru.arb` is complete. Every user-visible string goes
through `AppLocalizations.of(context)!.x`. Default locale: **ru** (`ru` → `en` fallback).

---

## 11. Legal surface (must exist in the shipped UI)

* `SourcesScreen` shows a persistent dismissible banner + a `Показать предупреждение`
  dialog: the app ships **no** catalog and **no** content; the user adds sources;
  responsibility for the sources they add lies with them; self-hosted/personal use.
* `About` section in Settings: name `MangaFlow`, version, license, "not affiliated with
  any manga portal, publisher or translation group".
* No third-party logos, no trademarked names in assets, no bundled catalog JSON.

---

## 12. Definition of done for the client

1. `flutter analyze` — no errors (warnings acceptable but listed).
2. `flutter test` — `test/` passes.
3. `flutter build apk --release --split-per-abi` produces
   `build/app/outputs/flutter-apk/app-<abi>-release.apk` (armeabi-v7a, arm64-v8a, x86_64).
4. `flutter build windows --release`, `flutter build linux --release`,
   `flutter build macos --release` succeed on the respective host.
5. App launches, Home renders, Catalog loads from the configured backend,
   Title opens, Reader shows pages, `Перевести` returns a Russian page,
   favorites/history survive a restart.
