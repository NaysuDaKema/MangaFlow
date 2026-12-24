import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/router/app_router.dart';
import 'package:mangaflow/core/theme/app_colors.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';
import 'package:mangaflow/widgets/cover_image.dart';
import 'package:mangaflow/widgets/empty_view.dart';
import 'package:mangaflow/widgets/error_view.dart';
import 'package:mangaflow/widgets/shimmer.dart';

/// `/subscriptions` — notify mode, chapter filter, unsubscribe
/// (`docs/CONTRACTS.md` §1.6, §2.5).
class SubscriptionsScreen extends ConsumerStatefulWidget {
  const SubscriptionsScreen({super.key});

  @override
  ConsumerState<SubscriptionsScreen> createState() =>
      _SubscriptionsScreenState();
}

class _SubscriptionsScreenState extends ConsumerState<SubscriptionsScreen> {
  List<Subscription> _items = const <Subscription>[];
  final Set<String> _busy = <String>{};
  bool _loading = true;
  String? _error;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) unawaited(_load());
    });
  }

  @override
  Widget build(BuildContext context) {
    final l10n = AppLocalizations.of(context);
    return Scaffold(
      appBar: AppBar(
        title: Text(l10n.subscriptionsTitle),
        actions: <Widget>[
          IconButton(
            icon: const Icon(Icons.refresh),
            tooltip: l10n.actionRefresh,
            onPressed: _loading ? null : () => unawaited(_load()),
          ),
        ],
      ),
      body: _body(l10n),
    );
  }

  Widget _body(AppLocalizations l10n) {
    if (_loading && _items.isEmpty) {
      return const ListSkeleton(itemHeight: 110);
    }
    if (_error != null && _items.isEmpty) {
      return ErrorView(
        message: _error!,
        onRetry: () => unawaited(_load()),
        retryLabel: l10n.actionRetry,
      );
    }
    if (_items.isEmpty) {
      return EmptyView(
        title: l10n.subscriptionsEmpty,
        subtitle: l10n.subscriptionsEmptySubtitle,
        icon: Icons.bookmark_border,
      );
    }
    return RefreshIndicator(
      onRefresh: _load,
      child: ListView.builder(
        padding: const EdgeInsets.fromLTRB(12, 10, 12, 24),
        itemCount: _items.length,
        itemBuilder: (context, index) => _card(l10n, _items[index]),
      ),
    );
  }

  Widget _card(AppLocalizations l10n, Subscription item) {
    final busy = _busy.contains(item.titleId);
    return Card(
      margin: const EdgeInsets.only(bottom: 10),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(10, 10, 6, 10),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                SizedBox(
                  width: 44,
                  height: 60,
                  child: CoverImage(url: item.coverUrl, radius: 6),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: <Widget>[
                      Text(
                        item.titleName.isEmpty ? item.titleId : item.titleName,
                        maxLines: 2,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                          fontWeight: FontWeight.w600,
                          fontSize: 14,
                        ),
                      ),
                      if (item.unreadCount > 0)
                        Padding(
                          padding: const EdgeInsets.only(top: 4),
                          child: Text(
                            l10n.subscriptionsUnread(item.unreadCount),
                            style: const TextStyle(
                              color: AppColors.accent,
                              fontSize: 12,
                            ),
                          ),
                        ),
                      if (item.createdAt != null)
                        Text(
                          l10n.subscriptionsSince(
                            item.createdAt!.toLocal().toString().split(' ').first,
                          ),
                          style: const TextStyle(
                            color: AppColors.textMuted,
                            fontSize: 11,
                          ),
                        ),
                    ],
                  ),
                ),
                if (busy)
                  const Padding(
                    padding: EdgeInsets.all(12),
                    child: SizedBox(
                      width: 18,
                      height: 18,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    ),
                  ),
              ],
            ),
            const SizedBox(height: 8),
            Wrap(
              spacing: 8,
              runSpacing: 4,
              children: <Widget>[
                for (final mode in NotifyMode.values)
                  ChoiceChip(
                    label: Text(_modeLabel(l10n, mode)),
                    selected: item.notifyMode == mode,
                    onSelected: busy
                        ? null
                        : (bool selected) {
                            if (selected) {
                              unawaited(_patch(item, notifyMode: mode));
                            }
                          },
                  ),
              ],
            ),
            const Divider(height: 20),
            Text(
              l10n.subscriptionsFilterTitle,
              style: const TextStyle(
                color: AppColors.textMuted,
                fontSize: 12,
                fontWeight: FontWeight.w600,
              ),
            ),
            const SizedBox(height: 6),
            Wrap(
              spacing: 8,
              runSpacing: 4,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: <Widget>[
                _minNumberChip(l10n, item, busy),
                _languageChip(l10n, item, busy),
                FilterChip(
                  label: Text(l10n.subscriptionsSkipFillers),
                  selected: item.chaptersFilter.skipFillers,
                  onSelected: busy
                      ? null
                      : (bool value) => unawaited(
                            _patch(
                              item,
                              filter: item.chaptersFilter
                                  .copyWith(skipFillers: value),
                            ),
                          ),
                ),
              ],
            ),
            const SizedBox(height: 6),
            Row(
              children: <Widget>[
                // 48 dp target (D-15) for both actions.
                ConstrainedBox(
                  constraints:
                      const BoxConstraints(minWidth: 48, minHeight: 48),
                  child: TextButton.icon(
                    onPressed: () => context.go(AppRoutes.title(item.titleId)),
                    icon: const Icon(Icons.open_in_new, size: 16),
                    label: Text(l10n.subscriptionsOpenTitle),
                  ),
                ),
                const Spacer(),
                ConstrainedBox(
                  constraints:
                      const BoxConstraints(minWidth: 48, minHeight: 48),
                  child: TextButton.icon(
                    onPressed: busy
                        ? null
                        : () => unawaited(_unsubscribe(item)),
                    style: TextButton.styleFrom(
                      foregroundColor: AppColors.danger,
                    ),
                    icon: const Icon(Icons.notifications_off_outlined, size: 16),
                    label: Text(l10n.subscriptionsUnsubscribe),
                  ),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  Widget _minNumberChip(
    AppLocalizations l10n,
    Subscription item,
    bool busy,
  ) {
    final value = item.chaptersFilter.minNumber;
    return ActionChip(
      avatar: const Icon(Icons.filter_alt_outlined, size: 16),
      label: Text(
        value == null
            ? l10n.subscriptionsMinNumberAny
            : l10n.subscriptionsMinNumberFrom(_formatNumber(value)),
      ),
      onPressed: busy ? null : () => unawaited(_editMinNumber(item)),
    );
  }

  Widget _languageChip(AppLocalizations l10n, Subscription item, bool busy) {
    final value = item.chaptersFilter.language;
    return ActionChip(
      avatar: const Icon(Icons.language, size: 16),
      label: Text(
        value == null || value.isEmpty
            ? l10n.subscriptionsLanguageAny
            : value.toUpperCase(),
      ),
      onPressed: busy ? null : () => unawaited(_editLanguage(item)),
    );
  }

  String _modeLabel(AppLocalizations l10n, NotifyMode mode) {
    switch (mode) {
      case NotifyMode.all:
        return l10n.subscriptionsNotifyAll;
      case NotifyMode.newChapters:
        return l10n.subscriptionsNotifyNewChapters;
      case NotifyMode.muted:
        return l10n.subscriptionsNotifyMuted;
    }
  }

  static String _formatNumber(double value) => value == value.roundToDouble()
      ? value.toInt().toString()
      : value.toString();

  // --------------------------------------------------------------------- data

  Future<void> _load() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final items = await ref.read(subscriptionsRepositoryProvider).list();
      if (!mounted) return;
      setState(() {
        _items = items;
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
        _error = AppLocalizations.of(context).labelError;
        _loading = false;
      });
    }
  }

  Future<void> _patch(
    Subscription item, {
    NotifyMode? notifyMode,
    ChaptersFilter? filter,
  }) async {
    setState(() => _busy.add(item.titleId));
    try {
      final updated = await ref.read(subscriptionsRepositoryProvider).patch(
            titleId: item.titleId,
            notifyMode: notifyMode,
            filter: filter,
          );
      if (!mounted) return;
      setState(() {
        _busy.remove(item.titleId);
        // Keep server-populated fields that a 204 echo cannot carry.
        _items = <Subscription>[
          for (final current in _items)
            if (current.titleId == item.titleId)
              updated.copyWith(
                titleName: updated.titleName.isEmpty
                    ? current.titleName
                    : updated.titleName,
                coverUrl: updated.coverUrl ?? current.coverUrl,
                unreadCount: current.unreadCount,
                createdAtRaw: updated.createdAtRaw ?? current.createdAtRaw,
              )
            else
              current,
        ];
      });
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() => _busy.remove(item.titleId));
      _snack(error.message);
    } catch (_) {
      if (!mounted) return;
      setState(() => _busy.remove(item.titleId));
      _snack(AppLocalizations.of(context).labelError);
    }
  }

  Future<void> _unsubscribe(Subscription item) async {
    final l10n = AppLocalizations.of(context);
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text(l10n.subscriptionsUnsubscribe),
        content: Text(l10n.subscriptionsUnsubscribeConfirm(item.titleName)),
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

    setState(() => _busy.add(item.titleId));
    try {
      await ref.read(subscriptionsRepositoryProvider).remove(item.titleId);
      if (!mounted) return;
      setState(() {
        _busy.remove(item.titleId);
        _items = _items
            .where((current) => current.titleId != item.titleId)
            .toList(growable: false);
      });
      _snack(l10n.subscriptionsRemoved);
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() => _busy.remove(item.titleId));
      _snack(error.message);
    } catch (_) {
      if (!mounted) return;
      setState(() => _busy.remove(item.titleId));
      _snack(AppLocalizations.of(context).labelError);
    }
  }

  Future<void> _editMinNumber(Subscription item) async {
    final l10n = AppLocalizations.of(context);
    final controller = TextEditingController(
      text: item.chaptersFilter.minNumber == null
          ? ''
          : _formatNumber(item.chaptersFilter.minNumber!),
    );
    final result = await showDialog<String>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text(l10n.subscriptionsMinNumber),
        content: TextField(
          controller: controller,
          autofocus: true,
          keyboardType: const TextInputType.numberWithOptions(decimal: true),
          decoration: InputDecoration(hintText: l10n.subscriptionsMinNumberHint),
        ),
        actions: <Widget>[
          TextButton(
            onPressed: () => Navigator.of(dialogContext).pop(''),
            child: Text(l10n.subscriptionsMinNumberAny),
          ),
          FilledButton(
            onPressed: () => Navigator.of(dialogContext).pop(controller.text),
            child: Text(l10n.actionSave),
          ),
        ],
      ),
    );
    controller.dispose();
    if (result == null || !mounted) return;

    final trimmed = result.trim();
    if (trimmed.isEmpty) {
      await _patch(item, filter: item.chaptersFilter.copyWith(clearMinNumber: true));
      return;
    }
    final parsed = double.tryParse(trimmed.replaceAll(',', '.'));
    if (parsed == null) {
      _snack(l10n.subscriptionsMinNumberInvalid);
      return;
    }
    await _patch(item, filter: item.chaptersFilter.copyWith(minNumber: parsed));
  }

  Future<void> _editLanguage(Subscription item) async {
    final l10n = AppLocalizations.of(context);
    const options = <String>['ru', 'en', 'ja', 'ko', 'zh'];
    final picked = await showModalBottomSheet<String>(
      context: context,
      builder: (sheetContext) => SafeArea(
        child: ListView(
          shrinkWrap: true,
          children: <Widget>[
            ListTile(
              title: Text(l10n.subscriptionsLanguageAny),
              onTap: () => Navigator.of(sheetContext).pop(''),
            ),
            for (final code in options)
              ListTile(
                title: Text(code.toUpperCase()),
                selected: item.chaptersFilter.language == code,
                onTap: () => Navigator.of(sheetContext).pop(code),
              ),
          ],
        ),
      ),
    );
    if (picked == null || !mounted) return;
    await _patch(
      item,
      filter: picked.isEmpty
          ? item.chaptersFilter.copyWith(clearLanguage: true)
          : item.chaptersFilter.copyWith(language: picked),
    );
  }

  void _snack(String message) {
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(message)));
  }
}
