import 'package:dio/dio.dart';
import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/network/endpoints.dart';
import 'package:mangaflow/core/utils/json_utils.dart';
import 'package:mangaflow/data/models/models.dart';

/// `GET /updates` plus the refresh/ack endpoints (`docs/CONTRACTS.md` §1.6).
///
/// **The client never deduplicates (D-07).** The feed is rendered exactly as the
/// backend returns it; the only client-side derivation is the local "new" badge
/// on [UpdateEntry.isNew] and the "only subscriptions" query parameter.
class UpdatesRepository {
  UpdatesRepository(this._api);

  final ApiClient _api;

  /// `GET /updates`.
  ///
  /// [onlySubscriptions] maps to `subscriptions_only=true`; the backend owns the
  /// filtering, so the raw feed and the filtered feed are the same endpoint.
  Future<UpdatesFeed> feed({
    bool onlySubscriptions = false,
    int? page,
    int pageSize = 50,
    CancelToken? cancelToken,
  }) async {
    final query = <String, dynamic>{
      'subscriptions_only': onlySubscriptions ? true : null,
      'page': page,
      'page_size': pageSize,
    };

    try {
      final json = await _api.getJson(
        Endpoints.updates,
        query: query,
        cancelToken: cancelToken,
      );
      final raw = json['items'] ?? json['updates'];
      return UpdatesFeed(
        entries: raw == null
            ? Json.mapList(json, UpdateEntry.fromJson)
            : Json.mapList(raw, UpdateEntry.fromJson),
        unreadCount: Json.asInt(json['unread'] ?? json['unread_count']) ?? 0,
        revision: Json.asInt(json['revision']),
      );
    } on ApiException catch (error) {
      // A bare JSON array is a legal answer for this endpoint; `getJson` cannot
      // represent it, so retry once through the list decoder.
      if (error.kind != ApiErrorKind.badResponse || error.statusCode != null) {
        rethrow;
      }
      final list = await _api.getJsonList(
        Endpoints.updates,
        query: query,
        cancelToken: cancelToken,
      );
      return UpdatesFeed(entries: Json.mapList(list, UpdateEntry.fromJson));
    }
  }

  /// `POST /updates/refresh` — starts an asynchronous source walk.
  Future<UpdateJob> refresh() async {
    final json = await _api.postJson(
      Endpoints.updatesRefresh,
      body: const <String, dynamic>{},
    );
    return UpdateJob.fromJson(json);
  }

  /// `GET /updates/jobs/{job_id}`.
  Future<UpdateJob> jobStatus(String jobId) async {
    final json = await _api.getJson(Endpoints.updatesJob(jobId));
    if (json.containsKey('job_id') || json.containsKey('status')) {
      return UpdateJob.fromJson(json);
    }
    final inner = json['job'];
    return inner is Map
        ? UpdateJob.fromJson(Json.map(inner))
        : UpdateJob(id: jobId);
  }

  /// Polls [jobStatus] until the job reaches a terminal state or [timeout]
  /// elapses. The backend walk is async, so the "Проверить сейчас" button can
  /// report real progress instead of guessing.
  Future<UpdateJob> waitForJob(
    String jobId, {
    Duration timeout = const Duration(seconds: 45),
    Duration interval = const Duration(seconds: 2),
    void Function(UpdateJob job)? onTick,
  }) async {
    final deadline = DateTime.now().add(timeout);
    var last = UpdateJob(id: jobId);
    while (DateTime.now().isBefore(deadline)) {
      last = await jobStatus(jobId);
      onTick?.call(last);
      if (last.isTerminal) return last;
      await Future<void>.delayed(interval);
    }
    return last;
  }

  /// `POST /updates/ack` with the entries the user has now seen.
  Future<void> ack(List<String> updateIds) async {
    if (updateIds.isEmpty) return;
    await _api.postJson(
      Endpoints.updatesAck,
      body: <String, dynamic>{'ids': updateIds},
    );
  }
}

/// One page of the updates feed: entries plus the unread counter for the badge.
class UpdatesFeed {
  const UpdatesFeed({
    this.entries = const <UpdateEntry>[],
    this.unreadCount = 0,
    this.revision,
  });

  static const UpdatesFeed empty = UpdatesFeed();

  final List<UpdateEntry> entries;
  final int unreadCount;
  final int? revision;

  bool get isEmpty => entries.isEmpty;

  /// Locally derived badge value: entries the feed reports as not yet delivered.
  ///
  /// Prefers the server counter, falls back to counting [UpdateEntry.isNew].
  int get badgeCount => unreadCount > 0
      ? unreadCount
      : entries.where((entry) => entry.isNew).length;

  /// Marks [ids] as delivered locally, so the badge drops immediately without
  /// waiting for the next poll.
  UpdatesFeed acknowledged(Set<String> ids) => UpdatesFeed(
        entries: <UpdateEntry>[
          for (final entry in entries)
            if (ids.contains(entry.id))
              entry.copyWith(notified: true)
            else
              entry,
        ],
        unreadCount: ids.isEmpty
            ? unreadCount
            : (unreadCount - ids.length).clamp(0, 1 << 30),
        revision: revision,
      );
}
