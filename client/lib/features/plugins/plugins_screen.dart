import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/theme/app_colors.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/data/repositories/plugins_repository.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';
import 'package:mangaflow/widgets/empty_view.dart';
import 'package:mangaflow/widgets/error_view.dart';
import 'package:mangaflow/widgets/shimmer.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:url_launcher/url_launcher.dart';

/// `/plugins` — plugin registry UI (`docs/CONTRACTS.md` §1.8, §4.1).
///
/// Complements the v1 `/sources` screen ("рядом", not instead of): a source row
/// is the *runtime* view, this one is the *registry* view with the manifest,
/// integrity hash, sandbox limits and the audit log.
class PluginsScreen extends ConsumerStatefulWidget {
  const PluginsScreen({super.key});

  @override
  ConsumerState<PluginsScreen> createState() => _PluginsScreenState();
}

class _PluginsScreenState extends ConsumerState<PluginsScreen> {
  static const String _bannerKey = 'mangaflow.pluginsWarning.dismissed';

  List<PluginInfo> _plugins = const <PluginInfo>[];
  final Set<String> _busy = <String>{};
  final Map<String, PluginCheckResult> _checks = <String, PluginCheckResult>{};

  bool _loading = true;
  String? _error;
  bool _bannerDismissed = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      unawaited(_loadBanner());
      unawaited(_load());
    });
  }

  @override
  Widget build(BuildContext context) {
    final l10n = AppLocalizations.of(context);
    return Scaffold(
      appBar: AppBar(
        title: Text(l10n.pluginsTitle),
        actions: <Widget>[
          IconButton(
            icon: const Icon(Icons.add_box_outlined),
            tooltip: l10n.pluginsInstall,
            onPressed: _busy.isEmpty ? () => unawaited(_openInstall()) : null,
          ),
          IconButton(
            icon: const Icon(Icons.refresh),
            tooltip: l10n.pluginsReload,
            onPressed: _loading ? null : () => unawaited(_load(reload: true)),
          ),
        ],
      ),
      body: _body(l10n),
    );
  }

  Widget _body(AppLocalizations l10n) {
    if (_loading && _plugins.isEmpty) {
      return const ListSkeleton(itemHeight: 150);
    }
    if (_error != null && _plugins.isEmpty) {
      return ErrorView(
        message: _error!,
        onRetry: () => unawaited(_load()),
        retryLabel: l10n.actionRetry,
      );
    }
    return ListView(
      padding: const EdgeInsets.fromLTRB(14, 12, 14, 28),
      children: <Widget>[
        if (!_bannerDismissed) _legalBanner(l10n),
        if (_plugins.isEmpty)
          SizedBox(
            height: 320,
            child: EmptyView(
              title: l10n.pluginsEmpty,
              subtitle: l10n.pluginsEmptySubtitle,
              icon: Icons.extension_outlined,
              action: FilledButton.icon(
                onPressed: () => unawaited(_openInstall()),
                icon: const Icon(Icons.add_box_outlined, size: 18),
                label: Text(l10n.pluginsInstall),
              ),
            ),
          )
        else
          for (final plugin in _plugins) _pluginCard(l10n, plugin),
      ],
    );
  }

  /// Stronger than the v1 sources banner on purpose: the user is installing
  /// third-party code that fetches content from third-party sites.
  Widget _legalBanner(AppLocalizations l10n) {
    return Card(
      color: AppColors.surfaceAlt,
      margin: const EdgeInsets.only(bottom: 14),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(14, 12, 8, 8),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              children: <Widget>[
                const Icon(Icons.gavel_outlined, color: AppColors.accent),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    l10n.pluginsLegalTitle,
                    style: const TextStyle(
                      fontWeight: FontWeight.w700,
                      fontSize: 14,
                    ),
                  ),
                ),
                IconButton(
                  icon: const Icon(Icons.close),
                  tooltip: l10n.actionClose,
                  onPressed: () => unawaited(_dismissBanner()),
                ),
              ],
            ),
            Padding(
              padding: const EdgeInsets.only(right: 8),
              child: Text(
                l10n.pluginsLegalBody,
                style: const TextStyle(color: AppColors.textMuted, fontSize: 12),
              ),
            ),
            Align(
              alignment: Alignment.centerRight,
              child: TextButton(
                onPressed: () => unawaited(_showLegal(l10n)),
                child: Text(l10n.pluginsLegalMore),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _pluginCard(AppLocalizations l10n, PluginInfo plugin) {
    final busy = _busy.contains(plugin.id);
    final check = _checks[plugin.id];
    return Card(
      margin: const EdgeInsets.only(bottom: 12),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(14, 10, 8, 12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              children: <Widget>[
                Expanded(
                  child: Text(
                    plugin.name.isEmpty ? plugin.id : plugin.name,
                    style: const TextStyle(
                      fontWeight: FontWeight.w700,
                      fontSize: 15,
                    ),
                  ),
                ),
                Switch(
                  value: plugin.enabled,
                  onChanged: busy || plugin.builtIn
                      ? null
                      : (bool value) => unawaited(_setEnabled(plugin, value)),
                ),
              ],
            ),
            Text(
              l10n.pluginsVersionLine(
                plugin.version.isEmpty ? '—' : plugin.version,
                plugin.author.isEmpty ? l10n.labelUnknown : plugin.author,
              ),
              style: const TextStyle(color: AppColors.textMuted, fontSize: 12),
            ),
            const SizedBox(height: 4),
            Wrap(
              spacing: 6,
              runSpacing: 6,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: <Widget>[
                _healthChip(l10n, plugin),
                Chip(
                  visualDensity: VisualDensity.compact,
                  label: Text(
                    l10n.pluginsApiVersion(
                      plugin.apiVersion.isEmpty ? '—' : plugin.apiVersion,
                    ),
                    style: const TextStyle(fontSize: 11),
                  ),
                ),
                Chip(
                  visualDensity: VisualDensity.compact,
                  label: Text(
                    plugin.runtime.wire,
                    style: const TextStyle(fontSize: 11),
                  ),
                ),
                if (plugin.builtIn)
                  Chip(
                    visualDensity: VisualDensity.compact,
                    label: Text(
                      l10n.pluginsBuiltIn,
                      style: const TextStyle(fontSize: 11),
                    ),
                  ),
                if (check != null)
                  Chip(
                    visualDensity: VisualDensity.compact,
                    avatar: Icon(
                      check.healthy
                          ? Icons.check_circle_outline
                          : Icons.error_outline,
                      size: 14,
                      color:
                          check.healthy ? AppColors.success : AppColors.danger,
                    ),
                    label: Text(
                      check.healthy
                          ? l10n.pluginsHealthy
                          : l10n.pluginsUnhealthy,
                      style: const TextStyle(fontSize: 11),
                    ),
                  ),
              ],
            ),
            if (plugin.description.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: 6, right: 6),
                child: Text(
                  plugin.description,
                  maxLines: 3,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(fontSize: 12),
                ),
              ),
            if (plugin.lastError != null && plugin.lastError!.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: 6, right: 6),
                child: Text(
                  l10n.pluginsLastError(plugin.lastError!),
                  style: const TextStyle(color: AppColors.danger, fontSize: 11),
                ),
              ),
            if (plugin.sourceUrl != null && plugin.sourceUrl!.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: 6),
                child: InkWell(
                  onTap: () => unawaited(_openSource(plugin.sourceUrl!)),
                  child: Padding(
                    padding: const EdgeInsets.symmetric(vertical: 8),
                    child: Row(
                      children: <Widget>[
                        const Icon(Icons.link, size: 14, color: AppColors.accent),
                        const SizedBox(width: 6),
                        Expanded(
                          child: Text(
                            plugin.sourceUrl!,
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: const TextStyle(
                              color: AppColors.accent,
                              fontSize: 12,
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
              ),
            if (plugin.allowedDomains.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: 2, right: 6),
                child: Text(
                  l10n.pluginsAllowedDomains(
                    plugin.allowedDomains.take(4).join(', '),
                  ),
                  style: const TextStyle(
                    color: AppColors.textMuted,
                    fontSize: 11,
                  ),
                ),
              ),
            if (plugin.legalNote != null && plugin.legalNote!.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: 6, right: 6),
                child: Text(
                  plugin.legalNote!,
                  style: const TextStyle(
                    color: AppColors.textMuted,
                    fontSize: 11,
                    fontStyle: FontStyle.italic,
                  ),
                ),
              ),
            const Divider(height: 20),
            Wrap(
              spacing: 4,
              runSpacing: 4,
              children: <Widget>[
                _action(
                  l10n.pluginsAudit,
                  Icons.receipt_long_outlined,
                  busy ? null : () => unawaited(_showAudit(plugin)),
                ),
                if (plugin.hasConfig)
                  _action(
                    l10n.pluginsConfig,
                    Icons.tune,
                    busy ? null : () => unawaited(_openConfig(plugin)),
                  ),
                _action(
                  l10n.pluginsCheck,
                  Icons.wifi_tethering,
                  busy ? null : () => unawaited(_check(plugin)),
                ),
                if (plugin.hasUpdate)
                  _action(
                    l10n.pluginsUpdate,
                    Icons.system_update_alt,
                    busy ? null : () => unawaited(_update(plugin)),
                  ),
                if (!plugin.builtIn)
                  _action(
                    l10n.actionDelete,
                    Icons.delete_outline,
                    busy ? null : () => unawaited(_remove(plugin)),
                    danger: true,
                  ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  /// 48 dp minimum touch target for every action (D-15).
  Widget _action(
    String label,
    IconData icon,
    VoidCallback? onPressed, {
    bool danger = false,
  }) {
    return ConstrainedBox(
      constraints: const BoxConstraints(minWidth: 48, minHeight: 48),
      child: TextButton.icon(
        onPressed: onPressed,
        style: danger ? TextButton.styleFrom(foregroundColor: AppColors.danger) : null,
        icon: Icon(icon, size: 16),
        label: Text(label),
      ),
    );
  }

  Widget _healthChip(AppLocalizations l10n, PluginInfo plugin) {
    late final Color color;
    late final String label;
    switch (plugin.health) {
      case PluginHealth.ok:
        color = AppColors.success;
        label = l10n.pluginsHealthOk;
      case PluginHealth.disabled:
        color = AppColors.textMuted;
        label = l10n.pluginsHealthDisabled;
      case PluginHealth.degraded:
        color = AppColors.danger;
        label = l10n.pluginsDegraded;
      case PluginHealth.incompatible:
        color = AppColors.danger;
        label = l10n.pluginsIncompatible(plugin.apiVersion);
      case PluginHealth.unsigned:
        color = AppColors.danger;
        label = l10n.pluginsUnsigned;
    }
    return Chip(
      visualDensity: VisualDensity.compact,
      avatar: Icon(Icons.circle, size: 10, color: color),
      label: Text(label, style: const TextStyle(fontSize: 11)),
    );
  }

  // --------------------------------------------------------------------- data

  Future<void> _loadBanner() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final dismissed = prefs.getBool(_bannerKey) ?? false;
      if (!mounted) return;
      setState(() => _bannerDismissed = dismissed);
    } catch (_) {
      // Best effort.
    }
  }

  Future<void> _dismissBanner() async {
    setState(() => _bannerDismissed = true);
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setBool(_bannerKey, true);
    } catch (_) {
      // Ignored.
    }
  }

  Future<void> _showLegal(AppLocalizations l10n) async {
    await showDialog<void>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text(l10n.pluginsLegalTitle),
        content: SingleChildScrollView(child: Text(l10n.pluginsLegalBody)),
        actions: <Widget>[
          TextButton(
            onPressed: () {
              Navigator.of(dialogContext).pop();
              unawaited(_dismissBanner());
            },
            child: Text(l10n.pluginsLegalAccept),
          ),
        ],
      ),
    );
  }

  Future<void> _load({bool reload = false}) async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final repository = ref.read(pluginsRepositoryProvider);
      final list = reload ? await repository.reload() : await repository.list();
      if (!mounted) return;
      setState(() {
        _plugins = list;
        _loading = false;
      });
      if (reload) _snack(AppLocalizations.of(context).pluginsReloaded(list.length));
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() {
        _error = error.message;
        _loading = false;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _error = AppLocalizations.of(context).labelError;
        _loading = false;
      });
    }
  }

  Future<void> _setEnabled(PluginInfo plugin, bool enabled) async {
    setState(() => _busy.add(plugin.id));
    try {
      final updated =
          await ref.read(pluginsRepositoryProvider).setEnabled(plugin.id, enabled);
      if (!mounted) return;
      setState(() {
        _busy.remove(plugin.id);
        _plugins = <PluginInfo>[
          for (final item in _plugins)
            if (item.id == plugin.id) _merge(plugin, updated) else item,
        ];
      });
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() => _busy.remove(plugin.id));
      _snack(_pluginError(error));
    } catch (_) {
      if (!mounted) return;
      setState(() => _busy.remove(plugin.id));
    }
  }

  Future<void> _update(PluginInfo plugin) async {
    setState(() => _busy.add(plugin.id));
    try {
      final updated = await ref.read(pluginsRepositoryProvider).update(plugin.id);
      if (!mounted) return;
      setState(() {
        _busy.remove(plugin.id);
        _plugins = <PluginInfo>[
          for (final item in _plugins)
            if (item.id == plugin.id) _merge(plugin, updated) else item,
        ];
      });
      _snack(AppLocalizations.of(context).pluginsUpdated(plugin.name));
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() => _busy.remove(plugin.id));
      _snack(_pluginError(error));
    } catch (_) {
      if (!mounted) return;
      setState(() => _busy.remove(plugin.id));
    }
  }

  Future<void> _remove(PluginInfo plugin) async {
    final l10n = AppLocalizations.of(context);
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text(l10n.actionDelete),
        content: Text(l10n.pluginsDeleteConfirm(plugin.name)),
        actions: <Widget>[
          TextButton(
            onPressed: () => Navigator.of(dialogContext).pop(false),
            child: Text(l10n.actionCancel),
          ),
          FilledButton(
            onPressed: () => Navigator.of(dialogContext).pop(true),
            child: Text(l10n.actionDelete),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;

    setState(() => _busy.add(plugin.id));
    try {
      await ref.read(pluginsRepositoryProvider).remove(plugin.id);
      if (!mounted) return;
      setState(() {
        _busy.remove(plugin.id);
        _plugins = _plugins
            .where((item) => item.id != plugin.id)
            .toList(growable: false);
      });
      _snack(l10n.pluginsDeleted);
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() => _busy.remove(plugin.id));
      _snack(_pluginError(error));
    } catch (_) {
      if (!mounted) return;
      setState(() => _busy.remove(plugin.id));
    }
  }

  Future<void> _check(PluginInfo plugin) async {
    setState(() => _busy.add(plugin.id));
    try {
      final result = await ref.read(pluginsRepositoryProvider).check(plugin.id);
      if (!mounted) return;
      setState(() {
        _busy.remove(plugin.id);
        _checks[plugin.id] = result;
      });
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() => _busy.remove(plugin.id));
      _snack(_pluginError(error));
    } catch (_) {
      if (!mounted) return;
      setState(() => _busy.remove(plugin.id));
    }
  }

  Future<void> _openSource(String url) async {
    final uri = Uri.tryParse(url);
    if (uri == null) return;
    try {
      await launchUrl(uri, mode: LaunchMode.externalApplication);
    } catch (_) {
      if (!mounted) return;
      _snack(AppLocalizations.of(context).pluginsLinkFailed);
    }
  }

  Future<void> _showAudit(PluginInfo plugin) async {
    final l10n = AppLocalizations.of(context);
    await showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      builder: (sheetContext) => DraggableScrollableSheet(
        expand: false,
        initialChildSize: 0.7,
        builder: (context, controller) => _AuditSheet(
          plugin: plugin,
          controller: controller,
          title: l10n.pluginsAudit,
          emptyLabel: l10n.pluginsAuditEmpty,
          errorLabel: l10n.labelError,
          retryLabel: l10n.actionRetry,
          onLoad: () => ref.read(pluginsRepositoryProvider).audit(plugin.id),
        ),
      ),
    );
  }

  Future<void> _openConfig(PluginInfo plugin) async {
    final l10n = AppLocalizations.of(context);
    final saved = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      builder: (sheetContext) => Padding(
        padding: EdgeInsets.only(
          bottom: MediaQuery.viewInsetsOf(sheetContext).bottom,
        ),
        child: _ConfigSheet(
          plugin: plugin,
          onSave: (Map<String, dynamic> config) =>
              ref.read(pluginsRepositoryProvider).configure(plugin.id, config),
        ),
      ),
    );
    if (saved == true && mounted) _snack(l10n.pluginsConfigSaved);
  }

  Future<void> _openInstall() async {
    // Captured before the first `await` so no `BuildContext` is used across an
    // async gap.
    final l10n = AppLocalizations.of(context);
    final installed = await showModalBottomSheet<PluginInfo>(
      context: context,
      isScrollControlled: true,
      builder: (sheetContext) => Padding(
        padding: EdgeInsets.only(
          bottom: MediaQuery.viewInsetsOf(sheetContext).bottom,
        ),
        child: _InstallSheet(
          onInstall: ({
            required String manifestPath,
            required String modulePath,
          }) async {
            final manifestFile = File(manifestPath.trim());
            final moduleFile = File(modulePath.trim());
            if (!await manifestFile.exists()) {
              throw PluginManifestException(
                l10n.pluginsFileMissing(manifestPath),
              );
            }
            if (!await moduleFile.exists()) {
              throw PluginManifestException(
                l10n.pluginsFileMissing(modulePath),
              );
            }
            final manifestText = await manifestFile.readAsString();
            parsePluginManifest(
              manifestText,
              moduleFileName: modulePath.trim(),
            );
            return ref.read(pluginsRepositoryProvider).install(
                  manifestBytes: await manifestFile.readAsBytes(),
                  moduleBytes: await moduleFile.readAsBytes(),
                  moduleFileName:
                      modulePath.trim().split(RegExp(r'[\\/]')).last,
                );
          },
        ),
      ),
    );
    if (installed != null && mounted) {
      setState(() {
        _plugins = <PluginInfo>[
          for (final item in _plugins)
            if (item.id != installed.id) item,
          installed,
        ];
      });
      _snack(l10n.pluginsInstalled(installed.name));
    }
  }

  /// Keeps the fields the server echo may not carry (manifest details).
  PluginInfo _merge(PluginInfo current, PluginInfo updated) => updated.copyWith(
        name: updated.name.isEmpty ? current.name : updated.name,
        version: updated.version.isEmpty ? current.version : updated.version,
        author: updated.author.isEmpty ? current.author : updated.author,
        description:
            updated.description.isEmpty ? current.description : updated.description,
        apiVersion:
            updated.apiVersion.isEmpty ? current.apiVersion : updated.apiVersion,
        sourceUrl: updated.sourceUrl ?? current.sourceUrl,
        legalNote: updated.legalNote ?? current.legalNote,
        integrityHash: updated.integrityHash.isEmpty
            ? current.integrityHash
            : updated.integrityHash,
        allowedDomains: updated.allowedDomains.isEmpty
            ? current.allowedDomains
            : updated.allowedDomains,
        permissions:
            updated.permissions.isEmpty ? current.permissions : updated.permissions,
        configSchema: updated.configSchema.isEmpty
            ? current.configSchema
            : updated.configSchema,
        builtIn: current.builtIn,
      );

  /// Turns the backend's refusal codes into something actionable (D-16 asks for
  /// a comprehensible error, not a bare status).
  String _pluginError(ApiException error) {
    final detail = (error.detail ?? '').toLowerCase();
    final l10n = AppLocalizations.of(context);
    if (detail.contains('integrity')) return l10n.pluginsErrorIntegrity;
    if (detail.contains('version_mismatch')) return l10n.pluginsErrorApiVersion;
    if (detail.contains('sandbox_unavailable')) return l10n.pluginsErrorSandbox;
    return error.message;
  }

  void _snack(String message) {
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(message)));
  }
}

