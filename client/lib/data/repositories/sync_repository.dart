import 'dart:convert';

import 'package:dio/dio.dart';
import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/network/endpoints.dart';
import 'package:mangaflow/core/utils/json_utils.dart';
import 'package:mangaflow/data/models/models.dart';

/// Sync client for `docs/CONTRACTS.md` §1.7 / D-08.
///
/// The interesting parts are the conditional requests:
/// * `GET /sync/pull` sends `If-None-Match`; a `304` means "your cache is
///   current" and is **not** an error;
/// * `POST /sync/push` sends `If-Match`; a `412` means another device moved the
///   revision, so the push is reported as conflicted instead of thrown;
/// * conflicts (`conflict: true`) are never applied here — the sync screen asks
///   the user and calls [resolve].
class SyncRepository {
  SyncRepository(this._api);

  final ApiClient _api;

  /// `GET /sync/state` — snapshot plus the `ETag` response header.
  Future<SyncState> state({CancelToken? cancelToken}) async {
    final response = await _api.sendJson(
      'GET',
      Endpoints.syncState,
      cancelToken: cancelToken,
    );
    return SyncState.fromJson(response.data, etag: response.etag);
  }

  /// `GET /sync/devices`.
  Future<List<SyncDevice>> devices() async {
    final json = await _api.getJson(Endpoints.syncDevices);
    final raw = json['items'] ?? json['devices'];
    return Json.mapList(raw ?? json, SyncDevice.fromJson);
  }

  /// `GET /sync/pull` with `If-None-Match`.
  Future<SyncPullResult> pull({String? etag, CancelToken? cancelToken}) async {
    final response = await _api.getConditional(
      Endpoints.syncPull,
      etag: etag,
      cancelToken: cancelToken,
    );
    if (response.isNotModified) {
      return SyncPullResult(notModified: true, etag: response.etag ?? etag);
    }
    final payload = response.data['envelope'] ?? response.data;
    final envelope = SyncEnvelope.fromJson(Json.map(payload));
    // A remote envelope must never smuggle a secret into the local store; the
    // backend rejects it with 422, and the client refuses it as well.
    envelope.assertNoSecrets();
    return SyncPullResult(
      envelope: envelope,
      etag: response.etag ?? envelope.checksum,
    );
  }

  /// `POST /sync/push` with `If-Match`.
  ///
  /// Returns [SyncPushResult.conflict] (never throws) when the revision moved.
  Future<SyncPushResult> push(
    SyncEnvelope envelope, {
    String? etag,
    CancelToken? cancelToken,
  }) async {
    envelope.assertNoSecrets();
    try {
      final response = await _api.postConditional(
        Endpoints.syncPush,
        body: envelope.toJson(),
        etag: etag,
        cancelToken: cancelToken,
      );
      final json = response.data;
      return SyncPushResult(
        revision: Json.asInt(json['revision']) ?? envelope.revision,
        etag: response.etag ?? Json.stringOrNull(json['etag']),
        applied: Json.asInt(json['applied']) ?? envelope.records.length,
        conflicts: Json.mapList(
          json['conflicts'],
          _recordFromConflictJson,
        ),
      );
    } on ApiException catch (error) {
      if (error.statusCode == 412) {
        return const SyncPushResult(
          revisionMoved: true,
          message: 'Другое устройство изменило состояние синхронизации.',
        );
      }
      rethrow;
    }
  }

  /// `POST /sync/resolve` for **one** conflict.
  ///
  /// The endpoint accepts a single `SyncResolveRequest`
  /// (`docs/CONTRACTS.md` §2.6 — `kind`, `key`, `winner_device_id`,
  /// `resolution`), **not** a batch wrapper: the body is the resolution object
  /// itself. Resolving several conflicts therefore means several requests, which
  /// [resolveAll] does.
  Future<void> resolve(SyncResolutionChoice choice) async {
    await _api.postJson(
      Endpoints.syncResolve,
      body: choice.toJson(),
    );
  }

  /// Resolves [choices] one request per conflict, aggregating the outcome.
  ///
  /// Deliberately **never throws**: a failure on one conflict must not discard
  /// the ones already resolved, so the caller can report partial success. Each
  /// request is the single-object body the backend expects.
  Future<SyncResolveOutcome> resolveAll(
    Iterable<SyncResolutionChoice> choices,
  ) async {
    final succeeded = <SyncResolutionChoice>[];
    final failures = <SyncResolveFailure>[];
    for (final choice in choices) {
      try {
        await resolve(choice);
        succeeded.add(choice);
      } on ApiException catch (error) {
        failures.add(SyncResolveFailure(choice: choice, message: error.message));
      } catch (error) {
        failures.add(
          SyncResolveFailure(choice: choice, message: '$error'),
        );
      }
    }
    return SyncResolveOutcome(succeeded: succeeded, failures: failures);
  }

