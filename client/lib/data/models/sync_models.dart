import 'dart:convert';

import 'package:crypto/crypto.dart';
import 'package:mangaflow/core/utils/json_utils.dart';

/// Record kinds a sync envelope may carry.
///
/// This is the **closed list** of D-08 / `docs/CONTRACTS.md` §2.6. Secrets are
/// not merely omitted, they are structurally unrepresentable: there is no kind
/// and no field for a token, a cookie or a password, and [SyncEnvelope.validate]
/// rejects any payload key that looks like one.
enum SyncRecordKind {
  progress('progress'),
  bookmark('bookmark'),
  readState('read_state'),
  library('library'),
  favorite('favorite'),
  readerSettings('reader_settings'),
  sourceList('source_list'),
  subscription('subscription'),
  glossary('glossary');

  const SyncRecordKind(this.wire);

  final String wire;

  static SyncRecordKind? tryFromWire(Object? value) {
    final raw = value is String ? value.trim().toLowerCase() : '';
    for (final kind in SyncRecordKind.values) {
      if (kind.wire == raw) return kind;
    }
    return null;
  }
}

/// Sync transports (D-08). `opds` is import/export of the *catalogue* only —
/// it is deliberately not a progress transport.
enum SyncTransport {
  http('http'),
  folder('folder'),
  git('git'),
  opds('opds');

  const SyncTransport(this.wire);

  final String wire;

  /// Human hint kept in one place so UI and tests agree.
  String get descriptionKey => 'syncTransport_$wire';

  static SyncTransport fromWire(Object? value) {
    final raw = value is String ? value.trim().toLowerCase() : '';
    for (final transport in SyncTransport.values) {
      if (transport.wire == raw) return transport;
    }
    return SyncTransport.http;
  }
}

/// Manual conflict resolution strategies accepted by `POST /sync/resolve`.
enum SyncResolution {
  manual('manual'),
  keepBoth('keep_both');

  const SyncResolution(this.wire);

  final String wire;
}

/// Payload keys that must never reach a sync envelope, an export file or a log.
///
/// Matches `docs/CONTRACTS.md` §2.6 — `data` payloads are scanned recursively,
/// so `{"auth": {"api_token": "…"}}` is caught as well as a bare `password`.
final RegExp forbiddenSyncFieldPattern = RegExp(
  r'(token|secret|password|cookie|passwd|authorization|api[_-]?key|private[_-]?key)',
  caseSensitive: false,
);

/// Structural envelope/record names that are allowed to exist even though the
/// pattern above would otherwise match them (`key` is a record field, and
/// `key` also feeds the `api[_-]?key` alternative).
const Set<String> _structuralSyncKeys = <String>{
  'format',
  'version',
  'profile_id',
  'profileId',
  'device_id',
  'deviceId',
  'revision',
  'generated_at',
  'generatedAt',
  'records',
  'checksum',
  'kind',
  'key',
  'updated_at',
  'updatedAt',
  'deleted',
  'conflict',
  'data',
};

/// A payload field that is not allowed to be synchronised.
class SyncViolation {
  const SyncViolation(this.path, this.key);

  /// JSON path of the offending field, e.g. `records[2].data.api_token`.
  final String path;
  final String key;

  @override
  String toString() => 'SyncViolation($path)';
}

/// Thrown when an envelope carries a forbidden field, mirroring the backend's
/// `422 validation_error`.
class SyncValidationException implements Exception {
  const SyncValidationException(this.violations);

  final List<SyncViolation> violations;

  String get message =>
      'Конверт синхронизации содержит запрещённые поля: '
      '${violations.map((v) => v.path).join(', ')}';

  @override
  String toString() => 'SyncValidationException($message)';
}

/// One operation-log record (`docs/CONTRACTS.md` §2.6).
class SyncRecord {
  const SyncRecord({
    required this.kind,
    required this.key,
    this.updatedAtRaw,
    this.updatedAt,
    this.deviceId = '',
    this.deleted = false,
    this.conflict = false,
    this.data = const <String, dynamic>{},
  });

