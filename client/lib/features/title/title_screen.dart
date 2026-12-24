import 'dart:ui' show ImageFilter;

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/network/endpoints.dart';
import 'package:mangaflow/core/router/app_router.dart';
import 'package:mangaflow/core/storage/local_store.dart';
import 'package:mangaflow/core/theme/app_colors.dart';
import 'package:mangaflow/core/utils/formatters.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';
import 'package:mangaflow/widgets/cover_image.dart';
import 'package:mangaflow/widgets/empty_view.dart';
import 'package:mangaflow/widgets/error_view.dart';
import 'package:mangaflow/widgets/section_header.dart';
import 'package:mangaflow/widgets/shimmer.dart';
import 'package:mangaflow/widgets/title_card_tile.dart';

/// Detail of a single title. `CatalogRepository` has no detail call, so the
/// payload is fetched straight through the API client.
///
/// The detail endpoint normally inlines `chapters`; when it does not, the
/// dedicated chapters endpoint is consulted and merged into the detail JSON.
final _titleDetailProvider =
    FutureProvider.autoDispose.family<TitleDetail, String>((ref, titleId) async {
  final api = ref.read(apiClientProvider);
  final json = await api.getJson(Endpoints.title(titleId));
  final rawChapters = json['chapters'];
  if (rawChapters is List && rawChapters.isNotEmpty) {
    return TitleDetail.fromJson(json);
  }
  final resp = await api.getJson(Endpoints.titleChapters(titleId));
  final items = (resp['items'] as List?) ?? const <dynamic>[];
  final chapters = items
      .map((e) => Chapter.fromJson(Map<String, dynamic>.from(e as Map)))
      .toList();
  return TitleDetail.fromJson(<String, dynamic>{
    ...json,
    'chapters': chapters.map((c) => c.toJson()).toList(),
  });
});

class TitleScreen extends ConsumerStatefulWidget {
  const TitleScreen({super.key, required this.titleId});

  final String titleId;

  @override
  ConsumerState<TitleScreen> createState() => _TitleScreenState();
}

class _TitleScreenState extends ConsumerState<TitleScreen> {
  static const double _expandedHeight = 340;
  static const double _collapseThreshold = 200;

  final ScrollController _scrollController = ScrollController();
  final Set<String> _downloading = <String>{};
  bool _expanded = false;
  bool _showTitle = false;

  @override
  void initState() {
    super.initState();
    _scrollController.addListener(_onScroll);
  }

  @override
  void dispose() {
    _scrollController.removeListener(_onScroll);
    _scrollController.dispose();
    super.dispose();
  }

  void _onScroll() {
    final next = _scrollController.hasClients &&
        _scrollController.offset > _collapseThreshold;
    if (next != _showTitle) {
      setState(() => _showTitle = next);
    }
  }

  @override
  Widget build(BuildContext context) {
    final l10n = AppLocalizations.of(context);
    final detailAsync = ref.watch(_titleDetailProvider(widget.titleId));
    final store = ref.watch(localStoreProvider);
    // Local read-progress / favourites are not reactive on their own.
    ref.watch(libraryRevisionProvider);

    return Scaffold(
      backgroundColor: AppColors.bg,
      body: detailAsync.when(
        loading: () => _buildLoading(),
        error: (error, _) => _buildError(error),
        data: (detail) => _buildContent(context, l10n, detail, store),
      ),
    );
  }

  // ---------------------------------------------------------------- states

  Widget _buildLoading() {
    return ListView(
      padding: const EdgeInsets.fromLTRB(16, kToolbarHeight + 24, 16, 24),
      children: const <Widget>[
        TitleGridSkeleton(count: 4),
        SizedBox(height: 24),
        ListSkeleton(count: 6),
      ],
    );
  }

  Widget _buildError(Object error) {
    return ListView(
      padding: const EdgeInsets.all(24),
      children: <Widget>[
        const SizedBox(height: kToolbarHeight),
        ErrorView(
          message: error is ApiException ? error.message : error.toString(),
          onRetry: () =>
              ref.invalidate(_titleDetailProvider(widget.titleId)),
        ),
      ],
    );
  }

