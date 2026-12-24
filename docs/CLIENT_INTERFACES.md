# MangaFlow client — INTERFACE CONTRACT (frozen)

Every symbol below is **frozen**. Four workstreams implement the client against this file:

| Stream | Owns |
|---|---|
| **A core** | `pubspec.yaml`, `analysis_options.yaml`, `l10n.yaml`, `lib/main.dart`, `lib/core/**`, `lib/l10n/*.arb` |
| **B data** | `lib/data/models/**`, `lib/data/repositories/**`, `lib/data/providers.dart` |
| **C features** | `lib/app.dart`, `lib/core/router/app_router.dart`, `lib/features/**`, `lib/widgets/**` |
| **D platform** | `platform_overrides/**`, `test/**` |

Rules: import paths are exactly as written here. Do not rename, do not add required
parameters, do not change return types. If something is genuinely missing, add it —
never repurpose an existing name.

Import root is `package:mangaflow/...`.

---

## 0. Routing (query-parameter style — decided)

Global ids look like `mangadex:80145cd2-…` and may contain `:` and `/`.
Path parameters would need `%2F`, which routers handle inconsistently, so ids travel as
**query parameters** (`Uri.encodeComponent` on the way in, `Uri.decodeComponent` on the way out).

| Route | Query | Screen |
|---|---|---|
| `/` | — | redirect → `/home` |
| `/home` | — | `HomeScreen` |
| `/catalog` | optional `q` | `CatalogScreen` |
| `/title` | `titleId` (required) | `TitleScreen` |
| `/reader` | `chapterId` (required), `titleId` (optional) | `ReaderScreen` |
| `/library` | optional `tab` ∈ `favorites\|history\|bookmarks\|downloads` | `LibraryScreen` |
| `/sources` | — | `SourcesScreen` |
| `/settings` | — | `SettingsScreen` |

Inside `AppShell` (StatefulShellRoute) the branches are `/home`, `/catalog`, `/library`,
`/sources`, `/settings`. `/title` and `/reader` are **root-level** routes (full screen,
no navigation chrome).

Named routes: `home`, `catalog`, `title`, `reader`, `library`, `sources`, `settings`.
Helper: `AppRoutes.title(String titleId)`, `AppRoutes.reader(String chapterId, {String? titleId})`.
Hand-written helpers live in `lib/core/router/app_router.dart`.

---

## 1. `lib/core/config/app_config.dart`

```dart
class AppConfig {
  static const String appName = 'MangaFlow';
  static const String appVersion = '1.0.0';
  static const String applicationId = 'app.mangaflow.reader';
  static const String license = 'MIT';

  /// --dart-define=MANGAFLOW_API_BASE_URL=http://host:8000  (wins over everything)
  static const String? envBaseUrl = String.fromEnvironment('MANGAFLOW_API_BASE_URL') is String
      ? const String.fromEnvironment('MANGAFLOW_API_BASE_URL') : null;

  /// Android emulator -> http://10.0.2.2:8000, everything else -> http://127.0.0.1:8000
  static String get defaultBaseUrl;

  static bool get isDesktop;   // Windows | Linux | macOS
  static bool get isMobile;    // Android | iOS
  static const bool isAndroid;

  static const double desktopBreakpoint = 900;  // >= -> desktop layout
  static const int defaultPageSize = 24;
  static const int historyLimit = 500;

  /// Normalises user input: trims, adds http:// when the scheme is missing, strips a
  /// trailing '/', and appends nothing else. Returns null when it cannot be salvaged.
  static String? normaliseBaseUrl(String raw);
}
```

## 2. `lib/core/config/app_constants.dart`

```dart
class AppConstants {
  static const List<String> contentTypes   = ['manga', 'manhwa', 'manhua'];
  static const List<String> statuses       = ['ongoing', 'completed', 'hiatus', 'dropped', 'unknown'];
  static const List<String> sorts          = ['popular', 'latest', 'rating', 'title', 'chapters'];
  static const List<String> originalLanguages = ['ja', 'ko', 'zh', 'en', 'ru', 'other'];
  static const List<int>    preloadOptions = [1, 2, 3, 5, 8];
  static const List<int>    yearRange      = [1950, 2030];
  static const Duration progressDebounce   = Duration(seconds: 2);
  static const Duration searchDebounce     = Duration(milliseconds: 400);
  static const Duration toastDuration      = Duration(seconds: 3);
  static const String languageDisplayName(String code);
}
```

