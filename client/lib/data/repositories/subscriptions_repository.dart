import 'package:dio/dio.dart';
import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/network/endpoints.dart';
import 'package:mangaflow/core/utils/json_utils.dart';
import 'package:mangaflow/data/models/models.dart';

/// Subscriptions (`POST|PATCH|DELETE /subscriptions`, `docs/CONTRACTS.md` §1.6).
class SubscriptionsRepository {
  SubscriptionsRepository(this._api);

  final ApiClient _api;

  /// `GET /subscriptions`.
  Future<List<Subscription>> list({CancelToken? cancelToken}) async {
    try {
      final json = await _api.getJson(
        Endpoints.subscriptions,
        query: <String, dynamic>{'page_size': 200},
        cancelToken: cancelToken,
      );
      final raw = json['items'] ?? json['subscriptions'];
      return Json.mapList(
        raw ?? json,
        Subscription.fromJson,
      );
    } on ApiException catch (error) {
      if (error.kind != ApiErrorKind.badResponse || error.statusCode != null) {
        rethrow;
      }
      final list = await _api.getJsonList(
        Endpoints.subscriptions,
        cancelToken: cancelToken,
      );
      return Json.mapList(list, Subscription.fromJson);
    }
  }

  /// `POST /subscriptions` — subscribe (or re-subscribe) to a title.
  Future<Subscription> subscribe({
    required String titleId,
    NotifyMode notifyMode = NotifyMode.newChapters,
    ChaptersFilter filter = ChaptersFilter.none,
  }) async {
    final json = await _api.postJson(
      Endpoints.subscriptions,
      body: <String, dynamic>{
        'title_id': titleId,
        'notify_mode': notifyMode.wire,
        'chapters_filter': filter.toJson(),
      },
    );
    return Subscription.fromJson(json);
  }

  /// `PATCH /subscriptions/{title_id}` — change the mode and/or the filter.
  ///
  /// Only the supplied fields are sent: the endpoint is a PATCH, and sending a
  /// stale `chapters_filter` would silently undo a concurrent edit.
  Future<Subscription> patch({
    required String titleId,
    NotifyMode? notifyMode,
    ChaptersFilter? filter,
  }) async {
    final body = <String, dynamic>{
      if (notifyMode != null) 'notify_mode': notifyMode.wire,
      if (filter != null) 'chapters_filter': filter.toJson(),
    };
    final json = await _api.patchJson(
      Endpoints.subscription(titleId),
      body: body,
    );
    if (json.isEmpty) {
      // Some backends answer 204; fall back to a local echo.
      return Subscription(titleId: titleId, notifyMode: notifyMode ?? NotifyMode.newChapters, chaptersFilter: filter ?? ChaptersFilter.none);
    }
    return Subscription.fromJson(json);
  }

  /// `DELETE /subscriptions/{title_id}`.
  Future<void> remove(String titleId) async {
    await _api.deleteJson(Endpoints.subscription(titleId));
  }
}
