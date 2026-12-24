import 'dart:convert';
import 'dart:io';

import 'package:hive_flutter/hive_flutter.dart';
import 'package:mangaflow/core/config/app_config.dart';
import 'package:mangaflow/data/models/models.dart';

/// Hive-backed offline library: favourites, history, bookmarks, downloads and
/// the page-url → translation-hash index.
///
/// Every box stores the model's `toJson()` map keyed by its natural id, so the
/// on-disk shape stays identical to the backend payloads.
class LocalStore {
  LocalStore._(
    this._favorites,
    this._history,
    this._bookmarks,
    this._downloads,
    this._cacheIndex,
    this._readerSettings,
  );

  static const String favoritesBox = 'favorites';
  static const String historyBox = 'history';
  static const String bookmarksBox = 'bookmarks';
  static const String downloadsBox = 'downloads';
  static const String cacheIndexBox = 'cache_index';

  /// v2: per-title reader settings (`/library/settings/per-series/{title_id}`).
  static const String readerSettingsBox = 'reader_settings';

  final Box<dynamic> _favorites;
  final Box<dynamic> _history;
  final Box<dynamic> _bookmarks;
  final Box<dynamic> _downloads;
  final Box<dynamic> _cacheIndex;
  final Box<dynamic> _readerSettings;

  /// Открывает шесть боксов Hive. Идемпотентен: уже открытый бокс переиспользуется
  /// (иначе `Hive.box` бросает исключение для закрытого бокса).
  ///
  /// Каталог выбирается с запасными вариантами: `Hive.initFlutter()` пишет в
  /// каталог поддержки приложения (`%APPDATA%\...` на Windows), который в
  /// ограниченных окружениях может быть недоступен на запись. Молча падать на
  /// старте из-за этого нельзя, поэтому пробуем [directory], затем штатный
  /// каталог и в последнюю очередь временный — библиотека и история продолжат
  /// работать хотя бы в пределах сессии.
  static Future<LocalStore> open({String? directory}) async {
    final candidates = <String?>[
      directory,
      null, // штатный путь: Hive.initFlutter()
      '${Directory.systemTemp.path}${Platform.pathSeparator}mangaflow',
    ];

    Object? lastError;
    for (final candidate in candidates) {
      try {
        if (candidate == null) {
          await Hive.initFlutter();
        } else {
          Directory(candidate).createSync(recursive: true);
          Hive.init(candidate);
        }

        final favorites = await _openBox(favoritesBox);
        final history = await _openBox(historyBox);
        final bookmarks = await _openBox(bookmarksBox);
        final downloads = await _openBox(downloadsBox);
        final cacheIndex = await _openBox(cacheIndexBox);
        final readerSettings = await _openBox(readerSettingsBox);
        return LocalStore._(
          favorites,
          history,
          bookmarks,
          downloads,
          cacheIndex,
          readerSettings,
        );
      } catch (error) {
        lastError = error;
      }
    }

    throw StateError(
      'Не удалось открыть локальное хранилище ни в одном из каталогов. '
      'Последняя ошибка: $lastError',
    );
  }

  static Future<Box<dynamic>> _openBox(String name) async {
    if (Hive.isBoxOpen(name)) {
      return Hive.box<dynamic>(name);
    }
    return Hive.openBox<dynamic>(name);
  }

  // ---------------------------------------------------------------- favorites

  /// Favourites, newest first. Uses a stored `createdAt` when present (entries
  /// written by `setFavorite`), otherwise falls back to reverse insertion order.
  List<TitleCard> get favorites {
    final rows = <_Ordered<TitleCard>>[];
    var order = 0;
    for (final key in _favorites.keys) {
      try {
        final map = _asMap(_favorites.get(key));
        rows.add(_Ordered<TitleCard>(
          value: TitleCard.fromJson(map),
          createdAt: _asDate(map['createdAt']),
          order: order,
        ));
      } catch (_) {
        // Corrupt entry — skip it instead of breaking the whole library.
      }
      order++;
    }

    final hasCreatedAt = rows.any((row) => row.createdAt != null);
    if (hasCreatedAt) {
      rows.sort((a, b) {
        final left = a.createdAt;
        final right = b.createdAt;
        if (left == null && right == null) return b.order.compareTo(a.order);
        if (left == null) return 1;
        if (right == null) return -1;
        return right.compareTo(left);
      });
    } else {
      rows.sort((a, b) => b.order.compareTo(a.order));
    }

    return List<TitleCard>.unmodifiable(rows.map((row) => row.value));
  }

