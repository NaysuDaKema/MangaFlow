import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:mangaflow/data/models/models.dart';

/// `SyncEnvelope` — `docs/CONTRACTS.md` §2.6.
Map<String, dynamic> envelopeJson({
  List<Map<String, dynamic>>? records,
}) =>
    <String, dynamic>{
      'format': 'mangaflow.sync',
      'version': 1,
      'profile_id': 'u_ab12',
      'device_id': '9f2c-device-a',
      'revision': 42,
      'generated_at': '2026-01-05T18:22:31.123Z',
      'records': records ??
          <Map<String, dynamic>>[
            <String, dynamic>{
              'kind': 'progress',
              'key': 'merged:8f14e45f',
              'updated_at': '2026-01-05T18:20:00.000Z',
              'device_id': '9f2c-device-a',
              'deleted': false,
              'conflict': false,
              'data': <String, dynamic>{
                'chapter_id': 'mangadex:chapter-uuid',
                'page': 7,
                'pages_count': 24,
                'progress': 0.29,
              },
            },
          ],
      'checksum': 'sha256:deadbeef',
    };

Map<String, dynamic> recordJson({
  required String kind,
  required String key,
  required String deviceId,
  required String updatedAt,
  bool conflict = false,
  bool deleted = false,
  Map<String, dynamic> data = const <String, dynamic>{},
}) =>
    <String, dynamic>{
      'kind': kind,
      'key': key,
      'updated_at': updatedAt,
      'device_id': deviceId,
      'deleted': deleted,
      'conflict': conflict,
      'data': data,
    };

