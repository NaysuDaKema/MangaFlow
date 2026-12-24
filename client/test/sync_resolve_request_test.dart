import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/network/endpoints.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/data/repositories/sync_repository.dart';

/// Records every request and answers with a canned response.
///
/// The point of this adapter is to pin the **wire format** of
/// `POST /sync/resolve`: `docs/CONTRACTS.md` §2.6 and
/// `backend/app/schemas/sync.py::SyncResolveRequest` define a single object
/// (`kind`, `key`, `winner_device_id`, `resolution`), not a
/// `{"resolutions": [...]}` batch wrapper. A unit test on the serializer would
/// not have caught the wrapper, because the wrapper was built at the call site.
class _RecordingAdapter implements HttpClientAdapter {
  _RecordingAdapter({this.failWhenKeyContains});

  /// When set, a request whose `key` contains this substring answers `500`.
  final String? failWhenKeyContains;

  final List<RequestOptions> requests = <RequestOptions>[];

  /// Bodies actually put on the wire, decoded.
  List<Object?> get bodies => requests.map((request) => request.data).toList();

  Object? get lastBody => requests.isEmpty ? null : requests.last.data;

  bool get lastWasFormData => lastBody is FormData;

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    requests.add(options);

    var status = 200;
    final body = options.data;
    if (body is Map && failWhenKeyContains != null) {
      final key = '${body['key']}';
      if (key.contains(failWhenKeyContains!)) status = 500;
    }

    return ResponseBody.fromString(
      jsonEncode(<String, dynamic>{'ok': status == 200}),
      status,
      headers: <String, List<String>>{
        Headers.contentTypeHeader: <String>[Headers.jsonContentType],
      },
    );
  }

  @override
  void close({bool force = false}) {}
}

void main() {
  late _RecordingAdapter adapter;
  late SyncRepository repository;

  SyncRepository buildRepository(_RecordingAdapter recording) {
    final dio = Dio()
      ..httpClientAdapter = recording
      ..options.responseType = ResponseType.json;
    final api = ApiClient(baseUrl: 'http://127.0.0.1:9', dio: dio);
    return SyncRepository(api);
  }

  setUp(() {
    adapter = _RecordingAdapter();
    repository = buildRepository(adapter);
  });

  SyncResolutionChoice choice({
    String key = 'merged:8f14e45f',
    String deviceId = 'device-b',
    SyncResolution resolution = SyncResolution.manual,
  }) =>
      SyncResolutionChoice(
        kind: SyncRecordKind.progress,
        key: key,
        winnerDeviceId: deviceId,
        resolution: resolution,
      );

  group('POST /sync/resolve wire format', () {
    test('sends a single resolution object, not a batch wrapper', () async {
      await repository.resolve(choice());

      expect(adapter.requests, hasLength(1));
      final request = adapter.requests.single;
      expect(request.method, 'POST');
      expect(request.path, endsWith(Endpoints.syncResolve));

      final body = adapter.lastBody;
      expect(body, isA<Map<String, dynamic>>());
      final map = body! as Map<String, dynamic>;

      expect(
        map.keys.toSet(),
        <String>{'kind', 'key', 'winner_device_id', 'resolution'},
        reason: 'the body must be exactly SyncResolveRequest',
      );
      expect(map['kind'], 'progress');
      expect(map['key'], 'merged:8f14e45f');
      expect(map['winner_device_id'], 'device-b');
      expect(map['resolution'], 'manual');

      expect(
        map.containsKey('resolutions'),
        isFalse,
        reason: 'the backend rejects the batch wrapper',
      );
      expect(
        map['kind'],
        isA<String>(),
        reason: 'the resolution fields must not be nested one level deeper',
      );
    });

    test('keep_both travels as the resolution literal the backend accepts',
        () async {
      await repository.resolve(choice(resolution: SyncResolution.keepBoth));

      expect((adapter.lastBody! as Map<String, dynamic>)['resolution'],
          'keep_both');
    });

    test('resolveAll issues one request per conflict, one object each',
        () async {
      final outcome = await repository.resolveAll(<SyncResolutionChoice>[
        choice(key: 'merged:1'),
        choice(key: 'merged:2', deviceId: 'device-c'),
        choice(
          key: 'merged:3',
          resolution: SyncResolution.keepBoth,
        ),
      ]);

      expect(adapter.requests, hasLength(3),
          reason: 'three conflicts = three single-object requests');
      for (final body in adapter.bodies) {
        final map = body! as Map<String, dynamic>;
        expect(map.keys.toSet(), <String>{
          'kind',
          'key',
          'winner_device_id',
          'resolution',
        });
        expect(map.containsKey('resolutions'), isFalse);
      }
      expect(
        adapter.bodies.map((body) => (body! as Map<String, dynamic>)['key']),
        <String>['merged:1', 'merged:2', 'merged:3'],
        reason: 'the order of the user\'s decisions is preserved',
      );

      expect(outcome.isFullySuccessful, isTrue);
      expect(outcome.succeededCount, 3);
      expect(outcome.failedCount, 0);
      expect(outcome.hasFailures, isFalse);
      expect(outcome.isPartialSuccess, isFalse);
    });

    test('a failure on one conflict does not cancel the others', () async {
      // The repository is rebuilt with an adapter that fails the middle request.
      final failing = _RecordingAdapter(failWhenKeyContains: 'merged:2');
      final partial = buildRepository(failing);

      final outcome = await partial.resolveAll(<SyncResolutionChoice>[
        choice(key: 'merged:1'),
        choice(key: 'merged:2'),
        choice(key: 'merged:3'),
      ]);

      expect(failing.requests, hasLength(3),
          reason: 'every request is still attempted');
      expect(outcome.succeeded.map((item) => item.key),
          <String>['merged:1', 'merged:3']);
      expect(outcome.failedCount, 1);
      expect(outcome.isPartialSuccess, isTrue);
      expect(outcome.isFullySuccessful, isFalse);
      expect(outcome.failures.single.choice.key, 'merged:2');
      expect(outcome.firstFailureMessage, isNotNull);
    });

    test('a total failure is reported and does not throw', () async {
      final failing = _RecordingAdapter(failWhenKeyContains: 'merged:');
      final broken = buildRepository(failing);

      final outcome = await broken.resolveAll(<SyncResolutionChoice>[
        choice(key: 'merged:1'),
        choice(key: 'merged:2'),
      ]);

      expect(outcome.succeededCount, 0);
      expect(outcome.failedCount, 2);
      expect(outcome.isPartialSuccess, isFalse);
      expect(outcome.hasFailures, isTrue);
    });

    test('an empty batch performs no request at all', () async {
      final outcome = await repository.resolveAll(const <SyncResolutionChoice>[]);

      expect(adapter.requests, isEmpty);
      expect(outcome.isFullySuccessful, isFalse,
          reason: 'nothing resolved is not a success');
      expect(outcome.hasFailures, isFalse);
    });
  });

  group('SyncResolutionChoice.toJson', () {
    test('is exactly the SyncResolveRequest schema', () {
      expect(choice().toJson(), <String, dynamic>{
        'kind': 'progress',
        'key': 'merged:8f14e45f',
        'winner_device_id': 'device-b',
        'resolution': 'manual',
      });
    });

    test('omits nothing the backend declares required', () {
      final json = choice(resolution: SyncResolution.keepBoth).toJson();

      expect(json.keys, containsAll(<String>['kind', 'key']));
      expect(json['resolution'], 'keep_both');
    });
  });
}