/// Audit log sheet: calls, network access and errors reported by the host.
class _AuditSheet extends StatefulWidget {
  const _AuditSheet({
    required this.plugin,
    required this.controller,
    required this.title,
    required this.emptyLabel,
    required this.errorLabel,
    required this.retryLabel,
    required this.onLoad,
  });

  final PluginInfo plugin;
  final ScrollController controller;
  final String title;
  final String emptyLabel;
  final String errorLabel;
  final String retryLabel;
  final Future<List<PluginAuditEntry>> Function() onLoad;

  @override
  State<_AuditSheet> createState() => _AuditSheetState();
}

class _AuditSheetState extends State<_AuditSheet> {
  List<PluginAuditEntry>? _entries;
  String? _error;
  bool _loading = true;

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  Future<void> _load() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final entries = await widget.onLoad();
      if (!mounted) return;
      setState(() {
        _entries = entries;
        _loading = false;
      });
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() {
        _error = error.message;
        _loading = false;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _error = widget.errorLabel;
        _loading = false;
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    return Column(
      children: <Widget>[
        Padding(
          padding: const EdgeInsets.all(14),
          child: Row(
            children: <Widget>[
              Expanded(
                child: Text(
                  '${widget.title} · ${widget.plugin.name}',
                  style: const TextStyle(
                    fontWeight: FontWeight.w700,
                    fontSize: 15,
                  ),
                ),
              ),
              IconButton(
                icon: const Icon(Icons.refresh),
                tooltip: widget.retryLabel,
                onPressed: _loading ? null : () => unawaited(_load()),
              ),
            ],
          ),
        ),
        const Divider(height: 1),
        Expanded(child: _content()),
      ],
    );
  }