  final SyncRecordKind kind;

  /// Natural key inside [kind]: a title id, a chapter id, `per_series:<id>`…
  final String key;

  final String? updatedAtRaw;
  final DateTime? updatedAt;

  /// Device that produced the newest version.
  final String deviceId;

  final bool deleted;

  /// Set by the backend when two devices wrote the same `(kind, key)` inside
  /// `MANGAFLOW_SYNC_SKEW_SECONDS`; a conflicted record is **never** applied.
  final bool conflict;

  final Map<String, dynamic> data;

  /// `(kind, key)` identity used for conflict grouping.
  String get identity => '${kind.wire}\u0000$key';

  /// Recursively collects forbidden payload fields. See [forbiddenSyncFieldPattern].
  List<SyncViolation> validate() {
    final out = <SyncViolation>[];
    _scan(data, 'data', out, skipStructural: false);
    return out;
  }

  factory SyncRecord.fromJson(Map<String, dynamic> json) {
    final rawUpdated = json['updated_at'];
    return SyncRecord(
      kind: SyncRecordKind.tryFromWire(json['kind']) ?? SyncRecordKind.progress,
      key: Json.string(json['key']),
      updatedAtRaw: Json.stringOrNull(rawUpdated),
      updatedAt: Json.date(rawUpdated),
      deviceId: Json.string(json['device_id']),
      deleted: Json.bool_(json['deleted']),
      conflict: Json.bool_(json['conflict']),
      data: Json.map(json['data']),
    );
  }

  Map<String, dynamic> toJson() => <String, dynamic>{
        'kind': kind.wire,
        'key': key,
        'updated_at': updatedAtRaw ?? Json.dateToIso(updatedAt),
        'device_id': deviceId,
        'deleted': deleted,
        'conflict': conflict,
        'data': data,
      };

  SyncRecord copyWith({
    SyncRecordKind? kind,
    String? key,
    String? updatedAtRaw,
    DateTime? updatedAt,
    String? deviceId,
    bool? deleted,
    bool? conflict,
    Map<String, dynamic>? data,
  }) =>
      SyncRecord(
        kind: kind ?? this.kind,
        key: key ?? this.key,
        updatedAtRaw: updatedAtRaw ?? this.updatedAtRaw,
        updatedAt: updatedAt ?? this.updatedAt,
        deviceId: deviceId ?? this.deviceId,
        deleted: deleted ?? this.deleted,
        conflict: conflict ?? this.conflict,
        data: data ?? this.data,
      );

  @override
  bool operator ==(Object other) =>
      identical(this, other) ||
      other is SyncRecord &&
          other.kind == kind &&
          other.key == key &&
          other.updatedAtRaw == updatedAtRaw &&
          other.deviceId == deviceId &&
          other.deleted == deleted &&
          other.conflict == conflict &&
          _deepEquals(other.data, data);

  @override
  int get hashCode =>
      Object.hash(kind, key, updatedAtRaw, deviceId, deleted, conflict, canonicalJson(data));

  @override
  String toString() =>
      'SyncRecord(${kind.wire}, $key, device: $deviceId, conflict: $conflict)';
}

/// A registered device of the profile (`GET /sync/devices`).
class SyncDevice {
  const SyncDevice({
    this.id = '',
    this.name = '',
    this.platform = '',
    this.lastSeenAtRaw,
    this.lastSeenAt,
    this.revision = 0,
    this.isCurrent = false,
  });

  final String id;
  final String name;
  final String platform;
  final String? lastSeenAtRaw;
  final DateTime? lastSeenAt;
  final int revision;
  final bool isCurrent;

  factory SyncDevice.fromJson(Map<String, dynamic> json) {
    final rawSeen = json['last_seen_at'];
    return SyncDevice(
      id: Json.string(json['device_id'] ?? json['id']),
      name: Json.string(json['name']),
      platform: Json.string(json['platform']),
      lastSeenAtRaw: Json.stringOrNull(rawSeen),
      lastSeenAt: Json.date(rawSeen),
      revision: Json.asInt(json['revision']) ?? 0,
      isCurrent: Json.bool_(json['is_current']),
    );
  }