## 3. `lib/core/network/api_exception.dart`

```dart
enum ApiErrorKind { network, timeout, notFound, rateLimited, server, badResponse, cancelled, unknown }

class ApiException implements Exception {
  final ApiErrorKind kind;
  final String message;      // user-facing, already localised-ish
  final int? statusCode;
  final String? detail;      // raw `detail` from the backend envelope

  const ApiException(this.kind, this.message, {this.statusCode, this.detail});

  factory ApiException.fromDio(DioException error);
  factory ApiException.fromResponse(int statusCode, Object? body);
  bool get isRetryable;      // network | timeout | server | rateLimited
  @override String toString();
}
```

## 4. `lib/core/network/endpoints.dart`

```dart
class Endpoints {
  static const String health            = '/health';
  static const String sources           = '/sources';
  static const String sourcesReload     = '/sources/reload';
  static String sourcesConfig(String id);
  static String sourcesEnable(String id);
  static String sourcesCheck(String id);

  static const String catalog           = '/catalog';
  static const String genres            = '/genres';
  static String title(String titleId);
  static String titleChapters(String titleId);
  static String chapter(String chapterId);
  static const String pages             = '/pages';

  static const String translate         = '/translate';
  static const String translateBatch    = '/translate/batch';
  static const String translateCache    = '/translate/cache';
  static String translateImage(String pageHash);

  static const String home              = '/home';
  static const String settings          = '/settings';
  static const String authLocal         = '/auth/local';
  static const String authMe            = '/auth/me';

  static const String favorites         = '/library/favorites';
  static String favorite(String titleId);
  static const String history           = '/library/history';
  static String historyItem(String titleId);
  static const String progress          = '/library/progress';
  static const String bookmarks         = '/library/bookmarks';
  static String bookmark(String chapterId);
  static const String downloads         = '/library/downloads';
  static String download(String chapterId);

  /// Endpoints prefix, WITHOUT a trailing slash. The client appends it to baseUrl.
  static const String apiPrefix = '/api/v1';

  /// `/api/v1/image?url=…&w=…&referer=…`
  static String imageProxy(String url, {int? width, String? referer});
}
```

## 5. `lib/core/network/api_client.dart`

```dart
class ApiClient {
  ApiClient({required String baseUrl, Dio? dio});

  String get baseUrl;                 // always normalised, never ends with '/'
  void setBaseUrl(String baseUrl);
  void setToken(String? token);
  bool get hasToken;

  /// GET /health. Returns false instead of throwing.
  Future<bool> ping();
  Future<Map<String, dynamic>> health();

  Future<Map<String, dynamic>> getJson(String path, {Map<String, dynamic>? query, CancelToken? cancelToken});
  Future<List<dynamic>>        getJsonList(String path, {Map<String, dynamic>? query, CancelToken? cancelToken});
  Future<Map<String, dynamic>> postJson(String path, {Object? body, CancelToken? cancelToken});
  Future<Map<String, dynamic>> putJson(String path, {Object? body, CancelToken? cancelToken});
  Future<Map<String, dynamic>> deleteJson(String path, {Map<String, dynamic>? query, CancelToken? cancelToken});
  Future<Uint8List>            getBytes(String url, {CancelToken? cancelToken});

  /// `/api/v1` + path, or an absolute URL passed through unchanged.
  String absoluteUrl(String pathOrUrl);

  void close();
}
```

* `path` is relative to `apiPrefix` (`/catalog` → `<base>/api/v1/catalog`).
* Adds `Authorization: Bearer <token>` when a token exists.
* **Never** logs the token, the `Authorization` header, or a full upstream URL —
  log the host only.
* Timeouts: connect 10 s, send 30 s, receive 45 s.
* `query` values that are `null`, `''` or empty collections are dropped.

## 6. `lib/core/storage/settings_store.dart`

