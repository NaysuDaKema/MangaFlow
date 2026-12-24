import 'dart:convert';

import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/network/endpoints.dart';
import 'package:mangaflow/core/utils/json_utils.dart';
import 'package:mangaflow/data/models/models.dart';

/// Plugin registry and lifecycle (`docs/CONTRACTS.md` §1.8).
///
/// Plugins run **only on the backend** (D-02); this repository is pure UI
/// plumbing around the registry API and never executes plugin code.
class PluginsRepository {
  PluginsRepository(this._api);

  final ApiClient _api;

  /// `GET /plugins`.
  Future<List<PluginInfo>> list() async {
    final json = await _api.getJson(Endpoints.plugins);
    final raw = json['items'] ?? json['plugins'];
    return Json.mapList(raw ?? json, PluginInfo.fromJson);
  }

  /// `GET /plugins/{id}` — card, manifest and the tail of the audit log.
  Future<PluginInfo> detail(String pluginId) async {
    final json = await _api.getJson(Endpoints.plugin(pluginId));
    return PluginInfo.fromJson(json);
  }

  /// `POST /plugins/install` (`multipart/form-data`: manifest + module).
  ///
  /// The backend verifies `integrityHash` against the uploaded module and
  /// answers `409 integrity_mismatch` when they disagree — that failure is
  /// surfaced verbatim, because silently installing a tampered plugin would be
  /// the worst possible outcome here.
  Future<PluginInfo> install({
    required List<int> manifestBytes,
    required List<int> moduleBytes,
    required String moduleFileName,
  }) async {
    final json = await _api.postMultipart(
      Endpoints.pluginsInstall,
      files: <String, ({List<int> bytes, String filename})>{
        'manifest': (bytes: manifestBytes, filename: 'manifest.json'),
        'module': (bytes: moduleBytes, filename: moduleFileName),
      },
    );
    return PluginInfo.fromJson(json);
  }

  /// `POST /plugins/{id}/enable` | `/disable`.
  Future<PluginInfo> setEnabled(String pluginId, bool enabled) async {
    final json = await _api.postJson(
      enabled ? Endpoints.pluginEnable(pluginId) : Endpoints.pluginDisable(pluginId),
      body: <String, dynamic>{'enabled': enabled},
    );
    return json.isEmpty
        ? PluginInfo(id: pluginId, enabled: enabled)
        : PluginInfo.fromJson(json);
  }

  /// `POST /plugins/{id}/update` — hash-checked in-place upgrade.
  Future<PluginInfo> update(String pluginId) async {
    final json = await _api.postJson(
      Endpoints.pluginUpdate(pluginId),
      body: const <String, dynamic>{},
    );
    return PluginInfo.fromJson(json);
  }

  /// `DELETE /plugins/{id}`.
  Future<void> remove(String pluginId) async {
    await _api.deleteJson(Endpoints.plugin(pluginId));
  }

  /// `POST /plugins/{id}/config` — the object is validated against the plugin's
  /// own `configSchema` by the host, not by the client.
  Future<PluginInfo> configure(
    String pluginId,
    Map<String, dynamic> config,
  ) async {
    final json = await _api.postJson(
      Endpoints.pluginConfig(pluginId),
      body: <String, dynamic>{'config': config},
    );
    return PluginInfo.fromJson(json);
  }

  /// `GET /plugins/{id}/audit` — calls, network access and errors.
  Future<List<PluginAuditEntry>> audit(String pluginId) async {
    final json = await _api.getJson(
      Endpoints.pluginAudit(pluginId),
      query: <String, dynamic>{'page_size': 200},
    );
    final raw = json['items'] ?? json['entries'] ?? json['audit'];
    return Json.mapList(raw ?? json, PluginAuditEntry.fromJson);
  }

  /// `POST /plugins/{id}/check` — health probe.
  Future<PluginCheckResult> check(String pluginId) async {
    final json = await _api.postJson(Endpoints.pluginCheck(pluginId));
    return PluginCheckResult.fromJson(json);
  }

  /// `POST /plugins/reload` — re-read the plugins directory.
  Future<List<PluginInfo>> reload() async {
    final json = await _api.postJson(Endpoints.pluginsReload);
    final raw = json['items'] ?? json['plugins'];
    if (raw == null) return list();
    return Json.mapList(raw, PluginInfo.fromJson);
  }
}

/// Raised by the install sheet before a request is made, when the manifest is
/// locally invalid. Keeps the message localisable and the checks in one place.
class PluginManifestException implements Exception {
  const PluginManifestException(this.message);

  final String message;

  @override
  String toString() => 'PluginManifestException($message)';
}

/// Parses and validates an uploaded `manifest.json` on the client
/// (`docs/CONTRACTS.md` §4.1). The backend repeats every check — this is a
/// courtesy that turns a round trip into an inline error.
PluginInfo parsePluginManifest(String manifestJson, {String? moduleFileName}) {
  final Object? decoded;
  try {
    decoded = jsonDecode(manifestJson);
  } on FormatException catch (error) {
    throw PluginManifestException(
      'manifest.json не является корректным JSON: ${error.message}',
    );
  }
  final json = Json.map(decoded);
  if (json.isEmpty) {
    throw const PluginManifestException('manifest.json пуст или не является объектом.');
  }

  final apiVersion = Json.string(json['apiVersion'] ?? json['api_version']);
  if (apiVersion.isNotEmpty && !isPluginApiVersionCompatible(apiVersion)) {
    throw PluginManifestException(
      'apiVersion "$apiVersion" несовместим с хостом $supportedPluginApiVersion.',
    );
  }

  final entry = Json.string(json['entry']);
  final effectiveModule = moduleFileName ?? entry;
  if (effectiveModule.isNotEmpty) {
    final isWasm = effectiveModule.toLowerCase().endsWith('.wasm');
    final isJs = effectiveModule.toLowerCase().endsWith('.js');
    if (!isWasm && !isJs) {
      throw PluginManifestException(
        'Модуль плагина должен быть .wasm или .js (получено "$effectiveModule").',
      );
    }
  }

  final info = PluginInfo.fromJson(json);
  if (info.id.isEmpty) {
    throw const PluginManifestException('В манифесте не указан id плагина.');
  }
  if (info.integrityHash.isEmpty) {
    throw const PluginManifestException(
      'В манифесте отсутствует integrityHash — установка без проверки хэша запрещена.',
    );
  }
  if (info.allowedDomains.isEmpty) {
    throw const PluginManifestException(
      'allowedDomains пуст: плагин без разрешённых доменов установить нельзя.',
    );
  }
  return info;
}