  Map<String, dynamic> toJson() => <String, dynamic>{
        'device_id': id,
        'name': name,
        'platform': platform,
        'last_seen_at': lastSeenAtRaw ?? Json.dateToIso(lastSeenAt),
        'revision': revision,
        'is_current': isCurrent,
      };

  SyncDevice copyWith({
    String? id,
    String? name,
    String? platform,
    String? lastSeenAtRaw,
    DateTime? lastSeenAt,
    int? revision,
    bool? isCurrent,
  }) =>
      SyncDevice(
        id: id ?? this.id,
        name: name ?? this.name,
        platform: platform ?? this.platform,
        lastSeenAtRaw: lastSeenAtRaw ?? this.lastSeenAtRaw,
        lastSeenAt: lastSeenAt ?? this.lastSeenAt,
        revision: revision ?? this.revision,
        isCurrent: isCurrent ?? this.isCurrent,
      );

  @override
  bool operator ==(Object other) =>
      identical(this, other) ||
      other is SyncDevice &&
          other.id == id &&
          other.name == name &&
          other.platform == platform &&
          other.lastSeenAtRaw == lastSeenAtRaw &&
          other.revision == revision &&
          other.isCurrent == isCurrent;

  @override
  int get hashCode =>
      Object.hash(id, name, platform, lastSeenAtRaw, revision, isCurrent);

  @override
  String toString() => 'SyncDevice($id, $name, current: $isCurrent)';
}

/// `GET /sync/state` — the snapshot the sync screen renders, plus the `ETag`
/// taken from the response headers.
class SyncState {
  const SyncState({
    this.profileId = '',
    this.deviceId = '',
    this.revision = 0,
    this.etag,
    this.updatedAtRaw,
    this.updatedAt,
    this.devices = const <SyncDevice>[],
    this.conflictCount = 0,
    this.pendingCount = 0,
    this.transports = const <SyncTransport>[],
    this.transport = SyncTransport.http,
  });

  final String profileId;
  final String deviceId;
  final int revision;

  /// `ETag` from `GET /sync/state` / `GET /sync/pull`; `null` when absent.
  final String? etag;

  final String? updatedAtRaw;
  final DateTime? updatedAt;
  final List<SyncDevice> devices;
  final int conflictCount;
  final int pendingCount;

  /// Transports the backend reports as enabled (`MANGAFLOW_SYNC_TRANSPORTS`).
  final List<SyncTransport> transports;
  final SyncTransport transport;

  bool get hasConflicts => conflictCount > 0;

  factory SyncState.fromJson(Map<String, dynamic> json, {String? etag}) {
    final rawUpdated = json['updated_at'];
    return SyncState(
      profileId: Json.string(json['profile_id']),
      deviceId: Json.string(json['device_id']),
      revision: Json.asInt(json['revision']) ?? 0,
      etag: etag ?? Json.stringOrNull(json['etag']),
      updatedAtRaw: Json.stringOrNull(rawUpdated),
      updatedAt: Json.date(rawUpdated),
      devices: Json.mapList(json['devices'], SyncDevice.fromJson),
      conflictCount: Json.asInt(json['conflicts'] ?? json['conflict_count']) ?? 0,
      pendingCount: Json.asInt(json['pending'] ?? json['pending_count']) ?? 0,
      transports: _transportsOf(json['transports']),
      transport: SyncTransport.fromWire(json['transport']),
    );
  }

  Map<String, dynamic> toJson() => <String, dynamic>{
        'profile_id': profileId,
        'device_id': deviceId,
        'revision': revision,
        'etag': etag,
        'updated_at': updatedAtRaw ?? Json.dateToIso(updatedAt),
        'devices': devices.map((device) => device.toJson()).toList(),
        'conflicts': conflictCount,
        'pending': pendingCount,
        'transports': transports.map((transport) => transport.wire).toList(),
        'transport': transport.wire,
      };

