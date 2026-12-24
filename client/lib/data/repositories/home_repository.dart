import 'package:dio/dio.dart';
import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/network/endpoints.dart';
import 'package:mangaflow/data/models/models.dart';

/// The home feed (`GET /home`, `docs/API.md` §9).
class HomeRepository {
  HomeRepository(this._api);

  final ApiClient _api;

  /// Every section is optional in the UI; the backend returns `[]`, never `null`.
  Future<HomeFeed> home({CancelToken? cancelToken}) async {
    try {
      final json = await _api.getJson(Endpoints.home, cancelToken: cancelToken);
      return HomeFeed.fromJson(json);
    } on ApiException {
      rethrow;
    }
  }
}
