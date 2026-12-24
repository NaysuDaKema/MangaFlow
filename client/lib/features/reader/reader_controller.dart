import 'dart:async';
import 'dart:io';

import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/network/endpoints.dart';
import 'package:mangaflow/core/storage/download_manager.dart';
import 'package:mangaflow/core/storage/local_store.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/data/repositories/catalog_repository.dart';
import 'package:mangaflow/data/repositories/library_repository.dart';
import 'package:mangaflow/data/repositories/translate_repository.dart';

/// Reader presentation mode (contract §18).
enum ReaderMode { paged, webtoon }

/// Marker stored in reader error fields when a failure was not an
/// [ApiException]. The UI maps it to the localised `errorUnknown` string, so
/// raw exception text never reaches the screen.
const String readerUnknownError = '@reader-unknown';

/// Top-level, side-effect free mapping of a title content type plus the user
/// preference to a concrete reader mode. Kept pure so it is unit-testable
/// without a backend (contract §18).
ReaderMode resolveReaderMode(
  String contentType,
  ReaderModePreference preference,
) {
  switch (preference) {
    case ReaderModePreference.paged:
      return ReaderMode.paged;
    case ReaderModePreference.webtoon:
      return ReaderMode.webtoon;
    case ReaderModePreference.auto:
      break;
  }
  final type = contentType.trim().toLowerCase();
  if (type == 'manhwa' || type == 'manhua') {
    return ReaderMode.webtoon;
  }
  return ReaderMode.paged;
}

/// Clamps [index] into `[0, pageCount - 1]`; `0` when there are no pages.
///
/// Top-level and pure so `test/reader_controller_test.dart` (stream D) can
/// cover the clamping rules without building a controller.
int clampPageIndex(int index, int pageCount) {
  if (pageCount <= 0) {
    return 0;
  }
  if (index < 0) {
    return 0;
  }
  if (index > pageCount - 1) {
    return pageCount - 1;
  }
  return index;
}

/// Progress of a 1-based [page] within [total] pages, clamped to `0..1`.
///
/// Also pure, for the same reason as [clampPageIndex].
double readerProgressFor(int page, int total) {
  if (total <= 0) {
    return 0;
  }
  return (page / total).clamp(0.0, 1.0).toDouble();
}

/// One page of the reader: the model plus everything the UI needs.
class ReaderPageState {
  const ReaderPageState({
    required this.page,
    this.translated = false,
    this.isLoading = false,
    this.error,
    this.localPath,
  });

  final ChapterPage page;

  /// Which image is shown: the translation when true, the original otherwise.
  final bool translated;

  /// A translation request is in flight for this page.
  final bool isLoading;

  /// User-facing error for this page; the page itself is never dropped.
  final String? error;

  /// Absolute path of the downloaded page file, when the chapter is offline.
  final String? localPath;

  bool get isLocal => localPath != null;

  /// The translation is available for this page (toggling is possible).
  bool get hasTranslation =>
      page.translationUrl != null && page.translationUrl!.isNotEmpty;

  /// Best url for the original image: the backend proxy when present, because
  /// it adds the `Referer`/`User-Agent` headers hotlink-protected CDNs want.
  String? get originalUrl {
    final proxy = page.proxyUrl;
    if (proxy != null && proxy.isNotEmpty) {
      return proxy;
    }
    return page.url.isEmpty ? null : page.url;
  }

  /// Network url for the currently selected variant, when one is needed.
  String? get networkUrl {
    if (translated && hasTranslation) {
      return page.translationUrl;
    }
    if (isLocal) {
      return null;
    }
    return originalUrl;
  }

  ReaderPageState copyWith({
    ChapterPage? page,
    bool? translated,
    bool? isLoading,
    String? error,
    bool clearError = false,
    String? localPath,
  }) {
    return ReaderPageState(
      page: page ?? this.page,
      translated: translated ?? this.translated,
      isLoading: isLoading ?? this.isLoading,
      error: clearError ? null : (error ?? this.error),
      localPath: localPath ?? this.localPath,
    );
  }
}

/// Immutable reader screen state (contract §18).
class ReaderState {
  const ReaderState({
    this.chapter,
    this.pages = const <ReaderPageState>[],
    this.currentIndex = 0,
    this.mode = ReaderMode.paged,
    this.overlayVisible = false,
    this.isLoading = false,
    this.error,
    this.errorKind,
    this.preloadCount = 3,
    this.fit = ReaderFit.contain,
    this.brightness = 1.0,
    this.rtl = false,
  });

