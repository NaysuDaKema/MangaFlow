import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/network/endpoints.dart';
import 'package:mangaflow/data/models/models.dart';

/// Source plugin management (`docs/API.md` §2).
///
/// [ApiException] is never swallowed: the sources screen needs `kind` to tell
/// "requires configuration" (`409`) from "offline" (`network`).
class SourcesRepository {
  SourcesRepository(this._api);

  final ApiClient _api;

  /// `GET /sources`.
  Future<List<SourceInfo>> list() async {
    try {
      final json = await _api.getJson(Endpoints.sources);
      return _asList(json['items'], SourceInfo.fromJson);
    } on ApiException {
      rethrow;
    }
  }

  /// `POST /sources/{id}/enable` with `{"enabled": <enabled>}`.
  Future<SourceInfo> setEnabled(String sourceId, bool enabled) async {
    try {
      final json = await _api.postJson(
        Endpoints.sourcesEnable(sourceId),
        body: <String, dynamic>{'enabled': enabled},
      );
      return SourceInfo.fromJson(json);
    } on ApiException {
      rethrow;
    }
  }

  /// `POST /sources/{id}/check`.
  Future<SourceCheck> check(String sourceId) async {
    try {
      final json = await _api.postJson(Endpoints.sourcesCheck(sourceId));
      return SourceCheck.fromJson(json);
    } on ApiException {
      rethrow;
    }
  }

  /// `POST /sources/reload` — hot-reloads `plugins/`. The envelope's `loaded`
  /// count is not modelled; the reloaded source list is.
  Future<List<SourceInfo>> reload() async {
    try {
      final json = await _api.postJson(Endpoints.sourcesReload);
      return _asList(json['items'], SourceInfo.fromJson);
    } on ApiException {
      rethrow;
    }
  }

  /// `POST /sources/{id}/config` with the adapter's own config object.
  Future<SourceInfo> configure(
    String sourceId,
    Map<String, dynamic> config,
  ) async {
    try {
      final json = await _api.postJson(
        Endpoints.sourcesConfig(sourceId),
        body: config,
      );
      return SourceInfo.fromJson(json);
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