  /// Copies [state] with a freshly observed `ETag`.
  SyncState withEtag(String? value) => SyncState(
        profileId: profileId,
        deviceId: deviceId,
        revision: revision,
        etag: value,
        updatedAtRaw: updatedAtRaw,
        updatedAt: updatedAt,
        devices: devices,
        conflictCount: conflictCount,
        pendingCount: pendingCount,
        transports: transports,
        transport: transport,
      );

  SyncState copyWith({
    String? profileId,
    String? deviceId,
    int? revision,
    String? etag,
    String? updatedAtRaw,
    DateTime? updatedAt,
    List<SyncDevice>? devices,
    int? conflictCount,
    int? pendingCount,
    List<SyncTransport>? transports,
    SyncTransport? transport,
  }) =>
      SyncState(
        profileId: profileId ?? this.profileId,
        deviceId: deviceId ?? this.deviceId,
        revision: revision ?? this.revision,
        etag: etag ?? this.etag,
        updatedAtRaw: updatedAtRaw ?? this.updatedAtRaw,
        updatedAt: updatedAt ?? this.updatedAt,
        devices: devices ?? this.devices,
        conflictCount: conflictCount ?? this.conflictCount,
        pendingCount: pendingCount ?? this.pendingCount,
        transports: transports ?? this.transports,
        transport: transport ?? this.transport,
      );
}

/// The JSON container exchanged by every transport (`docs/CONTRACTS.md` §2.6).
///
/// [validate] must pass before an envelope is pushed, exported or logged: the
/// invariant "a token/password/cookie is never serialised" is enforced here, in
/// one place, rather than trusted to each caller.
class SyncEnvelope {
  const SyncEnvelope({
    this.format = syncFormat,
    this.version = syncVersion,
    this.profileId = '',
    this.deviceId = '',
    this.revision = 0,
    this.generatedAtRaw,
    this.generatedAt,
    this.records = const <SyncRecord>[],
    this.checksum,
  });

  /// Frozen format marker.
  static const String syncFormat = 'mangaflow.sync';

  /// Frozen envelope version (D-16-adjacent: the sync format is versioned too).
  static const int syncVersion = 1;

  /// Default skew window, mirroring `MANGAFLOW_SYNC_SKEW_SECONDS`.
  static const int defaultSkewSeconds = 300;

  final String format;
  final int version;
  final String profileId;
  final String deviceId;
  final int revision;
  final String? generatedAtRaw;
  final DateTime? generatedAt;
  final List<SyncRecord> records;
  final String? checksum;

  /// Records the client must not apply: `conflict` flagged by the backend.
  List<SyncRecord> get conflictedRecords =>
      records.where((record) => record.conflict).toList(growable: false);

  /// Non-conflicted records, i.e. the ones safe to apply locally.
  List<SyncRecord> get applicableRecords =>
      records.where((record) => !record.conflict).toList(growable: false);

  /// Every forbidden payload field in the envelope. Empty means "safe to send".
  ///
  /// The whole serialised envelope is walked recursively, so a secret hidden in
  /// `records[n].data` or in a nested object is found; results are de-duplicated
  /// by path.
  List<SyncViolation> validate() {
    final out = <SyncViolation>[];
    _scan(toJson(), '', out, skipStructural: true);
    final seen = <String>{};
    final unique = <SyncViolation>[];
    for (final violation in out) {
      if (seen.add(violation.path)) unique.add(violation);
    }
    return unique;
  }

  /// Throws [SyncValidationException] when [validate] is not empty.
  void assertNoSecrets() {
    final violations = validate();
    if (violations.isNotEmpty) throw SyncValidationException(violations);
  }

