import 'package:mangaflow/core/utils/json_utils.dart';

/// Sandbox runtime of a plugin (`docs/CONTRACTS.md` §4.1).
enum PluginRuntime {
  wasm('wasm'),
  js('js');

  const PluginRuntime(this.wire);

  final String wire;

  static PluginRuntime fromWire(Object? value) {
    final raw = value is String ? value.trim().toLowerCase() : '';
    return raw == PluginRuntime.js.wire ? PluginRuntime.js : PluginRuntime.wasm;
  }
}

/// `apiVersion` supported by this client build (D-16: host is `1.0`).
const String supportedPluginApiVersion = '1.0';

/// `true` when a plugin's `apiVersion` is loadable by this host.
///
/// Mirrors the host rule in `docs/CONTRACTS.md` §4.1: the MAJOR version must
/// match and the MINOR must not exceed the host's. Kept pure so the plugin
/// screen can explain a mismatch *before* the user tries to install.
bool isPluginApiVersionCompatible(
  String apiVersion, {
  String host = supportedPluginApiVersion,
}) {
  final plugin = _parseApiVersion(apiVersion);
  final own = _parseApiVersion(host);
  if (plugin == null || own == null) return false;
  return plugin.$1 == own.$1 && plugin.$2 <= own.$2;
}

(int, int)? _parseApiVersion(String value) {
  final parts = value.trim().split('.');
  if (parts.length < 2) return null;
  final major = int.tryParse(parts[0]);
  final minor = int.tryParse(parts[1]);
  if (major == null || minor == null) return null;
  return (major, minor);
}

/// Reason why a plugin is not usable right now.
enum PluginHealth { ok, disabled, degraded, incompatible, unsigned }

/// Field type of one entry of a plugin's `configSchema`.
enum PluginConfigFieldType { text, number, boolean, select, unknown }

/// One field parsed out of a plugin's `configSchema` (a small JSON-Schema
/// subset: `type`, `title`, `description`, `default`, `enum`, `required`).
class PluginConfigField {
  const PluginConfigField({
    required this.key,
    this.title,
    this.description,
    this.type = PluginConfigFieldType.unknown,
    this.required = false,
    this.defaultValue,
    this.options = const <String>[],
  });

  final String key;
  final String? title;
  final String? description;
  final PluginConfigFieldType type;
  final bool required;
  final Object? defaultValue;
  final List<String> options;

  /// Label shown in the configuration sheet.
  String get label => (title != null && title!.isNotEmpty) ? title! : key;

  static PluginConfigField? tryParse(String key, Object? raw) {
    if (raw is! Map) return null;
    final json = Json.map(raw);
    final type = _typeFrom(json['type']);
    final rawEnum = json['enum'];
    return PluginConfigField(
      key: key,
      title: Json.stringOrNull(json['title']),
      description: Json.stringOrNull(json['description']),
      type: type,
      required: Json.bool_(json['required']),
      defaultValue: json['default'],
      options: rawEnum is List
          ? rawEnum.map((item) => item.toString()).toList(growable: false)
          : const <String>[],
    );
  }

  static PluginConfigFieldType _typeFrom(Object? value) {
    switch (value) {
      case 'string':
        return PluginConfigFieldType.text;
      case 'integer':
      case 'number':
        return PluginConfigFieldType.number;
      case 'boolean':
        return PluginConfigFieldType.boolean;
      case 'array':
        return PluginConfigFieldType.select;
      default:
        return PluginConfigFieldType.unknown;
    }
  }

  /// Coerces a value coming from a text field into the declared JSON type.
  Object? coerce(String raw) {
    final value = raw.trim();
    switch (type) {
      case PluginConfigFieldType.number:
        return num.tryParse(value) ?? value;
      case PluginConfigFieldType.boolean:
        return Json.boolOrNull(value) ?? false;
      case PluginConfigFieldType.text:
      case PluginConfigFieldType.select:
      case PluginConfigFieldType.unknown:
        return value;
    }
  }
}

/// A source plugin as exposed by `GET /plugins` (`docs/CONTRACTS.md` §1.8).
class PluginInfo {
  const PluginInfo({
    this.id = '',
    this.name = '',
    this.version = '',
    this.author = '',
    this.description = '',
    this.sourceUrl,
    this.legalNote,
    this.apiVersion = '',
    this.runtime = PluginRuntime.wasm,
    this.entry = '',
    this.integrityHash = '',
    this.allowedDomains = const <String>[],
    this.permissions = const <String>[],
    this.languages = const <String>[],
    this.contentTypes = const <String>[],
    this.configSchema = const <String, dynamic>{},
    this.enabled = false,
    this.degraded = false,
    this.lastError,
    this.installedAtRaw,
    this.installedAt,
    this.builtIn = false,
    this.hasUpdate = false,
  });

  final String id;
  final String name;
  final String version;
  final String author;
  final String description;

  /// Displayed to the user; https only per the manifest contract.
  final String? sourceUrl;

  /// The plugin author's own legal disclaimer; always shown, never editable.
  final String? legalNote;

