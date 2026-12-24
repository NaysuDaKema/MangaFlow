import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/router/app_router.dart';
import 'package:mangaflow/core/theme/app_colors.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/data/repositories/updates_repository.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';
import 'package:mangaflow/widgets/cover_image.dart';
import 'package:mangaflow/widgets/empty_view.dart';
import 'package:mangaflow/widgets/error_view.dart';
import 'package:mangaflow/widgets/shimmer.dart';

/// `/updates` — the new-chapter feed (`docs/CONTRACTS.md` §1.6).
///
/// The feed is rendered **as returned by the backend**: no client-side
/// deduplication (D-07). The only local derivations are the "new" badge from
/// [UpdateEntry.isNew] and the subscription-only toggle, which is a query
/// parameter the backend applies.
class UpdatesScreen extends ConsumerStatefulWidget {
  const UpdatesScreen({super.key});

  @override
  ConsumerState<UpdatesScreen> createState() => _UpdatesScreenState();
}

class _UpdatesScreenState extends ConsumerState<UpdatesScreen> {
  UpdatesFeed _feed = UpdatesFeed.empty;
  bool _loading = true;
  bool _onlySubscriptions = false;
  String? _error;

  /// Entries whose "seen" POST is in flight, so the row can be dimmed.
  final Set<String> _acking = <String>{};

