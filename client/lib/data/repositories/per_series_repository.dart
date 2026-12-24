import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/network/endpoints.dart';
import 'package:mangaflow/core/storage/local_store.dart';
import 'package:mangaflow/data/models/models.dart';

/// Per-title reader settings (`/library/settings/per-series/{title_id}`).
///
/// **Local-first, like the rest of the library.** The Hive copy is written
/// first, so the reader honours the user's layout immediately and keeps it
/// offline; the backend write is a best-effort mirror and never blocks or fails
/// the interaction.
class PerSeriesRepository {
  PerSeriesRepository({required ApiClient api, required LocalStore store})
      : _api = api,
        _store = store;

  final ApiClient _api;
  final LocalStore _store;

  /// Locally cached settings, available without a network round trip.
  PerSeriesReaderSettings cached(String titleId) =>
      _store.perSeriesSettings(titleId) ??
      PerSeriesReaderSettings(titleId: titleId);

  /// `GET /library/settings/per-series/{title_id}`.
  ///
  /// Falls back to the local cache when the network fails, and refreshes the
  /// cache when the server answers. Never throws: a missing per-series entry is
  /// the normal case, not an error.
  Future<PerSeriesReaderSettings> load(String titleId) async {
    if (titleId.isEmpty) return PerSeriesReaderSettings.empty;
    try {
      final json = await _api.getJson(Endpoints.perSeriesSetting(titleId));
      if (json.isEmpty) return cached(titleId);
      final settings = PerSeriesReaderSettings.fromJson(
        <String, dynamic>{'title_id': titleId, ...json},
      );
      await _store.savePerSeriesSettings(settings);
      return settings;
    } catch (_) {
      return cached(titleId);
    }
  }

  /// `PUT /library/settings/per-series/{title_id}`.
  ///
  /// Writes locally first; a failed mirror is swallowed on purpose (the setting
  /// is not lost, the next successful save or sync carries it).
  Future<PerSeriesReaderSettings> save(
    PerSeriesReaderSettings settings,
  ) async {
    final stamped = settings.copyWith(
      updatedAt: DateTime.now().toUtc(),
      updatedAtRaw: null,
    );
    await _store.savePerSeriesSettings(stamped);
    try {
      final json = await _api.putJson(
        Endpoints.perSeriesSetting(stamped.titleId),
        body: stamped.toJson(),
      );
      if (json.isEmpty) return stamped;
      return PerSeriesReaderSettings.fromJson(
        <String, dynamic>{'title_id': stamped.titleId, ...json},
      );
    } catch (_) {
      return stamped;
    }
  }

  /// Clears every override for [titleId] — "вернуть глобальные настройки".
  Future<PerSeriesReaderSettings> clear(String titleId) async {
    final cleared = PerSeriesReaderSettings(
      titleId: titleId,
      updatedAt: DateTime.now().toUtc(),
    );
    await _store.removePerSeriesSettings(titleId);
    try {
      await _api.putJson(
        Endpoints.perSeriesSetting(titleId),
        body: cleared.toJson(),
      );
    } catch (_) {
      // Offline-first: the local clear already happened.
    }
    return cleared;
  }
}