  /// `POST /sync/export` — asks the backend to materialise the envelope through
  /// [transport] (`http` / `folder` / `git`); `opds` exports the catalogue only.
  Future<SyncEnvelope> export({SyncTransport transport = SyncTransport.http}) async {
    final json = await _api.postJson(
      Endpoints.syncExport,
      body: <String, dynamic>{'transport': transport.wire},
    );
    final payload = json['envelope'] ?? json;
    final envelope = SyncEnvelope.fromJson(Json.map(payload));
    envelope.assertNoSecrets();
    return envelope;
  }

  /// `POST /sync/import`.
  ///
  /// [payload] is either the envelope object or its serialised form read from a
  /// `folder`/`git` transport by the user.
  Future<SyncEnvelope> import(
    Object payload, {
    SyncTransport? transport,
  }) async {
    final Map<String, dynamic> envelopeJson;
    if (payload is String) {
      final decoded = jsonDecode(payload);
      envelopeJson = Json.map(decoded);
    } else {
      envelopeJson = Json.map(payload);
    }
    final envelope = SyncEnvelope.fromJson(envelopeJson);
    envelope.assertNoSecrets();

    final json = await _api.postJson(
      Endpoints.syncImport,
      body: <String, dynamic>{
        'envelope': envelope.toJson(),
        if (transport != null) 'transport': transport.wire,
      },
    );
    final echo = json['envelope'];
    return echo is Map
        ? SyncEnvelope.fromJson(Json.map(echo))
        : envelope;
  }
}

/// One conflict the backend refused to resolve.
class SyncResolveFailure {
  const SyncResolveFailure({required this.choice, required this.message});

  final SyncResolutionChoice choice;
  final String message;

  @override
  String toString() => 'SyncResolveFailure(${choice.identity}: $message)';
}

/// Outcome of resolving one or more conflicts.
///
/// `manual`/`keep_both` are per-conflict operations, so a batch is really a
/// sequence of requests. Keeping the two lists apart lets the sync screen say
/// "3 из 4 разрешено" instead of silently swallowing a failure.
class SyncResolveOutcome {
  const SyncResolveOutcome({
    this.succeeded = const <SyncResolutionChoice>[],
    this.failures = const <SyncResolveFailure>[],
  });

  final List<SyncResolutionChoice> succeeded;
  final List<SyncResolveFailure> failures;

  bool get isFullySuccessful => failures.isEmpty && succeeded.isNotEmpty;
  bool get hasFailures => failures.isNotEmpty;

  /// Some succeeded and some did not — the case the UI must not hide.
  bool get isPartialSuccess => succeeded.isNotEmpty && failures.isNotEmpty;

  int get succeededCount => succeeded.length;
  int get failedCount => failures.length;

  /// First failure message, for a one-line notice.
  String? get firstFailureMessage =>
      failures.isEmpty ? null : failures.first.message;

  @override
  String toString() =>
      'SyncResolveOutcome(ok: $succeededCount, failed: $failedCount)';
}

/// Result of `GET /sync/pull`.
class SyncPullResult {  const SyncPullResult({this.notModified = false, this.envelope, this.etag});

  /// `true` for `304 Not Modified` — nothing to apply.
  final bool notModified;

  final SyncEnvelope? envelope;

  /// `ETag` to send as `If-None-Match` next time (falls back to the checksum).
  final String? etag;

  bool get hasChanges => !notModified && envelope != null;
}

/// Result of `POST /sync/push`.
class SyncPushResult {
  const SyncPushResult({
    this.revision = 0,
    this.etag,
    this.applied = 0,
    this.conflicts = const <SyncRecord>[],
    this.revisionMoved = false,
    this.message,
  });

  final int revision;
  final String? etag;
  final int applied;

  /// Records the backend refused to apply because they conflict.
  final List<SyncRecord> conflicts;

  /// `412`: the `If-Match` revision was stale.
  final bool revisionMoved;

  final String? message;

  bool get hasConflicts => conflicts.isNotEmpty;
}

SyncRecord _recordFromConflictJson(Map<String, dynamic> json) {
  final record = Json.map(json['record'] ?? json);
  return SyncRecord.fromJson(record);
}