  final String apiVersion;
  final PluginRuntime runtime;
  final String entry;
  final String integrityHash;
  final List<String> allowedDomains;
  final List<String> permissions;
  final List<String> languages;
  final List<String> contentTypes;

  /// Raw JSON schema of the plugin configuration.
  final Map<String, dynamic> configSchema;

  final bool enabled;

  /// The host killed or disabled the plugin (resource limit, repeated crash).
  final bool degraded;

  final String? lastError;
  final String? installedAtRaw;
  final DateTime? installedAt;

  /// Shipped with the backend; cannot be deleted from the client.
  final bool builtIn;

  /// A newer version is available in the registry.
  final bool hasUpdate;

  /// Effective state, derived once so every screen agrees.
  PluginHealth get health {
    if (!isPluginApiVersionCompatible(apiVersion) && apiVersion.isNotEmpty) {
      return PluginHealth.incompatible;
    }
    if (degraded) return PluginHealth.degraded;
    if (!enabled) return PluginHealth.disabled;
    if (integrityHash.isEmpty) return PluginHealth.unsigned;
    return PluginHealth.ok;
  }

  bool get isCompatible =>
      apiVersion.isEmpty || isPluginApiVersionCompatible(apiVersion);

  /// Parsed `configSchema.properties`, in declaration order where possible.
  List<PluginConfigField> get configFields {
    final properties = Json.map(configSchema['properties']);
    if (properties.isEmpty) return const <PluginConfigField>[];
    final required = configSchema['required'];
    final requiredKeys = required is List
        ? required.map((item) => item.toString()).toSet()
        : const <String>{};
    final out = <PluginConfigField>[];
    properties.forEach((key, value) {
      final field = PluginConfigField.tryParse(key, value);
      if (field == null) return;
      out.add(
        field.required || requiredKeys.contains(key)
            ? PluginConfigField(
                key: field.key,
                title: field.title,
                description: field.description,
                type: field.type,
                required: true,
                defaultValue: field.defaultValue,
                options: field.options,
              )
            : field,
      );
    });
    return out;
  }

  bool get hasConfig => configFields.isNotEmpty;

  factory PluginInfo.fromJson(Map<String, dynamic> json) {
    final manifest = Json.map(json['manifest']);
    final rawInstalled = json['installed_at'];
    // A registry row may nest the manifest under `manifest`; both shapes are
    // accepted so the same model serves `GET /plugins` and `GET /plugins/{id}`.
    String pick(String key, [String fallback = '']) {
      final value = json[key];
      if (value != null) return Json.string(value, fallback: fallback);
      return Json.string(manifest[key], fallback: fallback);
    }

    Object? pickRaw(String key) => json[key] ?? manifest[key];

    return PluginInfo(
      id: pick('id'),
      name: pick('name'),
      version: pick('version'),
      author: pick('author'),
      description: pick('description'),
      sourceUrl:
          Json.stringOrNull(pickRaw('sourceUrl') ?? pickRaw('source_url')),
      legalNote: Json.stringOrNull(
        pickRaw('legalNote') ?? pickRaw('legal_note') ?? json['legal_note'],
      ),
      apiVersion: pick('apiVersion', pick('api_version')),
      runtime: PluginRuntime.fromWire(pickRaw('runtime')),
      entry: pick('entry'),
      integrityHash: pick('integrityHash', pick('integrity_hash')),
      allowedDomains: Json.stringList(
        pickRaw('allowedDomains') ?? pickRaw('allowed_domains'),
      ),
      permissions: Json.stringList(pickRaw('permissions')),
      languages: Json.stringList(pickRaw('languages')),
      contentTypes: Json.stringList(
        pickRaw('contentTypes') ?? pickRaw('content_types'),
      ),
      configSchema: Json.map(
        pickRaw('configSchema') ?? pickRaw('config_schema'),
      ),
      enabled: Json.bool_(json['enabled']),
      degraded: Json.bool_(json['degraded']),
      lastError: Json.stringOrNull(json['last_error'] ?? json['error']),
      installedAtRaw: Json.stringOrNull(rawInstalled),
      installedAt: Json.date(rawInstalled),
      builtIn: Json.bool_(json['built_in'] ?? json['builtin']),
      hasUpdate: Json.bool_(json['has_update']),
    );
  }

  /// Flat registry shape. The manifest is re-emitted so a round trip preserves
  /// it even though the model keeps the fields it understands.
  Map<String, dynamic> toJson() => <String, dynamic>{
        'id': id,
        'name': name,
        'version': version,
        'author': author,
        'description': description,
        'sourceUrl': sourceUrl,
        'legalNote': legalNote,
        'apiVersion': apiVersion,
        'runtime': runtime.wire,
        'entry': entry,
        'integrityHash': integrityHash,
        'allowedDomains': allowedDomains,
        'permissions': permissions,
        'languages': languages,
        'contentTypes': contentTypes,
        'configSchema': configSchema,
        'enabled': enabled,
        'degraded': degraded,
        'last_error': lastError,
        'installed_at': installedAtRaw ?? Json.dateToIso(installedAt),
        'built_in': builtIn,
        'has_update': hasUpdate,
      };