  final Chapter? chapter;
  final List<ReaderPageState> pages;
  final int currentIndex;
  final ReaderMode mode;
  final bool overlayVisible;
  final bool isLoading;
  final String? error;

  /// Failure class behind [error]; `null` while there is no error. Lets the
  /// reader tell a cold-start wake-up from a real failure without matching on
  /// the message text.
  final ApiErrorKind? errorKind;

  final int preloadCount;

  /// Per-title (or global) fit mode; drives the image [BoxFit] (v2 §7).
  final ReaderFit fit;

  /// Screen brightness `0.2 … 1.0` (v2 §7); a dimming overlay in the reader.
  final double brightness;

  /// Right-to-left page order (v2 §7) — true for manga by default.
  final bool rtl;

  bool get hasPages => pages.isNotEmpty;

  int get pageCount => pages.length;

  /// 1-based page number for the UI; 0 when there is no page yet.
  int get currentPageNumber => pages.isEmpty ? 0 : currentIndex + 1;

  double get progress => readerProgressFor(currentIndex + 1, pages.length);

  bool get isTranslating => pages.any((page) => page.isLoading);

  ReaderPageState? get currentPage =>
      (currentIndex >= 0 && currentIndex < pages.length)
      ? pages[currentIndex]
      : null;

  ReaderState copyWith({
    Chapter? chapter,
    List<ReaderPageState>? pages,
    int? currentIndex,
    ReaderMode? mode,
    bool? overlayVisible,
    bool? isLoading,
    String? error,
    ApiErrorKind? errorKind,
    bool clearError = false,
    int? preloadCount,
    ReaderFit? fit,
    double? brightness,
    bool? rtl,
  }) {
    return ReaderState(
      chapter: chapter ?? this.chapter,
      pages: pages ?? this.pages,
      currentIndex: currentIndex ?? this.currentIndex,
      mode: mode ?? this.mode,
      overlayVisible: overlayVisible ?? this.overlayVisible,
      isLoading: isLoading ?? this.isLoading,
      error: clearError ? null : (error ?? this.error),
      errorKind: clearError ? null : (errorKind ?? this.errorKind),
      preloadCount: preloadCount ?? this.preloadCount,
      fit: fit ?? this.fit,
      brightness: brightness ?? this.brightness,
      rtl: rtl ?? this.rtl,
    );
  }
}

/// Family argument for [readerControllerProvider]; value-equal so the
/// auto-dispose family caches per chapter (contract §18).
class ReaderArgs {
  const ReaderArgs({required this.chapterId, this.title});

  final String chapterId;
  final TitleCard? title;

  @override
  bool operator ==(Object other) =>
      identical(this, other) ||
      other is ReaderArgs &&
          other.chapterId == chapterId &&
          other.title?.id == title?.id;

  @override
  int get hashCode => Object.hash(chapterId, title?.id);
}

/// Owns chapter loading, page navigation, offline pages and translation.
///
/// Progress is written to the local store *immediately* on every navigation;
/// `LibraryRepository.saveProgress` owns the network debounce, so there is no
/// second debounce here.
class ReaderController extends StateNotifier<ReaderState> {
  ReaderController({
    required this.catalog,
    required this.translate,
    required this.library,
    required this.store,
    required this.api,
    required this.preference,
    required String chapterId,
    TitleCard? title,
    this.preloadCount = 3,
    this.targetLanguage = 'ru',
    PerSeriesReaderSettings series = PerSeriesReaderSettings.empty,
  }) : _chapterId = chapterId,
       _title = title,
       _series = series,
       _modePreference = series.mode ?? preference,
       _downloads = DownloadManager(api: api, store: store),
       super(ReaderState());

  final CatalogRepository catalog;
  final TranslateRepository translate;
  final LibraryRepository library;
  final LocalStore store;
  final ApiClient api;

  /// Global preference; the per-series override wins when present.
  final ReaderModePreference preference;
  final int preloadCount;

  /// Target language for page translation (`settings.targetLanguage`).
  final String targetLanguage;

  /// Per-title overrides loaded from `/library/settings/per-series/{title_id}`.
  PerSeriesReaderSettings _series;

  /// Effective mode preference (`_series.mode ?? preference`).
  ReaderModePreference _modePreference;