```dart
enum ThemePreference { dark, light, system }
enum ReaderModePreference { auto, paged, webtoon }
enum ImageQuality { low, medium, high, original }   // extension: String get wire; int? get targetWidth

class AppSettings {
  final String baseUrl;
  final String locale;                       // 'ru' | 'en' | 'system'
  final ThemePreference theme;
  final String targetLanguage;               // 'ru'
  final bool autoTranslate;
  final ImageQuality imageQuality;
  final ReaderModePreference readerMode;
  final int preloadCount;
  final bool showOriginalFirst;
  final String? nickname;
  final String? token;
  final String? deviceId;

  const AppSettings({ ...all of the above with defaults... });

  static const AppSettings defaults = AppSettings(
    baseUrl: '', locale: 'ru', theme: ThemePreference.dark, targetLanguage: 'ru',
    autoTranslate: true, imageQuality: ImageQuality.high,
    readerMode: ReaderModePreference.auto, preloadCount: 3,
    showOriginalFirst: true, nickname: null, token: null, deviceId: null,
  );

  AppSettings copyWith({ ...every field, nullable fields use a sentinel-free API:
      pass `clearNickname: true` / `clearToken: true` to null them out... });
  Map<String, dynamic> toJson();
  factory AppSettings.fromJson(Map<String, dynamic> json);
}

class SettingsStore extends ChangeNotifier {
  static Future<SettingsStore> create();     // reads SharedPreferences, generates deviceId if absent
  AppSettings get settings;
  Future<void> save(AppSettings next);       // persist + notifyListeners
  Future<void> patch({ ...subset, same sentinels as copyWith... });
}
```

`baseUrl` is empty only before `create()` has filled in `AppConfig.defaultBaseUrl`.

## 7. `lib/core/storage/local_store.dart`

```dart
class LocalStore {
  static Future<LocalStore> open();          // Hive.initFlutter + openBox x5

  // favorites
  List<TitleCard> get favorites;
  bool isFavorite(String titleId);
  Future<void> setFavorite(TitleCard title, bool value);
  Future<void> toggleFavorite(TitleCard title);

  // history (newest first, capped at AppConfig.historyLimit)
  List<HistoryEntry> get history;
  HistoryEntry? historyFor(String titleId);
  Future<void> upsertHistory(HistoryEntry entry);
  Future<void> removeHistory(String titleId);
  Future<void> clearHistory();

  // bookmarks
  List<Chapter> get bookmarks;
  bool isBookmarked(String chapterId);
  Future<void> toggleBookmark(Chapter chapter);

  // downloads
  List<DownloadRecord> get downloads;
  bool isDownloaded(String chapterId);
  DownloadRecord? downloadFor(String chapterId);
  Future<void> saveDownload(DownloadRecord record);
  Future<void> removeDownload(String chapterId);

  // page url -> translation page_hash
  String? translatedHash(String pageUrl);
  Future<void> putTranslatedHash(String pageUrl, String hash);
  Future<void> clearTranslationIndex();

  Future<void> clearAll();
  Future<void> close();
}
```

## 8. `lib/core/storage/download_manager.dart`

```dart
class DownloadManager {
  DownloadManager({required ApiClient api, required LocalStore store});

  /// Downloads every page into `<appSupport>/downloads/<chapterId>/<index>.<ext>`
  /// and records it via `LocalStore.saveDownload`.
  Future<DownloadRecord> downloadChapter({
    required Chapter chapter,
    required TitleCard title,
    required List<ChapterPage> pages,
    void Function(int done, int total)? onProgress,
    CancelToken? cancelToken,
  });

  Future<void> deleteChapter(String chapterId);

  /// Local file for a page when the chapter is downloaded, else null.
  Future<File?> pageFile(String chapterId, int index);

  Future<int> cacheSizeBytes();
  Future<void> clearCache();
}
```

## 9. `lib/core/theme/app_colors.dart`

```dart
class AppColors {
  static const Color bg          = Color(0xFF0F1115);
  static const Color surface     = Color(0xFF171A21);
  static const Color surfaceAlt  = Color(0xFF1F232C);
  static const Color accent      = Color(0xFFFF6B35);
  static const Color accentAlt   = Color(0xFF7C5CFF);
  static const Color textPrimary = Color(0xFFECEFF4);
  static const Color textMuted   = Color(0xFF9AA4B2);
  static const Color danger      = Color(0xFFE5484D);
  static const Color success     = Color(0xFF30A46C);
  static const Color divider     = Color(0xFF262B36);
  static const double coverAspectRatio = 2 / 3;
  static const double cardRadius = 12;
  static const LinearGradient shimmerGradient;
}
```

## 10. `lib/core/theme/app_theme.dart`

```dart
class AppTheme {
  static ThemeData get dark;
  static ThemeData get light;
  static ThemeData of(ThemePreference pref, Brightness platformBrightness);
}
```
Dark is the default. Material 3, `useMaterial3: true`, accent as `colorScheme.primary`,
`surface` as `cardColor`, `AppColors.bg` as `scaffoldBackgroundColor`, rounded 12
everywhere. Must not reference `AppLocalizations` (theme has no `BuildContext` at construction).