  /// `sha256:<hex>` over the canonical form of [records] (sorted by
  /// `(kind, key)`, object keys sorted recursively).
  ///
  /// The algorithm is client-defined: `docs/CONTRACTS.md` §2.6 fixes the field,
  /// not its derivation, so both ends verify against the same canonical form.
  String computeChecksum() {
    final sorted = List<SyncRecord>.of(records)
      ..sort((a, b) => a.identity.compareTo(b.identity));
    final payload = sorted.map((record) => record.toJson()).toList();
    final digest = sha256.convert(utf8.encode(canonicalJson(payload)));
    return 'sha256:${digest.toString()}';
  }

  bool get isChecksumValid {
    final stored = checksum;
    if (stored == null || stored.isEmpty) return true;
    return stored == computeChecksum();
  }

  factory SyncEnvelope.fromJson(Map<String, dynamic> json) {
    final rawGenerated = json['generated_at'];
    return SyncEnvelope(
      format: Json.string(json['format'], fallback: syncFormat),
      version: Json.asInt(json['version']) ?? syncVersion,
      profileId: Json.string(json['profile_id']),
      deviceId: Json.string(json['device_id']),
      revision: Json.asInt(json['revision']) ?? 0,
      generatedAtRaw: Json.stringOrNull(rawGenerated),
      generatedAt: Json.date(rawGenerated),
      records: Json.mapList(json['records'], SyncRecord.fromJson),
      checksum: Json.stringOrNull(json['checksum']),
    );
  }

  /// `checksum` is written back exactly as received; a new envelope computes it.
  Map<String, dynamic> toJson() => <String, dynamic>{
        'format': format,
        'version': version,
        'profile_id': profileId,
        'device_id': deviceId,
        'revision': revision,
        'generated_at': generatedAtRaw ?? Json.dateToIso(generatedAt),
        'records': records.map((record) => record.toJson()).toList(),
        'checksum': checksum ?? computeChecksum(),
      };

  SyncEnvelope copyWith({
    String? format,
    int? version,
    String? profileId,
    String? deviceId,
    int? revision,
    String? generatedAtRaw,
    DateTime? generatedAt,
    List<SyncRecord>? records,
    String? checksum,
  }) =>
      SyncEnvelope(
        format: format ?? this.format,
        version: version ?? this.version,
        profileId: profileId ?? this.profileId,
        deviceId: deviceId ?? this.deviceId,
        revision: revision ?? this.revision,
        generatedAtRaw: generatedAtRaw ?? this.generatedAtRaw,
        generatedAt: generatedAt ?? this.generatedAt,
        records: records ?? this.records,
        checksum: checksum ?? this.checksum,
      );

  @override
  bool operator ==(Object other) =>
      identical(this, other) ||
      other is SyncEnvelope &&
          other.format == format &&
          other.version == version &&
          other.profileId == profileId &&
          other.deviceId == deviceId &&
          other.revision == revision &&
          other.generatedAtRaw == generatedAtRaw &&
          other.checksum == checksum &&
          _listEquals(other.records, records);

  @override
  int get hashCode => Object.hash(
        format,
        version,
        profileId,
        deviceId,
        revision,
        generatedAtRaw,
        checksum,
        Object.hashAll(records),
      );

  @override
  String toString() =>
      'SyncEnvelope($format v$version, rev $revision, ${records.length} records)';
}

/// A `(kind, key)` written by two devices inside the skew window.
///
/// The backend flags these; the client recomputes the grouping locally so the
/// conflict UI can present both versions and so the logic is unit-testable
/// without a server.
class SyncConflict {
  const SyncConflict({
    required this.kind,
    required this.key,
    required this.versions,
  });

  final SyncRecordKind kind;
  final String key;
  final List<SyncRecord> versions;

  String get identity => '${kind.wire}\u0000$key';

  /// Newest version, used as the "recommended" side of the manual choice.
  SyncRecord get newest {
    var best = versions.first;
    for (final candidate in versions) {
      final left = candidate.updatedAt;
      final right = best.updatedAt;
      if (left == null) continue;
      if (right == null || left.isAfter(right)) best = candidate;
    }
    return best;
  }