  final DownloadManager _downloads;

  String _chapterId;
  TitleCard? _title;

  CancelToken? _loadToken;
  CancelToken? _translationToken;
  bool _disposed = false;

  /// Applies per-title reader settings, resolving every unset field against the
  /// global values (brief §7: "с fallback на глобальные").
  ///
  /// Safe to call before or after [load]; a call while the chapter is still
  /// loading is remembered through [_modePreference] and honoured by [load].
  void setSeriesSettings(
    PerSeriesReaderSettings settings, {
    bool defaultRtl = false,
  }) {
    if (_disposed) return;
    _series = settings;
    final resolved = settings.resolve(
      globalMode: preference,
      globalFit: ReaderFit.contain,
      globalBrightness: 1.0,
      globalRtl: defaultRtl,
      globalPreloadCount: preloadCount,
      defaultRtl: defaultRtl,
    );
    _modePreference = resolved.mode;
    final contentType = _title?.type ?? '';
    state = state.copyWith(
      mode: resolveReaderMode(contentType, resolved.mode),
      fit: resolved.fit,
      brightness: resolved.brightness,
      rtl: resolved.rtl,
      preloadCount: resolved.preloadCount,
    );
  }

  /// Current per-title overrides (as last applied).
  PerSeriesReaderSettings get seriesSettings => _series;

  /// Public read-only view of the state.
  ///
  /// `StateNotifier.state` is protected, so the screen cannot read it directly
  /// without an analyzer warning; this accessor is the supported way in.
  ReaderState get readerState => state;

  /// Fetches the chapter and its pages, resolving offline files when the
  /// chapter has been downloaded.
  Future<void> load() async {
    _loadToken?.cancel();
    final token = CancelToken();
    _loadToken = token;
    state = state.copyWith(isLoading: true, clearError: true);
    try {
      final json = await api.getJson(
        Endpoints.chapter(_chapterId),
        cancelToken: token,
      );
      if (token.isCancelled || _disposed) {
        return;
      }
      final chapter = Chapter.fromJson(json);
      if (_title == null) {
        _title = await _titleFor(chapter.titleId, token);
        if (token.isCancelled || _disposed) {
          return;
        }
      }
      final pages = await _pagesFor(json, token);
      if (token.isCancelled || _disposed) {
        return;
      }
      final pageStates = await _hydrate(chapter, pages);
      if (token.isCancelled || _disposed) {
        return;
      }
      final restored = _restoredIndex(chapter, pageStates.length);
      final resolvedSeries = _series.resolve(
        globalMode: preference,
        globalFit: ReaderFit.contain,
        globalBrightness: 1.0,
        globalRtl: false,
        globalPreloadCount: preloadCount,
        defaultRtl: defaultRtlForContentType(_contentType(json)),
      );
      _modePreference = resolvedSeries.mode;
      state = ReaderState(
        chapter: chapter,
        pages: pageStates,
        currentIndex: restored,
        mode: resolveReaderMode(_contentType(json), _modePreference),
        overlayVisible: state.overlayVisible,
        isLoading: false,
        preloadCount: resolvedSeries.preloadCount,
        fit: resolvedSeries.fit,
        brightness: resolvedSeries.brightness,
        rtl: resolvedSeries.rtl,
      );
      _persistProgress();
    } on ApiException catch (error) {
      if (_disposed) {
        return;
      }
      state = state.copyWith(
        isLoading: false,
        error: error.message,
        errorKind: error.kind,
      );
    } catch (_) {
      if (_disposed) {
        return;
      }
      state = state.copyWith(
        isLoading: false,
        error: readerUnknownError,
        errorKind: ApiErrorKind.unknown,
      );
    }
  }

  /// Retries a failed load.
  Future<void> retry() => load();

  /// Re-initialises the controller for another chapter, cancelling any
  /// in-flight translation request.
  Future<void> loadChapter({required String chapterId, TitleCard? title}) async {
    _translationToken?.cancel();
    _translationToken = null;
    _loadToken?.cancel();
    _chapterId = chapterId;
    // Reset exactly to the new chapter's metadata: a stale card from the
    // previous chapter would break mode detection and the progress title.
    // A null title is re-fetched by [load] from the chapter's `title_id`.
    _title = title;
    state = ReaderState(
      mode: state.mode,
      overlayVisible: state.overlayVisible,
      isLoading: true,
      preloadCount: preloadCount,
    );
    await load();
  }