## 11. `lib/core/utils/`

```dart
// debouncer.dart
class Debouncer {
  Debouncer({Duration delay = const Duration(milliseconds: 300)});
  void run(void Function() action);
  void cancel();
  void dispose();
}

// formatters.dart
class Formatters {
  static String chapterNumber(double? number);      // 12.0 -> "12", 12.5 -> "12.5"
  static String relativeDate(DateTime? date);       // "3 дня назад"
  static String fileSize(int bytes);                // "734 МБ"
  static String rating(double? value);              // "8.4"
  static String progressPercent(double value);      // "35%"
  static String compactCount(int? value);           // "1,2 тыс."
}
```

## 12. `lib/main.dart`

```dart
Future<void> main() async;
```
Does: `WidgetsFlutterBinding.ensureInitialized()`, `Hive.initFlutter()`,
`SettingsStore.create()`, `LocalStore.open()`, `SystemChrome` edge-to-edge on Android,
desktop window sizing (`window_manager`, guarded by `AppConfig.isDesktop`),
then `runApp(ProviderScope(overrides: [...], child: const MangaFlowApp()))`.

`MangaFlowApp` lives in `package:mangaflow/app.dart` (stream C).

## 13. Data models — `lib/data/models/`

All classes are immutable, `const`-constructible where possible, with `fromJson`/`toJson`
and `copyWith`. Field names are camelCase; JSON keys are exactly those in `docs/API.md`.

### `title_card.dart`
```dart
class TitleCard {
  final String id, sourceId, sourceName, title, type, status, originalLanguage, translationStatus;
  final List<String> altTitles, genres;
  final String? coverUrl, coverProxyUrl, description, updatedAtRaw;
  final int? year, chaptersCount;
  final double? rating;
  final bool isFavorite;
  final DateTime? updatedAt;

  factory TitleCard.fromJson(Map<String, dynamic> json);
  Map<String, dynamic> toJson();
  TitleCard copyWith({ bool? isFavorite, String? translationStatus });
  bool get isWebtoon;              // type == 'manhwa' || type == 'manhua'
  String? coverFor(String baseUrl); // proxies through /image when possible
}
```

### `title_detail.dart`
```dart
class TitleDetail {
  final TitleCard card;
  final List<String> authors, artists, tags;
  final String? sourceUrl;
  final List<Chapter> chapters;
  final List<TitleCard> related;
  factory TitleDetail.fromJson(Map<String, dynamic> json);
  Map<String, dynamic> toJson();
}
```
`fromJson` reads all `TitleCard` fields from the same top-level object (the API returns a
flattened `TitleDetail`), i.e. `card: TitleCard.fromJson(json)`.

### `chapter.dart`
```dart
class Chapter {
  final String id, titleId, sourceId, language;
  final double? number;
  final int? volume, pagesCount;
  final String? title, uploader, publishedAtRaw;
  final DateTime? publishedAt;
  final bool isBookmarked, isDownloaded, read;
  final double progress;
  factory Chapter.fromJson(Map<String, dynamic> json);
  Map<String, dynamic> toJson();
  Chapter copyWith({ bool? isBookmarked, bool? isDownloaded, bool? read, double? progress });
  String get displayName;   // "Глава 12.5 — The meeting"
}
```

### `chapter_page.dart`
```dart
class ChapterPage {
  final int index;
  final String url;
  final String? proxyUrl, translationUrl, pageHash;
  final int? width, height;
  final bool translated;
  factory ChapterPage.fromJson(Map<String, dynamic> json);
  Map<String, dynamic> toJson();
  ChapterPage copyWith({ String? translationUrl, String? pageHash, bool? translated });
}
```

### `source_info.dart`
```dart
class SourceInfo {
  final String id, name, version;
  final String? iconUrl, homepage, legalNote;
  final List<String> languages, contentTypes;
  final bool enabled, requiresConfig;
  final Map<String, dynamic> configSchema;
  final bool? healthy;
  factory SourceInfo.fromJson(Map<String, dynamic> json);
  Map<String, dynamic> toJson();
}

class SourceCheck {                      // same file
  final String id; final bool healthy; final int? latencyMs; final String? error;
  factory SourceCheck.fromJson(Map<String, dynamic> json);
}
```

