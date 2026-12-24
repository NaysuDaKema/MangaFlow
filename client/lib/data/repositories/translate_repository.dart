import 'package:dio/dio.dart';
import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/network/endpoints.dart';
import 'package:mangaflow/core/storage/local_store.dart';
import 'package:mangaflow/data/models/models.dart';

/// Page translation through the backend (`docs/API.md` §5).
///
/// The page-url → page-hash index in [LocalStore] short-circuits the POST: when
/// a hash is already known and `force` is false, no network call happens.
class TranslateRepository {
  TranslateRepository({required ApiClient api, required LocalStore store})
      : _api = api,
        _store = store;

  final ApiClient _api;
  final LocalStore _store;

  /// Cached translation hash for [pageUrl], or `null` when unknown.
  String? cachedHash(String pageUrl) => _store.translatedHash(pageUrl);

  /// `POST /translate`.
  ///
  /// When [LocalStore] already knows a hash for [pageUrl] and [force] is false,
  /// the cached PNG is returned as a [TranslationResult] built from that hash:
  /// `blocks`/`width`/`height`/`elapsedMs` are `0` and `cached` is `true`,
  /// because block geometry cannot be reconstructed from a hash — the reader
  /// loads [TranslationResult.imageUrl] instead.
  ///
  /// A fresh response is remembered via `putTranslatedHash(pageUrl, pageHash)`.
  Future<TranslationResult> translatePage({
    required String pageUrl,
    required String targetLang,
    String? engine,
    bool force = false,
    String? titleId,
    String? chapterId,
    int? pageIndex,
    CancelToken? cancelToken,
  }) async {
    final knownHash = _store.translatedHash(pageUrl);
    if (!force && knownHash != null && knownHash.isNotEmpty) {
      return TranslationResult(
        pageHash: knownHash,
        engine: engine ?? '',
        sourceLang: '',
        targetLang: targetLang,
        imageUrl: Endpoints.translateImage(knownHash),
        cached: true,
        blocks: 0,
        width: 0,
        height: 0,
        elapsedMs: 0,
      );
    }

    final body = <String, dynamic>{
      'page_url': pageUrl,
      'target_lang': targetLang,
      'force': force,
      if (engine != null && engine.isNotEmpty) 'engine': engine,
      if (titleId != null) 'title_id': titleId,
      if (chapterId != null) 'chapter_id': chapterId,
      if (pageIndex != null) 'page_index': pageIndex,
    };

    try {
      final json = await _api.postJson(
        Endpoints.translate,
        body: body,
        cancelToken: cancelToken,
      );
      final result = TranslationResult.fromJson(json);
      if (result.pageHash.isNotEmpty) {
        await _store.putTranslatedHash(pageUrl, result.pageHash);
      }
      return result;
    } on ApiException {
      rethrow;
    }
  }

  /// `GET /translate/cache/stats`.
  Future<TranslationCacheStats> cacheStats() async {
    try {
      final json = await _api.getJson('${Endpoints.translateCache}/stats');
      return TranslationCacheStats.fromJson(json);
    } on ApiException {
      rethrow;
    }
  }

  /// `DELETE /translate/cache?older_than_days=…`; returns the cleared count
  /// (the response's `bytes_freed` is not modelled).
  Future<int> clearCache({int? olderThanDays}) async {
    try {
      final json = await _api.deleteJson(
        Endpoints.translateCache,
        query: olderThanDays == null
            ? null
            : <String, dynamic>{'older_than_days': olderThanDays},
      );
      return (json['cleared'] as num?)?.toInt() ?? 0;
    } on ApiException {
      rethrow;
    }
  }
}