  Widget _content() {
    if (_loading) return const ListSkeleton(count: 5, itemHeight: 64);
    final error = _error;
    if (error != null) {
      return ErrorView(
        message: error,
        onRetry: () => unawaited(_load()),
        retryLabel: widget.retryLabel,
      );
    }
    final entries = _entries ?? const <PluginAuditEntry>[];
    if (entries.isEmpty) {
      return EmptyView(
        title: widget.emptyLabel,
        icon: Icons.receipt_long_outlined,
      );
    }
    return ListView.separated(
      controller: widget.controller,
      padding: const EdgeInsets.all(12),
      itemCount: entries.length,
      separatorBuilder: (_, __) => const Divider(height: 1),
      itemBuilder: (context, index) {
        final entry = entries[index];
        final color = entry.isError
            ? AppColors.danger
            : entry.isWarning
                ? AppColors.accent
                : AppColors.textMuted;
        return ListTile(
          dense: true,
          leading: Icon(Icons.circle, size: 10, color: color),
          title: Text(entry.message.isEmpty ? entry.level : entry.message),
          subtitle: Text(
            <String>[
              if (entry.at != null)
                entry.at!.toLocal().toString().split('.').first,
              if (entry.method != null) entry.method!,
              if (entry.url != null) entry.url!,
              if (entry.durationMs != null) '${entry.durationMs} ms',
            ].join(' · '),
            maxLines: 2,
            overflow: TextOverflow.ellipsis,
          ),
          trailing: entry.code == null
              ? null
              : Text(entry.code!, style: TextStyle(color: color, fontSize: 11)),
        );
      },
    );
  }
}