  void goToPage(int index) {
    final count = state.pages.length;
    if (count == 0) {
      return;
    }
    final clamped = clampPageIndex(index, count);
    if (clamped == state.currentIndex) {
      return;
    }
    state = state.copyWith(currentIndex: clamped);
    _persistProgress();
  }

  void nextPage() => goToPage(state.currentIndex + 1);

  void previousPage() => goToPage(state.currentIndex - 1);

  void toggleOverlay() =>
      state = state.copyWith(overlayVisible: !state.overlayVisible);

  void setMode(ReaderMode mode) => state = state.copyWith(mode: mode);

  /// Translates the current page in place. On failure the original image stays
  /// and the error is attached to that page.
  Future<void> translateCurrentPage({bool force = false}) async {
    final index = state.currentIndex;
    if (index < 0 || index >= state.pages.length) {
      return;
    }
    final target = state.pages[index];
    if (target.isLoading) {
      return;
    }
    if (!force && target.hasTranslation) {
      return;
    }
    final pageUrl = target.page.url;
    _translationToken?.cancel();
    final token = CancelToken();
    _translationToken = token;
    _setPage(index, target.copyWith(isLoading: true, clearError: true));
    try {
      final result = await translate.translatePage(
        pageUrl: pageUrl,
        targetLang: targetLanguage,
        engine: null,
        force: force,
        titleId: state.chapter?.titleId ?? _title?.id,
        chapterId: _chapterId,
        pageIndex: index,
        cancelToken: token,
      );
      if (token.isCancelled || _disposed) {
        return;
      }
      final current = _pageAt(index);
      if (current == null) {
        return;
      }
      _setPage(
        index,
        current.copyWith(
          page: current.page.copyWith(
            translationUrl: result.imageUrl,
            pageHash: result.pageHash,
            translated: true,
          ),
          translated: true,
          isLoading: false,
          clearError: true,
        ),
      );
    } on ApiException catch (error) {
      if (_disposed) {
        return;
      }
      final current = _pageAt(index);
      if (current == null) {
        return;
      }
      _setPage(
        index,
        current.copyWith(isLoading: false, error: error.message),
      );
    } catch (_) {
      if (_disposed) {
        return;
      }
      final current = _pageAt(index);
      if (current == null) {
        return;
      }
      _setPage(
        index,
        current.copyWith(isLoading: false, error: readerUnknownError),
      );
    }
  }

  /// Flips a page between the original and its translation. Pages without a
  /// translation are left untouched.
  Future<void> toggleTranslation(int index) async {
    final page = _pageAt(index);
    if (page == null || !page.hasTranslation) {
      return;
    }
    _setPage(index, page.copyWith(translated: !page.translated));
  }

  /// Persists the current position locally (the repository debounces the
  /// network write itself). Safe to call after dispose.
  void saveProgress() {
    if (_disposed) {
      return;
    }
    _persistProgress();
  }

  @override
  void dispose() {
    _disposed = true;
    _loadToken?.cancel();
    _translationToken?.cancel();
    _loadToken = null;
    _translationToken = null;
    super.dispose();
  }

  // -------------------------------------------------------------------------
  // internals
  // -------------------------------------------------------------------------

  void _setPage(int index, ReaderPageState next) {
    if (_disposed || index < 0 || index >= state.pages.length) {
      return;
    }
    final pages = List<ReaderPageState>.of(state.pages);
    pages[index] = next;
    state = state.copyWith(pages: pages);
  }

  ReaderPageState? _pageAt(int index) {
    if (index < 0 || index >= state.pages.length) {
      return null;
    }
    return state.pages[index];
  }

  List<ChapterPage> _readPages(Map<String, dynamic> json) {
    final raw = json['pages'];
    final pages = <ChapterPage>[];
    if (raw is List) {
      for (final item in raw) {
        if (item is Map) {
          pages.add(ChapterPage.fromJson(Map<String, dynamic>.from(item)));
        }
      }
    }
    pages.sort((a, b) => a.index.compareTo(b.index));
    return pages;
  }

  /// `GET /chapters/{id}` carries its pages, but `GET /pages` is the documented
  /// fallback (and what a refresh uses) when the payload has none.
  Future<List<ChapterPage>> _pagesFor(
    Map<String, dynamic> json,
    CancelToken token,
  ) async {
    final inline = _readPages(json);
    if (inline.isNotEmpty) {
      return inline;
    }
    try {
      final remote = await catalog.pages(_chapterId, cancelToken: token);
      remote.sort((a, b) => a.index.compareTo(b.index));
      return remote;
    } catch (_) {
      return const <ChapterPage>[];
    }
  }