  bool isFavorite(String titleId) => _favorites.containsKey(titleId);

  Future<void> setFavorite(TitleCard title, bool value) async {
    if (!value) {
      await _favorites.delete(title.id);
      return;
    }
    final existing = _readMap(_favorites, title.id);
    await _favorites.put(title.id, <String, dynamic>{
      ...title.toJson(),
      'createdAt': (existing?['createdAt'] as String?) ??
          DateTime.now().toIso8601String(),
    });
  }

  Future<void> toggleFavorite(TitleCard title) =>
      setFavorite(title, !isFavorite(title.id));

  // ------------------------------------------------------------------ history

  /// History, newest first, capped at [AppConfig.historyLimit].
  List<HistoryEntry> get history {
    final entries = <HistoryEntry>[];
    for (final key in _history.keys) {
      try {
        entries.add(HistoryEntry.fromJson(_asMap(_history.get(key))));
      } catch (_) {
        // Corrupt entry — skip.
      }
    }
    entries.sort((a, b) {
      final left = a.updatedAt;
      final right = b.updatedAt;
      if (left == null && right == null) return 0;
      if (left == null) return 1; // nulls last
      if (right == null) return -1;
      return right.compareTo(left);
    });
    if (entries.length <= AppConfig.historyLimit) return entries;
    return entries.sublist(0, AppConfig.historyLimit);
  }

  HistoryEntry? historyFor(String titleId) {
    final map = _readMap(_history, titleId);
    if (map == null) return null;
    try {
      return HistoryEntry.fromJson(map);
    } catch (_) {
      return null;
    }
  }

  /// One row per title (mirrors the backend's `PK(profile_id, title_id)`).
  Future<void> upsertHistory(HistoryEntry entry) async {
    await _history.put(entry.titleId, entry.toJson());
    await _trimHistory();
  }

  Future<void> removeHistory(String titleId) async {
    await _history.delete(titleId);
  }

  Future<void> clearHistory() async {
    await _history.clear();
  }

  /// Deletes the oldest rows once the box exceeds [AppConfig.historyLimit].
  Future<void> _trimHistory() async {
    final limit = AppConfig.historyLimit;
    if (_history.length <= limit) return;

    final rows = <_Ordered<dynamic>>[];
    var order = 0;
    for (final key in _history.keys) {
      DateTime? updatedAt;
      try {
        updatedAt = HistoryEntry.fromJson(_asMap(_history.get(key))).updatedAt;
      } catch (_) {
        updatedAt = null;
      }
      rows.add(_Ordered<dynamic>(value: key, createdAt: updatedAt, order: order));
      order++;
    }

    // Ascending by updatedAt, nulls first (= oldest), insertion order as tiebreak.
    rows.sort((a, b) {
      final left = a.createdAt;
      final right = b.createdAt;
      if (left == null && right == null) return a.order.compareTo(b.order);
      if (left == null) return -1;
      if (right == null) return 1;
      return left.compareTo(right);
    });

    final excess = rows.length - limit;
    for (var i = 0; i < excess; i++) {
      await _history.delete(rows[i].value);
    }
  }

  // ---------------------------------------------------------------- bookmarks

  List<Chapter> get bookmarks {
    final entries = <Chapter>[];
    for (final key in _bookmarks.keys) {
      try {
        entries.add(Chapter.fromJson(_asMap(_bookmarks.get(key))));
      } catch (_) {
        // Corrupt entry — skip.
      }
    }
    return List<Chapter>.unmodifiable(entries);
  }

  bool isBookmarked(String chapterId) => _bookmarks.containsKey(chapterId);

  Future<void> toggleBookmark(Chapter chapter) async {
    if (_bookmarks.containsKey(chapter.id)) {
      await _bookmarks.delete(chapter.id);
      return;
    }
    await _bookmarks.put(chapter.id, chapter.toJson());
  }

  // ---------------------------------------------------------------- downloads

  /// Downloaded chapters, most recently cached first.
  List<DownloadRecord> get downloads {
    final records = <DownloadRecord>[];
    for (final key in _downloads.keys) {
      try {
        records.add(DownloadRecord.fromJson(_asMap(_downloads.get(key))));
      } catch (_) {
        // Corrupt entry — skip.
      }
    }
    records.sort((a, b) => b.cachedAt.compareTo(a.cachedAt));
    return List<DownloadRecord>.unmodifiable(records);
  }