  UpdateJob? _job;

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
        title: Text(l10n.updatesTitle),
        actions: <Widget>[
          IconButton(
            icon: const Icon(Icons.bookmark_outline),
            tooltip: l10n.subscriptionsTitle,
            onPressed: () => context.go(AppRoutes.subscriptions),
          ),
          IconButton(
            icon: const Icon(Icons.refresh),
            tooltip: l10n.actionRefresh,
            onPressed: _loading ? null : () => unawaited(_load()),
          ),
        ],
      ),
      body: Column(
        children: <Widget>[
          _toolbar(l10n),
          if (_job != null && !(_job!.isTerminal)) _jobBanner(l10n, _job!),
          Expanded(child: _body(l10n)),
        ],
      ),
    );
  }

  // ------------------------------------------------------------------- chrome

  Widget _toolbar(AppLocalizations l10n) {
    return Padding(
      padding: const EdgeInsets.fromLTRB(12, 8, 12, 0),
      child: Row(
        children: <Widget>[
          Expanded(
            child: FilterChip(
              label: Text(l10n.updatesOnlySubscriptions),
              selected: _onlySubscriptions,
              onSelected: (bool value) {
                setState(() => _onlySubscriptions = value);
                unawaited(_load());
              },
            ),
          ),
          const SizedBox(width: 8),
          FilledButton.icon(
            onPressed: _loading ? null : () => unawaited(_checkNow()),
            icon: _loading
                ? const SizedBox(
                    width: 16,
                    height: 16,
                    child: CircularProgressIndicator(strokeWidth: 2),
                  )
                : const Icon(Icons.cloud_sync_outlined, size: 18),
            label: Text(l10n.updatesCheckNow),
          ),
        ],
      ),
    );
  }

  Widget _jobBanner(AppLocalizations l10n, UpdateJob job) {
    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 12, 16, 0),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Text(
            l10n.updatesJobRunning(job.sourcesDone, job.sourcesTotal),
            style: const TextStyle(color: AppColors.textMuted, fontSize: 12),
          ),
          const SizedBox(height: 6),
          LinearProgressIndicator(value: job.progress),
        ],
      ),
    );
  }

  Widget _body(AppLocalizations l10n) {
    if (_loading && _feed.isEmpty) {
      return const ListSkeleton();
    }
    if (_error != null && _feed.isEmpty) {
      return ErrorView(
        message: _error!,
        onRetry: () => unawaited(_load()),
        retryLabel: l10n.actionRetry,
      );
    }
    if (_feed.isEmpty) {
      return RefreshIndicator(
        onRefresh: _load,
        child: ListView(
          children: <Widget>[
            SizedBox(
              height: 420,
              child: EmptyView(
                title: l10n.updatesEmpty,
                subtitle: _onlySubscriptions
                    ? l10n.updatesEmptySubscriptions
                    : l10n.updatesEmptySubtitle,
                icon: Icons.notifications_none,
                action: FilledButton.icon(
                  onPressed: () => unawaited(_checkNow()),
                  icon: const Icon(Icons.cloud_sync_outlined, size: 18),
                  label: Text(l10n.updatesCheckNow),
                ),
              ),
            ),
          ],
        ),
      );
    }

    return RefreshIndicator(
      onRefresh: _load,
      child: ListView.builder(
        padding: const EdgeInsets.fromLTRB(12, 8, 12, 24),
        itemCount: _feed.entries.length,
        itemBuilder: (context, index) => _entryCard(l10n, _feed.entries[index]),
      ),
    );
  }

  Widget _entryCard(AppLocalizations l10n, UpdateEntry entry) {
    final busy = _acking.contains(entry.id);
    return Card(
      margin: const EdgeInsets.only(bottom: 10),
      child: InkWell(
        borderRadius: BorderRadius.circular(AppColors.cardRadius),
        onTap: () => unawaited(_open(entry)),
        child: Padding(
          padding: const EdgeInsets.all(10),
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: <Widget>[
              SizedBox(
                width: 48,
                height: 66,
                child: CoverImage(
                  url: entry.coverUrl,
                  radius: 6,
                ),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: <Widget>[
                    Row(
                      children: <Widget>[
                        Expanded(
                          child: Text(
                            entry.titleName,
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: const TextStyle(
                              fontWeight: FontWeight.w600,
                              fontSize: 14,
                            ),
                          ),
                        ),
                        if (entry.isNew)
                          Container(
                            padding: const EdgeInsets.symmetric(
                              horizontal: 8,
                              vertical: 2,
                            ),
                            decoration: BoxDecoration(
                              color: AppColors.accent,
                              borderRadius: BorderRadius.circular(10),
                            ),
                            child: Text(
                              l10n.updatesNewBadge,
                              style: const TextStyle(
                                color: Colors.black,
                                fontSize: 10,
                                fontWeight: FontWeight.w700,
                              ),
                            ),
                          ),
                      ],
                    ),
                    const SizedBox(height: 4),
                    Text(
                      entry.displayName,
                      maxLines: 2,
                      overflow: TextOverflow.ellipsis,
                      style: const TextStyle(
                        color: AppColors.textMuted,
                        fontSize: 12,
                      ),
                    ),
                    if (entry.sourceId.isNotEmpty)
                      Text(
                        entry.sourceId,
                        style: const TextStyle(
                          color: AppColors.textMuted,
                          fontSize: 11,
                        ),
                      ),
                  ],
                ),
              ),
              // 48 dp minimum touch target (D-15), even though the glyph is 20.
              ConstrainedBox(
                constraints: const BoxConstraints(minWidth: 48, minHeight: 48),
                child: IconButton(
                  icon: busy
                      ? const SizedBox(
                          width: 16,
                          height: 16,
                          child: CircularProgressIndicator(strokeWidth: 2),
                        )
                      : Icon(
                          entry.isNew
                              ? Icons.mark_email_read_outlined
                              : Icons.check_circle_outline,
                          size: 20,
                        ),
                  tooltip: l10n.updatesMarkSeen,
                  onPressed: busy ? null : () => unawaited(_ack(<String>[entry.id])),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  // --------------------------------------------------------------------- data

  Future<void> _load() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final feed = await ref.read(updatesRepositoryProvider).feed(
            onlySubscriptions: _onlySubscriptions,
          );
      if (!mounted) return;
      setState(() {
        _feed = feed;
        _loading = false;
      });
      ref.read(updateBadgeProvider.notifier).state = feed.badgeCount;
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

  /// `POST /updates/refresh`, then poll `/updates/jobs/{id}` so the button
  /// reports real progress instead of pretending the walk is instant.
  Future<void> _checkNow() async {
    final l10n = AppLocalizations.of(context);
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final repository = ref.read(updatesRepositoryProvider);
      final started = await repository.refresh();
      if (!mounted) return;
      setState(() => _job = started);

      var job = started;
      if (started.id.isNotEmpty) {
        job = await repository.waitForJob(
          started.id,
          onTick: (UpdateJob tick) {
            if (mounted) setState(() => _job = tick);
          },
        );
      }
      if (!mounted) return;
      setState(() {
        _job = job;
        _loading = false;
      });
      await _load();
      if (!mounted) return;
      final found = job.newEntries;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(l10n.updatesCheckDone(found))),
      );
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() {
        _loading = false;
        _job = null;
      });
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(error.message)),
      );
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _loading = false;
        _job = null;
        _error = AppLocalizations.of(context).labelError;
      });
    }
  }

  /// Opening an entry acks it (`POST /updates/ack`) and, when it is a chapter,
  /// deep-links straight into the reader.
  Future<void> _open(UpdateEntry entry) async {
    await _ack(<String>[entry.id]);
    if (!mounted) return;
    final chapterId = entry.chapterId;
    if (chapterId == null || chapterId.isEmpty) {
      if (entry.titleId.isNotEmpty) {
        context.go(AppRoutes.title(entry.titleId));
      }
      return;
    }
    context.go(AppRoutes.reader(chapterId, titleId: entry.titleId));
  }

  Future<void> _ack(List<String> ids) async {
    if (ids.isEmpty) return;
    setState(() => _acking.addAll(ids));
    try {
      await ref.read(updatesRepositoryProvider).ack(ids);
      if (!mounted) return;
      final next = _feed.acknowledged(ids.toSet());
      setState(() {
        _feed = next;
        _acking.removeAll(ids);
      });
      ref.read(updateBadgeProvider.notifier).state = next.badgeCount;
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _acking.removeAll(ids);
        // The local badge stays as-is: pretending the ack succeeded would lose
        // the "new" marker the user still has not seen.
      });
    }
  }
}