void main() {
  group('SyncEnvelope round trip', () {
    test('fromJson reads the contract fields', () {
      final envelope = SyncEnvelope.fromJson(envelopeJson());

      expect(envelope.format, SyncEnvelope.syncFormat);
      expect(envelope.version, SyncEnvelope.syncVersion);
      expect(envelope.profileId, 'u_ab12');
      expect(envelope.deviceId, '9f2c-device-a');
      expect(envelope.revision, 42);
      expect(envelope.records, hasLength(1));
      expect(envelope.records.single.kind, SyncRecordKind.progress);
      expect(envelope.records.single.data['page'], 7);
      expect(envelope.generatedAt,
          DateTime.utc(2026, 1, 5, 18, 22, 31, 123));
    });

    test('round-trips through toJson, checksum included verbatim', () {
      final original = SyncEnvelope.fromJson(envelopeJson());
      final json = original.toJson();
      final restored = SyncEnvelope.fromJson(json);

      expect(restored, original);
      expect(json['checksum'], 'sha256:deadbeef');
      expect(json['format'], 'mangaflow.sync');
    });

    test('a new envelope computes its own sha256 checksum', () {
      final envelope = SyncEnvelope(
        deviceId: 'a',
        records: <SyncRecord>[
          SyncRecord(
            kind: SyncRecordKind.bookmark,
            key: 'ch:1',
            deviceId: 'a',
            updatedAt: DateTime.utc(2026, 1, 1),
            data: <String, dynamic>{'chapter_id': 'ch:1'},
          ),
        ],
      );

      final checksum = envelope.computeChecksum();
      expect(checksum, startsWith('sha256:'));
      expect(checksum.length, 'sha256:'.length + 64);
      expect(envelope.toJson()['checksum'], checksum);

      final verified = SyncEnvelope.fromJson(envelope.toJson());
      expect(verified.isChecksumValid, isTrue);
    });

    test('the checksum does not depend on record order', () {
      final a = SyncRecord(
        kind: SyncRecordKind.progress,
        key: 't1',
        updatedAt: DateTime.utc(2026, 1, 1),
      );
      final b = SyncRecord(
        kind: SyncRecordKind.favorite,
        key: 't2',
        updatedAt: DateTime.utc(2026, 1, 1),
      );

      expect(
        SyncEnvelope(records: <SyncRecord>[a, b]).computeChecksum(),
        SyncEnvelope(records: <SyncRecord>[b, a]).computeChecksum(),
      );
    });

    test('every allowed kind is accepted; an unknown one is not invented', () {
      const expected = <String>[
        'progress',
        'bookmark',
        'read_state',
        'library',
        'favorite',
        'reader_settings',
        'source_list',
        'subscription',
        'glossary',
      ];

      expect(
        SyncRecordKind.values.map((kind) => kind.wire).toList(),
        expected,
        reason: 'the D-08 kind list is closed',
      );
      expect(SyncRecordKind.tryFromWire('secrets'), isNull);
      expect(SyncRecordKind.tryFromWire('api_keys'), isNull);
    });
  });

  group('Sync conflict detection (skew window)', () {
    final recordA = SyncRecord.fromJson(recordJson(
      kind: 'progress',
      key: 'merged:1',
      deviceId: 'device-a',
      updatedAt: '2026-01-05T18:20:00.000Z',
    ));
    final recordB = SyncRecord.fromJson(recordJson(
      kind: 'progress',
      key: 'merged:1',
      deviceId: 'device-b',
      updatedAt: '2026-01-05T18:22:00.000Z',
    ));

    test('two devices inside the 300 s skew window conflict', () {
      final conflicts = detectSyncConflicts(<SyncRecord>[recordA, recordB]);

      expect(conflicts, hasLength(1));
      expect(conflicts.single.kind, SyncRecordKind.progress);
      expect(conflicts.single.key, 'merged:1');
      expect(conflicts.single.versions, hasLength(2));
      expect(conflicts.single.deviceIds, <String>['device-a', 'device-b']);
      expect(conflicts.single.newest.deviceId, 'device-b');
    });

    test('outside the skew window it is a normal last-write-wins', () {
      final older = recordB.copyWith(updatedAt: DateTime.utc(2026, 1, 5, 10));
      final conflicts =
          detectSyncConflicts(<SyncRecord>[recordA, older]);

      expect(conflicts, isEmpty);
    });

    test('the same device writing twice is never a conflict', () {
      final again = recordB.copyWith(deviceId: 'device-a');
      expect(detectSyncConflicts(<SyncRecord>[recordA, again]), isEmpty);
    });

    test('an explicit backend conflict flag is always reported', () {
      final flagged = recordA.copyWith(conflict: true);
      final conflicts = detectSyncConflicts(<SyncRecord>[flagged]);

      expect(conflicts, hasLength(1));
      expect(conflicts.single.versions.single.conflict, isTrue);
    });

    test('different keys or kinds do not group together', () {
      final otherKey =
          recordB.copyWith(key: 'merged:2', updatedAt: DateTime.utc(2026, 1, 5, 18, 20));
      final otherKind = recordB.copyWith(
        kind: SyncRecordKind.bookmark,
        updatedAt: DateTime.utc(2026, 1, 5, 18, 20),
      );

      expect(detectSyncConflicts(<SyncRecord>[recordA, otherKey]), isEmpty);
      expect(detectSyncConflicts(<SyncRecord>[recordA, otherKind]), isEmpty);
    });

    test('a custom skew widens or narrows the window', () {
      expect(
        detectSyncConflicts(<SyncRecord>[recordA, recordB], skewSeconds: 30),
        isEmpty,
      );
      expect(
        detectSyncConflicts(<SyncRecord>[recordA, recordB], skewSeconds: 600),
        hasLength(1),
      );
    });

    test('conflicted records are excluded from what may be applied', () {
      final envelope = SyncEnvelope(
        records: <SyncRecord>[
          recordA.copyWith(conflict: true),
          recordB,
        ],
      );

      expect(envelope.conflictedRecords, hasLength(1));
      expect(envelope.applicableRecords, hasLength(1));
      expect(envelope.applicableRecords.single.deviceId, 'device-b');
    });
  });

  group('Sync conflict resolution', () {
    final recordA = SyncRecord.fromJson(recordJson(
      kind: 'progress',
      key: 'merged:1',
      deviceId: 'device-a',
      updatedAt: '2026-01-05T18:20:00.000Z',
      data: <String, dynamic>{'page': 3},
    ));
    final recordB = SyncRecord.fromJson(recordJson(
      kind: 'progress',
      key: 'merged:1',
      deviceId: 'device-b',
      updatedAt: '2026-01-05T18:22:00.000Z',
      data: <String, dynamic>{'page': 9},
    ));

    test('manual keeps only the chosen device version', () {
      final applied = applySyncResolutions(
        <SyncRecord>[recordA, recordB],
        <SyncResolutionChoice>[
          SyncResolutionChoice(
            kind: SyncRecordKind.progress,
            key: 'merged:1',
            winnerDeviceId: 'device-b',
          ),
        ],
      );

      expect(applied, hasLength(1));
      expect(applied.single.deviceId, 'device-b');
      expect(applied.single.conflict, isFalse,
          reason: 'a resolved record is no longer ambiguous');
      expect(applied.single.data['page'], 9);
    });

    test('keep_both keeps every version and clears the flag', () {
      final applied = applySyncResolutions(
        <SyncRecord>[recordA, recordB],
        <SyncResolutionChoice>[
          const SyncResolutionChoice(
            kind: SyncRecordKind.progress,
            key: 'merged:1',
            winnerDeviceId: 'device-b',
            resolution: SyncResolution.keepBoth,
          ),
        ],
      );

      expect(applied, hasLength(2));
      expect(applied.every((record) => !record.conflict), isTrue);
    });

    test('unrelated records are left untouched', () {
      final other = SyncRecord.fromJson(recordJson(
        kind: 'favorite',
        key: 'merged:9',
        deviceId: 'device-a',
        updatedAt: '2026-01-05T18:00:00.000Z',
      ));

      final applied = applySyncResolutions(
        <SyncRecord>[recordA, recordB, other],
        <SyncResolutionChoice>[
          SyncResolutionChoice(
            kind: SyncRecordKind.progress,
            key: 'merged:1',
            winnerDeviceId: 'device-a',
          ),
        ],
      );

      expect(applied.map((record) => record.key), containsAll(<String>['merged:1', 'merged:9']));
      expect(applied.where((r) => r.key == 'merged:1').single.deviceId, 'device-a');
    });

    test('an empty resolution list changes nothing', () {
      final applied =
          applySyncResolutions(<SyncRecord>[recordA, recordB], const []);
      expect(applied, hasLength(2));
    });

    test('resolutions serialize the way POST /sync/resolve expects them', () {
      const choice = SyncResolutionChoice(
        kind: SyncRecordKind.readerSettings,
        key: 'per_series:merged:1',
        winnerDeviceId: 'device-b',
        resolution: SyncResolution.keepBoth,
      );

      expect(choice.identity, contains('reader_settings'));
      expect(choice.toJson(), <String, dynamic>{
        'kind': 'reader_settings',
        'key': 'per_series:merged:1',
        'winner_device_id': 'device-b',
        'resolution': 'keep_both',
      });
      expect(
        SyncResolutionChoice.fromJson(choice.toJson()).winnerDeviceId,
        'device-b',
      );
    });
  });

  group('secrets never reach a sync envelope (D-08 invariant)', () {
    test('a token in the payload is reported and refuses to serialize', () {
      final envelope = SyncEnvelope(
        records: <SyncRecord>[
          SyncRecord(
            kind: SyncRecordKind.library,
            key: 'merged:1',
            data: <String, dynamic>{
              'api_token': 'super-secret',
              'page': 1,
            },
          ),
        ],
      );

      final violations = envelope.validate();
      expect(violations, isNotEmpty);
      expect(violations.single.key, 'api_token');
      expect(violations.single.path, contains('data.api_token'));
      expect(envelope.assertNoSecrets, throwsA(isA<SyncValidationException>()));
    });

    test('nested, case-varied and camelCase secret names are all caught', () {
      final envelope = SyncEnvelope(
        records: <SyncRecord>[
          SyncRecord(
            kind: SyncRecordKind.glossary,
            key: 'g',
            data: <String, dynamic>{
              'auth': <String, dynamic>{'Cookie': 'session=1'},
              'Password': 'hunter2',
              'refreshToken': 'jwt',
              'private_key': 'pem',
            },
          ),
        ],
      );

      final keys = envelope.validate().map((v) => v.key).toList();
      expect(keys, containsAll(<String>['Cookie', 'Password', 'refreshToken', 'private_key']));
    });

    test('a serialized envelope contains no forbidden key anywhere', () {
      final envelope = SyncEnvelope(
        profileId: 'u_ab12',
        deviceId: 'device-a',
        revision: 7,
        generatedAt: DateTime.utc(2026, 1, 5),
        records: <SyncRecord>[
          SyncRecord(
            kind: SyncRecordKind.progress,
            key: 'merged:1',
            deviceId: 'device-a',
            updatedAt: DateTime.utc(2026, 1, 5),
            data: <String, dynamic>{'page': 7, 'progress': 0.29},
          ),
          SyncRecord(
            kind: SyncRecordKind.subscription,
            key: 'merged:1',
            deviceId: 'device-a',
            updatedAt: DateTime.utc(2026, 1, 5),
            data: <String, dynamic>{'notify_mode': 'all'},
          ),
        ],
      );

      final raw = jsonEncode(envelope.toJson());
      for (final forbidden in <String>[
        'token',
        'secret',
        'password',
        'cookie',
        'apikey',
        'api_key',
        'authorization',
      ]) {
        expect(
          raw.toLowerCase(),
          isNot(contains(forbidden)),
          reason: 'the exported envelope must not mention "$forbidden"',
        );
      }
      expect(envelope.validate(), isEmpty);
    });

    test('the structural record "key" field is not mistaken for an API key',
        () {
      final envelope = SyncEnvelope.fromJson(envelopeJson());
      expect(envelope.validate(), isEmpty,
          reason: 'record.key is part of the contract, not a secret');
    });

    test('SyncRecord.validate also works standalone', () {
      final record = SyncRecord(
        kind: SyncRecordKind.library,
        key: 'k',
        data: <String, dynamic>{'cookies': 'a=b'},
      );

      expect(record.validate(), hasLength(1));
    });
  });

  group('SyncState', () {
    test('keeps the ETag from the response headers', () {
      final state = SyncState.fromJson(
        <String, dynamic>{
          'profile_id': 'u_ab12',
          'device_id': 'device-a',
          'revision': 42,
          'updated_at': '2026-01-05T18:22:31Z',
          'devices': <Map<String, dynamic>>[
            <String, dynamic>{
              'device_id': 'device-a',
              'name': 'Pixel',
              'platform': 'android',
              'is_current': true,
              'revision': 42,
            },
          ],
          'conflicts': 2,
          'transports': <String>['http', 'folder', 'git'],
        },
        etag: 'W/"abc123"',
      );

      expect(state.etag, 'W/"abc123"');
      expect(state.revision, 42);
      expect(state.devices.single.isCurrent, isTrue);
      expect(state.hasConflicts, isTrue);
      expect(
        state.transports,
        <SyncTransport>[
          SyncTransport.http,
          SyncTransport.folder,
          SyncTransport.git,
        ],
      );
      expect(state.transports, isNot(contains(SyncTransport.opds)));
      expect(state.withEtag('next').etag, 'next');
    });

    test('an unknown transport falls back to http', () {
      expect(SyncTransport.fromWire('carrier-pigeon'), SyncTransport.http);
      expect(SyncTransport.fromWire('git'), SyncTransport.git);
    });

    test('opds is documented as a catalogue-only transport', () {
      expect(SyncTransport.opds.wire, 'opds');
      expect(SyncTransport.opds.descriptionKey, 'syncTransport_opds');
    });
  });
}