### `genre.dart`
```dart
class Genre {
  final String id, name, nameRu;
  factory Genre.fromJson(Map<String, dynamic> json);
  Map<String, dynamic> toJson();
  String label(String locale);           // locale == 'ru' -> nameRu (falls back to name)
}
```

### `history_entry.dart`
```dart
class HistoryEntry {
  final String titleId, chapterId, titleName;
  final String? coverUrl;
  final double? chapterNumber;
  final int page, pagesCount;
  final double progress;
  final DateTime? updatedAt;
  factory HistoryEntry.fromJson(Map<String, dynamic> json);
  Map<String, dynamic> toJson();
}
```

### `translation_result.dart`
```dart
class TranslationResult {
  final String pageHash, engine, sourceLang, targetLang, imageUrl;
  final bool cached;
  final int blocks, width, height, elapsedMs;
  factory TranslationResult.fromJson(Map<String, dynamic> json);
  Map<String, dynamic> toJson();
}

class TranslationCacheStats {            // same file
  final int entries, bytes, hits, misses;
  final double hitRate;
  factory TranslationCacheStats.fromJson(Map<String, dynamic> json);
}
```

### `download_record.dart`
```dart
class DownloadRecord {
  final String chapterId, titleId, titleName;
  final double? chapterNumber;
  final int pagesCount;
  final List<String> files;              // absolute paths, ordered by page index
  final DateTime cachedAt;
  final int sizeBytes;
  factory DownloadRecord.fromJson(Map<String, dynamic> json);
  Map<String, dynamic> toJson();
  factory DownloadRecord.fromApi(Map<String, dynamic> json);  // shape from GET /library/downloads
}
```

### `profile.dart`
```dart
class Profile {
  final String id, nickname;
  final DateTime? createdAt;
  factory Profile.fromJson(Map<String, dynamic> json);
  Map<String, dynamic> toJson();
}
```

### `catalog_page.dart`
```dart
class CatalogPage {
  final List<TitleCard> items;
  final int total, page, pageSize;
  final bool hasMore;
  factory CatalogPage.fromJson(Map<String, dynamic> json);
  const CatalogPage({ required this.items, required this.total, required this.page,
                      required this.pageSize, required this.hasMore });
  CatalogPage copyWith({ List<TitleCard>? items, bool? hasMore, int? page });
  static const CatalogPage empty = CatalogPage(items: [], total: 0, page: 1, pageSize: 24, hasMore: false);
}
```

### `home_feed.dart`
```dart
class HomeFeed {
  final List<HistoryEntry> continueReading;
  final List<TitleCard> latest, popular;
  final List<Genre> genres;
  factory HomeFeed.fromJson(Map<String, dynamic> json);
  static const HomeFeed empty = HomeFeed(continueReading: [], latest: [], popular: [], genres: []);
}
```

### `catalog_query.dart`
```dart
class CatalogQuery {
  final String? q, source, type, status, originalLanguage;
  final List<String> genres, tags;
  final int? yearFrom, yearTo;
  final String sort;
  final int page, pageSize;
  const CatalogQuery({ ...defaults: sort = 'popular', page = 1, pageSize = 24,
                       genres = const [], tags = const []... });
  CatalogQuery copyWith({ ...all fields... });
  Map<String, dynamic> toQueryParameters();   // drops nulls/empties, joins lists with ','
  bool get isEmptyFilter;
  int get activeFilterCount;
}
```

### `models.dart` (barrel)
```dart
export 'catalog_page.dart';
export 'catalog_query.dart';
export 'chapter.dart';
export 'chapter_page.dart';
export 'download_record.dart';
export 'genre.dart';
export 'history_entry.dart';
export 'home_feed.dart';
export 'profile.dart';
export 'source_info.dart';
export 'title_card.dart';
export 'title_detail.dart';
export 'translation_result.dart';
export 'app_settings.dart';   // `export '../..'` -> actually: export 'package:mangaflow/core/storage/settings_store.dart' show AppSettings, ThemePreference, ReaderModePreference, ImageQuality;
```

### `app_settings.dart`
Re-export barrel so `data/models/models.dart` can expose `AppSettings`:
```dart
export 'package:mangaflow/core/storage/settings_store.dart'
    show AppSettings, ThemePreference, ReaderModePreference, ImageQuality;
```

## 14. Repositories — `lib/data/repositories/`

### `catalog_repository.dart`
```dart
class CatalogRepository {
  CatalogRepository(this._api);
  Future<CatalogPage> search(CatalogQuery query, {CancelToken? cancelToken});
  Future<List<Genre>> genres({CancelToken? cancelToken});
}
```

