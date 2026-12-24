import 'dart:async';

import 'package:mangaflow/core/config/app_constants.dart';
import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/network/endpoints.dart';
import 'package:mangaflow/core/storage/local_store.dart';
import 'package:mangaflow/data/models/models.dart';

/// The local library: favourites, history and bookmarks (`docs/API.md` §8).
///
/// **Local-first.** Every write updates [LocalStore] first and only then tries
/// the server mirror; a failed server call is swallowed so the app stays fully
/// usable offline. This is the one repository whose methods do not rethrow
/// `ApiException` — that is deliberate, and [syncFromServer] swallows every
/// failure as well.
class LibraryRepository {
  LibraryRepository({required ApiClient api, required LocalStore store})
      : _api = api,
        _store = store;

  final ApiClient _api;
  final LocalStore _store;

  /// Pending debounced `POST /library/progress` (see [saveProgress]).
  Timer? _progressTimer;

  List<TitleCard> get localFavorites => _store.favorites;
  List<HistoryEntry> get localHistory => _store.history;
  List<Chapter> get localBookmarks => _store.bookmarks;
  List<DownloadRecord> get localDownloads => _store.downloads;

  /// Flips the favourite locally, then mirrors it with `POST /library/favorites`
  /// or `DELETE /library/favorites/{title_id}`.
  Future<void> toggleFavorite(TitleCard title) async {
    await _store.toggleFavorite(title);
    final isFavoriteNow = _store.isFavorite(title.id);
    try {
      if (isFavoriteNow) {
        await _api.postJson(
          Endpoints.favorites,
          body: <String, dynamic>{'title_id': title.id},
        );
      } else {
        await _api.deleteJson(Endpoints.favorite(title.id));
      }
    } catch (_) {
      // Offline-first: the local library wins; syncFromServer reconciles later.
    }
  }

  /// Flips the bookmark locally, then mirrors it with `POST /library/bookmarks`
  /// or `DELETE /library/bookmarks/{chapter_id}`.
  Future<void> toggleBookmark(Chapter chapter) async {
    await _store.toggleBookmark(chapter);
    final isBookmarkedNow = _store.isBookmarked(chapter.id);
    try {
      if (isBookmarkedNow) {
        await _api.postJson(
          Endpoints.bookmarks,
          body: <String, dynamic>{'chapter_id': chapter.id},
        );
      } else {
        await _api.deleteJson(Endpoints.bookmark(chapter.id));
      }
    } catch (_) {
      // Offline-first, as above.
    }
  }

  /// Writes the reading position to [LocalStore] **immediately**, then mirrors it
  /// with `POST /library/progress` **debounced** by
  /// [AppConstants.progressDebounce]: the reader calls this on every page turn
  /// and the local store already holds the newest position, so only the last
  /// position of a burst is sent.
  Future<void> saveProgress({
    required String titleId,
    required String chapterId,
    required int page,
    required int pagesCount,
    String? titleName,
    String? coverUrl,
    double? chapterNumber,
  }) async {
    final total = pagesCount < 0 ? 0 : pagesCount;
    final current = page < 0 ? 0 : page;
    final entry = HistoryEntry(
      titleId: titleId,
      chapterId: chapterId,
      titleName: titleName ?? '',
      coverUrl: coverUrl,
      chapterNumber: chapterNumber,
      page: current,
      pagesCount: total,
      progress: total > 0 ? (current / total).clamp(0.0, 1.0).toDouble() : 0.0,
      updatedAt: DateTime.now().toUtc(),
    );
    await _store.upsertHistory(entry);
    _progressTimer?.cancel();
    _progressTimer = Timer(AppConstants.progressDebounce, () {
      unawaited(_pushProgress(titleId, chapterId, current, total));
    });
  }

  /// Best-effort server mirror of a reading position; never throws.
  Future<void> _pushProgress(
    String titleId,
    String chapterId,
    int page,
    int pagesCount,
  ) async {
    try {
      await _api.postJson(
        Endpoints.progress,
        body: <String, dynamic>{
          'title_id': titleId,
          'chapter_id': chapterId,
          'page': page,
          'pages_count': pagesCount,
        },
      );
    } catch (_) {
      // Offline-first, as above.
    }
  }

  /// Removes one history entry locally, then `DELETE /library/history/{title_id}`.
  Future<void> removeHistory(String titleId) async {
    await _store.removeHistory(titleId);
    try {
      await _api.deleteJson(Endpoints.historyItem(titleId));
    } catch (_) {
      // Offline-first, as above.
    }
  }

  /// Clears the whole local history, then `DELETE /library/history`.
  Future<void> clearHistory() async {
    await _store.clearHistory();
    try {
      await _api.deleteJson(Endpoints.history);
    } catch (_) {
      // Offline-first, as above.
    }
  }

  /// Pulls favourites, history and bookmarks from the server into [LocalStore]
  /// and merges them with whatever is already local.
  ///
  /// **Best-effort: this method never throws.** Offline, a 4xx/5xx, or a
  /// malformed payload is swallowed section by section, because the local
  /// library must keep working without a backend.
  ///
  /// `GET /library/downloads` is intentionally *not* merged: the server manifest
  /// has no `files`/`size_bytes`, so a record built from it could never be read
  /// offline (`DownloadRecord.fromApi` documents the same gap).
  Future<void> syncFromServer() async {
    try {
      final favoritesJson = await _api.getJson(
        Endpoints.favorites,
        query: <String, dynamic>{'page': 1, 'page_size': 100},
      );
      for (final card in _asList(favoritesJson['items'], TitleCard.fromJson)) {
        if (!_store.isFavorite(card.id)) await _store.setFavorite(card, true);
      }
    } catch (_) {
      // Offline or unsupported: the local data stays authoritative.
    }

    try {
      final historyJson = await _api.getJson(
        Endpoints.history,
        query: <String, dynamic>{'page': 1, 'page_size': 100},
      );
      for (final entry in _asList(historyJson['items'], HistoryEntry.fromJson)) {
        final local = _store.historyFor(entry.titleId);
        if (local == null || _isNewer(entry.updatedAt, local.updatedAt)) {
          await _store.upsertHistory(entry);
        }
      }
    } catch (_) {
      // Offline or unsupported: the local data stays authoritative.
    }

    try {
      final bookmarksJson = await _api.getJson(Endpoints.bookmarks);
      for (final chapter in _asList(bookmarksJson['items'], Chapter.fromJson)) {
        if (!_store.isBookmarked(chapter.id)) {
          await _store.toggleBookmark(chapter);
        }
      }
    } catch (_) {
      // Offline or unsupported: the local data stays authoritative.
    }
  }
}

/// `true` when [candidate] is strictly newer than [current]. A missing candidate
/// never wins; a missing [current] always loses.
bool _isNewer(DateTime? candidate, DateTime? current) {
  if (candidate == null) return false;
  if (current == null) return true;
  return candidate.isAfter(current);
}

List<T> _asList<T>(Object? value, T Function(Map<String, dynamic>) parse) {
  if (value is! List) return <T>[];
  final out = <T>[];
  for (final item in value) {
    if (item is Map) out.add(parse(item.cast<String, dynamic>()));
  }
  return out;
}