/// Configuration form generated from the plugin's own `configSchema`.
class _ConfigSheet extends StatefulWidget {
  const _ConfigSheet({required this.plugin, required this.onSave});

  final PluginInfo plugin;
  final Future<PluginInfo> Function(Map<String, dynamic> config) onSave;

  @override
  State<_ConfigSheet> createState() => _ConfigSheetState();
}

class _ConfigSheetState extends State<_ConfigSheet> {
  final Map<String, String> _values = <String, String>{};
  bool _saving = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    for (final field in widget.plugin.configFields) {
      final value = field.defaultValue;
      _values[field.key] = value == null ? '' : value.toString();
    }
  }

  @override
  Widget build(BuildContext context) {
    final l10n = AppLocalizations.of(context);
    final fields = widget.plugin.configFields;
    return SafeArea(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Text(
              l10n.pluginsConfig,
              style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 16),
            ),
            const SizedBox(height: 8),
            if (fields.isEmpty)
              Text(
                l10n.pluginsConfigEmpty,
                style: const TextStyle(color: AppColors.textMuted, fontSize: 12),
              ),
            Flexible(
              child: SingleChildScrollView(
                child: Column(
                  children: <Widget>[
                    for (final field in fields) _field(field),
                  ],
                ),
              ),
            ),
            if (_error != null)
              Padding(
                padding: const EdgeInsets.only(top: 8),
                child: Text(
                  _error!,
                  style: const TextStyle(color: AppColors.danger, fontSize: 12),
                ),
              ),
            const SizedBox(height: 12),
            Row(
              children: <Widget>[
                Expanded(
                  child: Text(
                    l10n.pluginsConfigHint,
                    style: const TextStyle(
                      color: AppColors.textMuted,
                      fontSize: 11,
                    ),
                  ),
                ),
                FilledButton(
                  onPressed: _saving ? null : () => unawaited(_save()),
                  child: _saving
                      ? const SizedBox(
                          width: 16,
                          height: 16,
                          child: CircularProgressIndicator(strokeWidth: 2),
                        )
                      : Text(l10n.actionSave),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  Widget _field(PluginConfigField field) {
    final value = _values[field.key] ?? '';
    final label = field.required ? '${field.label} *' : field.label;
    if (field.type == PluginConfigFieldType.boolean) {
      return SwitchListTile(
        value: value.toLowerCase() == 'true',
        onChanged: (bool next) =>
            setState(() => _values[field.key] = next ? 'true' : 'false'),
        title: Text(label),
        subtitle:
            field.description == null ? null : Text(field.description!),
      );
    }
    if (field.type == PluginConfigFieldType.select && field.options.isNotEmpty) {
      return Padding(
        padding: const EdgeInsets.only(bottom: 8),
        child: DropdownButtonFormField<String>(
          value: field.options.contains(value) ? value : null,
          decoration: InputDecoration(labelText: label),
          items: <DropdownMenuItem<String>>[
            for (final option in field.options)
              DropdownMenuItem<String>(value: option, child: Text(option)),
          ],
          onChanged: (String? next) =>
              setState(() => _values[field.key] = next ?? ''),
        ),
      );
    }
    return Padding(
      padding: const EdgeInsets.only(bottom: 8),
      child: TextFormField(
        initialValue: value,
        decoration: InputDecoration(
          labelText: label,
          helperText: field.description,
        ),
        keyboardType: field.type == PluginConfigFieldType.number
            ? const TextInputType.numberWithOptions(decimal: true)
            : TextInputType.text,
        onChanged: (String next) => _values[field.key] = next,
      ),
    );
  }

  Future<void> _save() async {
    final l10n = AppLocalizations.of(context);
    setState(() {
      _saving = true;
      _error = null;
    });
    final config = <String, dynamic>{};
    for (final field in widget.plugin.configFields) {
      final raw = _values[field.key] ?? '';
      if (field.required && raw.trim().isEmpty) {
        setState(() {
          _saving = false;
          _error = l10n.pluginsConfigRequired(field.label);
        });
        return;
      }
      if (raw.isEmpty && !field.required) continue;
      config[field.key] = field.coerce(raw);
    }
    try {
      await widget.onSave(config);
      if (!mounted) return;
      Navigator.of(context).pop(true);
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() {
        _saving = false;
        _error = error.message;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _saving = false;
        _error = l10n.labelError;
      });
    }
  }
}

/// Install form: manifest + module paths, validated locally before upload.
class _InstallSheet extends StatefulWidget {
  const _InstallSheet({required this.onInstall});

  final Future<PluginInfo> Function({
    required String manifestPath,
    required String modulePath,
  }) onInstall;

  @override
  State<_InstallSheet> createState() => _InstallSheetState();
}

class _InstallSheetState extends State<_InstallSheet> {
  final TextEditingController _manifest = TextEditingController();
  final TextEditingController _module = TextEditingController();
  bool _busy = false;
  String? _error;
  PluginInfo? _preview;

  @override
  void dispose() {
    _manifest.dispose();
    _module.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final l10n = AppLocalizations.of(context);
    return SafeArea(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Text(
              l10n.pluginsInstall,
              style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 16),
            ),
            const SizedBox(height: 6),
            Text(
              l10n.pluginsInstallHint,
              style: const TextStyle(color: AppColors.textMuted, fontSize: 12),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: _manifest,
              decoration: InputDecoration(
                labelText: l10n.pluginsManifestPath,
                border: const OutlineInputBorder(),
              ),
            ),
            const SizedBox(height: 10),
            TextField(
              controller: _module,
              decoration: InputDecoration(
                labelText: l10n.pluginsModulePath,
                border: const OutlineInputBorder(),
              ),
            ),
            const SizedBox(height: 8),
            OutlinedButton.icon(
              onPressed: _busy ? null : () => unawaited(_validate()),
              icon: const Icon(Icons.fact_check_outlined, size: 18),
              label: Text(l10n.pluginsValidate),
            ),
            if (_preview != null)
              Padding(
                padding: const EdgeInsets.only(top: 10),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: <Widget>[
                    Text(
                      '${_preview!.name} v${_preview!.version}',
                      style: const TextStyle(fontWeight: FontWeight.w600),
                    ),
                    Text(
                      l10n.pluginsApiVersion(_preview!.apiVersion),
                      style: const TextStyle(
                        color: AppColors.textMuted,
                        fontSize: 12,
                      ),
                    ),
                    Text(
                      _preview!.integrityHash,
                      style: const TextStyle(
                        fontFamily: 'monospace',
                        fontSize: 11,
                        color: AppColors.textMuted,
                      ),
                    ),
                    if (_preview!.legalNote != null)
                      Text(
                        _preview!.legalNote!,
                        style: const TextStyle(
                          color: AppColors.textMuted,
                          fontSize: 11,
                          fontStyle: FontStyle.italic,
                        ),
                      ),
                  ],
                ),
              ),
            if (_error != null)
              Padding(
                padding: const EdgeInsets.only(top: 8),
                child: Text(
                  _error!,
                  style: const TextStyle(color: AppColors.danger, fontSize: 12),
                ),
              ),
            const SizedBox(height: 14),
            Row(
              mainAxisAlignment: MainAxisAlignment.end,
              children: <Widget>[
                TextButton(
                  onPressed: _busy ? null : () => Navigator.of(context).pop(),
                  child: Text(l10n.actionCancel),
                ),
                const SizedBox(width: 8),
                FilledButton(
                  onPressed: _busy ? null : () => unawaited(_install()),
                  child: _busy
                      ? const SizedBox(
                          width: 16,
                          height: 16,
                          child: CircularProgressIndicator(strokeWidth: 2),
                        )
                      : Text(l10n.pluginsInstall),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _validate() async {
    setState(() {
      _error = null;
      _preview = null;
    });
    // Captured before the first `await`: no BuildContext across an async gap.
    final l10n = AppLocalizations.of(context);
    try {
      final file = File(_manifest.text.trim());
      if (!await file.exists()) {
        throw PluginManifestException(
          l10n.pluginsFileMissing(_manifest.text.trim()),
        );
      }
      final info = parsePluginManifest(
        await file.readAsString(),
        moduleFileName: _module.text.trim(),
      );
      if (!mounted) return;
      setState(() => _preview = info);
    } on PluginManifestException catch (error) {
      if (!mounted) return;
      setState(() => _error = error.message);
    } catch (_) {
      if (!mounted) return;
      setState(() => _error = l10n.labelError);
    }
  }

  Future<void> _install() async {
    final l10n = AppLocalizations.of(context);
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final installed = await widget.onInstall(
        manifestPath: _manifest.text,
        modulePath: _module.text,
      );
      if (!mounted) return;
      Navigator.of(context).pop(installed);
    } on PluginManifestException catch (error) {
      if (!mounted) return;
      setState(() {
        _busy = false;
        _error = error.message;
      });
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() {
        _busy = false;
        _error = error.message;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _busy = false;
        _error = l10n.labelError;
      });
    }
  }
}