  /// Every device id that contributed a version, in encounter order.
  List<String> get deviceIds {
    final out = <String>[];
    for (final version in versions) {
      if (version.deviceId.isNotEmpty && !out.contains(version.deviceId)) {
        out.add(version.deviceId);
      }
    }
    return out;
  }

  @override
  String toString() =>
      'SyncConflict(${kind.wire}, $key, ${versions.length} versions)';
}

/// Groups [records] by `(kind, key)` and reports the ambiguous ones.
///
/// A group is a conflict when it holds two or more versions **with different
/// `device_id`s** whose `updated_at` timestamps are within [skewSeconds] of each
/// other, exactly as `docs/CONTRACTS.md` §2.6 specifies. Records already flagged
/// `conflict: true` by the backend are always reported.
List<SyncConflict> detectSyncConflicts(
  List<SyncRecord> records, {
  int skewSeconds = SyncEnvelope.defaultSkewSeconds,
}) {
  final groups = <String, List<SyncRecord>>{};
  for (final record in records) {
    groups.putIfAbsent(record.identity, () => <SyncRecord>[]).add(record);
  }

  final conflicts = <SyncConflict>[];
  groups.forEach((identity, versions) {
    if (versions.length < 2) {
      // A single record can still be a conflict when the backend says so.
      if (versions.single.conflict) {
        conflicts.add(
          SyncConflict(
            kind: versions.single.kind,
            key: versions.single.key,
            versions: versions,
          ),
        );
      }
      return;
    }
    final skew = Duration(seconds: skewSeconds < 0 ? 0 : skewSeconds);
    var ambiguous = versions.any((record) => record.conflict);
    for (var i = 0; i < versions.length && !ambiguous; i++) {
      for (var j = i + 1; j < versions.length && !ambiguous; j++) {
        final left = versions[i];
        final right = versions[j];
        if (left.deviceId == right.deviceId) continue;
        final a = left.updatedAt;
        final b = right.updatedAt;
        if (a == null || b == null) {
          // Missing timestamps cannot be ordered — treat as ambiguous.
          ambiguous = true;
          break;
        }
        if (a.difference(b).abs() <= skew) ambiguous = true;
      }
    }
    if (ambiguous) {
      conflicts.add(
        SyncConflict(
          kind: versions.first.kind,
          key: versions.first.key,
          versions: versions,
        ),
      );
    }
  });

  conflicts.sort((a, b) => a.identity.compareTo(b.identity));
  return conflicts;
}

/// The outcome of resolving one conflict: which version wins locally.
class SyncResolutionChoice {
  const SyncResolutionChoice({
    required this.kind,
    required this.key,
    required this.winnerDeviceId,
    this.resolution = SyncResolution.manual,
  });

  final SyncRecordKind kind;
  final String key;
  final String winnerDeviceId;
  final SyncResolution resolution;

  /// `(kind, key)` identity, matching [SyncRecord.identity].
  String get identity => '${kind.wire}\u0000$key';

  Map<String, dynamic> toJson() => <String, dynamic>{
        'kind': kind.wire,
        'key': key,
        'winner_device_id': winnerDeviceId,
        'resolution': resolution.wire,
      };

  factory SyncResolutionChoice.fromJson(Map<String, dynamic> json) =>
      SyncResolutionChoice(
        kind:
            SyncRecordKind.tryFromWire(json['kind']) ?? SyncRecordKind.progress,
        key: Json.string(json['key']),
        winnerDeviceId: Json.string(json['winner_device_id']),
        resolution: Json.string(json['resolution']) == SyncResolution.keepBoth.wire
            ? SyncResolution.keepBoth
            : SyncResolution.manual,
      );

  @override
  String toString() =>
      'SyncResolutionChoice(${kind.wire}, $key, winner: $winnerDeviceId, '
      '${resolution.wire})';
}