### `sources_repository.dart`
```dart
class SourcesRepository {
  SourcesRepository(this._api);
  Future<List<SourceInfo>> list();
  Future<SourceInfo> setEnabled(String sourceId, bool enabled);
  Future<SourceCheck> check(String sourceId);
  Future<List<SourceInfo>> reload();
  Future<SourceInfo> configure(String sourceId, Map<String, dynamic> config);
}
```

### `translate_repository.dart`
```dart
class TranslateRepository {
  TranslateRepository({required ApiClient api, required LocalStore store});
  String? cachedHash(String pageUrl);
  Future<TranslationResult> translatePage({
    required String pageUrl,
    required String targetLang,
    String? engine,
    bool force = false,
    String? titleId,
    String? chapterId,
    int? pageIndex,
    CancelToken? cancelToken,
  });
  Future<TranslationCacheStats> cacheStats();
  Future<int> clearCache({int? olderThanDays});
}
```

### `library_repository.dart`
```dart
class LibraryRepository {
  LibraryRepository({required ApiClient api, required LocalStore store});
  List<TitleCard> get localFavorites;
  List<HistoryEntry> get localHistory;
  List<Chapter> get localBookmarks;
  List<DownloadRecord> get localDownloads;

  Future<void> toggleFavorite(TitleCard title);       // local first, then best-effort POST/DELETE
  Future<void> toggleBookmark(Chapter chapter);
  Future<void> saveProgress({ required String titleId, required String chapterId,
                              required int page, required int pagesCount, String? titleName, String? coverUrl, double? chapterNumber });
  Future<void> removeHistory(String titleId);
  Future<void> clearHistory();
  Future<void> syncFromServer();                      // best-effort; must never throw
}
```

### `home_repository.dart`
```dart
class HomeRepository {
  HomeRepository(this._api);
  Future<HomeFeed> home({CancelToken? cancelToken});
}
```

## 15. `lib/data/providers.dart` (Riverpod, no codegen)

```dart
final settingsStoreProvider = Provider<SettingsStore>((ref) => throw UnimplementedError('overridden in ProviderScope'));
final localStoreProvider    = Provider<LocalStore>((ref)    => throw UnimplementedError('overridden in ProviderScope'));

final settingsProvider  = Provider<AppSettings>((ref) => ref.watch(settingsStoreProvider).settings);
final apiClientProvider = Provider<ApiClient>((ref) {
  final s = ref.watch(settingsProvider);
  final client = ApiClient(baseUrl: s.baseUrl)..setToken(s.token);
  ref.onDispose(client.close);
  return client;
});

final catalogRepositoryProvider   = Provider<CatalogRepository>((ref) => CatalogRepository(ref.watch(apiClientProvider)));
final sourcesRepositoryProvider   = Provider<SourcesRepository>((ref) => SourcesRepository(ref.watch(apiClientProvider)));
final homeRepositoryProvider      = Provider<HomeRepository>((ref) => HomeRepository(ref.watch(apiClientProvider)));
final translateRepositoryProvider = Provider<TranslateRepository>((ref) => TranslateRepository(api: ref.watch(apiClientProvider), store: ref.watch(localStoreProvider)));
final libraryRepositoryProvider   = Provider<LibraryRepository>((ref) => LibraryRepository(api: ref.watch(apiClientProvider), store: ref.watch(localStoreProvider)));
final downloadManagerProvider     = Provider<DownloadManager>((ref) => DownloadManager(api: ref.watch(apiClientProvider), store: ref.watch(localStoreProvider)));

/// Increments whenever the local library changes, so screens can refresh.
final libraryRevisionProvider = StateProvider<int>((ref) => 0);
```

---

## 16. Localisation keys

Both files exist: `lib/l10n/app_en.arb` (template) and `lib/l10n/app_ru.arb`.
**The key sets must be identical.** Stream C may use only the keys listed here.