  // --------------------------------------------------------------- content

  Widget _buildContent(
    BuildContext context,
    AppLocalizations l10n,
    TitleDetail detail,
    LocalStore store,
  ) {
    final api = ref.read(apiClientProvider);
    final card = detail.card;
    final history = store.historyFor(widget.titleId);
    final resume = _resumeChapter(detail, history);
    final isFavorite = store.isFavorite(card.id);
    final first = detail.chapters.isEmpty ? null : detail.chapters.first;

    return CustomScrollView(
      controller: _scrollController,
      slivers: <Widget>[
        SliverAppBar(
          expandedHeight: _expandedHeight,
          pinned: true,
          title: AnimatedOpacity(
            opacity: _showTitle ? 1 : 0,
            duration: const Duration(milliseconds: 150),
            child: Text(
              card.title,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
            ),
          ),
          flexibleSpace: FlexibleSpaceBar(
            background: ClipRect(
              child: Stack(
                fit: StackFit.expand,
                children: <Widget>[
                  Hero(
                    tag: 'cover-${card.id}',
                    child: CoverImage(
                      url: card.coverFor(api.baseUrl),
                      fit: BoxFit.cover,
                    ),
                  ),
                  BackdropFilter(
                    filter: ImageFilter.blur(sigmaX: 12, sigmaY: 12),
                    child: const ColoredBox(color: Colors.black45),
                  ),
                  const DecoratedBox(
                    decoration: BoxDecoration(
                      gradient: LinearGradient(
                        begin: Alignment.topCenter,
                        end: Alignment.bottomCenter,
                        colors: <Color>[Colors.transparent, AppColors.bg],
                        stops: <double>[0.45, 1],
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
        SliverToBoxAdapter(
          child: Padding(
            padding: const EdgeInsets.fromLTRB(16, 16, 16, 0),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                _buildHeaderRow(context, l10n, detail, api.baseUrl),
                const SizedBox(height: 16),
                _buildActionRow(
                  context,
                  l10n,
                  detail,
                  store,
                  resume: resume,
                  isFavorite: isFavorite,
                  first: first,
                ),
                const SizedBox(height: 20),
                _buildSynopsis(context, l10n, card),
                const SizedBox(height: 20),
                _buildInfo(context, l10n, detail),
                if (detail.related.isNotEmpty) ...<Widget>[
                  const SizedBox(height: 20),
                  SectionHeader(title: l10n.titleRelated),
                  const SizedBox(height: 12),
                  _buildRelated(context, detail),
                ],
                const SizedBox(height: 8),
              ],
            ),
          ),
        ),
        SliverToBoxAdapter(
          child: Padding(
            padding: const EdgeInsets.fromLTRB(16, 16, 16, 4),
            child: SectionHeader(title: l10n.titleChapters),
          ),
        ),
        if (detail.chapters.isEmpty)
          SliverToBoxAdapter(
            child: Padding(
              padding: const EdgeInsets.symmetric(vertical: 24),
              child: EmptyView(
                title: l10n.titleNoChapters,
                icon: Icons.menu_book_outlined,
              ),
            ),
          )
        else
          SliverList(
            delegate: SliverChildBuilderDelegate(
              (context, index) => _buildChapterTile(
                context,
                l10n,
                detail,
                store,
                detail.chapters[index],
              ),
              childCount: detail.chapters.length,
            ),
          ),
        const SliverToBoxAdapter(child: SizedBox(height: 24)),
      ],
    );
  }

  Widget _buildHeaderRow(
    BuildContext context,
    AppLocalizations l10n,
    TitleDetail detail,
    String baseUrl,
  ) {
    final card = detail.card;
    final textTheme = Theme.of(context).textTheme;
    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: <Widget>[
        CoverImage(
          url: card.coverFor(baseUrl),
          width: 110,
          height: 165,
          radius: 12,
        ),
        const SizedBox(width: 14),
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: <Widget>[
              Text(
                card.title,
                style: textTheme.headlineSmall,
                maxLines: 3,
                overflow: TextOverflow.ellipsis,
              ),
              if (card.altTitles.isNotEmpty) ...<Widget>[
                const SizedBox(height: 4),
                Text(
                  card.altTitles.join(' · '),
                  style: textTheme.bodySmall?.copyWith(
                    color: AppColors.textMuted,
                    fontStyle: FontStyle.italic,
                  ),
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                ),
              ],
              const SizedBox(height: 10),
              Wrap(
                spacing: 6,
                runSpacing: 6,
                children: <Widget>[
                  _chip(
                    context,
                    '${l10n.titleType}: '
                    '${TitleCardTile.typeLabel(card.type)}',
                  ),
                  _chip(
                    context,
                    '${l10n.titleStatus}: ${_statusLabel(l10n, card.status)}',
                  ),
                  if (card.year != null) _chip(context, '${card.year}'),
                  if (card.rating != null)
                    Chip(
                      avatar: const Icon(
                        Icons.star,
                        size: 14,
                        color: AppColors.accent,
                      ),
                      label: Text(Formatters.rating(card.rating)),
                      labelStyle: textTheme.labelSmall,
                      visualDensity: VisualDensity.compact,
                      materialTapTargetSize:
                          MaterialTapTargetSize.shrinkWrap,
                    ),
                ],
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _chip(BuildContext context, String text) {
    return Chip(
      label: Text(text),
      labelStyle: Theme.of(context).textTheme.labelSmall,
      visualDensity: VisualDensity.compact,
      materialTapTargetSize: MaterialTapTargetSize.shrinkWrap,
    );
  }

  Widget _buildActionRow(
    BuildContext context,
    AppLocalizations l10n,
    TitleDetail detail,
    LocalStore store, {
    required Chapter? resume,
    required bool isFavorite,
    required Chapter? first,
  }) {
    final busy = first != null && _downloading.contains(first.id);
    final downloaded = first != null && store.isDownloaded(first.id);
    return Row(
      children: <Widget>[
        Expanded(
          child: FilledButton.icon(
            onPressed: resume == null ? null : () => _openReader(resume),
            icon: const Icon(Icons.play_arrow),
            label: Text(
              resume == null || store.historyFor(widget.titleId) == null
                  ? l10n.titleRead
                  : l10n.titleContinue,
            ),
          ),
        ),
        const SizedBox(width: 8),
        IconButton(
          tooltip: isFavorite
              ? l10n.titleRemoveFromFavorites
              : l10n.titleAddToFavorites,
          onPressed: () => _toggleFavorite(detail.card),
          icon: Icon(
            isFavorite ? Icons.favorite : Icons.favorite_border,
            color: isFavorite ? AppColors.accent : null,
          ),
        ),
        if (first != null)
          PopupMenuButton<String>(
            tooltip: l10n.actionMore,
            icon: const Icon(Icons.more_vert),
            onSelected: (value) {
              if (value == 'download') {
                _downloadChapter(first, detail.card);
              } else if (value == 'delete') {
                _deleteChapter(first);
              }
            },
            itemBuilder: (context) => <PopupMenuEntry<String>>[
              if (!downloaded)
                PopupMenuItem<String>(
                  value: 'download',
                  enabled: !busy,
                  child: Row(
                    children: <Widget>[
                      busy
                          ? const SizedBox(
                              width: 20,
                              height: 20,
                              child: CircularProgressIndicator(strokeWidth: 2),
                            )
                          : const Icon(Icons.download_outlined),
                      const SizedBox(width: 12),
                      Text(
                        busy
                            ? l10n.titleDownloading
                            : l10n.titleDownloadChapter,
                      ),
                    ],
                  ),
                )
              else
                PopupMenuItem<String>(
                  value: 'delete',
                  child: Row(
                    children: <Widget>[
                      const Icon(Icons.delete_outline),
                      const SizedBox(width: 12),
                      Text(l10n.titleDeleteDownload),
                    ],
                  ),
                ),
            ],
          ),
      ],
    );
  }

  Widget _buildSynopsis(
    BuildContext context,
    AppLocalizations l10n,
    TitleCard card,
  ) {
    final description = (card.description ?? '').trim();
    if (description.isEmpty) {
      return const SizedBox.shrink();
    }
    final canToggle = description.length > 220;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: <Widget>[
        SectionHeader(title: l10n.titleDescription),
        const SizedBox(height: 8),
        Text(
          description,
          style: Theme.of(context).textTheme.bodyMedium,
          maxLines: _expanded ? null : 4,
          overflow: _expanded ? TextOverflow.visible : TextOverflow.ellipsis,
        ),
        if (canToggle)
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton(
              onPressed: () => setState(() => _expanded = !_expanded),
              child: Text(_expanded ? l10n.titleShowLess : l10n.titleShowMore),
            ),
          ),
      ],
    );
  }

  Widget _buildInfo(
    BuildContext context,
    AppLocalizations l10n,
    TitleDetail detail,
  ) {
    final authors = detail.authors.where((a) => a.trim().isNotEmpty).toList();
    final artists = detail.artists.where((a) => a.trim().isNotEmpty).toList();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: <Widget>[
        SectionHeader(title: l10n.titleInfo),
        const SizedBox(height: 8),
        if (authors.isNotEmpty)
          _InfoRow(label: l10n.titleAuthors, value: authors.join(', ')),
        if (artists.isNotEmpty)
          _InfoRow(label: l10n.titleArtists, value: artists.join(', ')),
        _InfoRow(
          label: l10n.titleTranslationStatus,
          value: _translationLabel(l10n, detail.card.translationStatus),
        ),
      ],
    );
  }

  Widget _buildRelated(BuildContext context, TitleDetail detail) {
    return SizedBox(
      height: 230,
      child: ListView.separated(
        scrollDirection: Axis.horizontal,
        padding: EdgeInsets.zero,
        itemCount: detail.related.length,
        separatorBuilder: (_, __) => const SizedBox(width: 12),
        itemBuilder: (context, index) {
          final related = detail.related[index];
          return TitleCardTile(
            title: related,
            width: 140,
            onTap: (card) => context.push(AppRoutes.title(card.id)),
          );
        },
      ),
    );
  }

  Widget _buildChapterTile(
    BuildContext context,
    AppLocalizations l10n,
    TitleDetail detail,
    LocalStore store,
    Chapter chapter,
  ) {
    final downloaded = store.isDownloaded(chapter.id);
    final bookmarked = store.isBookmarked(chapter.id);
    final busy = _downloading.contains(chapter.id);
    final pagesCount = chapter.pagesCount;

    return ListTile(
      contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 2),
      onTap: () => _openReader(chapter),
      onLongPress: downloaded ? () => _deleteChapter(chapter) : null,
      title: Text(
        chapter.displayName,
        maxLines: 2,
        overflow: TextOverflow.ellipsis,
      ),
      subtitle: pagesCount != null && pagesCount > 0
          ? Text(
              l10n.titleChaptersCount(pagesCount),
              style: Theme.of(context).textTheme.bodySmall?.copyWith(
                    color: AppColors.textMuted,
                  ),
            )
          : null,
      trailing: Row(
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          IconButton(
            visualDensity: VisualDensity.compact,
            onPressed: () => _toggleBookmark(chapter),
            icon: Icon(
              bookmarked ? Icons.bookmark : Icons.bookmark_border,
              color: bookmarked ? AppColors.accent : null,
            ),
          ),
          if (busy)
            const Padding(
              padding: EdgeInsets.all(12),
              child: SizedBox(
                width: 20,
                height: 20,
                child: CircularProgressIndicator(strokeWidth: 2),
              ),
            )
          else
            IconButton(
              visualDensity: VisualDensity.compact,
              tooltip: downloaded
                  ? l10n.titleDeleteDownload
                  : l10n.titleDownloadChapter,
              onPressed: downloaded
                  ? () => _deleteChapter(chapter)
                  : () => _downloadChapter(chapter, detail.card),
              icon: Icon(
                downloaded ? Icons.download_done : Icons.download_outlined,
                color: downloaded ? AppColors.success : null,
              ),
            ),
          if (chapter.read)
            const Padding(
              padding: EdgeInsets.only(left: 4, right: 4),
              child: Icon(
                Icons.check_circle,
                size: 18,
                color: AppColors.success,
              ),
            ),
        ],
      ),
    );
  }

  // --------------------------------------------------------------- helpers

  Chapter? _resumeChapter(TitleDetail detail, HistoryEntry? history) {
    if (detail.chapters.isEmpty) {
      return null;
    }
    if (history != null) {
      for (final chapter in detail.chapters) {
        if (chapter.id == history.chapterId) {
          return chapter;
        }
      }
    }
    return detail.chapters.first;
  }

  String _statusLabel(AppLocalizations l10n, String status) {
    switch (status) {
      case 'ongoing':
        return l10n.catalogStatusOngoing;
      case 'completed':
        return l10n.catalogStatusCompleted;
      case 'hiatus':
        return l10n.catalogStatusHiatus;
      case 'dropped':
        return l10n.catalogStatusDropped;
      default:
        return l10n.catalogStatusUnknown;
    }
  }

  String _translationLabel(AppLocalizations l10n, String status) {
    switch (status) {
      case 'partial':
        return l10n.titleTranslationPartial;
      case 'full':
        return l10n.titleTranslationFull;
      case 'none':
      default:
        return l10n.titleTranslationNone;
    }
  }

  void _openReader(Chapter chapter) {
    context.push(AppRoutes.reader(chapter.id, titleId: widget.titleId));
  }

  Future<void> _toggleFavorite(TitleCard card) async {
    await ref.read(localStoreProvider).toggleFavorite(card);
    if (!mounted) {
      return;
    }
    ref.read(libraryRevisionProvider.notifier).state++;
  }

  Future<void> _toggleBookmark(Chapter chapter) async {
    await ref.read(localStoreProvider).toggleBookmark(chapter);
    if (!mounted) {
      return;
    }
    ref.read(libraryRevisionProvider.notifier).state++;
  }

  Future<void> _downloadChapter(Chapter chapter, TitleCard title) async {
    if (_downloading.contains(chapter.id)) {
      return;
    }
    setState(() => _downloading.add(chapter.id));
    try {
      final api = ref.read(apiClientProvider);
      final json = await api.getJson(Endpoints.chapter(chapter.id));
      if (!mounted) {
        return;
      }
      final rawPages = (json['pages'] as List?) ?? const <dynamic>[];
      final pages = rawPages
          .map((e) => ChapterPage.fromJson(Map<String, dynamic>.from(e as Map)))
          .toList();
      await ref.read(downloadManagerProvider).downloadChapter(
            chapter: chapter,
            title: title,
            pages: pages,
          );
      if (!mounted) {
        return;
      }
      ref.read(libraryRevisionProvider.notifier).state++;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(AppLocalizations.of(context).titleDownloadDone)),
      );
    } catch (_) {
      if (!mounted) {
        return;
      }
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(AppLocalizations.of(context).titleDownloadFailed),
        ),
      );
    } finally {
      if (mounted) {
        setState(() => _downloading.remove(chapter.id));
      }
    }
  }

  Future<void> _deleteChapter(Chapter chapter) async {
    try {
      await ref.read(downloadManagerProvider).deleteChapter(chapter.id);
      if (!mounted) {
        return;
      }
      ref.read(libraryRevisionProvider.notifier).state++;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(AppLocalizations.of(context).titleDeleteDownload),
        ),
      );
    } catch (_) {
      if (!mounted) {
        return;
      }
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(AppLocalizations.of(context).titleDownloadFailed),
        ),
      );
    }
  }
}

class _InfoRow extends StatelessWidget {
  const _InfoRow({required this.label, required this.value});

  final String label;
  final String value;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          SizedBox(
            width: 120,
            child: Text(
              label,
              style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                    color: AppColors.textMuted,
                  ),
            ),
          ),
          Expanded(
            child: Text(
              value,
              style: Theme.of(context).textTheme.bodyMedium,
            ),
          ),
        ],
      ),
    );
  }
}