  /// The reader route can be opened without a [TitleCard]; the title is then
  /// fetched so auto mode detection (manhwa/manhua -> webtoon) still works, and
  /// so progress keeps a human-readable title. Best effort.
  Future<TitleCard?> _titleFor(String titleId, CancelToken token) async {
    if (titleId.isEmpty) {
      return null;
    }
    try {
      final detail = await catalog.title(titleId, cancelToken: token);
      return detail.card;
    } catch (_) {
      return null;
    }
  }

  String _contentType(Map<String, dynamic> json) {
    final fromTitle = _title?.type;
    if (fromTitle != null && fromTitle.isNotEmpty) {
      return fromTitle;
    }
    final raw = json['content_type'] ?? json['type'];
    return raw is String ? raw : '';
  }

  /// Reads downloaded page files from disk so an offline chapter needs no
  /// network at all, and re-attaches cached translation hashes.
  Future<List<ReaderPageState>> _hydrate(
    Chapter chapter,
    List<ChapterPage> pages,
  ) async {
    final record = store.downloadFor(chapter.id);
    final result = <ReaderPageState>[];
    for (var i = 0; i < pages.length; i++) {
      var page = pages[i];
      String? localPath;
      if (record != null) {
        File? file;
        try {
          file = await _downloads.pageFile(chapter.id, page.index);
        } catch (_) {
          file = null;
        }
        if (file != null) {
          localPath = file.path;
        } else if (i < record.files.length) {
          localPath = record.files[i];
        }
      }
      if (page.translationUrl == null) {
        final hash = store.translatedHash(page.url);
        if (hash != null && hash.isNotEmpty) {
          page = page.copyWith(
            translationUrl: Endpoints.translateImage(hash),
            pageHash: hash,
          );
        }
      }
      result.add(
        ReaderPageState(
          page: page,
          translated: page.translated && page.translationUrl != null,
          localPath: localPath,
        ),
      );
    }
    return result;
  }

  /// Resumes where the user stopped, when the local history knows this chapter.
  int _restoredIndex(Chapter chapter, int pageCount) {
    if (pageCount == 0) {
      return 0;
    }
    final entry = store.historyFor(chapter.titleId);
    if (entry == null || entry.chapterId != chapter.id) {
      return 0;
    }
    if (entry.page <= 0 || entry.page > pageCount) {
      return 0;
    }
    return entry.page - 1;
  }

  void _persistProgress() {
    final chapter = state.chapter;
    if (chapter == null || state.pages.isEmpty) {
      return;
    }
    final total = state.pages.length;
    final page = state.currentIndex + 1;
    unawaited(
      library.saveProgress(
        titleId: chapter.titleId,
        chapterId: chapter.id,
        page: page,
        pagesCount: total,
        titleName: _title?.title,
        coverUrl: _title?.coverUrl,
        chapterNumber: chapter.number,
      ),
    );
    state = state.copyWith(
      chapter: chapter.copyWith(progress: page / total, read: true),
    );
  }
}

/// Auto-disposed, per-chapter reader controller (contract §18).
final readerControllerProvider = StateNotifierProvider.autoDispose
    .family<ReaderController, ReaderState, ReaderArgs>((ref, args) {
      final settings = ref.watch(settingsProvider);
      final perSeries = ref.watch(perSeriesRepositoryProvider);
      final titleId = args.title?.id ?? '';
      return ReaderController(
        catalog: ref.watch(catalogRepositoryProvider),
        translate: ref.watch(translateRepositoryProvider),
        library: ref.watch(libraryRepositoryProvider),
        store: ref.watch(localStoreProvider),
        api: ref.watch(apiClientProvider),
        preference: settings.readerMode,
        chapterId: args.chapterId,
        title: args.title,
        preloadCount: settings.preloadCount,
        targetLanguage: settings.targetLanguage,
        // Cached per-title settings are applied immediately (offline-safe); the
        // reader screen refreshes them from the backend once the chapter — and
        // therefore the real title id — is known.
        series: titleId.isEmpty
            ? PerSeriesReaderSettings.empty
            : perSeries.cached(titleId),
      );
    });