```
common
  appTitle actionRetry actionCancel actionClose actionSave actionDelete actionOk
  actionClear actionApply actionReset actionSearch actionRefresh actionShare
  actionOpen actionCopy actionMore
  labelLoading labelError labelEmpty labelOffline labelUnknown labelYes labelNo
  labelAll labelNone labelVersion labelLicense

nav
  navHome navCatalog navLibrary navSources navSettings

home
  homeContinueReading homeLatest homePopular homeGenres homeSeeAll
  homeWelcomeTitle homeWelcomeSubtitle homeNoHistory homeEmpty

catalog
  catalogTitle catalogSearchHint catalogFilters catalogSort catalogSortPopular
  catalogSortLatest catalogSortRating catalogSortTitle catalogSortChapters
  catalogType catalogTypeManga catalogTypeManhwa catalogTypeManhua
  catalogStatus catalogStatusOngoing catalogStatusCompleted catalogStatusHiatus
  catalogStatusDropped catalogStatusUnknown
  catalogYearFrom catalogYearTo catalogOriginalLanguage catalogGenres catalogTags
  catalogResetFilters catalogResultsCount catalogEmptyTitle catalogEmptySubtitle
  catalogSource catalogAnySource catalogLoadMore

title
  titleChapters titleRead titleContinue titleAddToFavorites titleRemoveFromFavorites
  titleDescription titleShowMore titleShowLess titleInfo titleAuthors titleArtists
  titleYear titleStatus titleType titleRating titleTranslationStatus
  titleTranslationNone titleTranslationPartial titleTranslationFull
  titleDownloadChapter titleDownloadedChapter titleDeleteDownload titleDownloading
  titleDownloadFailed titleDownloadDone titleNoChapters titleRelated titleChaptersCount

library
  libraryTitle libraryFavorites libraryHistory libraryBookmarks libraryDownloads
  libraryEmptyFavorites libraryEmptyHistory libraryEmptyBookmarks libraryEmptyDownloads
  libraryClearHistory libraryClearHistoryConfirm libraryRemoveFromHistory
  libraryDeleteDownloadConfirm libraryDownloadedSize libraryOfflineNotice

reader
  readerTranslate readerShowOriginal readerShowTranslation readerTranslating
  readerTranslateFailed readerPage readerOf readerPrevChapter readerNextChapter
  readerEndOfChapter readerSettings readerMode readerModeAuto readerModePaged
  readerModeWebtoon readerFitWidth readerFitHeight readerFitScreen readerJumpToPage
  readerRetryPage readerNoPages readerChapter readerProgress

sources
  sourcesTitle sourcesWarningTitle sourcesWarningBody sourcesShowWarning
  sourcesEnabled sourcesDisabled sourcesCheck sourcesChecking sourcesHealthy
  sourcesUnhealthy sourcesRequiresConfig sourcesConfigure sourcesReload
  sourcesReloaded sourcesEmpty sourcesLegalNote sourcesAddTitle sourcesAddBody
  sourcesDismiss sourcesEnableAll

settings
  settingsTitle settingsServer settingsServerUrl settingsTestConnection
  settingsConnectionOk settingsConnectionFailed settingsTranslatorReachable
  settingsTranslatorUnreachable settingsReader settingsTranslation
  settingsTargetLanguage settingsAutoTranslate settingsAutoTranslateHint
  settingsImageQuality settingsQualityLow settingsQualityMedium settingsQualityHigh
  settingsQualityOriginal settingsPreloadCount settingsAppearance settingsTheme
  settingsThemeDark settingsThemeLight settingsThemeSystem settingsLanguage
  settingsLanguageRu settingsLanguageEn settingsLanguageSystem settingsCache
  settingsCacheTranslation settingsClearCache settingsClearCacheConfirm
  settingsCacheCleared settingsAbout settingsAboutBody settingsDisclaimer
  settingsProfile settingsNickname settingsSaveProfile

errors
  errorNetwork errorTimeout errorNotFound errorServer errorRateLimited
  errorBadResponse errorUnknown errorNoBackend errorSourceDisabled
```

Placeholders allowed but keep them minimal — use them only where a value is interpolated,
e.g. `catalogResultsCount` (`{count}`), `readerPage` (`{current}`, `{total}`),
`settingsVersion` (`{version}`), `libraryDownloadedSize` (`{size}`),
`titleChaptersCount` (`{count}`), `sourcesReloaded` (`{count}`), `readerProgress` (`{percent}`).
Richer strings may use `{n}` only.

---

## 17. Shared widgets — `lib/widgets/`

