import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:mangaflow/core/config/app_constants.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/network/endpoints.dart';
import 'package:mangaflow/core/router/app_router.dart';
import 'package:mangaflow/core/theme/app_colors.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';
import 'package:mangaflow/widgets/empty_view.dart';
import 'package:mangaflow/widgets/error_view.dart';
import 'package:mangaflow/widgets/shimmer.dart';

/// Source management: enable/disable, health check and the legal notice.
class SourcesScreen extends ConsumerStatefulWidget {
  const SourcesScreen({super.key});

  @override
  ConsumerState<SourcesScreen> createState() => _SourcesScreenState();
}

class _SourcesScreenState extends ConsumerState<SourcesScreen> {
  static const String _bannerKey = 'mangaflow.sourcesBanner.dismissed';

  List<SourceInfo> _sources = const <SourceInfo>[];
  final Map<String, SourceCheck> _checks = <String, SourceCheck>{};
  final Set<String> _checking = <String>{};
  final Set<String> _busy = <String>{};

  bool _loading = true;
  String? _error;
  bool _bannerDismissed = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) {
        return;
      }
      unawaited(_loadBanner());
      unawaited(_load());
    });
  }

  @override
  Widget build(BuildContext context) {
    final l10n = AppLocalizations.of(context);
    return Scaffold(
      appBar: AppBar(
        title: Text(l10n.sourcesTitle),
        actions: <Widget>[
          // The plugin registry is the "management" side of what this screen
          // shows at runtime (docs/CONTRACTS.md §1.8).
          IconButton(
            icon: const Icon(Icons.extension_outlined),
            tooltip: l10n.pluginsTitle,
            onPressed: () => context.go(AppRoutes.plugins),
          ),
          IconButton(
            icon: const Icon(Icons.refresh),
            tooltip: l10n.sourcesReload,
            onPressed: () => unawaited(_load(reload: true)),
          ),
        ],
      ),
      body: _body(l10n),
    );
  }

  // -------------------------------------------------------------------------
  // body
  // -------------------------------------------------------------------------

  Widget _body(AppLocalizations l10n) {
    if (_loading && _sources.isEmpty) {
      return const Padding(
        padding: EdgeInsets.all(16),
        child: ListSkeleton(),
      );
    }
    if (_error != null && _sources.isEmpty) {
      return ErrorView(
        message: _error!,
        onRetry: () => unawaited(_load()),
        retryLabel: l10n.actionRetry,
      );
    }
    return ListView(
      padding: const EdgeInsets.fromLTRB(16, 12, 16, 24),
      children: <Widget>[
        if (!_bannerDismissed) _legalBanner(l10n),
        if (_sources.isEmpty)
          SizedBox(
            height: 280,
            child: EmptyView(
              title: l10n.sourcesEmpty,
              icon: Icons.extension_outlined,
            ),
          )
        else
          for (final source in _sources) _sourceCard(l10n, source),
        const SizedBox(height: 16),
        _footerCard(l10n),
      ],
    );
  }

  Widget _legalBanner(AppLocalizations l10n) {
    return Card(
      color: AppColors.surfaceAlt,
      margin: const EdgeInsets.only(bottom: 16),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 12, 8, 8),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              children: <Widget>[
                const Icon(Icons.gavel_outlined, color: AppColors.accent),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    l10n.sourcesWarningTitle,
                    style: const TextStyle(
                      fontWeight: FontWeight.w600,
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
                l10n.sourcesWarningBody,
                style: const TextStyle(
                  color: AppColors.textMuted,
                  fontSize: 12,
                ),
              ),
            ),
            Align(
              alignment: Alignment.centerRight,
              child: TextButton(
                onPressed: () => unawaited(_showWarning(l10n)),
                child: Text(l10n.sourcesShowWarning),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _sourceCard(AppLocalizations l10n, SourceInfo source) {
    final check = _checks[source.id];
    final checking = _checking.contains(source.id);
    final busy = _busy.contains(source.id);
    final legalNote = source.legalNote;
    return Card(
      margin: const EdgeInsets.only(bottom: 12),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 8, 8, 12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              children: <Widget>[
                Expanded(
                  child: Text(
                    source.name,
                    style: const TextStyle(
                      fontWeight: FontWeight.w600,
                      fontSize: 15,
                    ),
                  ),
                ),
                Switch(
                  value: source.enabled,
                  onChanged: busy
                      ? null
                      : (bool value) => unawaited(_setEnabled(source, value)),
                ),
              ],
            ),
            Text(
              '${l10n.labelVersion} ${source.version}',
              style: const TextStyle(color: AppColors.textMuted, fontSize: 12),
            ),
            if (source.languages.isNotEmpty)
              Text(
                source.languages.join(', '),
                style: const TextStyle(
                  color: AppColors.textMuted,
                  fontSize: 12,
                ),
              ),
            if (source.contentTypes.isNotEmpty)
              Text(
                source.contentTypes.join(' · '),
                style: const TextStyle(
                  color: AppColors.textMuted,
                  fontSize: 12,
                ),
              ),
            if (legalNote != null && legalNote.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: 6, right: 8),
                child: Text(
                  legalNote,
                  style: const TextStyle(
                    color: AppColors.textMuted,
                    fontSize: 11,
                    fontStyle: FontStyle.italic,
                  ),
                ),
              ),
            const SizedBox(height: 8),
            Row(
              children: <Widget>[
                if (source.requiresConfig)
                  Chip(
                    visualDensity: VisualDensity.compact,
                    avatar: const Icon(
                      Icons.settings_outlined,
                      size: 14,
                      color: AppColors.textMuted,
                    ),
                    label: Text(l10n.sourcesRequiresConfig),
                  ),
                if (check != null)
                  Chip(
                    visualDensity: VisualDensity.compact,
                    avatar: Icon(
                      check.healthy
                          ? Icons.check_circle_outline
                          : Icons.error_outline,
                      size: 14,
                      color: check.healthy
                          ? AppColors.success
                          : AppColors.danger,
                    ),
                    label: Text(
                      check.healthy
                          ? l10n.sourcesHealthy
                          : l10n.sourcesUnhealthy,
                    ),
                  ),
                if (check?.latencyMs != null)
                  Padding(
                    padding: const EdgeInsets.only(left: 8),
                    child: Text(
                      '${check!.latencyMs} ms',
                      style: const TextStyle(
                        color: AppColors.textMuted,
                        fontSize: 12,
                      ),
                    ),
                  ),
                const Spacer(),
                if (checking)
                  const Padding(
                    padding: EdgeInsets.all(12),
                    child: SizedBox(
                      width: 18,
                      height: 18,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    ),
                  )
                else
                  TextButton.icon(
                    onPressed: () => unawaited(_check(source.id)),
                    icon: const Icon(Icons.wifi_tethering, size: 16),
                    label: Text(l10n.sourcesCheck),
                  ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  Widget _footerCard(AppLocalizations l10n) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Text(
              l10n.sourcesAddTitle,
              style: const TextStyle(fontWeight: FontWeight.w600),
            ),
            const SizedBox(height: 8),
            Text(
              l10n.sourcesAddBody,
              style: const TextStyle(color: AppColors.textMuted, fontSize: 13),
            ),
            const SizedBox(height: 12),
            const SelectableText(
              'backend/app/sources/plugins/',
              style: TextStyle(fontFamily: 'monospace', fontSize: 12),
            ),
            const SizedBox(height: 4),
            SelectableText(
              'POST ${Endpoints.apiPrefix}${Endpoints.sourcesReload}',
              style: const TextStyle(
                fontFamily: 'monospace',
                fontSize: 12,
                color: AppColors.accent,
              ),
            ),
          ],
        ),
      ),
    );
  }

  // -------------------------------------------------------------------------
  // data
  // -------------------------------------------------------------------------

  Future<void> _loadBanner() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final dismissed = prefs.getBool(_bannerKey) ?? false;
      if (!mounted) {
        return;
      }
      setState(() {
        _bannerDismissed = dismissed;
      });
    } catch (_) {
      // SharedPreferences is best effort only.
    }
  }

  Future<void> _dismissBanner() async {
    setState(() {
      _bannerDismissed = true;
    });
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setBool(_bannerKey, true);
    } catch (_) {
      // Ignored: the banner stays hidden for this session.
    }
  }

  Future<void> _showWarning(AppLocalizations l10n) async {
    await showDialog<void>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text(l10n.sourcesWarningTitle),
        content: SingleChildScrollView(child: Text(l10n.sourcesWarningBody)),
        actions: <Widget>[
          TextButton(
            onPressed: () {
              Navigator.of(dialogContext).pop();
              unawaited(_dismissBanner());
            },
            child: Text(l10n.sourcesDismiss),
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
      final repository = ref.read(sourcesRepositoryProvider);
      final list = reload ? await repository.reload() : await repository.list();
      if (!mounted) {
        return;
      }
      setState(() {
        _sources = list;
        _loading = false;
      });
      if (reload) {
        final l10n = AppLocalizations.of(context);
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(l10n.sourcesReloaded(list.length)),
            duration: AppConstants.toastDuration,
          ),
        );
      }
    } on ApiException catch (error) {
      if (!mounted) {
        return;
      }
      setState(() {
        _error = error.message;
        _loading = false;
      });
    } catch (_) {
      if (!mounted) {
        return;
      }
      setState(() {
        _error = AppLocalizations.of(context).labelError;
        _loading = false;
      });
    }
  }

  Future<void> _setEnabled(SourceInfo source, bool enabled) async {
    setState(() {
      _busy.add(source.id);
    });
    try {
      final updated = await ref
          .read(sourcesRepositoryProvider)
          .setEnabled(source.id, enabled);
      if (!mounted) {
        return;
      }
      setState(() {
        _busy.remove(source.id);
        _sources = <SourceInfo>[
          for (final item in _sources)
            if (item.id == updated.id) updated else item,
        ];
      });
    } on ApiException catch (error) {
      if (!mounted) {
        return;
      }
      setState(() {
        _busy.remove(source.id);
      });
      _snackApiError(error);
    } catch (_) {
      if (!mounted) {
        return;
      }
      setState(() {
        _busy.remove(source.id);
      });
    }
  }

  Future<void> _check(String sourceId) async {
    setState(() {
      _checking.add(sourceId);
    });
    try {
      final result = await ref.read(sourcesRepositoryProvider).check(sourceId);
      if (!mounted) {
        return;
      }
      setState(() {
        _checking.remove(sourceId);
        _checks[sourceId] = result;
      });
    } on ApiException catch (error) {
      if (!mounted) {
        return;
      }
      setState(() {
        _checking.remove(sourceId);
      });
      _snackApiError(error);
    } catch (_) {
      if (!mounted) {
        return;
      }
      setState(() {
        _checking.remove(sourceId);
      });
    }
  }

  void _snack(String message) {
    if (!mounted) {
      return;
    }
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(content: Text(message), duration: AppConstants.toastDuration),
    );
  }

  /// `409` means the source needs configuration before it can be used, which is
  /// more useful than the generic backend detail.
  void _snackApiError(ApiException error) {
    if (!mounted) {
      return;
    }
    final l10n = AppLocalizations.of(context);
    _snack(
      error.statusCode == 409 ? l10n.errorSourceDisabled : error.message,
    );
  }
}