/// Applies [choices] to [records], returning the list the client should keep.
///
/// Pure and side-effect free so `test/sync_conflict_test.dart` covers it without
/// a backend. `keep_both` keeps every version, so nothing is lost; `manual`
/// keeps only the chosen device's version (and the record loses its `conflict`
/// flag, because it has now been decided).
List<SyncRecord> applySyncResolutions(
  List<SyncRecord> records,
  List<SyncResolutionChoice> choices,
) {
  if (choices.isEmpty) return List<SyncRecord>.of(records);
  final byIdentity = <String, SyncResolutionChoice>{};
  for (final choice in choices) {
    byIdentity[choice.identity] = choice;
  }

  final out = <SyncRecord>[];
  final seen = <String>{};
  for (final record in records) {
    final choice = byIdentity[record.identity];
    if (choice == null) {
      out.add(record);
      continue;
    }
    if (choice.resolution == SyncResolution.keepBoth) {
      // `keep_both` keeps every version of the conflicted record and drops the
      // ambiguity flag: the user has decided to retain both sides.
      out.add(record.copyWith(conflict: false));
      continue;
    }
    if (record.deviceId != choice.winnerDeviceId) continue;
    if (seen.add(record.identity)) {
      out.add(record.copyWith(conflict: false));
    }
  }
  return out;
}

// ---------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------

/// Sorted-key JSON so a checksum never depends on map insertion order.
String canonicalJson(Object? value) => jsonEncode(_canonicalise(value));

Object? _canonicalise(Object? value) {
  if (value is Map) {
    final keys = value.keys.map((key) => key.toString()).toList()..sort();
    return <String, Object?>{
      for (final key in keys) key: _canonicalise(value[key]),
    };
  }
  if (value is List) return value.map(_canonicalise).toList();
  return value;
}

/// Walks [node] and collects keys matching [forbiddenSyncFieldPattern].
///
/// When [skipStructural] is true the envelope's own structural names are allowed
/// to appear at the root of the walk (`key`, `device_id`, …); payload objects are
/// always scanned without that exemption.
void _scan(
  Object? node,
  String path,
  List<SyncViolation> out, {
  required bool skipStructural,
}) {
  if (node is Map) {
    node.forEach((rawKey, value) {
      final key = rawKey.toString();
      final childPath = path.isEmpty ? key : '$path.$key';
      final allowed = skipStructural && _structuralSyncKeys.contains(key);
      if (!allowed && forbiddenSyncFieldPattern.hasMatch(key)) {
        out.add(SyncViolation(childPath, key));
      }
      // Never descend into a structurally allowed container at the envelope
      // root: `data` is scanned separately by SyncRecord.validate().
      _scan(value, childPath, out, skipStructural: false);
    });
    return;
  }
  if (node is List) {
    for (var i = 0; i < node.length; i++) {
      _scan(node[i], '$path[$i]', out, skipStructural: false);
    }
  }
}

List<SyncTransport> _transportsOf(Object? value) {
  if (value is! List) return const <SyncTransport>[];
  final out = <SyncTransport>[];
  for (final item in value) {
    final raw = item is String ? item.trim().toLowerCase() : '';
    for (final transport in SyncTransport.values) {
      if (transport.wire == raw && !out.contains(transport)) out.add(transport);
    }
  }
  return out;
}

bool _deepEquals(Object? left, Object? right) {
  if (identical(left, right)) return true;
  if (left is Map && right is Map) {
    if (left.length != right.length) return false;
    for (final key in left.keys) {
      if (!right.containsKey(key)) return false;
      if (!_deepEquals(left[key], right[key])) return false;
    }
    return true;
  }
  if (left is List && right is List) {
    if (left.length != right.length) return false;
    for (var i = 0; i < left.length; i++) {
      if (!_deepEquals(left[i], right[i])) return false;
    }
    return true;
  }
  return left == right;
}

bool _listEquals(List<SyncRecord> left, List<SyncRecord> right) {
  if (left.length != right.length) return false;
  for (var i = 0; i < left.length; i++) {
    if (left[i] != right[i]) return false;
  }
  return true;
}