  PluginInfo copyWith({
    String? id,
    String? name,
    String? version,
    String? author,
    String? description,
    String? sourceUrl,
    String? legalNote,
    String? apiVersion,
    PluginRuntime? runtime,
    String? entry,
    String? integrityHash,
    List<String>? allowedDomains,
    List<String>? permissions,
    List<String>? languages,
    List<String>? contentTypes,
    Map<String, dynamic>? configSchema,
    bool? enabled,
    bool? degraded,
    String? lastError,
    String? installedAtRaw,
    DateTime? installedAt,
    bool? builtIn,
    bool? hasUpdate,
  }) =>
      PluginInfo(
        id: id ?? this.id,
        name: name ?? this.name,
        version: version ?? this.version,
        author: author ?? this.author,
        description: description ?? this.description,
        sourceUrl: sourceUrl ?? this.sourceUrl,
        legalNote: legalNote ?? this.legalNote,
        apiVersion: apiVersion ?? this.apiVersion,
        runtime: runtime ?? this.runtime,
        entry: entry ?? this.entry,
        integrityHash: integrityHash ?? this.integrityHash,
        allowedDomains: allowedDomains ?? this.allowedDomains,
        permissions: permissions ?? this.permissions,
        languages: languages ?? this.languages,
        contentTypes: contentTypes ?? this.contentTypes,
        configSchema: configSchema ?? this.configSchema,
        enabled: enabled ?? this.enabled,
        degraded: degraded ?? this.degraded,
        lastError: lastError ?? this.lastError,
        installedAtRaw: installedAtRaw ?? this.installedAtRaw,
        installedAt: installedAt ?? this.installedAt,
        builtIn: builtIn ?? this.builtIn,
        hasUpdate: hasUpdate ?? this.hasUpdate,
      );

  @override
  bool operator ==(Object other) =>
      identical(this, other) ||
      other is PluginInfo &&
          other.id == id &&
          other.name == name &&
          other.version == version &&
          other.author == author &&
          other.description == description &&
          other.sourceUrl == sourceUrl &&
          other.legalNote == legalNote &&
          other.apiVersion == apiVersion &&
          other.runtime == runtime &&
          other.entry == entry &&
          other.integrityHash == integrityHash &&
          other.enabled == enabled &&
          other.degraded == degraded &&
          other.lastError == lastError &&
          other.installedAtRaw == installedAtRaw &&
          other.builtIn == builtIn &&
          other.hasUpdate == hasUpdate;

  @override
  int get hashCode => Object.hash(
        id,
        name,
        version,
        author,
        description,
        sourceUrl,
        legalNote,
        apiVersion,
        runtime,
        entry,
        integrityHash,
        enabled,
        degraded,
        lastError,
        installedAtRaw,
        builtIn,
        hasUpdate,
      );

  @override
  String toString() =>
      'PluginInfo($id, $name v$version, api $apiVersion, enabled: $enabled, '
      'degraded: $degraded)';
}

/// One row of `GET /plugins/{id}/audit`.
class PluginAuditEntry {
  const PluginAuditEntry({
    this.atRaw,
    this.at,
    this.level = 'info',
    this.method,
    this.message = '',
    this.url,
    this.code,
    this.durationMs,
  });

  final String? atRaw;
  final DateTime? at;
  final String level;
  final String? method;
  final String message;

  /// Target URL of a `host.fetch` call, already redacted by the backend.
  final String? url;
  final String? code;
  final int? durationMs;

  bool get isError => level.toLowerCase() == 'error';
  bool get isWarning => level.toLowerCase() == 'warn' || level.toLowerCase() == 'warning';

  factory PluginAuditEntry.fromJson(Map<String, dynamic> json) {
    final rawAt = json['at'] ?? json['timestamp'];
    return PluginAuditEntry(
      atRaw: Json.stringOrNull(rawAt),
      at: Json.date(rawAt),
      level: Json.string(json['level'], fallback: 'info'),
      method: Json.stringOrNull(json['method']),
      message: Json.string(json['message'] ?? json['msg']),
      url: Json.stringOrNull(json['url']),
      code: Json.stringOrNull(json['code']),
      durationMs: Json.asInt(json['duration_ms']),
    );
  }

  Map<String, dynamic> toJson() => <String, dynamic>{
        'at': atRaw ?? Json.dateToIso(at),
        'level': level,
        'method': method,
        'message': message,
        'url': url,
        'code': code,
        'duration_ms': durationMs,
      };

  @override
  String toString() => 'PluginAuditEntry($level, $message)';
}

/// Outcome of `POST /plugins/{id}/check`.
class PluginCheckResult {
  const PluginCheckResult({
    this.healthy = false,
    this.latencyMs,
    this.error,
    this.degraded = false,
  });

  final bool healthy;
  final int? latencyMs;
  final String? error;
  final bool degraded;

  factory PluginCheckResult.fromJson(Map<String, dynamic> json) =>
      PluginCheckResult(
        healthy: Json.bool_(json['healthy']),
        latencyMs: Json.asInt(json['latency_ms']),
        error: Json.stringOrNull(json['error']),
        degraded: Json.bool_(json['degraded']),
      );
}