```dart
class CoverImage extends StatelessWidget {
  const CoverImage({super.key, required this.url, this.width, this.height,
                    this.radius = AppColors.cardRadius, this.fit = BoxFit.cover});
}

class TitleCardTile extends StatelessWidget {
  const TitleCardTile({super.key, required this.title, required this.onTap, this.width = 140});
  // shows cover + title + optional badges (type, translation status), favourite heart
}

class TitleGrid extends StatelessWidget {
  const TitleGrid({super.key, required this.titles, required this.onTap,
                   this.onLoadMore, this.isLoadingMore = false, this.padding});
  // adaptive columns by width: <600 -> 2, <900 -> 3, <1200 -> 4, <1600 -> 6, else 7
}

class Shimmer extends StatefulWidget {
  const Shimmer({super.key, required this.child, this.enabled = true});
}

class SkeletonBox extends StatelessWidget {
  const SkeletonBox({super.key, this.width, this.height, this.radius = 8});
}

class TitleGridSkeleton extends StatelessWidget { const TitleGridSkeleton({super.key, this.count = 12}); }
class ListSkeleton      extends StatelessWidget { const ListSkeleton({super.key, this.count = 6}); }

class ErrorView extends StatelessWidget {
  const ErrorView({super.key, required this.message, this.onRetry, this.icon});
}

class EmptyView extends StatelessWidget {
  const EmptyView({super.key, required this.title, this.subtitle, this.icon, this.action});
}

class SectionHeader extends StatelessWidget {
  const SectionHeader({super.key, required this.title, this.onSeeAll, this.trailing});
}
```

## 18. Feature-level controller shapes

`lib/features/catalog/catalog_controller.dart`
```dart
class CatalogState {
  final CatalogQuery query;
  final List<TitleCard> items;
  final List<Genre> genres;
  final bool isLoading, isLoadingMore, hasMore;
  final String? error;
  const CatalogState({ ...});
  CatalogState copyWith({ ... });
}
class CatalogController extends StateNotifier<CatalogState> {
  CatalogController(this._repo);
  Future<void> init();
  Future<void> applyQuery(CatalogQuery next);   // resets to page 1
  Future<void> loadMore();
  Future<void> refresh();
  void resetFilters();
}
final catalogControllerProvider = StateNotifierProvider.autoDispose<CatalogController, CatalogState>((ref) => CatalogController(ref.watch(catalogRepositoryProvider)));
```

`lib/features/reader/reader_controller.dart`
```dart
enum ReaderMode { paged, webtoon }

class ReaderPageState { final ChapterPage page; final bool translated; final bool isLoading; final String? error; ... }

class ReaderState {
  final Chapter? chapter;
  final List<ReaderPageState> pages;
  final int currentIndex;
  final ReaderMode mode;
  final bool overlayVisible;
  final bool isLoading;
  final String? error;
  final int preloadCount;
  const ReaderState({ ... });
  ReaderState copyWith({ ... });
}

class ReaderController extends StateNotifier<ReaderState> {
  ReaderController({ required CatalogRepository catalog, required TranslateRepository translate, required LibraryRepository library, required LocalStore store, required AppConfigLike config, required ReaderModePreference preference, required TitleCard? title, required String chapterId });
  Future<void> load();
  Future<void> retry();
  void goToPage(int index);
  void nextPage();
  void previousPage();
  void toggleOverlay();
  void setMode(ReaderMode mode);
  Future<void> translateCurrentPage({bool force = false});
  Future<void> toggleTranslation(int index);
  Future<void> loadChapter({required String chapterId, TitleCard? title});
}
```

`ReaderMode resolveReaderMode(String contentType, ReaderModePreference preference)` is a
**top-level pure function** in `reader_controller.dart` so it is unit-testable without a
backend: `manhwa|manhua` → `webtoon`, otherwise `paged`; an explicit preference wins over
auto-detection.

`readerControllerProvider` is a `StateNotifierProvider.autoDispose.family<ReaderController, ReaderState, ReaderArgs>`
where `ReaderArgs` is an immutable `{String chapterId, TitleCard? title}` with `==`/`hashCode`.

---

## 19. `test/` (stream D)

| File | Covers |
|---|---|
| `models_test.dart` | `TitleCard`/`Chapter`/`ChapterPage`/`HistoryEntry`/`SourceInfo`/`CatalogPage` `fromJson` round-trips using JSON copied verbatim from `docs/API.md` |
| `endpoints_test.dart` | every `Endpoints.*` builder, incl. `imageProxy` percent-encoding and `apiPrefix` concatenation |
| `reader_controller_test.dart` | `resolveReaderMode` for all 3 content types × all 3 preferences; page clamping; progress maths |
| `api_exception_test.dart` | `ApiException.fromResponse` mapping for 400/404/409/422/429/500/503 and `isRetryable` |

No mocking package. Tests must not hit the network.
