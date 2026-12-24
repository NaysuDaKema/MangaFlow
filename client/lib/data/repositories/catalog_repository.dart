import 'package:dio/dio.dart';
import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/network/endpoints.dart';
import 'package:mangaflow/data/models/models.dart';

/// Catalog, title and chapter reads (`GET /catalog`, `/genres`, `/titles/…`,
/// `/chapters/…`, `/pages`).
///
/// The contract (`CLIENT_INTERFACES.md` §14) freezes [search] and [genres];
/// [title], [chapters], [chapter] and [pages] are additive, because §18 hands
/// the reader only a `CatalogRepository` for title/chapter data.
///
/// Every method calls [ApiClient] only — never `Dio` — and lets [ApiException]
/// propagate untouched so screens can branch on `ApiErrorKind`.
class CatalogRepository {
  CatalogRepository(this._api);

  final ApiClient _api;

  /// `GET /catalog` with the query's non-empty filters.
  Future<CatalogPage> search(CatalogQuery query,
      {CancelToken? cancelToken}) async {
    try {
      final json = await _api.getJson(
        Endpoints.catalog,
        query: query.toQueryParameters(),
        cancelToken: cancelToken,
      );
      return CatalogPage.fromJson(json);
    } on ApiException {
      rethrow;
    }
  }

  /// `GET /genres`.
  Future<List<Genre>> genres({CancelToken? cancelToken}) async {
    try {
      final json = await _api.getJson(Endpoints.genres, cancelToken: cancelToken);
      return _asList(json['items'], Genre.fromJson);
    } on ApiException {
      rethrow;
    }
  }

  /// `GET /titles/{title_id}` — the API returns a flattened [TitleDetail].
  Future<TitleDetail> title(String titleId, {CancelToken? cancelToken}) async {
    try {
      final json =
          await _api.getJson(Endpoints.title(titleId), cancelToken: cancelToken);
      return TitleDetail.fromJson(json);
    } on ApiException {
      rethrow;
    }
  }

  /// `GET /titles/{title_id}/chapters?page&page_size` — the requested page of
  /// chapters only (the envelope's `total`/`has_more` are not modelled).
  Future<List<Chapter>> chapters(
    String titleId, {
    int page = 1,
    int pageSize = 100,
    CancelToken? cancelToken,
  }) async {
    try {
      final json = await _api.getJson(
        Endpoints.titleChapters(titleId),
        query: <String, dynamic>{'page': page, 'page_size': pageSize},
        cancelToken: cancelToken,
      );
      return _asList(json['items'], Chapter.fromJson);
    } on ApiException {
      rethrow;
    }
  }

  /// `GET /chapters/{chapter_id}` — the chapter itself; its `pages` are read
  /// separately through [pages] (there is no `ChapterDetail` model in §13).
  Future<Chapter> chapter(String chapterId, {CancelToken? cancelToken}) async {
    try {
      final json = await _api
          .getJson(Endpoints.chapter(chapterId), cancelToken: cancelToken);
      return Chapter.fromJson(json);
    } on ApiException {
      rethrow;
    }
  }

  /// `GET /pages?chapter_id=…&refresh=…`.
  Future<List<ChapterPage>> pages(
    String chapterId, {
    bool refresh = false,
    CancelToken? cancelToken,
  }) async {
    try {
      final json = await _api.getJson(
        Endpoints.pages,
        query: <String, dynamic>{'chapter_id': chapterId, 'refresh': refresh},
        cancelToken: cancelToken,
      );
      return _asList(json['pages'], ChapterPage.fromJson);
    } on ApiException {
      rethrow;
    }
  }
}

List<T> _asList<T>(Object? value, T Function(Map<String, dynamic>) parse) {
  if (value is! List) return <T>[];
  final out = <T>[];
  for (final item in value) {
    if (item is Map) out.add(parse(item.cast<String, dynamic>()));
  }
  return out;
}
