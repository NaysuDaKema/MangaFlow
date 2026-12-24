/// `SourceInfo` — a source adapter descriptor (`docs/API.md` §2).
class SourceInfo {
  const SourceInfo({
    this.id = '',
    this.name = '',
    this.version = '',
    this.iconUrl,
    this.homepage,
    this.legalNote,
    this.languages = const <String>[],
    this.contentTypes = const <String>[],
    this.enabled = false,
    this.requiresConfig = false,
    this.configSchema = const <String, dynamic>{},
    this.healthy,
  });

  final String id;
  final String name;
  final String version;
  final String? iconUrl;
  final String? homepage;
  final String? legalNote;
  final List<String> languages;
  final List<String> contentTypes;
  final bool enabled;
  final bool requiresConfig;

  /// Raw JSON-schema object of the adapter's config; surfaced as-is so the
  /// configure screen can render it without a model per adapter.
  final Map<String, dynamic> configSchema;

  /// `null` when the backend did not report a health probe for this source.
  final bool? healthy;

  factory SourceInfo.fromJson(Map<String, dynamic> json) => SourceInfo(
        id: _asString(json['id']),
        name: _asString(json['name']),
        version: _asString(json['version']),
        iconUrl: _asStringOrNull(json['icon_url']),
        homepage: _asStringOrNull(json['homepage']),
        legalNote: _asStringOrNull(json['legal_note']),
        languages: _asStringList(json['languages']),
        contentTypes: _asStringList(json['content_types']),
        enabled: _asBool(json['enabled']),
        requiresConfig: _asBool(json['requires_config']),
        configSchema: _asMap(json['config_schema']),
        healthy: _asBoolOrNull(json['healthy']),
      );

  Map<String, dynamic> toJson() => <String, dynamic>{
        'id': id,
        'name': name,
        'version': version,
        'icon_url': iconUrl,
        'homepage': homepage,
        'languages': languages,
        'content_types': contentTypes,
        'enabled': enabled,
        'requires_config': requiresConfig,
        'config_schema': configSchema,
        'legal_note': legalNote,
        'healthy': healthy,
      };

  SourceInfo copyWith({
    String? id,
    String? name,
    String? version,
    String? iconUrl,
    String? homepage,
    String? legalNote,
    List<String>? languages,
    List<String>? contentTypes,
    bool? enabled,
    bool? requiresConfig,
    Map<String, dynamic>? configSchema,
    bool? healthy,
  }) =>
      SourceInfo(
        id: id ?? this.id,
        name: name ?? this.name,
        version: version ?? this.version,
        iconUrl: iconUrl ?? this.iconUrl,
        homepage: homepage ?? this.homepage,
        legalNote: legalNote ?? this.legalNote,
        languages: languages ?? this.languages,
        contentTypes: contentTypes ?? this.contentTypes,
        enabled: enabled ?? this.enabled,
        requiresConfig: requiresConfig ?? this.requiresConfig,
        configSchema: configSchema ?? this.configSchema,
        healthy: healthy ?? this.healthy,
      );
}

/// `SourceCheck` — the body of `POST /sources/{source_id}/check`.
class SourceCheck {
  const SourceCheck({
    this.id = '',
    this.healthy = false,
    this.latencyMs,
    this.error,
  });

  final String id;
  final bool healthy;
  final int? latencyMs;
  final String? error;

  factory SourceCheck.fromJson(Map<String, dynamic> json) => SourceCheck(
        id: _asString(json['id']),
        healthy: _asBool(json['healthy']),
        latencyMs: _asInt(json['latency_ms']),
        error: _asStringOrNull(json['error']),
      );

  Map<String, dynamic> toJson() => <String, dynamic>{
        'id': id,
        'healthy': healthy,
        'latency_ms': latencyMs,
        'error': error,
      };
}

String _asString(Object? value, {String fallback = ''}) =>
    value is String ? value : fallback;

String? _asStringOrNull(Object? value) {
  if (value is! String) return null;
  final trimmed = value.trim();
  return trimmed.isEmpty ? null : trimmed;
}

List<String> _asStringList(Object? value) {
  if (value is! List) return const <String>[];
  final out = <String>[];
  for (final item in value) {
    if (item is String && item.isNotEmpty) out.add(item);
  }
  return out;
}

Map<String, dynamic> _asMap(Object? value) {
  if (value is Map) return value.cast<String, dynamic>();
  return const <String, dynamic>{};
}

int? _asInt(Object? value) {
  if (value is num) return value.toInt();
  if (value is String) return int.tryParse(value.trim());
  return null;
}

bool _asBool(Object? value) {
  if (value is bool) return value;
  if (value is num) return value != 0;
  if (value is String) {
    final raw = value.trim().toLowerCase();
    return raw == 'true' || raw == '1';
  }
  return false;
}

bool? _asBoolOrNull(Object? value) {
  if (value == null) return null;
  if (value is bool) return value;
  if (value is num) return value != 0;
  if (value is String) {
    final raw = value.trim().toLowerCase();
    if (raw.isEmpty) return null;
    return raw == 'true' || raw == '1';
  }
  return null;
}
