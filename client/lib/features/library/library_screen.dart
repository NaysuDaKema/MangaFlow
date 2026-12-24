import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:mangaflow/core/config/app_config.dart';
import 'package:mangaflow/core/router/app_router.dart';
import 'package:mangaflow/core/theme/app_colors.dart';
import 'package:mangaflow/core/utils/formatters.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/data/repositories/library_repository.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';
import 'package:mangaflow/widgets/cover_image.dart';
import 'package:mangaflow/widgets/empty_view.dart';
import 'package:mangaflow/widgets/title_grid.dart';
import 'package:mangaflow/widgets/warming_up_view.dart';

/// Offline-first library: favourites, history, bookmarks and downloads.
///
/// Every tab renders straight from the local store and refreshes from the
/// server in the background; `libraryRevisionProvider` triggers the rebuild
/// after any local write.
class LibraryScreen extends ConsumerStatefulWidget {
  const LibraryScreen({super.key, this.initialTab});

  /// One of `favorites`, `history`, `bookmarks`, `downloads`.
  final String? initialTab;

  @override
  ConsumerState<LibraryScreen> createState() => _LibraryScreenState();
}

class _LibraryScreenState extends ConsumerState<LibraryScreen>
    with SingleTickerProviderStateMixin {
  static const List<String> _tabs = <String>[
    'favorites',
    'history',
    'bookmarks',
    'downloads',
  ];

  late final TabController _tabController;
  late int _lastIndex;

  /// `true` when the last server sync failed because the free instance is
  /// waking up. The library keeps rendering from the local store; only a banner
  /// is added.
  bool _serverWarming = false;

  @override
  void initState() {
    super.initState();
    final initial = _tabs.indexOf(widget.initialTab ?? 'favorites');
    _lastIndex = initial < 0 ? 0 : initial;
    _tabController = TabController(
      length: _tabs.length,
      vsync: this,
      initialIndex: _lastIndex,
    );
    _tabController.addListener(_handleTabChanged);
    WidgetsBinding.instance.addPostFrameCallback((_) => unawaited(_sync()));
  }

  @override
  void didUpdateWidget(covariant LibraryScreen oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.initialTab != oldWidget.initialTab &&
        widget.initialTab != null) {
      final index = _tabs.indexOf(widget.initialTab!);
      if (index >= 0 && index != _tabController.index) {
        // `didUpdateWidget` runs inside the build phase; animating here would
        // notify listeners (and call setState) mid-build.
        WidgetsBinding.instance.addPostFrameCallback((_) {
          if (!mounted) {
            return;
          }
          _tabController.animateTo(index);
        });
      }
    }
  }

  @override
  void dispose() {
    _tabController.removeListener(_handleTabChanged);
    _tabController.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final l10n = AppLocalizations.of(context);
    final repository = ref.watch(libraryRepositoryProvider);
    ref.watch(libraryRevisionProvider);
    final desktop = AppConfig.isDesktop ||
        MediaQuery.sizeOf(context).width >= AppConfig.desktopBreakpoint;

    final labels = <String>[
      l10n.libraryFavorites,
      l10n.libraryHistory,
      l10n.libraryBookmarks,
      l10n.libraryDownloads,
    ];

    final tabs = <Widget>[
      _favoritesTab(context, repository, l10n),
      _historyTab(context, repository, l10n),
      _bookmarksTab(context, repository, l10n),
      _downloadsTab(context, repository, l10n),
    ];

    return Scaffold(
      appBar: AppBar(
        title: Text(l10n.libraryTitle),
        actions: <Widget>[
          if (_tabController.index == 1)
            IconButton(
              icon: const Icon(Icons.delete_sweep_outlined),
              tooltip: l10n.libraryClearHistory,
              onPressed: _confirmClearHistory,
            ),
          // Offline CBZ export/import (D-13) lives next to the download list it
          // operates on.
          IconButton(
            icon: const Icon(Icons.archive_outlined),
            tooltip: l10n.libraryCbzAction,
            onPressed: () => context.go(AppRoutes.cbz),
          ),
          IconButton(
            icon: const Icon(Icons.refresh),
            tooltip: l10n.actionRefresh,
            onPressed: () => unawaited(_sync()),
          ),
        ],
      ),
      body: Column(
        children: <Widget>[
          // The library is offline-first: while the free instance wakes up, the
          // local content stays on screen and only this banner is added.
          if (_serverWarming)
            WarmingUpBanner(onRetry: () => unawaited(_sync())),
          if (desktop)
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 12, 16, 4),
              child: SegmentedButton<int>(
                showSelectedIcon: false,
                segments: <ButtonSegment<int>>[
                  for (var i = 0; i < labels.length; i++)
                    ButtonSegment<int>(value: i, label: Text(labels[i])),
                ],
                selected: <int>{_tabController.index},
                onSelectionChanged: (Set<int> selection) {
                  if (selection.isEmpty) {
                    return;
                  }
                  _tabController.animateTo(selection.first);
                },
              ),
            )
          else
            TabBar(
              controller: _tabController,
              tabs: <Widget>[
                for (final label in labels) Tab(text: label),
              ],
            ),
          Expanded(
            child: desktop
                ? IndexedStack(index: _tabController.index, children: tabs)
                : TabBarView(controller: _tabController, children: tabs),
          ),
        ],
      ),
    );
  }

  // -------------------------------------------------------------------------
  // tabs
  // -------------------------------------------------------------------------

  Widget _favoritesTab(
    BuildContext context,
    LibraryRepository repository,
    AppLocalizations l10n,
  ) {
    final titles = repository.localFavorites;
    if (titles.isEmpty) {
      return EmptyView(
        title: l10n.libraryEmptyFavorites,
        subtitle: l10n.libraryOfflineNotice,
        icon: Icons.favorite_border,
      );
    }
    return TitleGrid(
      titles: titles,
      padding: const EdgeInsets.all(16),
      onTap: (TitleCard title) => context.push(AppRoutes.title(title.id)),
    );
  }

  Widget _historyTab(
    BuildContext context,
    LibraryRepository repository,
    AppLocalizations l10n,
  ) {
    final entries = repository.localHistory;
    if (entries.isEmpty) {
      return EmptyView(title: l10n.libraryEmptyHistory, icon: Icons.history);
    }
    return ListView.builder(
      padding: const EdgeInsets.symmetric(vertical: 8),
      itemCount: entries.length,
      itemBuilder: (context, index) {
        final entry = entries[index];
        return Dismissible(
          key: ValueKey<String>('history:${entry.titleId}'),
          direction: DismissDirection.endToStart,
          background: Container(
            color: AppColors.danger,
            alignment: Alignment.centerRight,
            padding: const EdgeInsets.symmetric(horizontal: 20),
            child: const Icon(Icons.delete_outline, color: Colors.white),
          ),
          onDismissed: (DismissDirection direction) =>
              unawaited(_removeHistory(entry.titleId)),
          child: ListTile(
            leading: CoverImage(
              url: entry.coverUrl ?? '',
              width: 44,
              height: 62,
            ),
            title: Text(
              entry.titleName,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
            ),
            subtitle: Text(
              '${l10n.readerChapter} '
              '${Formatters.chapterNumber(entry.chapterNumber)} · '
              '${Formatters.progressPercent(entry.progress)}',
            ),
            onTap: () => context.push(
              AppRoutes.reader(entry.chapterId, titleId: entry.titleId),
            ),
            trailing: IconButton(
              icon: const Icon(Icons.close),
              tooltip: l10n.libraryRemoveFromHistory,
              onPressed: () => unawaited(_removeHistory(entry.titleId)),
            ),
          ),
        );
      },
    );
  }

  Widget _bookmarksTab(
    BuildContext context,
    LibraryRepository repository,
    AppLocalizations l10n,
  ) {
    final chapters = repository.localBookmarks;
    if (chapters.isEmpty) {
      return EmptyView(
        title: l10n.libraryEmptyBookmarks,
        icon: Icons.bookmark_border,
      );
    }
    return ListView.builder(
      padding: const EdgeInsets.symmetric(vertical: 8),
      itemCount: chapters.length,
      itemBuilder: (context, index) {
        final chapter = chapters[index];
        return ListTile(
          leading: const Icon(Icons.bookmark_border, color: AppColors.accent),
          title: Text(
            chapter.displayName,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
          ),
          subtitle: Text(Formatters.relativeDate(chapter.publishedAt)),
          onTap: () => context.push(
            AppRoutes.reader(chapter.id, titleId: chapter.titleId),
          ),
          trailing: IconButton(
            icon: const Icon(Icons.delete_outline),
            tooltip: l10n.actionDelete,
            onPressed: () => unawaited(_removeBookmark(chapter)),
          ),
        );
      },
    );
  }

  Widget _downloadsTab(
    BuildContext context,
    LibraryRepository repository,
    AppLocalizations l10n,
  ) {
    final downloads = repository.localDownloads;
    if (downloads.isEmpty) {
      return EmptyView(
        title: l10n.libraryEmptyDownloads,
        icon: Icons.download_outlined,
      );
    }
    final totalBytes = downloads.fold<int>(
      0,
      (int sum, DownloadRecord record) => sum + record.sizeBytes,
    );
    return ListView.builder(
      padding: const EdgeInsets.symmetric(vertical: 8),
      itemCount: downloads.length + 1,
      itemBuilder: (context, index) {
        if (index == 0) {
          return ListTile(
            dense: true,
            leading: const Icon(Icons.storage, color: AppColors.textMuted),
            title: Text(
              l10n.libraryDownloadedSize(Formatters.fileSize(totalBytes)),
            ),
          );
        }
        final record = downloads[index - 1];
        return ListTile(
          leading: const Icon(Icons.download_outlined, color: AppColors.accent),
          title: Text(
            record.titleName,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
          ),
          subtitle: Text(
            '${l10n.readerChapter} '
            '${Formatters.chapterNumber(record.chapterNumber)} · '
            '${Formatters.fileSize(record.sizeBytes)}',
          ),
          trailing: IconButton(
            icon: const Icon(Icons.delete_outline),
            tooltip: l10n.actionDelete,
            onPressed: () => unawaited(_confirmDeleteDownload(record)),
          ),
        );
      },
    );
  }

  // -------------------------------------------------------------------------
  // actions
  // -------------------------------------------------------------------------

  void _handleTabChanged() {
    if (!mounted || _tabController.index == _lastIndex) {
      return;
    }
    _lastIndex = _tabController.index;
    setState(() {});
  }

  Future<void> _sync() async {
    // `LibraryRepository.syncFromServer` deliberately swallows per-section
    // failures (the local library stays authoritative offline), so the cold-start
    // state is read from the shared `/health` probe instead: one extra request,
    // no change to the offline-first contract.
    final warmup = ref.read(serverWarmupProvider);
    await Future.wait<void>(<Future<void>>[
      ref.read(libraryRepositoryProvider).syncFromServer(),
      warmup.warmUp(),
    ]);
    if (!mounted) {
      return;
    }
    setState(() => _serverWarming = warmup.isWarming);
    ref.read(libraryRevisionProvider.notifier).state++;
  }

  Future<void> _removeHistory(String titleId) async {
    await ref.read(libraryRepositoryProvider).removeHistory(titleId);
    if (!mounted) {
      return;
    }
    ref.read(libraryRevisionProvider.notifier).state++;
  }

  Future<void> _removeBookmark(Chapter chapter) async {
    await ref.read(libraryRepositoryProvider).toggleBookmark(chapter);
    if (!mounted) {
      return;
    }
    ref.read(libraryRevisionProvider.notifier).state++;
  }

  Future<void> _confirmClearHistory() async {
    final l10n = AppLocalizations.of(context);
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text(l10n.libraryClearHistory),
        content: Text(l10n.libraryClearHistoryConfirm),
        actions: <Widget>[
          TextButton(
            onPressed: () => Navigator.of(dialogContext).pop(false),
            child: Text(l10n.actionCancel),
          ),
          FilledButton(
            onPressed: () => Navigator.of(dialogContext).pop(true),
            child: Text(l10n.actionClear),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) {
      return;
    }
    await ref.read(libraryRepositoryProvider).clearHistory();
    if (!mounted) {
      return;
    }
    ref.read(libraryRevisionProvider.notifier).state++;
  }

  Future<void> _confirmDeleteDownload(DownloadRecord record) async {
    final l10n = AppLocalizations.of(context);
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text(record.titleName),
        content: Text(l10n.libraryDeleteDownloadConfirm),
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
    if (confirmed != true || !mounted) {
      return;
    }
    await ref.read(downloadManagerProvider).deleteChapter(record.chapterId);
    if (!mounted) {
      return;
    }
    ref.read(libraryRevisionProvider.notifier).state++;
  }
}