  bool isDownloaded(String chapterId) => _downloads.containsKey(chapterId);

  DownloadRecord? downloadFor(String chapterId) {
    final map = _readMap(_downloads, chapterId);
    if (map == null) return null;
    try {
      return DownloadRecord.fromJson(map);
    } catch (_) {
      return null;
    }
  }

  Future<void> saveDownload(DownloadRecord record) async {
    await _downloads.put(record.chapterId, record.toJson());
  }

  Future<void> removeDownload(String chapterId) async {
    await _downloads.delete(chapterId);
  }

  // ------------------------------------------------------- translation index

  /// Translation `page_hash` cached for [pageUrl], or null.
  String? translatedHash(String pageUrl) {
    final value = _cacheIndex.get(pageUrl);
    if (value is String && value.isNotEmpty) return value;
    return null;
  }

  Future<void> putTranslatedHash(String pageUrl, String hash) async {
    await _cacheIndex.put(pageUrl, hash);
  }

  Future<void> clearTranslationIndex() async {
    await _cacheIndex.clear();
  }

  // -------------------------------------------------- per-series reader settings

  /// Reader settings for [titleId], or `null` when nothing has been overridden.
  ///
  /// Cached locally so the reader keeps the user's per-title layout while
  /// offline; [PerSeriesRepository] refreshes it from the backend when it can.
  PerSeriesReaderSettings? perSeriesSettings(String titleId) {
    final map = _readMap(_readerSettings, titleId);
    if (map == null) return null;
    try {
      return PerSeriesReaderSettings.fromJson(map);
    } catch (_) {
      return null;
    }
  }

  Future<void> savePerSeriesSettings(PerSeriesReaderSettings settings) async {
    if (settings.titleId.isEmpty) return;
    await _readerSettings.put(settings.titleId, settings.toJson());
  }

  Future<void> removePerSeriesSettings(String titleId) async {
    await _readerSettings.delete(titleId);
  }

  List<PerSeriesReaderSettings> get perSeriesSettingsAll {
    final out = <PerSeriesReaderSettings>[];
    for (final key in _readerSettings.keys) {
      final map = _readMap(_readerSettings, '$key');
      if (map == null) continue;
      try {
        out.add(PerSeriesReaderSettings.fromJson(map));
      } catch (_) {
        // Corrupt entry — skip.
      }
    }
    return List<PerSeriesReaderSettings>.unmodifiable(out);
  }

  // -------------------------------------------------------------- maintenance

  /// Clears all six boxes (favourites, history, bookmarks, downloads, index,
  /// per-series reader settings).
  Future<void> clearAll() async {
    await _favorites.clear();
    await _history.clear();
    await _bookmarks.clear();
    await _downloads.clear();
    await _cacheIndex.clear();
    await _readerSettings.clear();
  }

  Future<void> close() async {
    await _favorites.close();
    await _history.close();
    await _bookmarks.close();
    await _downloads.close();
    await _cacheIndex.close();
    await _readerSettings.close();
  }

  // ------------------------------------------------------------------ helpers

  Map<String, dynamic>? _readMap(Box<dynamic> box, String key) {
    final value = box.get(key);
    if (value == null) return null;
    try {
      return _asMap(value);
    } catch (_) {
      return null;
    }
  }
}

/// Parses a stored value into a JSON map, tolerating a JSON string payload.
Map<String, dynamic> _asMap(Object? value) {
  if (value is Map<String, dynamic>) return value;
  if (value is Map) {
    return value.map<String, dynamic>(
      (key, item) => MapEntry<String, dynamic>(key.toString(), item),
    );
  }
  if (value is String) {
    final decoded = jsonDecode(value);
    if (decoded is Map<String, dynamic>) return decoded;
    if (decoded is Map) {
      return decoded.map<String, dynamic>(
        (key, item) => MapEntry<String, dynamic>(key.toString(), item),
      );
    }
  }
  throw const FormatException('Stored value is not a JSON object');
}

DateTime? _asDate(Object? value) {
  if (value is DateTime) return value;
  if (value is String) return DateTime.tryParse(value);
  if (value is int) return DateTime.fromMillisecondsSinceEpoch(value);
  return null;
}

/// Small sort helper so ordering logic stays in one place.
class _Ordered<T> {
  const _Ordered({required this.value, required this.createdAt, required this.order});

  final T value;
  final DateTime? createdAt;
  final int order;
}
